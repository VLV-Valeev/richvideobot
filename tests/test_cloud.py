from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from videobot1.bot import Bot


class CloudFlow(unittest.TestCase):
    def test_download_render_and_multipart_upload(self):
        import videobot1.cloud as cloud

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / 'fixture.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=180x320:r=30',
                            '-t', '0.2', str(clip)], check=True)
            video = clip.read_bytes()
            requests = []
            uploads = []

            class Handler(BaseHTTPRequestHandler):
                def reply(self, body):
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def do_GET(self):
                    requests.append(self.path)
                    self.reply(video)

                def do_POST(self):
                    method = self.path.rsplit('/', 1)[-1]
                    requests.append(method)
                    body = self.rfile.read(int(self.headers['Content-Length']))
                    result = {'message_id': 9}
                    if method == 'getFile':
                        result = {'file_path': 'videos/file_1.mp4', 'file_size': len(video)}
                    if method == 'sendVideo':
                        message = BytesParser(policy=policy.default).parsebytes(
                            f'Content-Type: {self.headers["Content-Type"]}\r\n\r\n'.encode() + body)
                        uploads.append({p.get_param('name', header='content-disposition'): p.get_payload(decode=True)
                                        for p in message.iter_parts()})
                    self.reply(json.dumps({'ok': True, 'result': result}).encode())

                def log_message(self, *_):
                    pass

            with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with patch.object(cloud, 'ORIGIN', f'http://127.0.0.1:{server.server_port}'):
                        api = cloud.CloudAPI('123:fake')
                    bot = Bot(api, owner_id=42, data=root / 'data')
                    bot.save_template(1, {})
                    message = {'chat': {'id': 42, 'type': 'private'}, 'from': {'id': 42},
                               'message_id': 1, 'video': {'file_id': 'VIDEO', 'file_size': len(video)}}
                    bot.handle({'message': message})
                    self.assertEqual((bot.project(1) / 'source.mp4').read_bytes(), video)
                    bot.handle({'message': dict(message, message_id=2)})
                    self.assertFalse(bot.project(1).exists())
                    bot.action('format:1:2')
                    self.assertEqual(bot.choice['project'], 2)
                    bot.action('format:2:2')
                    bot.handle({'message': dict(message, message_id=3)})
                    self.assertFalse(bot.project(2).exists())
                    bot.action('render:2:2:1')
                    bot.action('render:3:2:1')  # Cannot skip the format choice.
                    self.assertEqual(uploads, [])
                    bot.action('format:3:1')
                    bot.action('render:3:1:1')
                    self.assertIn('/file/bot123:fake/videos/file_1.mp4', requests)
                    sent, = uploads
                    self.assertTrue(sent['video'])
                    self.assertEqual(sent['chat_id'], b'42')
                    self.assertFalse(bot.project(3).exists())
                    self.assertIn('deleteMessage', requests)
                    message['message_id'] = 4
                    message['video']['file_size'] = 21_000_000
                    bot.handle({'message': message})
                    self.assertEqual(requests.count('getFile'), 3)
                    self.assertFalse(bot.project(4).exists())
                finally:
                    server.shutdown()
                    thread.join()
