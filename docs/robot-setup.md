# Set up a Wireless Reachy

These steps install Reachy Wizard on the robot itself. You do this once for each robot, from any
computer with Windows, Mac or Linux.

> These steps follow Reachy's official guides but have not been tried on a physical robot yet. If
> something is different, please correct this page.

## 1. Prepare the robot

1. If Reachy is new, set it up with the
   [Reachy Mini phone app](https://github.com/pollen-robotics/reachy_mini/blob/main/docs/source/platforms/mobile_app/get_started.md)
   and connect it to Wi-Fi.
2. Update it to the latest version. In
   [Reachy Mini Control](https://github.com/pollen-robotics/reachy-mini-desktop-app/releases/latest),
   connect to the robot and use **System Updates**. The app needs version 1.15.1 or newer.
3. Connect your computer to the same Wi-Fi as Reachy.

## 2. Download the app to your computer

On this repository's GitHub page, press **Code**, then **Download ZIP**, and extract it. You need to
be signed in to GitHub with an account that has been invited to the repository.

Open a terminal **in the folder that contains `pyproject.toml`**. On Windows, open that folder in
File Explorer, right-click an empty area and choose **Open in Terminal**.

## 3. Copy it to the robot and install it

Run these one at a time:

```
ssh pollen@reachy-mini.local "rm -rf /tmp/reachy_wizard && mkdir /tmp/reachy_wizard"
```

```
scp -r pyproject.toml README.md reachy_wizard pollen@reachy-mini.local:/tmp/reachy_wizard/
```

```
ssh pollen@reachy-mini.local "/venvs/apps_venv/bin/python -m pip install /tmp/reachy_wizard"
```

- Each command asks for the robot's password. It is `root` unless your lab changed it. Nothing
  appears while you type it.
- The first time, answer `yes` when asked whether to continue connecting.
- If `reachy-mini.local` isn't found, or you have more than one Reachy, use the robot's IP address
  instead. Reachy Mini Control shows it.

## 4. Add the voice key on the robot

Connect to the robot:

```
ssh pollen@reachy-mini.local
```

Then, in the same window:

```
mkdir -p ~/.reachy_wizard && nano ~/.reachy_wizard/keys.json
```

Type this with your own key, then press Ctrl+O, Enter and Ctrl+X to save and close:

```json
{ "GEMINI_API_KEY": "your key" }
```

Make the file readable only by the robot's own user, and disconnect:

```
chmod 600 ~/.reachy_wizard/keys.json && exit
```

Anyone who can sign in to the robot can read this key. On a shared robot, use a key that belongs to
the lab, with a spending limit.

## 5. Start it

**From a phone:** in the Reachy Mini app, connect to Reachy and open **Apps**. Under **On your
robot**, choose Reachy Wizard and tap **Start**, then **Open app interface**.

**From a computer:** in Reachy Mini Control, connect to Reachy, open **Applications** and start
Reachy Wizard.

While it runs, any phone or computer on the same Wi-Fi can also open it in a browser:

```
http://reachy-mini.local:8042
```

Some Android phones can't open `.local` addresses. Use the robot's IP address, for example
`http://192.168.0.20:8042`.

## Move sentences from a computer to the robot

If you prepared sentences on a computer, stop Reachy Wizard on both machines and run this on the
computer. It copies the sentences, recordings and keys, and **replaces the sentences on the robot**.

Windows:

```powershell
scp -r "$HOME\.reachy_wizard" pollen@reachy-mini.local:
```

Mac or Linux:

```bash
scp -r ~/.reachy_wizard pollen@reachy-mini.local:
```

## Update or remove it

To update, stop the app, download it again and repeat step 3. Your sentences and keys stay.

To remove it:

```
ssh pollen@reachy-mini.local "/venvs/apps_venv/bin/python -m pip uninstall -y reachy-wizard"
```

This leaves your sentences and key in `~/.reachy_wizard` on the robot. Delete that folder too if the
robot is moving to someone else.
