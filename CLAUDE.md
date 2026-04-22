# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

STB is a Telegram bot that captures screenshots and analyzes them with OpenAI's vision API, primarily to assist with ClickHouse SQL practice exercises.

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run the bot (starts Flask on :10111 + Telegram polling)
python app.py

# Docker
docker-compose up --build
```

No test suite exists. The system requires `scrot` installed on the host for screen capture.

## Configuration

Copy `.env.example` to `.env` and fill in:
- `TOKEN` — Telegram bot token
- `AUTHMSG` — password users must send to authenticate
- `OPENAI_API_KEY` — OpenAI API key
- `OPENAI_VISION_MODEL` — model name (e.g. `gpt-4o`)

## Architecture

### Entry point: `app.py`

`ImageProcessingBot` extends `Bot` (from `bot.py`) and is the core of the application. It runs two concurrent loops:
1. **Telegram polling loop** (inherited from `Bot`) — receives commands and routes them to handlers
2. **Watch loop** (background thread) — periodically captures the screen and sends frames to OpenAI

**Commands handled:** `/start`, `/stop`, `/process_images`, `/watch_start [interval]`, `/watch_stop`

### Base class: `bot.py`

`Bot` handles the Telegram polling mechanics: fetching updates with offset tracking, routing messages to `text_recv()`, sending messages (with 4096-char truncation), and persisting authorized chat IDs in a local `chats` JSON file.

### Config: `config.py`

Reads all secrets from environment variables via `python-decouple`.

### Watch mode internals

- Captures active window or full desktop via `scrot` into a temp dir (`tmpdir/stb_watch/`)
- Downscales frame to 96×96 luma and computes mean absolute difference against the previous frame — skips OpenAI call if below threshold (~10.0)
- Deduplicates via SHA256 of a 72×72 luma fingerprint to avoid reprocessing identical frames
- Enforces a 45-second cooldown between API calls regardless of frame changes
- All shared state is protected by explicit threading locks (`_vision_lock`, `_watch_lock`)

### Screenshots directory

`/process_images` reads PNG/JPG/JPEG files from `~/screenshots/` and sends each to OpenAI vision with the configured prompt.

### OpenAI prompt

The vision prompt (embedded in `app.py`) is tuned for ClickHouse SQL exercises: it requests copy-pasteable shell/SQL commands, handles exploration tasks, and targets the 4096-character Telegram message limit.
