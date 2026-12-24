# Notes for AI agents

Reachy Wizard makes a Reachy Mini robot say typed sentences with matching movement. The person you
are helping has probably just downloaded it: assume that nothing is installed, that they may not be
a programmer, and that they have not seen the app before. Start with [README.md](README.md).

## Find out first

- **Which Reachy do they have?** Wireless, Lite, or none yet (the simulator works without a robot).
- **Is the robot with them, switched on, and on the same Wi-Fi as their computer?**
- **What do they want?** Then follow the matching guide:
  - Install, update or remove it on a Wireless Reachy: [docs/robot-setup.md](docs/robot-setup.md)
  - Use it from a computer, with a Lite Reachy or the simulator:
    [docs/computer-setup.md](docs/computer-setup.md)
  - Something doesn't work: "If something goes wrong" in [README.md](README.md)
  - Change the app: [docs/development.md](docs/development.md)

The Status section of the README says what has never been tried on a real robot. When a step there
turns out differently, correct the guide in the same change.

## Keep them safe

- **Voice keys:** have the person type the key into `keys.json` themselves, so that it stays out of
  the chat, the code and the commits.
- **The robot's password:** have the person type it when a command asks for it.
- **`~/.reachy_wizard` holds their only copy of their sentences, recordings and keys.** Before you
  copy over it or delete it, show them what is there and get a yes. For tests, set
  `REACHY_WIZARD_HOME` to a temporary folder.
- **The robot moves when the app speaks.** Tell them before you start it with a real Reachy, so that
  there is clear space around it.
- **This repository is public.** Keep keys, sentences, recordings and participant details out of it,
  and ask before you push or publish anything for them.

## Testing changes

Run `python -m pytest`; it needs no robot, speaker or key. To check screens, use the demo described
in [docs/development.md](docs/development.md).

To check movement, start a simulator of your own. The person's Reachy Mini Control may already be
using port 8000 with a robot or simulator connected, and a test there would move it. Use another
port:

```
reachy-mini-daemon --mockup-sim --robot-name wizard_test --fastapi-port 8010 --no-media --no-nfc
```

Then connect with `ReachyWizard().wrapped_run(port=8010)`.

Record facts about one person's setup, such as their robot type, in `agents.local.md`. Git ignores
that file, so it stays on their computer.
