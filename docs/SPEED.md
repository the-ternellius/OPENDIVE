[← README](../README.md) · [Features](FEATURES.md) · [How it's fast](SPEED.md) · [Setup](SETUP.md) · [Architecture](ARCHITECTURE.md)

# How it's fast

Skydive is fast because it doesn't loop "screenshot → think → click → screenshot". OpenPeeP works the same way and adds its own tricks:

1. **A pipelined plan.** The planner writes the plan as JSONL, one action per line, and each line runs as soon as it is complete. The first action starts while the model is still writing the rest.
2. **Reflexes without a model.** Commands such as "open Telegram", "search for the weather in Moscow", "go to github.com" or "scroll down" are recognized locally and run in tens of milliseconds, with no LLM call at all.
3. **Fast paths first, the VLA last.** The order is: press by name through Accessibility (~10–40 ms) → **a click at the coordinates the brain itself picked on the screenshot** (independent of the Mac's chip) → Dexter-1 only for continuous gestures. In detail: to press a button, the harness first tries the Accessibility API (~10 ms, the mouse doesn't move), then a click on the element's frame, and only then Dexter-1. Latin letters and digits are typed with real key codes carrying the character in the event (this works in Calculator, in games and in the terminal); other scripts are typed as Unicode chunks; the clipboard is never touched. Menu items are chosen through AX; apps and sites are opened through LaunchServices.
4. **A hot Dexter session.** As soon as you start talking, a websocket and a live 30 fps ScreenCaptureKit stream of the screen open and are kept alive. A pointer action starts on the next frame. Screenshots for the planner come from the same stream for free.
5. **Warm-up while you talk.** The system prompt is written into the prompt cache in advance (`max_tokens: 0`), and the screen snapshot (AX tree and frame) is captured before you finish the sentence.
6. **Compact context.** Instead of a screenshot loop, the planner gets a text digest: app, window, menus, elements with coordinates, plus one frame. A verification round (`check`) runs only when it can't be avoided.
7. **Model speed levels.** `Default` is `claude-opus-5-5` with effort `low`. `Fastest` adds fast mode (`speed: "fast"`, up to ~2.5× faster generation). The model is set with an environment variable, and any OpenAI-compatible server works (ollama, LM Studio, Groq, Cerebras, OpenRouter…).

The honest truth about Dexter: according to its authors, one VLA step takes 700 ms or more on a Mac (MLX), and some gestures fail. We measured about 1 s per step on a base M3. On a 4090-class GPU a prediction comes roughly every 133 ms. For the hand to move at Skydive's pace, run the Dexter server on a GPU (for example RunPod; see Dexter's README) or use their hosted Dexter-1 4B. Many tasks don't need the VLA at all: the fast paths from point 3 cover them.

8. **Acting before the last word.** Every partial transcript is planned (a few plans a second at most), and safe first steps (open an app or a page, bring a window forward) start before you finish talking. The on-device tinyasr recognizer ends a phrase about 0.3 s after the last word instead of waiting for a fixed silence.

9. **A live log of the screen instead of a video.** A background watcher (four looks a second, a few ms each) records which app came forward, which windows opened or closed and what page or document a window now shows. The planner gets the log with every request, so it knows what happened between requests, including what the user did.
10. **Waiting for what the plan expects, not asking the model again.** `wait_for` returns within ~60 ms of a title, button or link appearing, so a multi-step plan runs in one model round instead of a "check" round per screen.
11. **Web pages as elements.** Chromium browsers (Dia, Chrome, Arc, Brave, Edge) expose a page's links and buttons only to assistive apps that ask; OpenPeeP asks (`AXManualAccessibility`). "Open the setup guide" on GitHub went from 5.6 s and two model rounds (a screenshot click) to 0.36 s (the link pressed by name in 7 ms).

Measured numbers: [BENCHMARKS.md](BENCHMARKS.md) (reaction and whole-task flow, with others' published figures) and [SKYDIVE_TIMING.md](SKYDIVE_TIMING.md).
