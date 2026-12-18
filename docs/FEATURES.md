[← README](../README.md) · [Features](FEATURES.md) · [How it's fast](SPEED.md) · [Setup](SETUP.md) · [Architecture](ARCHITECTURE.md)

# Features

Start with [the Instant Assistant guide](INSTANT_ASSISTANT.md) for Ask, Show, Do, the local notebook, photo scanning, search, roles, file export and Screen Ninja. Peep is the default name. Choose your own in Setup Assistant or Settings. The desktop features below describe Do unless otherwise noted.

| Widget at the top of the screen | Overlay: agent cursor, marks, answers |
|---|---|
| ![The top widget: Peep, the pill with the task title, Talk or type, the review card](top-widget.png) | ![The overlay: a circled element, a label, the agent cursor and a caption](overlay.png) |

- **An orb under the menu bar, centered.** Peep stands in for the blue "flower". Idle, he is translucent; while you talk, he breathes with your voice; while thinking, he blows bubbles; at work, he "dives".
- **A pill under the orb.** While you talk it says `Listening`; at work it shows a short task title ("Draw usage diagram"). On the right is a white ■ Stop button.
- **`Talk or type`.** **⌘D** turns the orb into a text field with a blue border, a microphone level meter and a stop button.
- **Captions where the work happens.** An answer is a single black block with white text that appears right under the cursor or under the spot the agent just worked on. Lines stream in word by word, with a white dot at the end. Spoken replies are optional (off by default).
- **The agent's own cursor.** A coral arrow with a white outline flies to the target and ripples on click. When Dexter drives the pointer, the real cursor gets a highlight ring.
- **Drawing over any app:** circles, boxes, arrows, labels; every mark has a ✕ button.
- **Review before acting.** Flagged steps require explicit approval. Esc cancels. A review expires after two minutes without approval.
- **⌃Space** shows and hides the widget, and stops a running task (⌥Space or ⇧⌘Space can be picked in the menu). **Esc Esc** and the Stop button also stop a task.
- **Grab the mouse and the agent yields:** the action pauses and resumes when you let go.
- **Knows when it is being addressed.** When the microphone is on, lines meant for viewers or another person ("chat, what do you think?", "guys…") don't start a task. Chatter during work doesn't interrupt it: it is queued and sorted out afterwards. Addressing it by name ("Peep, …") is always a command.
- **Memory.** Recent requests are summarized. The newest task keeps compact turns without screenshots. The planner can save facts in `~/.opendive/memory.md`, which you can edit by hand. See [session context](ARCHITECTURE.md#session-context).
- **Space.** The agent sees every window, including minimized ones and those on other desktops, plus browser tabs. It switches instantly (`focus_window` via AX), without going through the Window menu. In games it moves by holding keys (`hold`: w/a/s/d, space) and looks where it ended up.
- **Windows across displays.** "Move Katana to the center of the main display" is a single `arrange_window` call: centered, full screen or half the screen, on the display you name.
- **Real-time games.** `play` is a fast loop of "frame → one-line decision → key hold". That's how Skydive steered in a race and on skis ("timed key holds"). The next decision is requested while the current one runs.
- **Optional early actions.** In Do, enable early app opening for named voice commands. It is off by default.
- **Spotlight.** Apps with localized or unknown names, settings and files are opened through Spotlight, using your actual shortcut from System Settings. `OPENDIVE_APP_LAUNCH=spotlight` always uses Spotlight, like Skydive.
- **Speeds like Skydive's:** Model speed is `Default` / `Fastest`, Action speed is `Deliberate` / `Balanced` / `Fast`. Pick them in Peep's menu in the menu bar.

Voice commands are understood in English and Russian by the built-in reflexes and the addressing check; the planner understands any language its brain does.

## Added since the first release

- **Long tasks.** A rolling context carries the goal, corrections, recent results and any planner checklist between rounds. Explicitly ask to continue unfinished work in the same app. The default limits are 60 rounds, three idle rounds in a row or 15 minutes. A checklist can trigger the stronger model once on round three. Local task journals in `~/Library/Logs/OPENDIVE/tasks/` help diagnose failures. See [long sessions](SETUP.md#long-sessions).
- **Reflex clicks.** For "keep clicking X", the vision hand clicks X once. Peep then remembers how it looked and finds it again in every new frame in a few milliseconds, then clicks at once. This runs in the screen-capture process, on each frame as it arrives, while the main process keeps the guard: clicks only into the planned app, never under another window. When a match is unsure, and every two minutes, the model looks again. On the Skydive-style click test (MacBook Pro 14", M3, Safari, 60 s): 1,407 hits a minute at a 36 ms average reaction (Skydive Fastest in OpenAI's video: 322 and 178 ms). On a native 16x16 test timed the way other open-source agents publish theirs: up to 2,345 hits a minute, 24.68-25.73 ms on average (26.9 ms with many other apps open). Run it yourself with `opendive bench` (`--clock command`, `paint` or `flush` for the three published timings).
- **Safer clicks and typing.** A click by screenshot pixels is refused if its window moved since the screenshot. Typing stops if another app comes to the front, and never presses Enter into it. Peep's own windows stay out of what the models see. Each new screenshot tells the planner that the steps marked ok may already have taken effect.
- **Skydive-style pointer pacing.** On Fast the pointer jumps to the target. On Balanced and Deliberate it glides there in log(distance) time (150 / 450 ms for 600 points), so you can see where it goes and take over.
- **Clarifications.** A question pauses Do for up to five minutes. Answer in the panel or address Peep by name. Adjust the notification sound in Settings.
- **Sending.** When a send is flagged, click Continue or address the assistant by name and say “Peep, send it”. Say “no” or press Esc to decline. Silence never approves a flagged step.
- **Dictation.** `{"do":"dictate","translate_to":"English"}`: your next phrases are typed at the caret, cleaned up and translated, 0.7–0.9 s after you say them; "at the beginning, write Dear Anna instead" edits the text through accessibility; "that's it" ends it, a command ("send it") ends it and runs.
- **Editable drawings and notes.** Drawings have ids, so one circle can be recolored or one word erased; new shapes (underline, highlight, big text, lines and arrows between points for diagrams) and colors; a to-do card in a corner that Peep updates and ticks off.
- **Two jobs at once.** `{"do":"when","file":"~/Downloads/*.zip","then":"unzip it"}`: Peep waits in the background (partial downloads do not count) and runs the follow-up by itself, while you give other requests.
- **Surprises mid-task.** If another app jumps forward or a system prompt opens a window, Peep stops pressing on blindly and replans from the new screen.
- **Window changes.** While a desktop task or drawing needs it, the watcher tracks changes in apps, windows and page titles.
- **Live mode (Gemini Live).** One realtime model hears you, watches the screen and acts while it talks, the way Skydive is built. Your voice streams to Google (silence is not sent), and screen frames go up to once a second, only when something changed. It answers by voice with a caption. It acts through the same executor and safety review as the planner: sends get the countdown, deletes and payments a confirmation. Longer jobs go to the planner, which reports back when done. Turn it on in the menu or Settings once a Gemini key is saved. Peep's voice is echo-cancelled where macOS allows it; otherwise the microphone pauses while Peep speaks.
- **A real-time control loop.** A small policy model can drive keys and the mouse 20 times a second from the live screen: newest frame wins, keys are held states, the mouse moves by deltas.
- **Keeps up with your words.** A plan being written is no longer thrown away when your sentence goes on, so the first steps (opening Spotlight, a new tab, an app) run while you talk. Text you dictate into what was just opened follows your words as you say them, with no model call per word. Enter waits for your last word. If the recognizer splits "open Spotlight … and type Telegram" into two phrases, the second one knows Spotlight is open.
- **Steer a running task.** Type while Peep works, or say something to Peep by name, and the task changes course without starting over. The step in progress finishes, the rest of that batch is dropped, and the next round follows your correction. The stop button and "stop" still stop.
- **Named browsers, quitting apps.** `{"do":"open_url","url":"…","browser":"Safari"}` opens a page in the browser you name. `{"do":"quit_app","app":"Telegram"}` quits an app the way ⌘Q does: the app may still ask to save, and nothing is force-quit.
- **Several displays.** The planner gets a list of the displays and which one each window is on, plus small previews of the displays other than the main one. Pixel clicks and the vision hand act on the main display.
- **Cool when idle.** The screen is captured at 120 fps only while Peep acts, and at 30 fps four seconds after the last action. On an M3 this cut the capture process from about 15% of a core to about 4.5% while you work and Peep waits.
- **Logs without your content.** By default the logs and the task journal keep timings and outcomes, not what you asked, typed or had on screen. Per-app memory keeps how a request was done, not what you typed. `OPENDIVE_LOG_TEXT=1` turns text logging on for debugging on your own Mac.
- **A stronger model when Live is stuck.** Gemini Live acts quickly but plans weakly. When it is plainly stuck, OpenPeeP asks the planner's stronger model (Claude): a click refused because the point was on something else, presses that change nothing, or the same step failing again. That model sees the screen, the request and the last 8 steps. It answers with at most three steps by visible label, or says the request looks finished, and the answer is added to the step results. This happens at most twice per request. Live can also ask once itself with `think`. After Rikinshah787's live advisor.
- **Game hand (optional).** `{"do":"game","seconds":30}` or `opendive game --seconds 30`: Open-P2P (Elefant AI's 150M game-playing policy, MIT) plays the 3D game in front from its live frames, 20 times a second (W A S D, Space, 1-4, E F Q Z, arrows, Shift, mouse-look, clicks). The policy runs in its own process with torch (`opendive game-hand-server`, started on first use); torch stays out of the harness. It stops at once when you touch the mouse or keyboard, press Esc, or another app comes forward, after the time (at most 5 minutes), and always lets go of every key and button. It takes no text instructions: the model's text encoder (EmbeddingGemma-300M) is gated and not shipped. Setup: [SETUP.md](SETUP.md#game-hand-open-p2p-optional).
- **Flow instead of pauses.** Measured on real Blender, Excalidraw, TextEdit and Minecraft runs:
  - The everyday planner answers without a thinking pause: the first step arrives in 0.5-0.9 s instead of up to 10 s. Only the stronger model that a real failure escalates to still thinks, and a task with a checklist can escalate once on round three.
  - Pastes put the user's clipboard back in the background: 25-50 ms instead of 660 ms.
  - Presses by on-screen text read the screen alongside the accessibility lookup and are no longer blocked by the Dock's invisible full-screen window: 0.6-1.1 s instead of 3-5 s through the vision hand.
  - A precise drag step draws shapes in 0.3 s; before, the vision hand took 3.5 s.
  - Planned waits end once the screen settles, and wait_for gives up after 3 s of a still screen.
  - A guard holding a click back, or a wait that did not see its target, is replanned from a fresh look rather than by the slow model.
- **Any keyboard layout.** Shortcuts with Cmd or Ctrl and a letter are pressed in a Latin layout for that moment, and the user's layout comes back 80 ms later. With a Russian layout, Blender had read Cmd+V as Cmd+"м".
- **Typing safeguards.** The desktop agent checks the foreground app and target field before typing. Review effects on your Mac, especially on forms or in accounts.
- **Early recognition.** With early actions enabled in Do, a named request to open an app can start before speech recognition finishes. The final words determine whether to keep the early plan.
- **Edits where the text is.** Every look says where the keyboard focus is and what that field holds (Spotlight's panel included), so "remove 'bot'" or "write it again" changes the text in place.
- **A model for hard steps.** Settings → Brain → "For hard steps": Sonnet 5.5 (default, thinking off, ~1.3 s to answer), Opus 5.5 (thinks first, 2-30 s) or off.

