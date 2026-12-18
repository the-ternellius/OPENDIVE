[← README](../README.md) · [Features](FEATURES.md) · [How it's fast](SPEED.md) · [Setup](SETUP.md) · [Architecture](ARCHITECTURE.md)

# Setup

## Install and run

On an Apple Silicon Mac with macOS 14 or later, download [OpenPeeP-2.0.0.dmg](https://github.com/the-ternellius/OpenPeeP/releases/download/v2.0.0/OpenPeeP-2.0.0.dmg) and [SHA256SUMS](https://github.com/the-ternellius/OpenPeeP/releases/download/v2.0.0/SHA256SUMS) from the [official release](https://github.com/the-ternellius/OpenPeeP/releases/tag/v2.0.0). The app includes its own Python runtime and desktop agent.

Upgrading from 0.1.1? The default mode for normal use is now **Ask**. Select **Do** in the menu bar to keep using desktop commands. Try **Show** for one screenshot, or use **Scan** on an attached photo to read its text locally. See the [Instant Assistant guide](INSTANT_ASSISTANT.md).

### Verify the download

With both files in the same folder, open Terminal in that folder and run the following command.

```bash
shasum -a 256 -c SHA256SUMS
```

Look for `OpenPeeP-2.0.0.dmg: OK`. If verification fails, discard the download. The checksum checks the file contents. The app is ad hoc signed and has not been notarized by Apple.

Finish any active task before quitting an older copy. Open the DMG, drag OpenPeeP to Applications and launch it from there. If macOS blocks a build you trust, see [Apple’s guide to opening apps](https://support.apple.com/en-us/102445). You can also build from source.

### Build from source

On an Apple Silicon Mac with macOS 14 or later, install Xcode Command Line Tools and [uv](https://docs.astral.sh/uv/). Build from a clone or skip the first two lines if you are already in the repository.

```bash
git clone https://github.com/the-ternellius/OpenPeeP.git
cd OpenPeeP
./scripts/setup.sh
```

The script opens `build/OPENDIVE.app`.

### First launch

Choose **Try without a key** for a sample desktop, or connect a provider. Claude supports an API key or `ant auth login`. Ollama uses a local model. Hosted providers may receive screen context and charge for usage.

Allow Screen Recording and Accessibility for desktop control. For voice, allow the microphone and, if requested, Speech Recognition. Choose **Continue with typing** to skip microphone access. Review your first request, then run it or finish setup without running it. Reopen **Setup Assistant** from the menu bar later.

For a self-contained installer, run `./scripts/build-dmg.sh`. See [installer details](../README.md#get-started). Optional gestures require a separate Dexter server. To start it from the repository root, run `cd harness && uv run opendive dexter-server`. The first run downloads weights.

To check the installation from the repository root, run the following.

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

## Fast voice (tinyasr)

`./scripts/setup.sh` also builds the fast on-device recognizer when Rust is installed; on its own:

```bash
./scripts/setup-asr.sh
```

It picks the language pack for your macOS languages (English + Russian + Ukrainian by default; `./scripts/setup-asr.sh fr-de` for another) and puts everything in `~/.opendive/asr`. With a voice language chosen in the menu, a phrase is final about 0.3 s after your last word. With "System", Peep listens in all your languages and waits for the surest text (about 0.6–0.9 s). Without the helper, or with `defaults write dev.opendive.app voiceEngine apple`, OpenPeeP uses Apple's recognizer. Details and the license: [asr/README.md](../asr/README.md).

## Dexter's frame encoder on the Neural Engine (optional)

`./scripts/setup-ane.sh` builds a small Core ML bridge and converts Dexter-1's vision tower for your display into `~/.opendive/ane` (a few minutes, once). The Dexter server then encodes frames on the Neural Engine, ~87 ms instead of ~200 ms on a base M3, which makes the first step of every pointer action about 25 % faster.

## Game hand: Open-P2P (optional)

```bash
cd harness
uv run opendive game-hand-weights --download   # once: the 150M checkpoint (2.2 GB, MIT) -> ~/.opendive/models/open-p2p
uv run opendive game --bench 300               # the policy's step time on a dummy frame (nothing is pressed)
uv run opendive game --seconds 30              # switch to the game within 3 s; it plays, then prints a report
```

The policy runs in its own process, in an environment uv builds on first use (torch 2.15, Python 3.12; about a minute,
then 10-15 s to load and compile). The harness starts it when needed and it exits after 15 minutes without a game;
`opendive game-hand-server` runs it in the foreground instead (log: `~/Library/Logs/OPENDIVE/game-hand-server.log`).
The terminal (or OpenPeeP) needs Accessibility and Screen Recording. The game must be on the main display, in a
window or full screen. Mouse moves are the policy's raw pixel deltas; `--mouse-scale` (or
`OPENDIVE_GAME_MOUSE_SCALE`) scales them to the game's sensitivity.

## Settings window (menu bar → Settings…)

In Peep's menu in the menu bar, choose **Settings…** (⌘,):
- **Brain.** Pick the brain: Claude, Cerebras · Qwen3.8-27B, OpenAI · GPT-6 Luna, DeepSeek · V4.1 Flash or a local Ollama. Here too: the model, the API key field (the key is kept in the macOS Keychain and never shown back in the UI), and the "Use this brain" and "Check" buttons; Check is a free test of the key and model. The brain switches on the fly and the session memory is kept.
- **Speed.** Model speed (Default/Fastest) and Action speed (Deliberate/Balanced/Fast).
- **Hands.** The Dexter-1 server address and its status.
- **Live mode — Gemini Live.** The Gemini API key (from aistudio.google.com; kept in the Keychain) and the Live switch. While Live is on, your voice and screen frames go to Google.
- **Voice and shortcut.** Choose the Apple speech locale, spoken replies, the question sound, optional early actions in Do and a keyboard shortcut. The installed speech engine and model determine language support.

Your choices are stored in `~/.opendive/settings.json` and take precedence over environment variables.

![settings](settings.png)

| Brain | Price | Strengths |
|---|---|---|
| Claude Opus 5.5 | paid API | best at understanding the task; Fastest adds fast mode |
| Cerebras · Qwen3.8-27B | $0.99 / $1.49 per 1M tokens; $5 trial for 30 days (a payment method is required) | ~1850 tokens/s, sees images; up to 2 images per request on the trial tier |
| OpenAI · GPT-6 Luna | $0.10 / $0.50 per 1M tokens | OpenAI's fastest model, sees images; reasoning is turned off for speed |
| DeepSeek · V4.1 Flash | $0.15 / $0.60 per 1M tokens off-peak (2x at peak); cached input almost free | the Dec 14, 2026 Flash update, tuned for agents and computer use, sees images; thinking is turned off |
| Local · Ollama | free | works offline, but is weaker and shares memory with Dexter |

## Long sessions

One session can contain many requests. The usual budget per desktop task is 15 minutes or 60 planner rounds. For one supervised task, type `/long` followed by the request. This explicitly enables Do for up to eight hours or 1,920 rounds, whichever comes first. Configured environment limits take precedence. Check provider costs before starting. The task can finish or stop much earlier. The harness checks them between rounds, so an in-flight call can still finish later. Three consecutive rounds without a successful action stop the loop. Press Esc twice to stop manually.

For a supervised long test, change both limits in `~/.opendive/env` before restarting the app. For example, `OPENDIVE_MAX_TASK_S=21600` and `OPENDIVE_MAX_ROUNDS=1200` allow up to six hours or 1,200 rounds, whichever comes first. Shorter rounds may reach the count first. Watch provider costs and use disposable data. Remove these overrides to return to defaults.

Say “continue” or “продолжи” in the same app to recover the last unfinished checklist within eight hours. Keep the harness running. This feature does not restore a session after a crash or restart. See [session context](ARCHITECTURE.md#session-context).

## Environment variables (`~/.opendive/env`)

| Variable | Default | What it does |
|---|---|---|
| `OPENDIVE_PROVIDER` | `anthropic` | `anthropic`, `openai` (any OpenAI-compatible server) or `demo` |
| `OPENDIVE_MODEL` | `claude-opus-5-5` | planner model |
| `OPENDIVE_MODEL_FASTEST` | — | a separate model for the Fastest level |
| `OPENDIVE_BASE_URL` / `OPENDIVE_API_KEY` | — | for `openai`; without a key, a local ollama is used |
| `OPENDIVE_EFFORT` | `low` | planner effort |
| `OPENDIVE_LOG_TEXT` | `0` | `1`: logs and the task journal also keep requests, plans and screen text |
| `OPENDIVE_MAX_ROUNDS` | `60` | maximum planner rounds per task |
| `OPENDIVE_MAX_TASK_S` | `900` | elapsed seconds per task, checked between rounds |
| `OPENDIVE_IDLE_FPS` | `30` | capture rate while Peep waits (`0`: always the full rate) |
| `OPENDIVE_REASONING_EFFORT` | — | for OpenAI-compatible hosts, e.g. `none` for Qwen on Cerebras/Groq |
| `OPENDIVE_VISION` | `1` | whether to attach a screen frame |
| `OPENDIVE_DEXTER_URL` | `ws://127.0.0.1:8765/ws` | the Dexter-1 server; `off` means fast paths only |
| `OPENDIVE_REFLEXES` | `1` | model-free reflexes |
| `OPENDIVE_APP_LAUNCH` | `launchservices` | `spotlight` opens apps through Spotlight, like Skydive |
| `OPENDIVE_MODEL_SPEED` / `OPENDIVE_ACTION_SPEED` | `default` / `balanced` | starting speed levels |
| `GEMINI_API_KEY` | — | the key for Live mode (otherwise the one saved in Settings) |
| `OPENDIVE_LIVE_MODEL` | `gemini-4-live` | the Gemini Live model |
