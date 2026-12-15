"""Owner-only Telegram flow and template management."""

import json
from pathlib import Path
import re
import shutil
import subprocess
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .render import inspect, render


class ApiError(Exception):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class LocalAPI:
    def __init__(self, endpoint: str, token: str):
        url = urlsplit(endpoint)
        if (url.scheme != 'http' or url.hostname not in {'127.0.0.1', '::1'}
                or url.path not in {'', '/'} or url.query or url.fragment or url.username):
            raise ValueError('Bot API должен работать на локальном адресе')
        if not re.fullmatch(r'[0-9]+:[a-zA-Z0-9_-]+', token):
            raise ValueError('Некорректный формат токена бота')
        self._url = f'{endpoint.rstrip("/")}/bot{token}/'
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def call(self, method: str, **payload):
        try:
            request = Request(self._url + method, json.dumps(payload).encode(),
                              {'Content-Type': 'application/json'})
            with self._opener.open(request, timeout=600 if method == 'sendVideo' else 60) as response:
                body = json.load(response)
        except (URLError, OSError, ValueError):
            raise ApiError(f'Нет корректного ответа Bot API: {method}') from None
        if not isinstance(body, dict) or body.get('ok') is not True or 'result' not in body:
            raise ApiError(f'Bot API не подтвердил операцию: {method}')
        return body['result']


ROLES = ('background', 'upper', 'banner', 'hook')
PROMPTS = ('фото или видео фона', 'верхнее видео', 'баннер', 'хук')
EXT = ({'.jpg', '.jpeg', '.png', '.mp4'}, {'.mp4'},
       {'.jpg', '.jpeg', '.png', '.mp4', '.gif'}, {'.mp4', '.gif'})


class Bot:
    def __init__(self, api: LocalAPI, *, owner_id: int, data: Path, api_files: Path | None = None):
        self.api = api
        self.owner = owner_id
        self.data = data.resolve()
        self.api_files = api_files.resolve(strict=True) if api_files is not None else None
        self.project_id: int | None = None
        self.step: int | None = None
        self.draft: dict[str, str] = {}
        self.slot = 1
        self.editing = False
        self.confirm_slot = None
        self.confirm_project = None
        self.busy = False
        self.choice_file = self.data / 'pending-choice.json'
        try:
            self.choice = json.loads(self.choice_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            self.choice = {}
        if type(self.choice.get('project')) is int:
            self.project_id = self.choice['project']

    def manifest(self, slot: int) -> Path:
        return self.data / 'templates' / str(slot) / 'template.json'

    def load_template(self, slot: int) -> dict:
        return json.loads(self.manifest(slot).read_text(encoding='utf-8'))

    def save_template(self, slot: int, layers: dict):
        manifest = self.manifest(slot)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        tmp = manifest.with_suffix('.tmp')
        tmp.write_text(json.dumps(layers), encoding='utf-8')
        tmp.replace(manifest)

    def templates(self):
        buttons = []
        for slot in (1, 2, 3):
            exists = self.manifest(slot).is_file()
            buttons.append((f'Шаблон {slot}' if exists else f'Создать шаблон {slot}',
                            f'tpl:{"edit" if exists else "new"}:{slot}'))
        self.say('Шаблоны', *buttons)

    def edit_menu(self, slot: int):
        layers = self.load_template(slot)
        buttons = []
        for index, role in enumerate(ROLES):
            buttons.append((f'Загрузить: {PROMPTS[index]}', f'tpl:replace:{slot}:{index}'))
            if role in layers:
                buttons.append((f'Убрать: {PROMPTS[index]}', f'tpl:remove:{slot}:{index}'))
        self.say(f'Шаблон {slot}', *buttons, ('Удалить шаблон', f'tpl:delete:{slot}'))

    def say(self, text: str, *buttons: tuple[str, str]):
        markup = {'reply_markup': {'inline_keyboard': [[{'text': label, 'callback_data': code}]
                  for label, code in buttons]}} if buttons else {}
        return self.api.call('sendMessage', chat_id=self.owner, text=text, **markup)

    def project(self, number: int) -> Path:
        return self.data / 'projects' / f'project-{number}'

    def remove_project(self, number: int):
        path = self.project(number)
        if path.resolve() != path:
            raise ValueError('Некорректная папка проекта')
        shutil.rmtree(path)
        if self.project_id == number:
            self.project_id = None

    def project_action(self, code: str) -> bool:
        match = re.fullmatch(r'(keep|delete|confirm-delete|cancel-delete|pick):([1-9][0-9]*)', code)
        if not match:
            return False
        action, token = match.groups()
        number = int(token)
        project = self.project(number)
        if project.resolve() != project or not (project / '.sent').is_file():
            return True
        if action == 'keep':
            (project / '.keep').touch()
            self.say('Проект оставлен на диске.')
        elif action == 'delete':
            self.confirm_project = number
            self.say('Удалить исходник и результат с диска? Сообщение в Telegram останется.',
                     ('Удалить с диска', f'confirm-delete:{number}'), ('Отмена', f'cancel-delete:{number}'))
        elif action == 'cancel-delete' and self.confirm_project == number:
            self.confirm_project = None
        elif action == 'confirm-delete' and self.confirm_project == number:
            self.confirm_project = None
            self.remove_project(number)
            self.say('Проект удалён с диска.')
        elif action == 'pick':
            self.project_id = number
            self.menu(number)
        return True

    def copy_file(self, file_id: str, target: Path):
        if self.api_files is None:
            from tempfile import TemporaryDirectory
            from .cloud import MAX_DOWNLOAD
            target.parent.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(target.parent).free < MAX_DOWNLOAD + 64_000_000:
                raise ValueError('Недостаточно места для скачивания')
            with TemporaryDirectory(dir=target.parent) as tmp:
                downloaded = Path(tmp) / target.name
                self.api.download(file_id, downloaded)
                metadata = inspect(downloaded)
                if target.suffix == '.mp4' and not metadata['duration']:
                    raise ValueError('Не удалось определить длительность видео')
                downloaded.replace(target)
            return
        result = self.api.call('getFile', file_id=file_id)
        path = result.get('file_path') if isinstance(result, dict) else None
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ApiError('Bot API не вернул локальный путь')
        src = Path(path).resolve(strict=True)
        if not src.is_relative_to(self.api_files) or not src.is_file():
            raise ValueError('Файл недоступен в каталоге Bot API')
        metadata = inspect(src)
        if target.suffix == '.mp4' and not metadata['duration']:
            raise ValueError('Не удалось определить длительность видео')
        target.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(target.parent).free < src.stat().st_size + 64_000_000:
            raise ValueError('Недостаточно места для сохранения файла')
        tmp = target.with_name(target.name + '.part')
        shutil.copyfile(src, tmp)
        tmp.replace(target)

    def menu(self, number: int, layout: int | None = None):
        if layout is None and self.choice.get('project') == number:
            layout = self.choice.get('layout')
        if layout is None:
            sent = self.say('Исходник сохранён. Выбери формат видео.',
                            *((f'Формат {i}', f'format:{number}:{i}') for i in (1, 2, 3)))
        else:
            buttons = [(f'Шаблон элементов {slot}', f'render:{number}:{layout}:{slot}')
                       if self.manifest(slot).is_file() else
                       (f'Создать шаблон элементов {slot}', f'new:{number}' if slot == 1 else f'new:{number}:{slot}')
                       for slot in (1, 2, 3)]
            sent = self.say(f'Формат {layout}. Выбери шаблон элементов видео.', *buttons)
        new_message = sent.get('message_id') if isinstance(sent, dict) else None
        old_message = self.choice.get('message')
        if old_message != new_message:
            self.clear_choice()
        self.choice = {'project': number, 'layout': layout, 'message': new_message}
        self.data.mkdir(parents=True, exist_ok=True)
        tmp = self.choice_file.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.choice), encoding='utf-8')
        tmp.replace(self.choice_file)

    def clear_choice(self):
        message = self.choice.get('message')
        self.choice_file.unlink(missing_ok=True)
        self.choice = {}
        if type(message) is int:
            try:
                self.api.call('deleteMessage', chat_id=self.owner, message_id=message)
            except ApiError:
                pass  # An old or already deleted Telegram message is not a blocker.

    def next_step(self):
        number, step = self.project_id, self.step
        if step == len(ROLES):
            self.save_template(self.slot, self.draft)
            self.step = None
            self.menu(number) if number is not None else self.templates()
        else:
            cancel = ('Отмена', 'tpl:cancel')
            if self.editing:
                self.say(f'Загрузи {PROMPTS[step]} для замены.', cancel)
                return
            skip = (f'skip:{number}:{step}' if number is not None and self.slot == 1
                    else f'tpl:skip:{self.slot}:{step}')
            self.say(f'Загрузи {PROMPTS[step]} или пропусти этот шаг.',
                     ('Пропустить', skip), cancel)

    def handle(self, update: dict, *, worker_busy: bool = False):
        callback = update.get('callback_query')
        message = callback.get('message', {}) if callback else update.get('message', {})
        chat = message.get('chat', {})
        sender = (callback or message).get('from', {})
        if chat.get('type') != 'private' or chat.get('id') != self.owner or sender.get('id') != self.owner:
            return
        if callback:
            self.api.call('answerCallbackQuery', callback_query_id=callback['id'])
        if self.busy or worker_busy:
            self.say('Бот занят монтажом или отправкой. Попробуй ещё раз после завершения.')
            return
        try:
            if callback:
                self.action(callback.get('data', ''))
            else:
                self.message(message)
        except (ValueError, OSError, ApiError, subprocess.SubprocessError):
            self.say('Не удалось обработать файл или выполнить действие. Проверь формат и место на диске.')

    def message(self, message: dict):
        if message.get('text') == '/start':
            self.say('Пришли или перешли исходное видео MP4. Меню шаблонов: /templates')
            return
        if message.get('text') in {'/templates', 'Шаблоны'}:
            self.confirm_slot = None
            self.next_step() if self.step is not None else self.templates()
            return
        kind = next((k for k in ('animation', 'video', 'document', 'photo') if k in message), None)
        if kind is None:
            return
        item = message[kind][-1] if kind == 'photo' else message[kind]
        if self.api_files is None:
            from .cloud import MAX_DOWNLOAD
            if type(item.get('file_size')) is int and item['file_size'] > MAX_DOWNLOAD:
                self.say('Этот файл больше 20 МБ. Для режима «только токен» пришли сжатую копию.')
                return
        default = {'photo': '.jpg', 'video': '.mp4', 'animation': '.mp4', 'document': ''}
        suffix = Path(item.get('file_name', '')).suffix.lower() or default[kind]
        number = message['message_id']
        if type(number) is not int or number < 1:
            return
        if self.step is not None:
            if suffix not in EXT[self.step]:
                self.say('Этот формат не подходит для текущего элемента.')
                self.next_step()
                return
            role = ROLES[self.step]
            name = f'{role}-{number}{suffix}'
            self.copy_file(item['file_id'], self.manifest(self.slot).parent / name)
            if self.editing:
                layers = self.load_template(self.slot)
                layers[role] = name
                self.save_template(self.slot, layers)
                self.step, self.editing = None, False
                self.edit_menu(self.slot)
                return
            self.draft[role] = name
            self.step += 1
            self.next_step()
        elif suffix == '.mp4':
            source = self.project(number) / 'source.mp4'
            if not source.is_file():
                self.copy_file(item['file_id'], source)
            previous = self.choice.get('project')
            if previous != number:
                self.clear_choice()
                if type(previous) is int and previous > 0:
                    folder = self.project(previous)
                    if folder.is_dir() and not (folder / '.sent').exists() and not any(folder.glob('result*.mp4')):
                        self.remove_project(previous)
            self.project_id = number
            self.menu(number)
        else:
            self.say('Исходник должен быть в формате MP4.')

    def action(self, code: str):
        if code.startswith('tpl:'):
            self.template_action(code)
            return
        if self.step is None and self.project_action(code):
            return
        fmt = re.fullmatch(r'format:([1-9][0-9]*):([123])', code)
        if self.step is None and fmt:
            number, layout = map(int, fmt.groups())
            if self.choice.get('project') == number and self.choice.get('layout') is None:
                self.menu(number, layout)
            return
        selection = re.fullmatch(r'render:([1-9][0-9]*):([123]):([123])(:retry)?', code)
        if self.step is None and selection:
            number, layout, slot = map(int, selection.groups()[:3])
            project = self.project(number)
            pending = self.choice.get('project') == number and self.choice.get('layout') == layout
            allowed = (project / f'.retry-{layout}-{slot}').is_file() if selection[4] else pending
            if allowed and project.resolve() == project and (project / 'source.mp4').is_file() and self.manifest(slot).is_file():
                if pending:
                    self.clear_choice()
                self.deliver(number, slot, layout)
            else:
                self.say('Этот выбор уже неактуален. Используй меню последнего исходника.')
            return
        legacy = re.fullmatch(r'render:([1-9][0-9]*)(?::([123]))?', code)
        if self.step is None and legacy:
            number, slot = int(legacy[1]), int(legacy[2] or 1)
            project = self.project(number)
            if (project.resolve() == project and self.result_path(number, slot, 1).is_file()
                    and self.manifest(slot).is_file()):
                self.deliver(number, slot)
            elif self.choice.get('project') == number:
                self.menu(number)
            return
        number = self.project_id
        if number is None:
            return
        create = re.fullmatch(rf'new:{number}(?::([123]))?', code)
        if create and self.step is None and self.choice.get('project') == number and self.choice.get('layout'):
            slot = int(create[1] or 1)
            if not self.manifest(slot).is_file():
                self.slot, self.step, self.draft = slot, 0, {}
                self.next_step()
        elif code == f'cancel:{number}' and self.step is not None:
            self.step, self.draft = None, {}
            self.menu(number)
        elif self.step is not None and not self.editing and self.slot == 1 and code == f'skip:{number}:{self.step}':
            self.step += 1
            self.next_step()


    def template_action(self, code: str):
        if code == 'tpl:cancel':
            self.step, self.editing, self.draft, self.confirm_slot = None, False, {}, None
            self.menu(self.project_id) if self.project_id is not None else self.templates()
            return
        if self.step is not None:
            if not self.editing and code == f'tpl:skip:{self.slot}:{self.step}':
                self.step += 1
                self.next_step()
            return
        match = re.fullmatch(r'tpl:(new|edit|replace|remove|delete|confirm):([123])(?::([0-3]))?', code)
        if not match:
            return
        action, slot, step = match.groups()
        slot = int(slot)
        if action != 'confirm':
            self.confirm_slot = None
        if not self.manifest(slot).is_file():
            if action == 'new':
                self.slot, self.step, self.draft = slot, 0, {}
                self.next_step()
            return
        if action == 'edit':
            self.edit_menu(slot)
        elif action == 'replace' and step is not None:
            self.slot, self.step, self.editing = slot, int(step), True
            self.next_step()
        elif action == 'remove' and step is not None:
            layers = self.load_template(slot)
            layers.pop(ROLES[int(step)], None)
            self.save_template(slot, layers)
            self.edit_menu(slot)
        elif action == 'delete':
            self.confirm_slot = slot
            self.say(f'Удалить шаблон {slot}? Проекты не изменятся.',
                     ('Удалить', f'tpl:confirm:{slot}'), ('Отмена', 'tpl:cancel'))
        elif action == 'confirm' and self.confirm_slot == slot:
            directory = self.manifest(slot).parent
            if directory.resolve() != directory:
                raise ValueError('Некорректная папка шаблона')
            shutil.rmtree(directory)
            self.confirm_slot = None
            self.templates()

    def deliver(self, number: int, slot: int, layout: int = 1):
        self.busy = True
        try:
            self._deliver(number, slot, layout)
        finally:
            self.busy = False

    def result_path(self, number: int, slot: int, layout: int) -> Path:
        if layout != 1:
            return self.project(number) / f'result-format{layout}-{slot}.mp4'
        return self.project(number) / ('result.mp4' if slot == 1 else f'result-{slot}.mp4')

    def _deliver(self, number: int, slot: int, layout: int):
        project = self.project(number)
        source = project / 'source.mp4'
        result = self.result_path(number, slot, layout)
        retry = f'render:{number}:{layout}:{slot}:retry'
        marker = project / f'.retry-{layout}-{slot}'
        marker.touch()
        template = self.load_template(slot)
        layers = {role: self.manifest(slot).parent / name for role, name in template.items()
                  if role in ROLES and re.fullmatch(rf'{role}-[0-9]+\.(jpg|jpeg|png|mp4|gif)', name)}
        if not result.is_file():
            if shutil.disk_usage(project).free < max(source.stat().st_size * 3, 64_000_000):
                self.say('Не хватает места для монтажа. Исходник сохранён.', ('Повторить', retry))
                return
            self.say('Начинаю монтаж.')
            try:
                from tempfile import TemporaryDirectory
                with TemporaryDirectory(dir=project) as tmp:
                    staged = Path(tmp) / 'result.mp4'
                    if layout != 1:
                        from .render import render_format2
                        render_format2(source, staged, **layers, hook_in_middle=layout == 3)
                    else:
                        render(source, staged, **layers, chroma_key=True)
                    staged.replace(result)
            except (ValueError, OSError, subprocess.SubprocessError):
                self.say('Монтаж не удался. Исходник сохранён.', ('Повторить', retry))
                return
        from .cloud import MAX_UPLOAD
        limit = MAX_UPLOAD if self.api_files is None else 2_000_000_000
        if result.stat().st_size > limit:
            self.say(f'Результат больше {limit // 1_000_000} МБ. Файл сохранён на диске.')
            return
        try:
            if self.api_files is None:
                sent = self.api.send_video(self.owner, result)
            else:
                sent = self.api.call('sendVideo', chat_id=self.owner, video=result.as_uri(), supports_streaming=True)
            if not isinstance(sent, dict) or type(sent.get('message_id')) is not int:
                raise ApiError('Не получен ID сообщения с результатом')
        except ApiError:
            self.say('Отправку видео подтвердить не удалось. Файл сохранён.',
                     ('Повторить отправку', retry))
            return
        if not (project / '.keep').exists():
            self.remove_project(number)
        else:
            marker.unlink(missing_ok=True)
        self.say('Видео отправлено. Готов принять новое видео.')
