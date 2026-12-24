# Set up a computer

Use this for a Lite Reachy, or to prepare sentences and practise with the simulator.

## 1. Download the app

On this repository's GitHub page, press **Code**, then **Download ZIP**, and extract it. You need to
be signed in to GitHub with an account that has been invited to the repository. On Windows, extract
it somewhere with a short path, such as `C:\reachy`.

Open a terminal **in the folder that contains `pyproject.toml`**. On Windows, open that folder in
File Explorer, right-click an empty area and choose **Open in Terminal**.

## 2. Install and start it

### Windows, with Reachy Mini Control

Install and open
[Reachy Mini Control](https://github.com/pollen-robotics/reachy-mini-desktop-app/releases/latest) at
least once first. Then run this in PowerShell:

```powershell
& "$env:LOCALAPPDATA\Reachy Mini Control\uv.exe" pip install --reinstall-package reachy-wizard --python "$env:LOCALAPPDATA\Reachy Mini Control\apps_venv\Scripts\python.exe" .
```

In Reachy Mini Control, connect to Reachy or the simulator, open **Applications** and start Reachy
Wizard. Stop any other app first.

To update, download the app again and run the same command. To remove it:

```powershell
& "$env:LOCALAPPDATA\Reachy Mini Control\uv.exe" pip uninstall --python "$env:LOCALAPPDATA\Reachy Mini Control\apps_venv\Scripts\python.exe" reachy-wizard
```

### Any computer, by hand

You need Python 3.11 or newer, and Reachy or its simulator already running. Close any other app that
is controlling Reachy, or both will move it at once.

Windows:

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install .
.venv\Scripts\python -m reachy_wizard.main
```

Mac or Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -m reachy_wizard.main
```

Press Ctrl+C in the window to stop the app.

## 3. Add the voice key

On Windows, this creates the file and opens it in Notepad:

```powershell
$f = "$HOME\.reachy_wizard\keys.json"; mkdir -Force "$HOME\.reachy_wizard" | Out-Null; if (-not (Test-Path $f)) { '{ "GEMINI_API_KEY": "your key" }' | Out-File $f -Encoding utf8 }; notepad $f
```

On Mac or Linux:

```bash
mkdir -p ~/.reachy_wizard && nano ~/.reachy_wizard/keys.json
```

Put your own key between the quotes and save. The [README](../README.md#add-a-voice-key) shows what
the file should contain.

## 4. Open it

On the computer: `http://localhost:8042`

On a phone on the same Wi-Fi: `http://<the computer's address>:8042`. On Windows, run `ipconfig` and
use the "IPv4 Address" under Wi-Fi. If Windows asks about network access, allow it.
