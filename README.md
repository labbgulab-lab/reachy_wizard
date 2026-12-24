---
title: Reachy Wizard
emoji: 🎭
colorFrom: red
colorTo: blue
sdk: static
pinned: false
short_description: Type a sentence and Reachy Mini says it, with movement
tags:
 - reachy_mini
 - reachy_mini_python_app
---

# Reachy Wizard

Type a sentence and Reachy Mini says it, with a matching movement. Save sentences into
sections and replay them with one press, from a phone or a computer. Works in Hebrew.

## Put it in Reachy Mini Control (Windows)

Run this in PowerShell, with the path of this folder at the end:

```powershell
& "$env:LOCALAPPDATA\Reachy Mini Control\uv.exe" pip install --reinstall-package reachy-wizard --python "$env:LOCALAPPDATA\Reachy Mini Control\apps_venv\Scripts\python.exe" "C:\path\to\reachy_wizard"
```

Reachy Wizard then appears with your installed apps in the **Applications** tab. Only one app runs
at a time, so stop the running one first. Start Reachy Wizard and open `http://localhost:8042`.
The first person to open it chooses the PIN.

To update it, run the same command again. To remove it, run:

```powershell
& "$env:LOCALAPPDATA\Reachy Mini Control\uv.exe" pip uninstall --python "$env:LOCALAPPDATA\Reachy Mini Control\apps_venv\Scripts\python.exe" reachy-wizard
```

## Or start it by hand

You need Python 3.11 or newer, and Reachy (or its simulator) already running. Close any other
app that is controlling Reachy first, or both will move it at once.

On Windows, first put this folder somewhere with a short path, such as `C:\reachy_wizard`. In a
deep folder, Windows refuses to load some of the parts. Then, in this folder:

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -e .
.venv\Scripts\python -m reachy_wizard.main
```

On Mac or Linux use `python3 -m venv .venv` and `.venv/bin/python` instead.

Open `http://localhost:8042`. The first person to open it chooses the PIN. Press Ctrl+C in the
window to stop the app.

## Add a voice key

The app needs a key from at least one voice service:

- **Gemini**: <https://aistudio.google.com/apikey>. This key also chooses the movement for each
  sentence. Without it, new sentences get a gentle head sway until you choose a movement by hand.
- **ElevenLabs**: <https://elevenlabs.io/app/settings/api-keys>

On the machine that runs the app, create a file called `keys.json` in the `.reachy_wizard` folder
of your home folder (on Windows, `C:\Users\you\.reachy_wizard\keys.json`):

With a Gemini key only:

```json
{ "GEMINI_API_KEY": "your key" }
```

With an ElevenLabs key only:

```json
{ "ELEVENLABS_API_KEY": "your key" }
```

With both, put a comma between them:

```json
{ "GEMINI_API_KEY": "your key", "ELEVENLABS_API_KEY": "your key" }
```

If you use Notepad, choose "All files" when saving, or it names the file `keys.json.txt`. There is
no need to restart. Press **Voice** in the app to
choose a voice and hear it in Hebrew. Keys stay on that machine and are never sent to the phone.

You can also set `GEMINI_API_KEY` and `ELEVENLABS_API_KEY` as environment variables.

**Cost:** to speak without delay, the app records your sentence each time you pause while typing.
The voice service charges for each recording. Replaying a saved sentence is free and works
without internet.

## Use it from a phone

The phone must be on the same Wi-Fi as the machine that runs the app.

- App on your computer: open `http://<computer's address>:8042`. On Windows, `ipconfig` shows the
  address as "IPv4 Address". If Windows asks about network access, allow private networks.
- App on a Wireless Reachy: open `http://reachy-mini.local:8042`.

The connection is not encrypted, so use a Wi-Fi network you trust.

## Install it on a Wireless Reachy

```bash
ssh pollen@reachy-mini.local "rm -rf /tmp/reachy_wizard"
scp -r reachy_wizard pollen@reachy-mini.local:/tmp/reachy_wizard
ssh pollen@reachy-mini.local "/venvs/apps_venv/bin/pip install /tmp/reachy_wizard"
```

Run these from the folder that contains `reachy_wizard`. If it has a `.venv` folder inside, copy the
app without it, because it is large and only works on your computer. The same commands update the
app. Then start Reachy Wizard from
Reachy's dashboard. The keys file goes in the home folder of the user that runs the app there.

## On a computer

| Key | Does |
|---|---|
| Enter | Say the sentence |
| Shift+Enter | New line |
| Esc | Stop |
| 1 to 9 | Play one of the first nine saved sentences |

Number keys work when you are not typing in a box.

## Forgotten PIN

Stop the app, run this on the machine it runs on, and start it again. Your sentences stay, and the
next person to open the app chooses a new PIN.

```
python -c "import json,pathlib; p=pathlib.Path.home()/'.reachy_wizard'/'sentences.json'; d=json.loads(p.read_text('utf-8')); d['settings'].pop('pin',None); p.write_text(json.dumps(d,ensure_ascii=False),'utf-8')"
```

## Good to know

- Everything you save is in the `.reachy_wizard` folder. Copy it to back up or move your sentences.
- While the app runs, your computer may show the microphone as in use. Reachy's software opens the
  speaker and microphone together. This app never reads the microphone.

## For developers

```
python -m pip install pytest
python -m pytest
python -m tests.demo
```

The last command shows the screens at `http://localhost:8043` with a stand-in voice and robot.
