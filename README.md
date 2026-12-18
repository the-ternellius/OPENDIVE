<h1 align="center">OpenPeeP 2</h1>
<p align="center">An open-source Instant Assistant for your Mac.</p>

<p align="center">
  <a href="https://the-ternellius.github.io/OpenPeeP/#demo"><img src="docs/media/peep-mac.png" width="580" alt="Peep checks off a reminder, adds a meeting to Calendar and connects two years in Excalidraw"></a>
</p>

<p align="center">
  <a href="https://the-ternellius.github.io/OpenPeeP/#demo"><b>Watch the demo (1:41)</b></a> &nbsp; · &nbsp;
  <a href="#get-started">Download for Mac</a> &nbsp; · &nbsp;
  <a href="https://the-ternellius.github.io/OpenPeeP/">Website</a>
</p>

Photograph a packing list. **Scan** reads it on your Mac. Save the list in Peep’s menu bar notes or ask the spreadsheet assistant to turn it into a CSV. Open the saved note later and choose **Use in question** to pick up where you left off.

- **Ask** answers in the panel. It starts with your words and any reference you attach.
- **Show** takes one screenshot and can highlight where to look.
- **Do** lets Peep operate your Mac. Type `/do open Calendar` for one task, or select Do to keep using desktop commands.

[Try the Instant Assistant](docs/INSTANT_ASSISTANT.md) · [See the measured changes](docs/BENCHMARKS.md)

Watch [three tasks in 30 seconds](docs/media/three-tasks.mp4), [a meeting added by voice](docs/media/friday.mp4) or [a 13-second drawing](docs/media/connect.mp4). The [full demo](docs/media/openpeep-demo.mp4) also covers Safari and image creation. These recordings show desktop control before v2 and are edited for length.

## Get started

**[Download OpenPeeP 2.0.0 for Mac](https://github.com/the-ternellius/OpenPeeP/releases/download/v2.0.0/OpenPeeP-2.0.0.dmg)** · [Release notes and SHA256SUMS](https://github.com/the-ternellius/OpenPeeP/releases/tag/v2.0.0)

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

Choose a name and a look at any time. Classic, Arctic Dot and Screen Ninja share the same tools. Screen Ninja adds an optional visual slicing effect.

<img src="docs/onboarding-look.jpg" width="760" alt="Choose Peep’s name and one of three looks in Setup Assistant">

</details>

## How it works

The Swift app listens, handles shortcuts and shows the cursor and captions. In Do, the Python harness reads the active window and streams steps from the selected model. Common actions use macOS Accessibility, menus and keystrokes. Some app launches bypass the model entirely.

- **Correct a task while it runs.** Say Peep’s name and your correction, or type the change. Early app opening in Do is opt-in. If Peep asks a question, it pauses and plays a sound.
- **Continue a longer task.** Peep keeps recent screens, the goal, corrections and a checklist when the planner writes one. Explicitly say “continue” in the same app to revisit unfinished work within eight hours in the same running session. See [what is retained](docs/ARCHITECTURE.md#session-context).
- **Work across apps.** Dictate and translate text, draw on screen, switch windows or wait for a download. See [all features](docs/FEATURES.md).

## What leaves your Mac

Ask sends your question, selected references and recent conversation to the model. Show adds one screenshot. In Do a hosted planner may also receive app text and screen images. Web, article and photo searches reach DuckDuckGo or Wikimedia. Scan and saved notes are local. Optional Live mode streams audio and screen context to Google. Local Ollama is available. Model usage can cost money.

Watch Peep work. Flagged sends, payments, deletions and signing wait for explicit approval. Esc declines the step. Review the destination and check the result. The planner and local checks can make mistakes.

## Measurements

On the same M3 Mac, local target detection went from 225/256 positions to 256/256 after the screen-edge fix. Median Retina text lookup fell from 656 to 478 ms over 60 paired attempts. Peep still missed three of the 20 controls. See the [component comparison and limitations](docs/BENCHMARKS.md) and [raw data](docs/bench/v2/).

The individual typed requests below were recorded **before v2** on a MacBook Pro M3 with 16 GB of RAM, using Claude Haiku 5.5 with screen recording on.

| Request | First action | Finished |
| --- | ---: | ---: |
| Open Calculator | 1 ms | 1.55 s |
| Click the Calculator icon in the Dock | 0.71 s | 0.83 s |
| Open Calculator and compute 56 × 78 | 0.77 s | 6.20 s |

Speech recognition adds time. See [benchmark conditions](docs/BENCHMARKS.md), [latency optimizations](docs/SPEED.md) and [the offline context test](docs/ARCHITECTURE.md#session-context).

## Development

The package, CLI, build paths and environment variables still use `opendive` or `OPENDIVE`.

```bash
swift test --package-path app -c release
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
