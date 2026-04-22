# STB — Screenshot-to-Bot

Telegram bot that sends screenshots to OpenAI's vision API and replies with analysis in your Telegram chat.
Designed for ClickHouse / SQL practice: take a screenshot of a task, get copy-pasteable commands back.

## What it does

- `/process_images` — reads all images from `~/screenshots/`, sends them to OpenAI, replies with analysis
- `/watch_start [seconds] [full]` — auto-captures the active window every N seconds (default 15); only calls OpenAI when the screen changes significantly (threshold-based frame diff). `full` captures the whole desktop instead of the active window
- `/watch_stop` — stops the auto-capture loop
- Deduplication: identical frames (by pixel fingerprint) are never sent to the API twice

---

## Installation on Kubuntu

### 1. System dependencies

```bash
sudo apt update
sudo apt install python3 python3-pip python3-venv scrot
```

`scrot` is required for `/watch_start`. `/process_images` works without it.

### 2. Clone and set up a virtual environment

```bash
git clone <repo-url> stb
cd stb
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Create the screenshots folder

```bash
mkdir -p ~/screenshots
```

This is where `/process_images` looks for images. Put `.png`, `.jpg`, or `.jpeg` files here.

### 4. Configure secrets

```bash
cp .env.example .env
```

Edit `.env`:

```
TOKEN=<your Telegram bot token>
AUTHMSG=<a secret passphrase users must send to authenticate>
OPENAI_API_KEY=<your OpenAI API key>
OPENAI_VISION_MODEL=gpt-4o
```

Get a bot token from [@BotFather](https://t.me/BotFather) on Telegram.

### 5. Run

```bash
source .venv/bin/activate
python app.py
```

The bot starts polling Telegram immediately. Open your bot in Telegram, send the passphrase you set as `AUTHMSG`, then send `/start`.

---

## KDE / Kubuntu screenshot hotkeys

Set up a hotkey that saves a screenshot directly to `~/screenshots/` so you can take a shot and immediately run `/process_images`.

### Option A — KDE custom shortcut (recommended)

1. Open **System Settings → Shortcuts → Custom Shortcuts**
2. Click **Edit → New → Global Shortcut → Command/URL**
3. Name it `Screenshot to STB`
4. In the **Trigger** tab, set your key combo — e.g. `Ctrl+Alt+Num+7` (numpad 7)
5. In the **Action** tab, set the command:

```bash
scrot '%Y-%m-%d_%H-%M-%S.png' -e 'mv $f ~/screenshots/'
```

For active window only (no decorations):

```bash
scrot -u '%Y-%m-%d_%H-%M-%S.png' -e 'mv $f ~/screenshots/'
```

For a region you select with the mouse:

```bash
scrot -s '%Y-%m-%d_%H-%M-%S.png' -e 'mv $f ~/screenshots/'
```

### Option B — Spectacle (KDE's built-in screenshot tool)

1. Open **System Settings → Shortcuts → Applications** and search for **Spectacle**
2. Spectacle saves to `~/Pictures/Screenshots/` by default — change it:
   - Open Spectacle → **Configure** → **Save** tab → set **Default Save Location** to `~/screenshots`
3. Use the default shortcut `Print Screen` or assign your own

### Clearing old screenshots

`/process_images` sends **all** images in `~/screenshots/`. Clear the folder before each new task.

**Terminal command:**

```bash
rm -f ~/screenshots/*.png ~/screenshots/*.jpg ~/screenshots/*.jpeg && echo "cleared"
```

**KDE custom shortcut (one-key clear):**

1. Open **System Settings → Shortcuts → Custom Shortcuts**
2. Click **Edit → New → Global Shortcut → Command/URL**
3. Name it `Clear STB Screenshots`
4. Set a trigger key, e.g. `Ctrl+Alt+Num+8`
5. Set the command:

```bash
bash -c 'rm -f ~/screenshots/*.png ~/screenshots/*.jpg ~/screenshots/*.jpeg && notify-send "STB" "Screenshots cleared"'
```

`notify-send` pops a desktop notification so you know it ran. It requires the `libnotify-bin` package:

```bash
sudo apt install libnotify-bin
```

**Dolphin (file manager):**

Open `~/screenshots` in Dolphin, select all with `Ctrl+A`, delete with `Delete`.

---

## Running as a background service (systemd)

To keep the bot running after you close the terminal:

```bash
mkdir -p ~/.config/systemd/user
```

Create `~/.config/systemd/user/stb.service`:

```ini
[Unit]
Description=STB Screenshot Bot
After=network.target

[Service]
WorkingDirectory=/path/to/stb
ExecStart=/path/to/stb/.venv/bin/python app.py
Restart=on-failure
RestartSec=5
EnvironmentFile=/path/to/stb/.env

[Install]
WantedBy=default.target
```

Replace `/path/to/stb` with your actual path, then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now stb
systemctl --user status stb
journalctl --user -u stb -f   # live logs
```

---

## Docker

```bash
cp .env.example .env   # fill in your values
docker-compose up --build -d
```

Note: `/watch_start` will not work inside Docker unless you pass through the host display (`DISPLAY`, `/tmp/.X11-unix`) and install `scrot` in the image. For watch mode, run the bot directly on the host.

---

## Bot commands reference

| Command | Description |
|---------|-------------|
| `/start` | Register this chat and show help |
| `/stop` | Unregister this chat and stop watch mode |
| `/process_images` | Analyse all images in `~/screenshots/` |
| `/watch_start [sec] [full]` | Start auto-capture every `sec` seconds (5–120, default 15). Add `full` for whole desktop |
| `/watch_stop` | Stop auto-capture |

### Watch mode details

- Only calls OpenAI when the mean pixel difference between the current and previous frame exceeds the threshold (~10/255)
- Minimum 45 seconds between API calls regardless of how much the screen changes
- Identical frames (same pixels) are skipped via SHA-256 fingerprint
- Temporary frames are stored in `/tmp/stb_watch/` and deleted after each analysis; `~/screenshots/` is not touched
