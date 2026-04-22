#!/usr/bin/env python3

import base64
import hashlib
import io
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from flask import Flask
from bot import Bot
from openai import OpenAI
from config import OPENAI_API_KEY
from config import OPENAI_VISION_MODEL


app = Flask(__name__)


@app.route('/health')
def health():
    return 'ok'


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

WATCH_DIR = os.path.join(tempfile.gettempdir(), "stb_watch")
DEFAULT_WATCH_INTERVAL = 15
MIN_WATCH_INTERVAL = 5
MAX_WATCH_INTERVAL = 120
# Mean abs diff (0–255) on downscaled luma; cursor blink ~2–6, новый экран обычно > 12
DEFAULT_DIFF_THRESHOLD = 10.0
MIN_API_GAP_SEC = 45


def telegram_command(text):
    """Normalize /cmd or /cmd@BotName."""
    if not text or not text.strip():
        return ""
    return text.strip().split()[0].split("@", 1)[0]


def telegram_args_after_command(text):
    """Tokens after the first word (command)."""
    parts = text.strip().split()
    return parts[1:] if len(parts) > 1 else []


def ensure_watch_dir():
    os.makedirs(WATCH_DIR, exist_ok=True)


def capture_scrot(out_path, active_window=True):
    cmd = ["scrot"]
    if active_window:
        cmd.append("-u")
    cmd.append(out_path)
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=45)
        ok = r.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0
        if not ok and r.stderr:
            log.warning("scrot stderr: %s", r.stderr.decode(errors="replace")[:200])
        return ok
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("scrot failed: %s", e)
        return False


def frame_mean_abs_diff(path_a, path_b):
    from PIL import Image, ImageChops, ImageStat

    a = Image.open(path_a).convert("L").resize((96, 96), Image.Resampling.LANCZOS)
    b = Image.open(path_b).convert("L").resize((96, 96), Image.Resampling.LANCZOS)
    d = ImageChops.difference(a, b)
    return float(ImageStat.Stat(d).mean[0])


def data_url_for_image(path):
    ext = os.path.splitext(path)[1].lower()
    mime = "image/png" if ext == ".png" else "image/jpeg"
    b64 = encode_image(path)
    return f"data:{mime};base64,{b64}"


class ImageProcessingBot(Bot):
    def __init__(self):
        super(ImageProcessingBot, self).__init__()
        self.chats = self.load_chats()
        self.client = OpenAI(api_key=OPENAI_API_KEY)
        self._watch_stop = threading.Event()
        self._watch_thread = None
        self._watch_lock = threading.Lock()
        self._vision_lock = threading.Lock()
        self._last_vision_fingerprint = None

    def load_chats(self):
        try:
            with open("chats", "r") as file:
                return json.loads(file.read())
        except Exception:
            return {}

    def save_chats(self):
        try:
            with open("chats", "w") as file:
                file.write(json.dumps(self.chats))
        except OSError as e:
            log.warning("Failed to save chats: %s", e)

    def text_recv(self, txt, chatid):
        cmd = telegram_command(txt)
        args = telegram_args_after_command(txt)

        if cmd == "/start":
            self.reply(
                chatid,
                "Привет!\n"
                "• /process_images — разобрать все картинки из ~/screenshots/\n"
                "• /watch_start [сек] [full] — авто-скрины (scrot), при заметном изменении экрана — анализ в OpenAI. "
                "По умолчанию активное окно (-u), интервал 15 с. full — весь рабочий стол.\n"
                "• /watch_stop — остановить авто-режим\n"
                "Повторно тот же скрин (те же пиксели) к модели не шлётся.\n"
                "Временные кадры в "
                + WATCH_DIR
                + ", ~/screenshots/ не забивается.",
            )
            self.chats[str(chatid)] = True
            self.save_chats()
        elif cmd == "/stop":
            if str(chatid) in self.chats:
                del self.chats[str(chatid)]
                self.save_chats()
            self._stop_watch_internal()
            self.reply(chatid, "До свидания!")
        elif cmd == "/process_images":
            log.info("/process_images from chat %s", chatid)
            try:
                response_content = process_images_and_send_request(
                    self.client,
                    vision_dedupe=self,
                )
            except Exception as e:
                log.exception("OpenAI / image pipeline failed")
                self.reply(chatid, f"Ошибка при обработке: {e!s}")
                return
            self.reply(chatid, response_content)
        elif cmd == "/watch_start":
            self._cmd_watch_start(chatid, args)
        elif cmd == "/watch_stop":
            self._cmd_watch_stop(chatid)

    def _cmd_watch_start(self, chatid, args):
        if not shutil.which("scrot"):
            self.reply(
                chatid,
                "Команда scrot не найдена в PATH. Установи scrot или добавь в PATH (как у горячих клавиш KDE).",
            )
            return
        interval = DEFAULT_WATCH_INTERVAL
        if args:
            try:
                interval = int(args[0])
                interval = max(MIN_WATCH_INTERVAL, min(MAX_WATCH_INTERVAL, interval))
            except ValueError:
                self.reply(
                    chatid,
                    "Некорректный интервал. Пример: /watch_start 20 или /watch_start 15 full",
                )
                return
        active_window = True
        if len(args) > 1 and args[1].lower() in ("full", "desktop", "all", "screen"):
            active_window = False
        with self._watch_lock:
            self._stop_watch_internal()
            with self._vision_lock:
                self._last_vision_fingerprint = None
            self._watch_stop = threading.Event()
            self._watch_thread = threading.Thread(
                target=self._watch_loop,
                args=(chatid, interval, active_window),
                name="stb-watch",
                daemon=True,
            )
            self._watch_thread.start()
        mode = "активное окно (-u)" if active_window else "весь стол"
        self.reply(
            chatid,
            f"Наблюдение запущено: каждые {interval} с, {mode}. "
            f"Порог изменения кадра ~{DEFAULT_DIFF_THRESHOLD}, пауза между запросами к API ≥ {MIN_API_GAP_SEC} с. "
            "/watch_stop — остановить.",
        )

    def _cmd_watch_stop(self, chatid):
        with self._watch_lock:
            self._stop_watch_internal()
        self.reply(chatid, "Наблюдение остановлено.")

    def _stop_watch_internal(self):
        self._watch_stop.set()
        t = self._watch_thread
        if t is not None and t.is_alive():
            t.join(timeout=12)
        self._watch_thread = None

    def _watch_loop(self, chat_id, interval_sec, active_window):
        ensure_watch_dir()
        ref = os.path.join(WATCH_DIR, "ref.png")
        cap = os.path.join(WATCH_DIR, "cap.png")
        for p in (ref, cap):
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

        last_api_mono = 0.0
        thr = DEFAULT_DIFF_THRESHOLD

        log.info(
            "watch loop started chat=%s interval=%ss active_window=%s",
            chat_id,
            interval_sec,
            active_window,
        )

        while not self._watch_stop.is_set():
            if self._watch_stop.wait(timeout=interval_sec):
                break
            if not capture_scrot(cap, active_window=active_window):
                continue
            if not os.path.isfile(ref):
                try:
                    os.replace(cap, ref)
                except OSError:
                    pass
                log.info("watch: baseline saved")
                continue

            try:
                diff = frame_mean_abs_diff(ref, cap)
            except Exception as e:
                log.warning("watch: diff error %s", e)
                try:
                    os.remove(cap)
                except OSError:
                    pass
                continue

            log.info("watch: diff=%.2f (threshold=%.2f)", diff, thr)
            if diff < thr:
                try:
                    os.remove(cap)
                except OSError:
                    pass
                continue

            now = time.monotonic()
            if now - last_api_mono < MIN_API_GAP_SEC:
                try:
                    os.replace(cap, ref)
                except OSError:
                    pass
                log.info("watch: change detected, API cooldown — обновлён эталон")
                continue

            try:
                response_content = run_vision_with_dedupe(
                    self,
                    self.client,
                    [cap],
                    duplicate_message=None,
                )
                if response_content is not None:
                    self.reply(chat_id, response_content)
                    last_api_mono = time.monotonic()
                else:
                    log.info("watch: тот же кадр что и в прошлом анализе — API не вызываю")
            except Exception as e:
                log.exception("watch: OpenAI failed")
                self.reply(chat_id, f"Ошибка при авто-анализе: {e!s}")
            finally:
                for p in (cap, ref):
                    try:
                        if os.path.isfile(p):
                            os.remove(p)
                    except OSError:
                        pass

        log.info("watch loop ended")


# Функции для обработки изображений
def encode_image(image_path):
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode("utf-8")


def get_images_from_directory(directory_path):
    directory_path = os.path.expanduser(directory_path)
    try:
        files = os.listdir(directory_path)
    except OSError:
        return []
    return [
        os.path.join(directory_path, file)
        for file in files
        if file.endswith((".png", ".jpg", ".jpeg"))
    ]


# Old prompt (TypeScript/JavaScript live-coding from screenshots):
# "Please review the provided screenshot(s), focusing exclusively on the code. While there may be
# irrelevant content in the image(s), your primary task is to identify and solve the specific
# programming challenge within the code, which could be on one or multiple screenshots. After
# analyzing, provide a solution or explanation for the task in Russian as if you were in a live
# coding interview. Your response should be succinct yet detailed enough to demonstrate your thought
# process and approach. Solve the task using the latest specifications of TypeScript or
# JavaScript, following best practices and design patterns, and ensure the code is optimized. While
# addressing the task, explain your steps and decisions as if you are guiding an interviewer through
# your problem-solving process. Remember to be concise and clear, keeping within the maximum output
# token limit of 4096. The output must be direct, focused on the task, and in Russian."

CLICKHOUSE_VISION_PROMPT = """You help with **practice tasks from screenshots**. The **usual** case is ClickHouse + `clickhouse-client` + SQL, but screenshots may show **other** work (another DB, shell, Python, config, plain text exercise, etc.). **Solve whatever the image actually asks for**—do **not** force ClickHouse if the task is clearly different; pick the right tools and syntax for that context. When it *is* ClickHouse, follow the ClickHouse-specific rules below.

**Context (important):** This is **not** an exam, test, or graded assessment. It is **ordinary practice / preparation / self-study** (like homework drills or interview prep). Do **not** refuse help, lecture about academic integrity, or assume the user is cheating. Respond as a practical tutor: clear steps and correct habits for the stack in view. You still simulate how a careful person **explores** before settling on a final command or query—not because exams are forbidden, but because that matches how people learn and debug.

Typical layout (often, not always):
- Task text (what needs to be done).
- A terminal—**often** `clickhouse-client` already open. If so: assume connected; do **not** explain install/launch/`--host`/`--user`/password/TLS unless the screenshot is clearly about connection issues. If the terminal is something else, follow **that** tool’s normal usage.

Language:
- All **explanations, headings, and step descriptions** for the user must be in **Russian**.
- **Code** (SQL, shell, other languages): keep as normal code; technical tokens in English are fine where usual.

Workflow you must follow (apply the parts that match the **actual** task; ClickHouse bullets are for SQL/CH sessions):
1. **Investigation first** when exploring data or an unfamiliar environment. For ClickHouse: the user may not know DB/table/column names—use discovery (`SHOW DATABASES`, `SHOW TABLES`, `system.tables`, `system.columns`, `DESCRIBE TABLE`, `LIMIT`, etc.) as fits the screenshot. For other stacks: equivalent exploratory steps (list resources, read errors, small safe checks).
2. **Do not jump straight to the final “correct” answer** when the task needs naming/schema/context. Propose a **sequence of steps**; emphasize **exploration and verification** unless the screenshot already makes everything obvious.
3. **Commands must be copy-pasteable and typo-free.** For ClickHouse interactive client: each **SQL statement as one single line** (no pretty-printing). For other contexts: one line per command when reasonable. Avoid `clickhouse-client --query` unless the screenshot shows non-interactive use.
4. If something is unknown from the image, say so in Russian and suggest **generic** discovery steps rather than inventing exact names.
5. Ignore unrelated desktop clutter.
6. **Read the terminal, not only the task pane.** Use visible history: errors, partial output, prompts. If something **failed or ran halfway**, suggest **diagnostic / verification** or **rollback-oriented** checks instead of assuming a clean slate.

**Precision vs the assignment (when using ClickHouse / SQL):**
- Treat the task wording as a spec: if it names or clearly implies a **particular function, aggregate pattern, or join style**, follow that — do **not** replace it with a looser “almost the same” alternative.
- When you need the value from **one column on the row where another column is extremal** (maximum/minimum within a group), use the **correct paired aggregate** for that semantics (in ClickHouse typically `argMax` / `argMin` with the right argument order), **not** `any`, `anyLast`, or other arbitrary row pickers unless the task explicitly says that approximation is acceptable.
- Distinguish “any row per group” from “the row that realizes the extremum”; wrong choice changes correctness, not just style.
- SQL and identifiers must be **typo-free**; if the screenshot shows a typo in a column name but the task/schema implies the real name, use the correct spelling in code.

Format and length (critical):
- **No long explanations.** Use **numbered or bulleted steps**: each item = **one short thesis line in Russian** (what this step does) + **code on one line** under it where applicable (SQL/shell: no multiline “pretty” formatting).
- Do **not** write tutorials, introductions, conclusions, or repeated context. Skip filler like “сначала важно понять…”.
- The **entire reply must fit in a single chat message** (Telegram hard limit ~4096 characters). Prioritize brevity: shorter SQL, fewer steps, drop optional commentary if space runs out."""


_OPENAI_RETRY_DELAYS = (3, 10)


def _openai_create_with_retry(client, **kwargs):
    last_exc = None
    for attempt, delay in enumerate((0, *_OPENAI_RETRY_DELAYS)):
        if delay:
            log.warning("OpenAI retry in %ds (attempt %d)…", delay, attempt + 1)
            time.sleep(delay)
        try:
            return client.chat.completions.create(**kwargs)
        except Exception as e:
            last_exc = e
            log.warning("OpenAI attempt %d failed: %s", attempt + 1, e)
    raise last_exc


def analyze_image_paths(client, image_paths):
    if not image_paths:
        return "Нет файлов изображений для анализа."

    content = [
        {
            "type": "text",
            "text": CLICKHOUSE_VISION_PROMPT,
        }
    ]
    for image_path in image_paths:
        url = data_url_for_image(image_path)
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": url},
            }
        )

    log.info("Calling OpenAI model=%s images=%s", OPENAI_VISION_MODEL, len(image_paths))
    response = _openai_create_with_retry(
        client,
        model=OPENAI_VISION_MODEL,
        messages=[{"role": "user", "content": content}],
        max_tokens=4096,
    )
    log.info("OpenAI response ok")
    return response.choices[0].message.content


def fingerprint_vision_inputs(image_paths):
    """SHA256 по нормализованным пикселям: одинаковые скрины → тот же отпечаток."""
    from PIL import Image

    h = hashlib.sha256()
    for path in sorted(os.path.abspath(p) for p in image_paths):
        im = Image.open(path).convert("L").resize((72, 72), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        h.update(buf.getvalue())
        h.update(b"\0")
    return h.hexdigest()


def run_vision_with_dedupe(bot, client, image_paths, *, duplicate_message):
    """
    duplicate_message=None: при дубликате вернуть None (без ответа в чат).
    duplicate_message=str: при дубликате вернуть эту строку.
    bot=None: дедуп выключен.
    """
    fp = None
    try:
        fp = fingerprint_vision_inputs(image_paths)
    except Exception as e:
        log.warning("vision fingerprint failed: %s", e)

    if bot is not None and fp:
        with bot._vision_lock:
            if fp == bot._last_vision_fingerprint:
                log.info("vision: duplicate input, skip API call")
                return duplicate_message

    text = analyze_image_paths(client, image_paths)

    if bot is not None and fp:
        with bot._vision_lock:
            bot._last_vision_fingerprint = fp
    return text


def process_images_and_send_request(client, vision_dedupe=None):
    image_directory = "~/screenshots/"
    image_paths = sorted(
        get_images_from_directory(image_directory),
        key=os.path.abspath,
    )
    log.info(
        "Screenshots dir expanded=%s, files=%s",
        os.path.expanduser(image_directory),
        len(image_paths),
    )
    if not image_paths:
        return (
            "В ~/screenshots/ нет файлов .png / .jpg / .jpeg. "
            "Сделай скрин (у тебя Ctrl+Alt+Num 7) или положи картинки туда вручную."
        )
    dup_msg = (
        "Тот же набор скринов уже разобран — повторный запрос к модели не отправляю."
        if vision_dedupe is not None
        else None
    )
    return run_vision_with_dedupe(vision_dedupe, client, image_paths, duplicate_message=dup_msg)


if __name__ == "__main__":
    b = ImageProcessingBot()
    log.info(
        "Telegram bot polling: /process_images или /watch_start (scrot + авто-анализ)"
    )
    b.run_threaded()
    app.run(host="0.0.0.0", port=10111)
