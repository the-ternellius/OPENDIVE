[← README](../README.md) · [Features](FEATURES.md) · [How it's fast](SPEED.md) · [Setup](SETUP.md) · [Architecture](ARCHITECTURE.md)

# Features

Everything Pip can do, and how it mirrors the anatomy of ChatGPT's Skydive mode. The mascot and the palette are OPENDIVE's own.

| Widget at the top of the screen | Overlay: agent cursor, marks, answers |
|---|---|
| ![The top widget: Pip, the pill with the task title, Talk or type, the review card](top-widget.png) | ![The overlay: a circled element, a label, the agent cursor and a caption](overlay.png) |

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

## Added since the first release

- **Long tasks hold together.** For work that takes many rounds (building a model, a multi-part edit, a setup), the planner first decides the whole result and keeps a checklist with exact names and numbers (`{"progress":...}`). The checklist comes back every round and with your next request, so "now give him a hat" continues the same snowman. A task is no longer cut off after 6 rounds: it stops when 3 rounds in a row get nothing done, or after 15 minutes. From the third round on, the stronger model plans. In 3D editors, CAD, engines and games, Pip builds with exact values (the app's console or typed fields), reads the result back from the app and looks at it from a fitting view. It uses its own know-how for things you may not know (lighting, modifiers, settings) and says what it did. Every round is logged locally in `~/Library/Logs/OPENDIVE/tasks/` (14 days kept) to work out what went wrong in a long task.
- **Reflex clicks.** For "keep clicking X", the vision hand clicks X once. Pip then remembers how it looked and finds it again in every new frame in a few milliseconds, then clicks at once. This runs in the screen-capture process, on each frame as it arrives, while the main process keeps the guard: clicks only into the planned app, never under another window. When a match is unsure, and every two minutes, the model looks again. On the Skydive-style click test (MacBook Pro 14", M3, Safari, 60 s): 1,407 hits a minute at a 36 ms average reaction (Skydive Fastest in OpenAI's video: 322 and 178 ms). On a native 16x16 test timed the way other open-source agents publish theirs: up to 2,345 hits a minute, 24.68-25.73 ms on average (26.9 ms with many other apps open). Run it yourself with `opendive bench` (`--clock command`, `paint` or `flush` for the three published timings).
- **Safer clicks and typing.** A click by screenshot pixels is refused if its window moved since the screenshot. Typing stops if another app comes to the front, and never presses Enter into it. Pip's own windows stay out of what the models see. Each new screenshot tells the planner that the steps marked ok may already have taken effect.
- **Skydive-style pointer pacing.** On Fast the pointer jumps to the target. On Balanced and Deliberate it glides there in log(distance) time (150 / 450 ms for 600 points), so you can see where it goes and take over.
- **Acts before you finish.** Every partial phrase is planned (a few plans a second), and safe first steps (opening an app or a page) start before your last word. The fast on-device recognizer ends a phrase about 0.3 s after you stop.
- **Send countdown.** A send waits 5 seconds on the review card and then goes; Tab or saying "send" / "да" sends now, Esc stops, and anything else you say pauses it. Money, deleting and signing always wait for an explicit yes.
- **Dictation.** `{"do":"dictate","translate_to":"English"}`: your next phrases are typed at the caret, cleaned up and translated, 0.7–0.9 s after you say them; "at the beginning, write Dear Anna instead" edits the text through accessibility; "that's it" ends it, a command ("send it") ends it and runs.
- **Editable drawings and notes.** Drawings have ids, so one circle can be recolored or one word erased; new shapes (underline, highlight, big text, lines and arrows between points for diagrams) and colors; a to-do card in a corner that Pip updates and ticks off.
- **Two jobs at once.** `{"do":"when","file":"~/Downloads/*.zip","then":"unzip it"}`: Pip waits in the background (partial downloads do not count) and runs the follow-up by itself, while you give other requests.
- **Surprises mid-task.** If another app jumps forward or a system prompt opens a window, Pip stops pressing on blindly and replans from the new screen.
- **A live log of the screen.** The planner sees what changed between requests (apps, windows, page titles), including what you did yourself.
- **Live mode (Gemini Live).** One realtime model hears you, watches the screen and acts while it talks, the way Skydive is built. Your voice streams to Google (silence is not sent), and screen frames go up to once a second, only when something changed. It answers by voice with a caption. It acts through the same executor and safety review as the planner: sends get the countdown, deletes and payments a confirmation. Longer jobs go to the planner, which reports back when done. Turn it on in the menu or Settings once a Gemini key is saved. Pip's voice is echo-cancelled where macOS allows it; otherwise the microphone pauses while Pip speaks.
- **A real-time control loop.** A small policy model can drive keys and the mouse 20 times a second from the live screen: newest frame wins, keys are held states, the mouse moves by deltas.
