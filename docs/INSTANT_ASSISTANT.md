[OpenPeeP 2](../README.md) · [Install](SETUP.md) · [Measurements](BENCHMARKS.md)

# Instant Assistant

Open Peep with **Control–Space**. Click the pill below the mascot for controls. Press **⌘D** to type. With the microphone on, use the name you picked in setup. The examples below use Peep.

<img src="media/instant-assistant.png" width="414" alt="The Ask panel previews a diagram with Capture, Inspect and Store connected by arrows. Export SVG saves the file.">

## Try it in a minute

1. **Bring in a reference.** Type `/images Venice`. Open a picture, check the source and credit, add a note and press **Save**.
2. **Pick it up later.** Choose **Saved notes & images** from the menu bar. Open the picture and click **Use in question**. Peep attaches it to Ask. You can still remove it.
3. **Ask for help.** With a vision model, ask “Which details would make this building recognizable in a sketch?” Choose **Save** to keep the answer with the picture.
4. **Give Peep a task.** Click **Use in task**, check the text and type “Open a new document and write a sketch brief from these notes.” Peep starts when you submit. This handoff uses the reply text. It leaves out the photo.

For a paper list, choose **Take a photo** or attach an image. **Scan** uses Apple Vision on your Mac. Review the text and press **Save** for a local copy with the image. To turn the photo into a file with a vision model, choose **Spreadsheet assistant** and ask “Create a table with item and quantity columns. Leave missing quantities blank.” Verify the preview and export CSV. Scan alone sends no photo to a model.

## Decide what Peep can see and do

| Mode | Input and behavior | Example |
|---|---|---|
| Ask | Starts with words and selected references. It has no desktop executor. | `/ask Why is my formula returning zero?` |
| Show | Adds one main-display screenshot. An optional box can point to a control. It cannot click. | `/show Where can I change the date?` |
| Do | Can inspect apps, click, type and use shortcuts. Watch the steps. | `/do open Calendar` |

A prefix applies to one request, then the previous mode returns. The mode picker stays on the selected mode. A regular session starts in Ask. The sample desktop uses Do. Close a photo or reference before switching modes with a prefix. Removing a reference, switching modes in the picker or clearing the conversation resets the short thread.

Voice examples include “Peep, find images of Venice”, “Пип, найди картинки Рима”, “Пип, посмотри на экран, где фильтр?” and “Пип, возьми управление, открой календарь”. Direct speech in Ask and Show requires the assistant’s name. Do also has a conversational addressing check. Mute to stop listening. Typing mode alone does not mute the microphone. Choose an Apple speech locale in Settings. Availability depends on the speech engine, language packs and model. Local phrases cover a subset of languages. Typed slash commands work independently of the speech locale.

## Search and remember

| Command | Result |
|---|---|
| `/web Venice architecture` | Opens DuckDuckGo results in a private web view. Select a link to keep it or open it in a browser. |
| `/images Venice` | Searches Wikimedia Commons. Check the original file page for reuse terms. |
| `/note Bring tracing paper` | Saves a local note. Use `/note` alone to open an editor. |
| `/notes` | Opens saved notes, images and links. |
| `/camera` | Opens the camera preview. Use the shutter to attach one photo. |

Switch to **Wikipedia** in the search panel for English or Russian article results. Search terms go to the selected service. Recent searches stay in memory. Saved items are separate and only saved on request. Open **Saved** to search, edit or delete them. The file is `~/Library/Application Support/OpenPeeP/Library/Notes.sqlite3`. It uses local file permissions and is not an encrypted vault. Assume other processes running under your account can read it.

## Roles and export

Use the role menu to choose General, Diagram designer, UX / UI reviewer, Prototype tester, Form helper, Spreadsheet assistant or Drawing & 3D. A role changes how Peep approaches a request. It grants no permissions. The role persists between launches.

In **Ask**, the following literal inputs work without model inference when there is no attachment, reference or Think pass.

| Role | Try typing or pasting | File |
|---|---|---|
| Diagram designer | `Capture → Inspect → Store` | SVG, up to 8 labels and 12 arrows |
| Spreadsheet assistant | Paste tab-separated values with a header and at least one row | CSV, up to 12 columns and 200 rows |
| Drawing & 3D | `stack of 4 blocks 3x2x1` or `ряд из 3 блоков 2×3×4` | OBJ, up to 48 axis-aligned boxes with Z up |
| General | `56 × 78`, then `Now subtract 68` | Local arithmetic result |

For free-form requests the model has to produce valid structured data. Only a valid result gets an **Export** button. Invalid or incomplete output stays text. A save dialog chooses the destination. **Save** keeps the structured reply in the notebook. Reopen it for a preview or export directly from the saved note. CSV previews show up to four rows and columns. Formula-like text is escaped on export. Check dimensions in a 3D editor. Boxes remain separate meshes and their preview may hide intersecting faces. These are block models, with no engineering tolerance or CAD constraint solver.

## While Peep works

- **Correct** a Do task by name or click **Add a correction**. The current action may finish before Peep replans. Move the pointer to take over temporarily. Use **Stop** or **Esc twice** to end a task.
- **Answer** a clarification by typing or saying the name and your reply. Peep pauses for up to five minutes. Settings can silence the question sound.
- **Review** flagged steps. Click **Continue** or say “Peep, send it” for a flagged send. Say “no” or press Esc to decline. The card expires after two minutes. Checks can miss sensitive actions. Review the recipient, account and content yourself.
- **Think on next request** uses the configured Claude step-up model. Ask and Show send a draft for a second pass. Do uses the stronger model for the first planning round and can escalate after failed steps. Additional calls can increase cost and latency.
- **Long tasks** start with a typed `/long` followed by a desktop request. The default extended budget is up to eight hours or 1,920 rounds for that task. Provider costs apply. Keep the Mac awake, stay available for questions and check the target after interruptions. See [limits and resume](SETUP.md#long-sessions).

## What stays in context

Ask and Show keep the last five exchanges in memory with bounded text. A new role, model or thread starts fresh. A model can receive your selected attachments again on follow-up questions. **Clear conversation** removes the active references and short thread. It leaves saved notes and the separate Do session history intact.

Do can send app text, history and screenshots to the selected provider. With early actions enabled in Settings, Do may prepare screen context before a final transcript and start opening apps during named requests. Apple speech may use Apple’s servers if on-device recognition is unavailable. **Gemini Live** is a separate, optional audio and screen stream to Google. The camera button only takes individual photos.

## Screen Ninja

Choose **Screen Ninja** in Settings. Type `/slice` and drag a rectangle, or try `/slice Cancel` on a visible label. Peep uses local text recognition and falls back to selection when the target is ambiguous. A temporary copy splits and falls away. The real window stays intact. Press Esc to cancel. Screen Recording permission is required and Reduce Motion is respected.
