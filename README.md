<h1 align="center">Meet OpenPeeP</h1>
<p align="center">Control your Mac with your voice. Open source for Apple Silicon.</p>

<p align="center">
  <a href="https://the-ternellius.github.io/OpenPeeP/#demo"><img src="docs/media/peep-mac.png" width="580" alt="Peep checks off a reminder, adds a meeting to Calendar and connects two years in Excalidraw"></a>
</p>

<p align="center">
  <a href="https://the-ternellius.github.io/OpenPeeP/#demo"><b>Watch the demo (1:41)</b></a> &nbsp; · &nbsp;
  <a href="#get-started">Download for Mac</a> &nbsp; · &nbsp;
  <a href="https://the-ternellius.github.io/OpenPeeP/">Website</a>
</p>

Ask Peep to write **2026** and **2027** on a canvas. Then say **“Can you connect them?”** Peep reads the screen, selects the arrow tool and draws a line between the two years.

Watch [three tasks in 30 seconds](docs/media/three-tasks.mp4), [a meeting added by voice](docs/media/friday.mp4) or [a 13-second drawing](docs/media/connect.mp4). The [full demo](docs/media/openpeep-demo.mp4) also covers Safari and image creation. These screen recordings are edited for length.

## Get started

**[Download OpenPeeP 0.1.1 for Mac](https://github.com/the-ternellius/OpenPeeP/releases/download/v0.1.1/OpenPeeP-0.1.1.dmg)** · [Release notes and SHA256SUMS](https://github.com/the-ternellius/OpenPeeP/releases/tag/v0.1.1)

Requires Apple Silicon and macOS 14 or later. Open the DMG, drag OpenPeeP into Applications, then launch it from there. Python and the desktop agent are bundled. This build uses an ad hoc signature and has not been notarized by Apple. [Verify the download](docs/SETUP.md#verify-the-download) before opening it.

<details>
<summary>Build from source instead</summary>

Install Xcode Command Line Tools and [uv](https://docs.astral.sh/uv/), then run the following in Terminal.

```bash
git clone https://github.com/the-ternellius/OpenPeeP.git
cd OpenPeeP
./scripts/setup.sh
```

The script builds and opens the app.

</details>

**Try without a key** runs a sample desktop. For your own apps, select a provider, allow Screen Recording and Accessibility, then review your first request before running it. You can skip the microphone and type.

Press **Control–Space** to show or hide Peep, **⌘D** to switch input modes and **Esc twice** to stop a task. Open **Setup Assistant** from the menu bar to revisit setup.

<details>
<summary>Build a DMG for another Mac</summary>

Run `./scripts/build-dmg.sh` from the repository root. The script bundles the Python runtime and harness, then writes `build/OpenPeeP-<version>.dmg` and `build/SHA256SUMS`. The destination Mac needs no development tools. Drag Peep to Applications. This build is not notarized. For your own verified build, the first launch may require **System Settings → Privacy & Security → Open Anyway**.

</details>

<details>
<summary>Choose a model, voice engine and appearance</summary>

Use **Settings** (⌘,) to switch between Claude, Cerebras, OpenAI, DeepSeek and local Ollama. The app saves keys entered in Settings in macOS Keychain. The [setup guide](docs/SETUP.md) covers provider configuration, optional [tinyasr speech recognition](asr/README.md) and [Dexter-1](docs/DEXTER_APPLE_SILICON.md) for gestures.

Choose a name and a look at any time. Classic, Arctic Dot and Screen Ninja have the same capabilities.

<img src="docs/onboarding-look.jpg" width="760" alt="Choose Peep’s name and one of three looks in Setup Assistant">

</details>

## How it works

The Swift app listens, handles shortcuts and shows the cursor and captions. The Python harness reads the active window and streams steps from the selected model. Common actions use macOS Accessibility, menus and keystrokes. Some app launches bypass the model entirely.

- **Correct a task while it runs.** Say Peep’s name and your correction, or type the change. Peep can start opening an app while you speak.
- **Continue a longer task.** Peep keeps recent screens, the goal, corrections and a checklist when the planner writes one. Explicitly say “continue” in the same app to revisit unfinished work within eight hours in the same running session. See [what is retained](docs/ARCHITECTURE.md#session-context).
- **Work across apps.** Dictate and translate text, draw on screen, switch windows or wait for a download. See [all features](docs/FEATURES.md).

## What leaves your Mac

A hosted planner may receive your request, screen images, app text and recent history. Optional Live mode streams audio and screen context to Google. Local Ollama is available. Model usage can cost money.

Watch Peep work. A flagged send can proceed after **five seconds** unless you cancel with Esc. Flagged payments, deletions and signing wait for approval. Review the destination and check the result. The planner and local checks can make mistakes.

## Measurements

On a MacBook Pro M3 with 16 GB of RAM, using Claude Haiku 5.5 with screen recording on, these individual typed requests had the following timings.

| Request | First action | Finished |
| --- | ---: | ---: |
| Open Calculator | 1 ms | 1.55 s |
| Click the Calculator icon in the Dock | 0.71 s | 0.83 s |
| Open Calculator and compute 56 × 78 | 0.77 s | 6.20 s |

Speech recognition adds time. See [benchmark conditions](docs/BENCHMARKS.md), [latency optimizations](docs/SPEED.md) and [the offline context test](docs/ARCHITECTURE.md#session-context).

## Development

The package, CLI, build paths and environment variables still use `opendive` or `OPENDIVE`.

```bash
swift build --package-path app -c release
cd harness
uv run python -m pytest -q
```

[Architecture](docs/ARCHITECTURE.md) · [Component research](docs/COMPONENTS.md) · [Skydive timing notes](docs/SKYDIVE_TIMING.md)

## Roadmap

- Lighter on the API when the mic hears a lot of talk around you
- Faster Dexter-1 gestures on base M-series chips (now 1.3–2x faster than stock, see [docs/DEXTER_APPLE_SILICON.md](docs/DEXTER_APPLE_SILICON.md))
- More languages for the fast on-device recognizer out of the box

## Credits and license

Dexter-1 is by Steelman Labs (Apache-2.0). The optional game hand runs Open-P2P, Elefant AI's game-playing policy (MIT), through OpenPeeP's own re-implementation of its inference. Its weights are downloaded separately. OpenPeeP is an independent project, not affiliated with OpenAI. "Skydive" and "ChatGPT" are OpenAI product names, mentioned for comparison. Peep, the palette and the cursor are OpenPeeP's own.

OpenPeeP is licensed under the [Apache License 2.0](LICENSE). The optional speech helper in [`asr/`](asr/README.md) links tinyasr and is GPL-3.0-or-later. It is a separate program the app talks to through pipes.
