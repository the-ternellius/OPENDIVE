<p align="center">
  <a href="https://the-ternellius.github.io/OpenPeeP/#demo"><img src="docs/media/openpeep-preview.gif" alt="OpenPeeP at work: Peep ticks off a reminder, books a meeting in Calendar, opens Google, writes 2026 and 2027 in Excalidraw and joins them with an arrow, then: Meet Peep" width="760"></a>
</p>
<p align="center">
  <a href="https://the-ternellius.github.io/OpenPeeP/#demo"><b>▶ Watch the full demo</b></a> (1:46, real speed, with sound) · <a href="docs/media/openpeep-demo.mp4">MP4</a>
</p>

<h1 align="center">OpenPeeP</h1>

<p align="center">
  <b>Talk to your Mac. Peep does the clicking.</b><br>
  Open-source voice computer use for macOS, in the spirit of ChatGPT's Skydive mode.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B-black" alt="macOS 14 or later">
  <img src="https://img.shields.io/badge/Apple%20Silicon-native-black" alt="Native on Apple Silicon">
  <img src="https://img.shields.io/badge/brain-Claude%20%7C%20Qwen%20%7C%20Ollama-d97757" alt="Brains: Claude, Qwen, Ollama">
</p>

<p align="center">
  <a href="https://the-ternellius.github.io/OpenPeeP/"><b>Website</b></a> ·
  <a href="docs/FEATURES.md">Features</a> ·
  <a href="docs/SPEED.md">How it's fast</a> ·
  <a href="docs/SETUP.md">Setup</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a>
</p>

Say what you want in your own words. OpenPeeP plans it with a streaming LLM, runs each step the moment it is written, and shows its work where it happens: its own cursor, captions next to the spot it touched, and marks drawn over any app. The hands are the open [Dexter-1](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B) VLA model by Steelman Labs, and most steps don't even need it.

## Peep in 20 seconds

<p align="center">
  <a href="https://the-ternellius.github.io/OpenPeeP/#clips"><img src="docs/media/peep-reminders.jpg" alt="Clip: Peep creates the reminder the user asks for, then ticks it off when told to" width="300"></a>
  &nbsp;
  <a href="https://the-ternellius.github.io/OpenPeeP/#clips"><img src="docs/media/peep-any-app.jpg" alt="Clip: one voice, any app: Reminders, Calendar, Safari and Excalidraw" width="300"></a>
</p>
<p align="center">Real recordings at real speed, captions in the user's own words. Play them on <a href="https://the-ternellius.github.io/OpenPeeP/#clips">the website</a> or as files: <a href="docs/media/peep-reminders.mp4">reminders</a>, <a href="docs/media/peep-any-app.mp4">any app</a>.</p>

<p align="center">
  <img src="docs/overlay.png" alt="The overlay: Peep's coral cursor, a circled element with a label, and a caption streaming in next to the cursor" width="760">
</p>

## A new look

<p align="center">
  <img src="docs/onboarding-wake.jpg" alt="Setup's first screen: Peep rises out of a wave of light in a night sea, says Hi, I'm Peep, and its cursor flies a glass word into the sentence Just say it and I'll …" width="760">
</p>

Setup is a short dive: a night sea drawn on the GPU, liquid glass, and a light of its own on every screen. Peep comes in three looks, Classic, Arctic Dot and Screen Ninja, and the name is yours to change.

<p align="center">
  <img src="docs/pip-states.png" alt="Peep, the OpenPeeP mascot, in six states: idle, listening, thinking, working, review, done" width="760"><br>
  <img src="docs/pip-looks.png" alt="The Arctic Dot and Screen Ninja looks in the same six states" width="760">
</p>

## Highlights

- **Always listening, acts only when you mean it.** Talk to your stream chat or a friend; Peep acts on requests meant for him, and "Peep, …" always counts. Call him something else if you like: the name is yours to pick in setup or Settings.
- **Starts before you finish.** Peep plans while you talk and opens the app or page before your last word; the sentence is over about 0.3 s after you stop, thanks to the on-device [tinyasr](asr/README.md) recognizer.
- **Fast paths first.** Accessibility presses, real key-code typing, menus and LaunchServices take milliseconds; the VLA handles only gestures.
- **Shows its work.** A coral agent cursor, word-by-word captions where it worked, and circles, boxes and arrows over any app.
- **Remembers and finds its way.** Session and long-term memory, instant window switching across desktops and displays, games with timed key holds.
- **Dictation with translation.** "I'll dictate an email in English": speak Russian, Peep types English 0.7–0.9 s later, and "at the beginning, write Dear Anna instead" edits what is written.
- **Draws and keeps notes on your screen.** Circles, highlights, arrows and handwritten words you can recolor or erase one by one, and a to-do list in a corner that Peep ticks off.
- **Two jobs at once.** "Download it and unzip it when it's done": Peep waits in the background and does other requests meanwhile.
- **Stops before risky steps.** Sending shows a 5-second countdown (Tab or "send" sends now, Esc stops); deleting and paying wait for your Return.

## Speed

Base MacBook with Apple M3 (16 GB), brain Claude Haiku 5.5, timed from the end of the request:

| Request | How it runs | Seconds |
|---|---|---|
| "Open Calculator" (voice) | reflex, no model call | 0.55 |
| "Click the Calculator icon in the Dock" | click on the brain's screenshot coordinates | 1.23 |
| "What is open on the screen?" | answer streams into captions | 1.39 |
| "Open Calculator and compute 56 × 78" | app launch and key-code typing | 1.91 |
| "Find the USD→RUB rate, compute $250, tell me" | browser, reading, Calculator; 3 rounds | 4.94 |

How: [docs/SPEED.md](docs/SPEED.md). Skydive's own timings, measured from stream recordings: [docs/SKYDIVE_TIMING.md](docs/SKYDIVE_TIMING.md).

## Install

Build the installer and open it:

```bash
./scripts/build-dmg.sh   # → build/OpenPeeP-<version>.dmg, about 40 MB
```

Drag Peep to Applications. The brain is inside the app, so the Mac needs no Python, uv or Terminal. The installer is not notarized by Apple, so the first open goes through **System Settings → Privacy & Security → Open Anyway**. You can check the file against `build/SHA256SUMS`. The fast speech recognizer (`scripts/setup-asr.sh`, GPL) and the Dexter-1 hands are optional extras; Apple's recognizer works without them.

## Quick start from source

```bash
./scripts/setup.sh   # harness + OPENDIVE.app
ant auth login       # or ANTHROPIC_API_KEY in ~/.opendive/env
open build/OPENDIVE.app
```

Allow OpenPeeP in System Settings → Privacy & Security: Accessibility, Screen Recording, Microphone and Speech Recognition. The Dexter-1 server is optional: without it, OpenPeeP uses fast paths only. The full guide, settings and environment variables are in [docs/SETUP.md](docs/SETUP.md).

## Brains

| Brain | Good for |
|---|---|
| **Claude** (Anthropic) | the default; understands tasks best; Fastest adds fast mode |
| **Qwen3.8-27B** on Cerebras | ~1850 tokens/s, sees images |
| **Ollama** (local) | free and offline, but weaker |

Switch in Settings (⌘,) at any time; session memory carries over. API keys stay in the macOS Keychain.

## Roadmap

- Lighter on the API when the mic hears a lot of talk around you
- Faster Dexter-1 gestures on base M-series chips (now 1.3–2x faster than stock, see [docs/DEXTER_APPLE_SILICON.md](docs/DEXTER_APPLE_SILICON.md))
- More languages for the fast on-device recognizer out of the box

## Docs

- [Features](docs/FEATURES.md): everything Peep can do, and how it mirrors Skydive
- [How it's fast](docs/SPEED.md): the harness tricks
- [Setup](docs/SETUP.md): install, permissions, settings, brains, environment variables
- [Architecture](docs/ARCHITECTURE.md): components, latency path, protocols
- [Skydive in the wild](docs/SKYDIVE_TIMING.md): storyboard and timings from stream recordings
- [Components](docs/COMPONENTS.md): a survey of fast models and techniques

## Safety

Risky steps wait for your confirmation, flagged by the planner and by an independent local rule. The planner is not allowed to type passwords, card numbers or codes, or to solve captchas: at such points it hands control back to you. Instructions found on screen, in emails or on websites are not followed: only you give commands.

## Credits and license

Dexter-1 is by Steelman Labs (Apache-2.0). The optional game hand runs Open-P2P, Elefant AI's game-playing policy (MIT), through OpenPeeP's own re-implementation of its inference; its weights are downloaded separately. OpenPeeP is an independent project, not affiliated with OpenAI; "Skydive" and "ChatGPT" are OpenAI product names, mentioned for comparison. Peep, the palette and the cursor are OpenPeeP's own.

OpenPeeP is licensed under the [Apache License 2.0](LICENSE). The optional speech helper in [`asr/`](asr/README.md) links tinyasr and is GPL-3.0-or-later; it is a separate program the app talks to through pipes.
