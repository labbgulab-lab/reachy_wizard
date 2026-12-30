# Development

Reachy Wizard is a Python `ReachyMiniApp` with a FastAPI server and plain HTML, CSS and JavaScript.
There is no build step.

| File in `reachy_wizard/` | Does |
|---|---|
| `main.py` | Starts and stops everything |
| `web.py` | Web API and live updates to every open screen |
| `director.py` | Makes recordings, picks movements, says, saves and replays |
| `performer.py` | Plays the sound and moves Reachy |
| `gestures.py` | The list of movements, and choosing one |
| `voices.py` | Gemini and ElevenLabs, and reading the keys |
| `services.py` | Keeps the voice services in step with the keys file |
| `store.py` | Sections, sentences and settings, saved in one file |
| `talk.py` | Conversations: the microphone, OpenAI for hearing and answering, and who speaks when |
| `personalities.py` | The personalities for conversations, saved in one file |
| `journal.py` | The session record |
| `static/` | The screens |

## Run it

In a Python 3.11 or newer environment, from the repository folder:

```
python -m pip install -e . pytest
python -m pytest
python -m tests.demo
```

The demo shows the screens at `http://localhost:8043` with a stand-in voice and robot. It needs no
key, robot or speaker. Typing "offline" makes the voice fail.

To try movement without a robot, start a simulator with `reachy-mini-daemon --mockup-sim`, then run
`python -m reachy_wizard.main`.

## Things to know before changing it

- **Speech goes into one speaker that stays open** (`performer.RobotSound`). Don't use the Reachy
  software's `play_sound`: on a computer it searches for the speaker each time and freezes for
  seconds.
- **Routes are added after the web server has started**, so error handling is in the route class in
  `web.py`, not in middleware.
- **There is no sign-in.** The Reachy software's own guard refuses requests from other websites, and
  a test checks this.
- `REACHY_WIZARD_HOME` changes the data folder. `GEMINI_API_KEY` and `ELEVENLABS_API_KEY` in the
  environment win over `keys.json`.
- To add a voice service, add a class to `voices.py` with `id`, `label`, `voices()` and `speak()`,
  then add it to `available()` and `KEY_NAMES`.
