#!/usr/bin/env python

import logging
import time
import requests
from threading import Thread
import os
from config import TOKEN

logger = logging.getLogger(__name__)

TELEGRAM_TIMEOUT = 30
_RETRY_DELAYS = (2, 5)


class Bot:
    def __init__(self):
        self.token = TOKEN
        self.api = 'https://api.telegram.org/bot%s/' % self.token
        self.offset = self._load_offset()
        self.me = self.botq('getMe')
        self.running = False
        self._poll_thread = None

    def _load_offset(self):
        try:
            with open('offset', 'r') as f:
                return int(f.read().split()[0])
        except (OSError, ValueError, IndexError):
            return 0

    def _save_offset(self):
        try:
            with open('offset', 'w') as f:
                f.write('%s' % self.offset)
        except OSError as e:
            logger.warning("Failed to save offset: %s", e)

    def botq(self, method, params=None):
        url = self.api + method
        params = params or {}
        last_exc = None
        for attempt, delay in enumerate((0, *_RETRY_DELAYS)):
            if delay:
                time.sleep(delay)
            try:
                resp = requests.post(url, params, timeout=TELEGRAM_TIMEOUT)
                return resp.json()
            except (requests.ConnectionError, requests.Timeout) as e:
                last_exc = e
                logger.warning("botq %s network error (attempt %d): %s", method, attempt + 1, e)
            except Exception as e:
                logger.error("botq %s unexpected error: %s", method, e)
                return {'ok': False, 'description': str(e)}
        logger.error("botq %s gave up after retries: %s", method, last_exc)
        return {'ok': False, 'description': str(last_exc)}

    def msg_recv(self, msg):
        ''' method to override '''
        pass

    def text_recv(self, txt, chatid):
        ''' method to override '''
        pass

    def updates(self):
        data = {'offset': self.offset}
        r = self.botq('getUpdates', data)
        if not r.get('ok'):
            logger.warning("getUpdates not ok: %s", r)
            return
        for up in r.get('result', []):
            uid = up['update_id']
            msg = up.get('message') or up.get('edited_message')
            if msg is None:
                self.offset = uid + 1
                continue
            self.msg_recv(msg)
            try:
                txt = msg.get('text')
                if txt:
                    self.text_recv(txt, self.get_to_from_msg(msg))
            except Exception:
                logger.exception("text_recv failed")
            self.offset = uid + 1
        self._save_offset()

    def get_to_from_msg(self, msg):
        try:
            return msg['chat']['id']
        except (KeyError, TypeError):
            return ''

    def reply(self, to, msg):
        if type(to) not in [int, str]:
            to = self.get_to_from_msg(to)
        # Plain text: long model answers often break Telegram Markdown (e.g. underscores in SQL).
        params = {
            'chat_id': to,
            'text': msg,
            'disable_web_page_preview': True,
        }
        if len(msg) > 4096:
            params['text'] = msg[:4090] + "\n…(обрезано, лимит Telegram 4096 символов)"
        resp = self.botq('sendMessage', params)
        if not resp.get('ok'):
            logger.warning("sendMessage failed: %s", resp)
        return resp

    def run(self):
        self.running = True
        backoff = 1
        while self.running:
            try:
                self.updates()
                backoff = 1
            except Exception:
                logger.exception("updates() raised unexpectedly, backing off %ss", backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            time.sleep(1)

    def run_threaded(self):
        self._poll_thread = Thread(target=self.run, name='stb-poll', daemon=True)
        self._poll_thread.start()
        return self._poll_thread

    def stop(self):
        self.running = False


if __name__ == '__main__':
    bot = Bot()
    bot.run()
