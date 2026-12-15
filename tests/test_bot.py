from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import unquote, urlsplit

from videobot1.bot import Bot, LocalAPI
from test_render import probe


class BotFlow(unittest.TestCase):
    def test_three_slots_replace_remove_and_delete(self):
        class FakeAPI:
            def call(self, method, **body):
                if method == 'getFile':
                    return {'file_path': str(files / body['file_id'])}
                if method == 'sendMessage':
                    self.buttons = {b['callback_data'] for row in body.get('reply_markup', {}).get('inline_keyboard', []) for b in row}
                return True

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = root / 'api-files'
            files.mkdir()
            for color in ('red', 'blue'):
                subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color={color}:s=180x320:r=30',
                                '-t', '0.2', str(files / f'{color}.mp4')], check=True)
            (files / 'bad.mp4').write_text('not a video')
            api = FakeAPI()
            data = root / 'data'
            actor = {'id': 42}
            chat = {'id': 42, 'type': 'private'}
            def message(**fields):
                bot.handle({'message': {'chat': chat, 'from': actor, **fields}})
            def choose(code):
                self.assertIn(code, api.buttons)
                bot.handle({'callback_query': {'id': code, 'from': actor, 'message': {'chat': chat}, 'data': code}})
            def upload(i, name):
                message(message_id=i, document={'file_name': name, 'file_id': name})

            bot = Bot(api, owner_id=42, data=data, api_files=files)
            for slot in (1, 2, 3):
                message(text='/templates')
                choose(f'tpl:new:{slot}')
                upload(slot, 'red.mp4')
                for step in (1, 2, 3):
                    choose(f'tpl:skip:{slot}:{step}')
            bot = Bot(api, owner_id=42, data=data, api_files=files)
            message(text='/templates')
            self.assertEqual(api.buttons, {'tpl:edit:1', 'tpl:edit:2', 'tpl:edit:3'})
            choose('tpl:edit:2')
            choose('tpl:replace:2:0')
            manifest = data / 'templates' / '2' / 'template.json'
            before = manifest.read_bytes()
            upload(10, 'bad.mp4')
            self.assertEqual(manifest.read_bytes(), before)
            upload(11, 'blue.mp4')
            self.assertNotEqual(manifest.read_bytes(), before)
            choose('tpl:remove:2:0')
            self.assertEqual(json.loads(manifest.read_text()), {})
            choose('tpl:delete:2')
            self.assertTrue(manifest.exists())
            choose('tpl:confirm:2')
            self.assertFalse(manifest.exists())
            self.assertTrue((data / 'templates' / '1' / 'template.json').is_file())
    def test_incoming_video_during_send_is_rejected(self):
        class FakeAPI:
            def call(self, method, **body):
                if method == 'sendVideo':
                    bot.handle({'message': {'chat': {'id': 42, 'type': 'private'}, 'from': {'id': 42},
                                'message_id': 2, 'video': {'file_id': 'NEW'}}})
                if method == 'getFile':
                    self.calls += 1
                    return {'file_path': str(root / 'missing.mp4')}
                return {'message_id': 9}
            calls = 0

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            api = FakeAPI()
            bot = Bot(api, owner_id=42, data=root / 'data', api_files=root)
            bot.save_template(1, {})
            bot.project(1).mkdir(parents=True)
            (bot.project(1) / 'result.mp4').touch()
            bot.deliver(1, 1)
            self.assertEqual(api.calls, 0)
            self.assertFalse(bot.project(2).exists())

    def test_delivery_failure_recovery_and_cleanup(self):
        from videobot1.bot import ApiError

        class FakeAPI:
            fail = False
            def call(self, method, **body):
                if method == 'sendVideo' and self.fail:
                    raise ApiError('offline')
                return {'message_id': 9}

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            api = FakeAPI()
            bot = Bot(api, owner_id=42, data=root / 'data', api_files=root)
            bot.save_template(1, {})
            for i in range(1, 6):
                bot.project(i).mkdir(parents=True)
                (bot.project(i) / 'source.mp4').touch()
                (bot.project(i) / 'result.mp4').touch()
            bot.deliver(2, 1)
            self.assertFalse(bot.project(2).exists())
            api.fail = True
            bot.deliver(3, 1)
            self.assertTrue((bot.project(3) / 'result.mp4').is_file())
            bot = Bot(api, owner_id=42, data=root / 'data', api_files=root)
            api.fail = False
            bot.action('render:3')
            self.assertTrue(bot.project(1).exists())
            self.assertFalse(bot.project(3).exists())
            bot.deliver(5, 1)
            self.assertTrue(bot.project(4).exists())
            self.assertFalse(bot.project(5).exists())
            self.assertTrue(bot.manifest(1).exists())

    def test_owner_can_render_via_local_api(self):
        calls = []
        sent_durations = []
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            api_files = base / 'api-files'
            api_files.mkdir()
            source = api_files / 'telegram.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=180x320:r=30',
                            '-t', '0.5', str(source)], check=True)

            class Handler(BaseHTTPRequestHandler):
                def do_POST(self):
                    method = self.path.rsplit('/', 1)[-1]
                    body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    calls.append((method, body))
                    if method == 'sendVideo':
                        file = Path(unquote(urlsplit(body['video']).path))
                        sent_durations.append(float(probe(file)[0]['duration']))
                    result = {'file_path': str(source)} if method == 'getFile' else {'message_id': 9}
                    data = json.dumps({'ok': True, 'result': result}).encode()
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

                def log_message(self, *_):
                    pass

            with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    api = LocalAPI(f'http://127.0.0.1:{server.server_port}', '123:fake')
                    data = base / 'bot'
                    bot = Bot(api, owner_id=42, data=data, api_files=api_files)
                    chat = {'id': 42, 'type': 'private'}
                    msg = {'message_id': 12, 'chat': chat, 'document': {'file_id': 'VIDEO',
                           'file_name': 'original.mp4'}, 'forward_origin': {'type': 'hidden_user'}}
                    bot.handle({'message': dict(msg, **{'from': {'id': 7}})})
                    self.assertEqual(calls, [])
                    bot.handle({'message': dict(msg, **{'from': {'id': 42}})})

                    def choose(code):
                        buttons = calls[-1][1]['reply_markup']['inline_keyboard']
                        self.assertIn(code, [b['callback_data'] for row in buttons for b in row])
                        bot.handle({'callback_query': {'id': code, 'from': {'id': 42},
                                   'message': {'chat': chat}, 'data': code}})

                    choose('format:12:3')
                    choose('new:12')
                    for i in range(3):
                        choose(f'skip:12:{i}')
                    bot.handle({'message': dict(msg, message_id=13, **{'from': {'id': 42}})})
                    bot = Bot(api, owner_id=42, data=data, api_files=api_files)
                    choose('render:12:3:1')
                    sent, = [body for method, body in calls if method == 'sendVideo']
                    result = Path(unquote(urlsplit(sent['video']).path))
                    self.assertEqual(result.parent, data / 'projects' / 'project-12')
                    self.assertEqual(result.name, 'result-format3-1.mp4')
                    self.assertEqual(sent_durations, [1.0])
                    self.assertFalse(result.parent.exists())
                    self.assertEqual(calls[-1], ('sendMessage', {'chat_id': 42, 'text': 'Видео отправлено. Готов принять новое видео.'}))
                finally:
                    server.shutdown()
                    thread.join()
