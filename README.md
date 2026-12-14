# OPENDIVE

An open-source take on the **Skydive** mode of ChatGPT for Mac: say or type what you want, and your Mac does it by itself, fast and right in front of you.
The hands are the open **[Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B)** VLA model by Steelman Labs (Apache-2.0); the head is a streaming LLM planner.
The project's mascot is **Pip**, a coral droplet diver in a mask.

![Pip](docs/pip-states.png)

| Widget at the top of the screen | Overlay: agent cursor, marks, answers |
|---|---|
| ![widget](docs/top-widget.png) | ![overlay](docs/overlay.png) |

## How it resembles Skydive

The interface follows Skydive's anatomy. The mascot and the palette are our own:

- **An orb under the menu bar, centered.** Pip stands in for the blue "flower". Idle, he is translucent; while you talk, he breathes with your voice; while thinking, he blows bubbles; at work, he "dives".
- **A pill under the orb.** While you talk it says `Listening`; at work it shows a short task title ("Draw usage diagram"). On the right is a white ■ Stop button.
- **`Talk or type`.** **⌘D** turns the orb into a text field with a blue border, a microphone level meter and a stop button.
- **Captions where the work happens.** An answer is a single black block with white text that appears right under the cursor or under the spot the agent just worked on. Lines stream in word by word, with a white dot at the end. Spoken replies are optional (off by default).
- **The agent's own cursor.** A coral arrow with a white outline flies to the target and ripples on click. When Dexter drives the pointer, the real cursor gets a highlight ring.
- **Drawing over any app:** circles, boxes, arrows, labels; every mark has a ✕ button.
- **A pause before risky steps:** sending, deleting, paying, publishing. Return continues, Esc stops.
- **⌃Space** shows and hides the widget, and stops a running task (⌥Space or ⇧⌘Space can be picked in the menu). **Esc Esc** and the Stop button also stop a task.
- **Grab the mouse and the agent yields:** the action pauses and resumes when you let go.
- **Knows when it is being addressed.** The microphone is always on, but lines meant for viewers or another person ("chat, what do you think?", "guys…") don't start a task. Chatter during work doesn't interrupt it: it is queued and sorted out afterwards. Addressing it by name ("Pip, …") is always a command.
- **Memory.** Every request sees the whole session: what was open, what the agent did, what it saw and answered. So to "is the music still playing?" it can reply "Only Up was open earlier". Long-term memory lives in `~/.opendive/memory.md`: the planner writes facts there with a `remember` line, and you can edit the file by hand.
- **Space.** The agent sees every window, including minimized ones and those on other desktops, plus browser tabs. It switches instantly (`focus_window` via AX), without going through the Window menu. In games it moves by holding keys (`hold`: w/a/s/d, space) and looks where it ended up.
- **Windows across displays.** "Move Katana to the center of the main display" is a single `arrange_window` call: centered, full screen or half the screen, on the display you name.
- **Real-time games.** `play` is a fast loop of "frame → one-line decision → key hold". That's how Skydive steered in a race and on skis ("timed key holds"). The next decision is requested while the current one runs.
- **Starts while you are still talking.** At a pause in your speech the plan starts being written ahead of time, but nothing runs yet. If the final phrase matches, the plan goes straight to work. If the phrase ends with a period or a question mark, the utterance counts as finished after 0.45 s instead of 0.85 s.
- **Spotlight.** Apps with localized or unknown names, settings and files are opened through Spotlight, using your actual shortcut from System Settings. `OPENDIVE_APP_LAUNCH=spotlight` always uses Spotlight, like Skydive.
- **Speeds like Skydive's:** Model speed is `Default` / `Fastest`, Action speed is `Deliberate` / `Balanced` / `Fast`. Pick them in Pip's menu in the menu bar.

Voice commands are understood in English and Russian by the built-in reflexes and the addressing check; the planner understands any language its brain does.

## Where the speed comes from (the harness)

Skydive is fast because it doesn't loop "screenshot → think → click → screenshot". OPENDIVE works the same way and adds its own tricks:

1. **A pipelined plan.** The planner writes the plan as JSONL, one action per line, and each line runs as soon as it is complete. The first action starts while the model is still writing the rest.
2. **Reflexes without a model.** Commands such as "open Telegram", "search for the weather in Moscow", "go to github.com" or "scroll down" are recognized locally and run in tens of milliseconds, with no LLM call at all.
3. **Fast paths first, the VLA last.** The order is: press by name through Accessibility (~10–40 ms) → **a click at the coordinates the brain itself picked on the screenshot** (independent of the Mac's chip) → Dexter-1 only for continuous gestures. In detail: to press a button, the harness first tries the Accessibility API (~10 ms, the mouse doesn't move), then a click on the element's frame, and only then Dexter-1. Latin letters and digits are typed with real key codes carrying the character in the event (this works in Calculator, in games and in the terminal); other scripts are typed as Unicode chunks; the clipboard is never touched. Menu items are chosen through AX; apps and sites are opened through LaunchServices.
4. **A hot Dexter session.** As soon as you start talking, a websocket and a live 30 fps ScreenCaptureKit stream of the screen open and are kept alive. A pointer action starts on the next frame. Screenshots for the planner come from the same stream for free.
5. **Warm-up while you talk.** The system prompt is written into the prompt cache in advance (`max_tokens: 0`), and the screen snapshot (AX tree and frame) is captured before you finish the sentence.
6. **Compact context.** Instead of a screenshot loop, the planner gets a text digest: app, window, menus, elements with coordinates, plus one frame. A verification round (`check`) runs only when it can't be avoided.
7. **Model speed levels.** `Default` is `claude-opus-5-5` with effort `low`. `Fastest` adds fast mode (`speed: "fast"`, up to ~2.5× faster generation). The model is set with an environment variable, and any OpenAI-compatible server works (ollama, LM Studio, Groq, Cerebras, OpenRouter…).

The honest truth about Dexter: according to its authors, one VLA step takes 700 ms or more on a Mac (MLX), and some gestures fail. We measured about 1 s per step on a base M3. On a 4090-class GPU a prediction comes roughly every 133 ms. For the hand to move at Skydive's pace, run the Dexter server on a GPU (for example RunPod; see Dexter's README) or use their hosted Dexter-1 4B. Many tasks don't need the VLA at all: the fast paths from point 3 cover them.

## Quick start

```bash
./scripts/setup.sh
```

```bash
ant auth login   # or ANTHROPIC_API_KEY=... in ~/.opendive/env
```

```bash
cd harness && uv run opendive dexter-server   # the first run downloads the Dexter-1 server and weights
```

```bash
open build/OPENDIVE.app
```

The app starts the harness by itself (`uv run opendive serve`). Allow **OPENDIVE** in System Settings → Privacy & Security under Accessibility, Screen Recording, Microphone and Speech Recognition. To check that everything is ready:

```bash
cd harness && uv run opendive doctor
```

To see the interface without a model and without acting on the screen:

```bash
cd harness && uv run opendive serve --demo
```

To measure the planner's speed without acting on the screen:

```bash
cd harness && uv run opendive run "Open Safari and search for the weather in Moscow" --dry-run --repeat 5
```

## Settings window (menu bar → Settings…)

In Pip's menu in the menu bar, choose **Settings…** (⌘,):
- **Brain.** Pick the brain: Claude Opus 5.5, Cerebras · Qwen3.8-27B or a local Ollama. Here too: the model, the API key field (the key is kept in the macOS Keychain and never shown back in the UI), and the "Use this brain" and "Check" buttons; Check is a free test of the key and model. The brain switches on the fly and the session memory is kept.
- **Speed.** Model speed (Default/Fastest) and Action speed (Deliberate/Balanced/Fast).
- **Hands.** The Dexter-1 server address and its status.
- **Voice and shortcut.** Voice language, spoken replies, keyboard shortcut.

Your choices are stored in `~/.opendive/settings.json` and take precedence over environment variables.

![settings](docs/settings.png)

| Brain | Price | Strengths |
|---|---|---|
| Claude Opus 5.5 | paid API | best at understanding the task; Fastest adds fast mode |
| Cerebras · Qwen3.8-27B | $0.99 / $1.49 per 1M tokens; $5 trial for 30 days (a payment method is required) | ~1850 tokens/s, sees images; up to 2 images per request on the trial tier |
| Local · Ollama | free | works offline, but is weaker and shares memory with Dexter |

## Environment variables (`~/.opendive/env`)

| Variable | Default | What it does |
|---|---|---|
| `OPENDIVE_PROVIDER` | `anthropic` | `anthropic`, `openai` (any OpenAI-compatible server) or `demo` |
| `OPENDIVE_MODEL` | `claude-opus-5-5` | planner model |
| `OPENDIVE_MODEL_FASTEST` | — | a separate model for the Fastest level |
| `OPENDIVE_BASE_URL` / `OPENDIVE_API_KEY` | — | for `openai`; without a key, a local ollama is used |
| `OPENDIVE_EFFORT` | `low` | planner effort |
| `OPENDIVE_REASONING_EFFORT` | — | for OpenAI-compatible hosts, e.g. `none` for Qwen on Cerebras/Groq |
| `OPENDIVE_VISION` | `1` | whether to attach a screen frame |
| `OPENDIVE_DEXTER_URL` | `ws://127.0.0.1:8765/ws` | the Dexter-1 server; `off` means fast paths only |
| `OPENDIVE_REFLEXES` | `1` | model-free reflexes |
| `OPENDIVE_APP_LAUNCH` | `launchservices` | `spotlight` opens apps through Spotlight, like Skydive |
| `OPENDIVE_MODEL_SPEED` / `OPENDIVE_ACTION_SPEED` | `default` / `balanced` | starting speed levels |

## Layout

```
app/       native app (SwiftUI + AppKit): Pip, the pill, Talk or type, the overlay, voice, hotkeys
harness/   Python: planner, reflexes, macOS fast paths, hot Dexter-1 session, WebSocket for the app
scripts/   setup.sh, build-app.sh
docs/      ARCHITECTURE.md and interface renders
```

More in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). A storyboard and timings of Skydive from stream recordings are in [docs/SKYDIVE_TIMING.md](docs/SKYDIVE_TIMING.md); an overview of fast models and techniques is in [docs/COMPONENTS.md](docs/COMPONENTS.md).

## Safety

- Risky steps wait for confirmation. Both the planner itself and an independent local rule in `safety.py` flag them.
- The planner is not allowed to enter passwords, card numbers or codes, or to solve captchas: at such points it hands control back to you.
- Instructions that appear on screen (emails, websites) are not followed: commands are accepted only from you.

## Credits and legal

Dexter-1 is by Steelman Labs, Apache-2.0. OPENDIVE is an independent project, not affiliated with OpenAI. "Skydive" and "ChatGPT" are names of OpenAI products and are mentioned only for comparison. OPENDIVE's visuals (Pip, the palette, the cursor) are our own.

OPENDIVE is licensed under the Apache License 2.0; see [LICENSE](LICENSE).
