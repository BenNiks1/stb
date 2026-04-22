#!/usr/bin/env python

import logging
import time
import requests
from threading import Thread
import os
from config import TOKEN

logger = logging.getLogger(__name__)

class Bot:
    def __init__(self):
        try:
            self.token = TOKEN
        except:
            raise Exception("The token file is invalid")

        self.api = 'https://api.telegram.org/bot%s/' % self.token
        try:
            self.offset = int(open('offset').read().split()[0])
        except:
            self.offset = 0
        self.me = self.botq('getMe')
        self.running = False

    def botq(self, method, params=None):
        url = self.api + method
        params = params if params else {}
        resp=requests.post(url, params)
        return resp.json()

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
        open('offset', 'w').write('%s' % self.offset)

    def get_to_from_msg(self, msg):
        to = ''
        try:
            to = msg['chat']['id']
        except:
            to = ''
        return to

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
        while self.running:
            self.updates()
            time.sleep(1)

    def run_threaded(self):
        t = Thread(target=self.run)
        t.start()

    def stop(self):
        self.running = False


if __name__ == '__main__':
    bot = Bot()
    bot.run()
