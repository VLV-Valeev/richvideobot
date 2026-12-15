"""Run a single videobot1 worker against an already configured local Bot API."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import time

from .bot import ApiError, Bot, LocalAPI
from .cloud import CloudAPI


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--endpoint', default='http://127.0.0.1:8081')
    parser.add_argument('--owner-id', type=int, required=True)
    parser.add_argument('--data', type=Path, required=True, help='Private directory excluded from backups')
    parser.add_argument('--api-files', type=Path, help='Root of local Bot API downloads')
    parser.add_argument('--cloud', action='store_true', help='Use standard Telegram API, token only')
    args = parser.parse_args()
    token = os.environ.get('VIDEOBOT_TOKEN')
    if not token:
        parser.error('Set VIDEOBOT_TOKEN in the environment')
    if args.owner_id < 1:
        parser.error('Owner ID must be positive')
    if args.cloud == (args.api_files is not None):
        parser.error('Choose either --cloud or --api-files')
    try:
        api = CloudAPI(token) if args.cloud else LocalAPI(args.endpoint, token)
        bot = Bot(api, owner_id=args.owner_id, data=args.data, api_files=args.api_files)
    except (ValueError, OSError):
        parser.error('Check the local endpoint, token and API files directory')
    with ThreadPoolExecutor(max_workers=1) as pool:
        poll(bot, api, pool)


def handle(bot, update, *, worker_busy=False):
    try:
        bot.handle(update, worker_busy=worker_busy)
    except ApiError:
        print('Bot API did not confirm a response to an update', file=sys.stderr)


def poll(bot, api, pool):
    offset = 0
    render_job = None
    while True:
        try:
            updates = api.call('getUpdates', offset=offset, timeout=30,
                               allowed_updates=['message', 'callback_query'])
            if not isinstance(updates, list):
                raise ApiError('Unexpected getUpdates response')
        except ApiError:
            print('Local Bot API unavailable; retry in 5 seconds', file=sys.stderr)
            time.sleep(5)
            continue
        for update in updates:
            if not isinstance(update, dict) or type(update.get('update_id')) is not int:
                continue
            if render_job is not None and render_job.done():
                render_job.result()
                render_job = None
            data = (update.get('callback_query') or {}).get('data', '')
            if render_job is not None:
                handle(bot, update, worker_busy=True)
            elif isinstance(data, str) and data.startswith('render:'):
                render_job = pool.submit(handle, bot, update)
            else:
                handle(bot, update)
            offset = max(offset, update['update_id'] + 1)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
