#!/usr/bin/env python3
"""Configure or run videobot1 inside its container."""

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import signal
import shutil
import socket
import subprocess
import sys
import time
import warnings

ROOT = Path(__file__).resolve().parent
RUNTIME = Path('/state')
CONFIG = RUNTIME / 'secrets.json'
CLOUD_CONFIG = RUNTIME / 'cloud-secrets.json'

PORT = 8081


def configure(cloud=False):
    target, other = (CLOUD_CONFIG, CONFIG) if cloud else (CONFIG, CLOUD_CONFIG)
    if other.exists() or other.is_symlink():
        raise SystemExit('This volume is already configured for the other API mode.')
    if target.exists() or target.is_symlink():
        load(target, cloud)
        print('Reusing the existing private configuration.')
        return
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise SystemExit('Run setup in an interactive SSH terminal.')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            values = {'token': getpass.getpass('BotFather token: ').strip()}
            if not cloud:
                values['api_id'] = getpass.getpass('Telegram api_id: ').strip()
                values['api_hash'] = getpass.getpass('Telegram api_hash: ').strip()
            values['owner_id'] = getpass.getpass('Your numeric Telegram user ID: ').strip()
        except (getpass.GetPassWarning, EOFError):
            raise SystemExit('Could not read input with echo disabled.') from None
    validate(values, cloud)
    with (CLOUD_CONFIG if cloud else CONFIG).open('x', encoding='utf-8') as fp:
        json.dump(values, fp)
    print('Настройки сохранены в приватной папке проекта.')


def validate(values, cloud=False):
    patterns = {'token': r'[1-9][0-9]*:[A-Za-z0-9_-]+', 'owner_id': r'[1-9][0-9]*'}
    if not cloud:
        patterns.update(api_id=r'[1-9][0-9]*', api_hash=r'[0-9a-fA-F]{32}')
    if not isinstance(values, dict) or any(not isinstance(values.get(k), str) or not re.fullmatch(p, values[k])
                                           for k, p in patterns.items()):
        raise SystemExit('Проверь формат Telegram-настроек. Секреты не выводятся.')


def listen():
    try:
        with socket.create_connection(('127.0.0.1', PORT), timeout=0.25):
            return True
    except OSError:
        return False


def load(config, cloud=False):
    if not config.is_file():
        action = 'configure-cloud' if cloud else 'configure'
        raise SystemExit(f'Нет настроек: запусти python3 run_local.py {action} в своём SSH-терминале.')
    if config.is_symlink() or config.stat().st_mode & 0o077:
        raise SystemExit('Файл настроек должен быть обычным файлом с правами 600.')
    try:
        values = json.loads(config.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise SystemExit('Не удалось прочитать файл настроек.') from None
    validate(values, cloud)
    return values


def logout_cloud():
    from videobot1.bot import ApiError
    from videobot1.cloud import CloudAPI
    values = load(CONFIG)
    marker = RUNTIME / 'cloud-logout.done'
    if marker.is_file() and not marker.is_symlink():
        print('Reusing the saved cloud logOut confirmation.')
        return
    if marker.exists() or marker.is_symlink():
        raise SystemExit('Invalid cloud logOut confirmation in the state volume.')
    try:
        if CloudAPI(values['token']).call('logOut') is not True:
            raise ApiError('No confirmation')
    except ApiError:
        raise SystemExit('Telegram did not confirm cloud logOut; local service was not started.') from None
    marker.touch(exist_ok=False)
    print('Telegram confirmed cloud logOut.')


def run(cloud=False):
    values = load(CLOUD_CONFIG if cloud else CONFIG, cloud)
    if not cloud and listen():
        raise SystemExit('Порт 8081 уже занят. Чужой процесс не останавливаем.')
    storage = RUNTIME / 'api'
    data = RUNTIME / ('data-cloud' if cloud else 'data')
    scratch = RUNTIME / 'tmp'
    for folder in ((data, scratch) if cloud else (storage, data, scratch)):
        folder.mkdir(exist_ok=True)
        if folder.resolve() != folder or folder.stat().st_mode & 0o077:
            raise SystemExit('Рабочие каталоги проекта должны быть закрыты для других пользователей.')
    base = os.environ.copy()
    for key in ('TELEGRAM_API_ID', 'TELEGRAM_API_HASH', 'VIDEOBOT_TOKEN'):
        base.pop(key, None)
    if not all(shutil.which(tool) for tool in ('ffmpeg', 'ffprobe')):
        raise SystemExit('FFmpeg and ffprobe were not found in the image.')
    bot_env = {**base, 'VIDEOBOT_TOKEN': values['token'], 'PYTHONPATH': str(ROOT / 'src'),
               'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': str(scratch)}
    if cloud:
        os.chdir(ROOT)
        os.execve(sys.executable, [sys.executable, '-m', 'videobot1', '--cloud',
                  '--owner-id', values['owner_id'], '--data', str(data)], bot_env)
    api_env = {**base, 'TELEGRAM_API_ID': values['api_id'], 'TELEGRAM_API_HASH': values['api_hash']}
    command = ['/usr/bin/telegram-bot-api', '--local', '--http-ip-address=127.0.0.1',
               f'--http-port={PORT}', f'--dir={storage}', f'--files-dir={storage}', f'--temp-dir={scratch}',
               '--verbosity=0']
    children = []
    try:
        api = subprocess.Popen(command, env=api_env, cwd=RUNTIME,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        children.append(api)
        for _ in range(60):
            if api.poll() is not None:
                raise SystemExit(f'Local Bot API завершился с кодом {api.returncode}.')
            if listen():
                break
            time.sleep(.25)
        else:
            raise SystemExit('Local Bot API не открыл порт за 15 секунд.')
        bot = subprocess.Popen([sys.executable, '-m', 'videobot1', '--owner-id', values['owner_id'],
                                '--data', str(data), '--api-files', str(storage)], env=bot_env, cwd=ROOT)
        children.append(bot)
        print('Локальный API слушает 127.0.0.1:8081. Проверка бота — в личном чате.', flush=True)
        while all(child.poll() is None for child in children):
            time.sleep(.5)
        raise SystemExit('Один из процессов остановился; останавливаю второй.')
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def stop(*_):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('configure', 'run', 'configure-cloud', 'run-cloud', 'logout-cloud'))
    args = parser.parse_args()
    os.umask(0o077)
    if (not RUNTIME.is_dir() or RUNTIME.is_symlink() or RUNTIME.stat().st_uid != os.getuid()
            or RUNTIME.stat().st_mode & 0o777 != 0o700):
        raise SystemExit('The state volume must be worker-owned and have mode 700.')
    cloud = args.action.endswith('-cloud')
    if args.action == 'logout-cloud':
        logout_cloud()
    elif args.action.startswith('configure'):
        try:
            configure(cloud)
        except FileExistsError:
            raise SystemExit('Настройки уже есть; существующий файл не перезаписываю.') from None
    else:
        signal.signal(signal.SIGTERM, stop)
        try:
            run(cloud)
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
