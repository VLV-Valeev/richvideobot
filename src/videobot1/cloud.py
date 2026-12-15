"""Standard HTTPS Telegram Bot API for token-only operation."""

import json
from pathlib import Path
import re
import secrets
from urllib.request import Request

from .bot import ApiError, LocalAPI

ORIGIN = 'https://api.telegram.org'
MAX_DOWNLOAD = 20_000_000
MAX_UPLOAD = 50_000_000
CHUNK = 256 * 1024


class CloudAPI(LocalAPI):
    def __init__(self, token: str):
        super().__init__('http://127.0.0.1', token)
        self._url = f'{ORIGIN}/bot{token}/'
        self._files_url = f'{ORIGIN}/file/bot{token}/'

    def download(self, file_id: str, dest: Path):
        result = self.call('getFile', file_id=file_id)
        if not isinstance(result, dict):
            raise ApiError('Telegram не вернул данные файла')
        path = result.get('file_path')
        size = result.get('file_size')
        if type(size) is int and size > MAX_DOWNLOAD:
            raise ApiError('Файл больше 20 МБ')
        if (not isinstance(path, str) or not re.fullmatch(r'[A-Za-z0-9._/-]{1,512}', path)
                or any(part in ('', '.', '..') for part in path.split('/'))):
            raise ApiError('Некорректный путь к файлу Telegram')
        try:
            with self._opener.open(self._files_url + path, timeout=60) as response, dest.open('xb') as output:
                total = 0
                while chunk := response.read(CHUNK):
                    total += len(chunk)
                    if total > MAX_DOWNLOAD:
                        raise ApiError('Файл больше 20 МБ')
                    output.write(chunk)
                if total == 0 or (type(size) is int and total != size):
                    raise ApiError('Получен неполный файл')
        except (OSError, ValueError) as error:
            raise ApiError('Не удалось скачать файл из Telegram') from None

    def send_video(self, chat_id: int, path: Path):
        boundary = secrets.token_hex(24)
        size = path.stat().st_size
        if size > MAX_UPLOAD:
            raise ApiError('Результат больше 50 МБ')
        head = (f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="supports_streaming"\r\n\r\ntrue\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="video"; filename="result.mp4"\r\n'
                'Content-Type: video/mp4\r\n\r\n').encode()
        tail = f'\r\n--{boundary}--\r\n'.encode()

        def chunks():
            yield head
            with path.open('rb') as video:
                while chunk := video.read(CHUNK):
                    yield chunk
            yield tail

        try:
            request = Request(self._url + 'sendVideo', data=chunks(), method='POST', headers={
                'Content-Type': f'multipart/form-data; boundary={boundary}',
                'Content-Length': str(len(head) + size + len(tail)),
            })
            with self._opener.open(request, timeout=600) as response:
                body = json.load(response)
        except (OSError, ValueError):
            raise ApiError('Telegram не подтвердил отправку видео') from None
        if not isinstance(body, dict) or body.get('ok') is not True:
            raise ApiError('Telegram не подтвердил отправку видео')
        return body.get('result')
