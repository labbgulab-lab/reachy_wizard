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

An app that lets a person speak through a Reachy Mini robot. You type a sentence, and Reachy says it
with a matching movement. In research this is called a "Wizard of Oz" setup: the robot seems to act
by itself while someone controls it.

Sentences can be saved into sections such as Opening, Questions and Closing, and replayed
with one press from a phone or a computer. It speaks Hebrew, English and other languages.

![The app on a computer, with sentences in three sections](docs/images/computer.png)

## Status

- **Tested on a simulated Reachy Mini on Windows:** the app, its screens and its movements.
- **Tried on one physical Reachy Mini (Wireless, software 1.15.1):** saved and typed sentences with an
  ElevenLabs voice and movement; conversations in Hebrew with spoken, pressed and typed answers; the
  camera in a conversation; the session record. The microphone was tried in a quiet room, with
  sentences played from a computer's speakers.
- **Not tested yet:** the robot setup steps as written (the app was copied to the robot by hand),
  Gemini voices on a physical Reachy, conversations with children's voices or in a noisy room, the
  conversation controls on a real phone or tablet, and conversations in the demo. Do a full run on
  your robot before you use it in a session, and check the loudness, the timing and how the
  movements look. Please update this list as you go.

## Set it up

1. Install the app, either way:
   - **[On a Wireless Reachy](docs/robot-setup.md)**: it runs on the robot and you control it from
     a phone or computer. Best for sessions.
   - **[On a computer](docs/computer-setup.md)**: for a Lite Reachy, or to prepare and practise
     with the simulator.
2. Add a voice key, as described below.
3. Open the app, press **Voice**, choose a voice and press **Test in Hebrew**.

## Add a voice key

The app needs a key from at least one voice service:

| Service | Get a key | Good to know |
|---|---|---|
| Gemini | <https://aistudio.google.com/apikey> | Also chooses the movement for each sentence. Start with this one. |
| ElevenLabs | <https://elevenlabs.io/app/settings/api-keys> | Offers the voices in your ElevenLabs account. |

The key goes in a file called `keys.json`, in the `.reachy_wizard` folder of the home folder, **on
the machine that runs the app**. Phones never need it. The setup pages show how to make the file.
It should contain one of these:

```json
{ "GEMINI_API_KEY": "your key" }
```

```json
{ "GEMINI_API_KEY": "your key", "ELEVENLABS_API_KEY": "your key" }
```

To let Reachy hold a conversation by itself, add an OpenAI key in the same way, as
`"OPENAI_API_KEY"`. OpenAI only listens and chooses the words. The voice is still Gemini's or
ElevenLabs'.

You don't need to restart the app after adding a key. **Never put a key in this repository, a chat
or an email.**

## Use it

| To | Do this |
|---|---|
| Say something now | Type it and press **Say** |
| Keep it for later | Choose a section and press **Save** |
| Replay a sentence | Press it |
| Stop at once | Press **Stop**, which works from any phone or computer |
| Play a dance | Open **Dances** and press one. **With music** are dances made to well-known songs, from 9 seconds to over 3 minutes; **Without music** are Reachy's own. **Our own** are dances recorded on this robot with Reachy's Marionette app; they show after this app is started again. **Stop the dance** or **Stop** ends it in the middle. |
| Play a whole show at one press | Press it under **Shows**. A show is sentences, dances and pauses in order, written to `shows.json` through `PUT /api/shows`: each step is `{"say": words, "gestures": [ids]}`, `{"dance": id}` or `{"pause": seconds}`. A sentence with `"hide": true` is said from hiding, head tucked down, and Reachy stays hidden until the next sentence or dance. **Stop** ends it, and so does pressing any sentence. **Stop the dance** only skips the dance. |
| Give one of your own dances its real name | Put a text file with the name on its first line beside the dance, for example `uga-uga.txt` beside `uga-uga.json`. |
| Make Reachy louder or quieter | Drag **Volume** at the top. The app sets it again each time it starts. |
| Change the text, movement, voice, order or section | Press **Edit** next to the sentence |
| Have Reachy hide, for peekaboo | **Edit** the sentence and choose the movement **Hide until the next sentence**. Reachy says it with its head tucked down and antennas folded, and stays so until the next sentence, a dance or **Stop**. |
| Add, rename or move a section | **Add section** or **Edit section** |

On a computer: **Enter** says the sentence, **Shift+Enter** starts a new line, **Esc** stops, and
**1 to 9** play the first nine saved sentences when you are not typing.

Several people can have the app open at once. Everyone sees the same sentences and what is playing.

### Conversations

With an OpenAI key, Reachy can also talk by itself. A **personality** tells it who it is and what
to do, for example a game to lead, and can give the first sentence word for word. While
somebody speaks, Reachy leans in a little to listen, and stays so until it answers a few seconds
later.

| To | Do this |
|---|---|
| Start | Choose a personality and press **Start conversation** |
| Answer by voice | Speak to Reachy. It listens after it finishes each sentence. |
| Answer by hand | Press one of the likely answers, type what was said and press **Send**, or press **No answer** |
| Use pressed answers only, for example in a noisy room | Untick **Listen through the microphone** |
| Let Reachy see who it is talking to | Tick **Let Reachy see through its camera**. It stays as you leave it. |
| Have Reachy turn to whoever is speaking | Tick **Turn towards whoever is speaking**. Reachy's microphones tell the side a voice comes from, and the head turns up to 40 degrees to it while the person speaks. Shown only on robots whose software tells directions. |
| Get answers sooner | Tick **Answer sooner, with the quicker voice**: the same ElevenLabs voice through a faster model, about a second sooner per answer and a little less expressive. Shown only when the default voice is an ElevenLabs one. |
| Ask Reachy to dance | Ask it in the conversation. It offers two or three of the dances with music and your own, by name and as buttons, dances the one chosen and goes on talking. **Stop the dance** ends only the dance. |
| Step in | Press any saved sentence, or type and **Say**. Reachy says it and the conversation goes on from there. |
| Silence Reachy | Press **Stop**. The conversation waits until you press **Resume**. |
| Write or change a personality | **New personality** or **Edit personality** |
| Choose the movement that goes with the first sentence | **Edit personality** → **Movement with the first sentence** |

Reachy does not listen while it is speaking, so talking over it does not interrupt it. It answers a
few seconds after the other person stops, because the sound goes to OpenAI and the answer to the
voice service first.

### The session record

Everything Reachy says, every answer it hears or is given, and every Stop is written to a file in
the `sessions` folder inside `.reachy_wizard`, with the time. Press **Session** to see the file's
name and to start a new one under a code, such as a participant number. Sound is not kept.

<img src="docs/images/phone.png" alt="The app on a phone" width="280">

## Before a session

- Save your sentences ahead of time and play each one once. Saved sentences play from their
  recordings, without internet or cost. New sentences need internet.
- Check that your phone can open the app on the Wi-Fi you will use. Guest, university and
  conference networks often stop devices from reaching each other. A router or phone hotspot of
  your own avoids this.
- Stop any other Reachy app first. Only one can run at a time.

## Privacy, access and cost

- **There is no password.** While the app runs, anyone on the same Wi-Fi who opens its address can
  control Reachy, change your sentences and use your voice credit. Use a network you trust.
- **What you type is sent to Google, ElevenLabs or both**, to make the voice and choose the
  movement. This happens each time you pause while typing, even before you press **Say**. Don't
  type names or other personal details of participants unless your study's rules allow it.
- **Each of those pauses is a recording that the voice service may charge for.** Replaying a saved
  sentence is free.
- Reachy's software opens the microphone together with the speaker, so a computer may show it as in
  use. The app reads the microphone only during a conversation with **Listen through the
  microphone** ticked. Then what it hears is sent to OpenAI to be turned into words, and the words
  are kept in the session record. The sound itself is not kept by this app.
- With **Let Reachy see through its camera** ticked, one picture from the camera is sent to OpenAI
  with each thing that is said in a conversation. The app keeps no pictures, and the session record
  only notes that one was sent. It is off until somebody ticks it.
- **The session record holds what people said.** It stays on the machine running the app, readable
  only by that account. Treat it as your study's rules treat participant data.

## How it works

```mermaid
flowchart LR
    P["Phone or computer<br>(web page)"] -->|"Say or replay"| A["Reachy Wizard<br>on the robot or a computer"]
    A -->|"Sentence"| V["Gemini or ElevenLabs"]
    V -->|"Recording"| A
    A -->|"Sentence"| M["Gemini"]
    M -->|"Best movement"| A
    A -->|"Sound and movement"| R["Reachy Mini"]
```

1. The app is a small website that runs on the robot or a computer. Phones and other computers only
   open its page, so they need nothing installed.
2. While you type, it asks the voice service for a recording and asks Gemini to choose one of about
   100 recorded emotions and dances.
3. When you press **Say**, Reachy plays the recording and performs the movement, and its head sways
   with the speech.
4. When you press **Save**, the recording and the movement are kept, so a replay is the same every
   time. You can choose another movement by hand.

Without a Gemini key, or if Gemini can't be reached, Reachy still speaks but only sways its head.

Sentences, recordings and keys are in the `.reachy_wizard` folder on the machine that runs the app.
Each robot or computer has its own. Copy the folder to back it up or move it.

## If something goes wrong

| What you see | What to do |
|---|---|
| "Add a Gemini or ElevenLabs key to keys.json first" | Add the key on the machine that runs the app, not on your phone or another computer. |
| "The app can't read keys.json" | Check the quotes, and that there is no comma after the last key. |
| "The keys file is named keys.json.txt" | Rename it to `keys.json`. In Notepad, choose "All files" when saving. |
| "...didn't accept the key" | Copy the key again from the service's website. |
| "...usage limit is reached" | Wait, or check the credit in that service's account. |
| "Can't reach Gemini" or "Can't reach ElevenLabs" | Check the internet. Saved sentences still work. |
| "Lost contact with Reachy" | Check that Reachy is on, then stop and start the app. |
| "Can't play through Reachy's speaker" | Stop any other app that uses it. |
| The page doesn't open | Check that the app is running, the address starts with `http://`, and both devices are on the same Wi-Fi. |

Known limits:

- If changing the default voice is interrupted, some saved sentences keep the old voice.
- Running out of ElevenLabs credit shows a general "try again" message.
- If the sentence file is damaged, the app keeps a copy of it and starts with empty sections,
  without explaining this on the screen.

## For developers

See [docs/development.md](docs/development.md). AI coding agents should start with
[AGENTS.md](AGENTS.md).

## License

[MIT](LICENSE): you may use, change and share this app if you keep the license notice.

`index.html` and `style.css` in the main folder come from the app template in Pollen Robotics'
[Reachy Mini software](https://github.com/pollen-robotics/reachy_mini), which has the Apache 2.0
license.
