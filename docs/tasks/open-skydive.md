# Open-skydive

Status: validating
Branch: open-skydive
Worktree: .worktrees/open-skydive
Mode: hands-off
Goal: Start a task by voice on the Mac and change it while Dexter works. See the corrected result in the target app, answer a question by voice and stop the task immediately with either control. Acceptance: the user gives open-skydive any task of their choice that needs the mouse, steers it by voice while it works, and it completes the task. The loop holds no rule, example or word list made for one task or one app. Useless if the demo requires typing, waits until the batch ends to accept input, stops on every utterance or requires a terminal to see progress.

## Context

The [Skydive Mac guide](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac) describes steering by voice or text while work continues. Muting the microphone and stopping the task are separate controls. Stop leaves the app open. Pressing Escape twice within one second also stops the task.

The [launch article](https://openai.com/index/meet-skydive/) describes live desktop video and audio sent directly to the model. The public documentation does not specify how Skydive revises queued actions. Open-skydive uses local Whisper transcripts and Dexter screenshots.

Dexter’s public Python client already runs batches, reports progress, edits pending steps and stops active work. Steel-agent’s batch player depends on private browser and tracing code.

An offline test with Dexter’s real player and a fake desktop at `29c4748` showed that typing continued after a pointer timeout or an impossible result. A raised action error held the batch before typing. Dexter also accepted a change to pending text while refusing to remove the active pointer step.

## Design

### File tree

The first release needs one app package and the public Dexter submodule. The tree shows the files that own behavior. Empty package markers and repository tooling are omitted.

```text
open-skydive/
  .env.example
  pyproject.toml
  dexter/
  src/open_skydive/
    app.py
    settings.py
    session_record.py
    desktop.py
    adapters/
      mac.py
    agent/
      task.py
      conversation.py
      model.py
      reply.py
      prompt.md
    voice/
      microphone.py
      transcription.py
    panel/
      panel.py
      Input.qml
      Notifications.qml
  tests/
    test_dependencies.py
    test_app.py
    test_settings.py
    test_desktop.py
    adapters/
      test_mac.py
    agent/
      test_task.py
      test_conversation.py
      test_model.py
      test_reply.py
    voice/
      test_microphone.py
      test_transcription.py
    panel/
      test_panel.py
```

### File responsibilities

- `.env.example` lists the settings a user can change.
- `pyproject.toml` declares dependencies, the launch command and packaged prompt and panel files.
- `app.py` starts the app, connects input and feedback, and sends both Stop controls to the active task.
- `settings.py` reads and validates configuration once at startup.
- `adapters/mac.py` selects `MacAdapter` and handles Mac shortcuts, permissions, focus and window placement.
- `desktop.py` owns the Dexter session and translates validated desktop actions into Dexter calls.
- `agent/task.py` runs one task, routes incoming messages, checks progress and rejects results after Stop.
- `agent/conversation.py` keeps ordered turns and manages which screenshots the model sees.
- `agent/model.py` sends model requests and reports provider errors without exposing credentials.
- `agent/reply.py` defines the action schemas for the prompt and validates replies against them.
- `agent/prompt.md` gives the model desktop guidance and explains steering, questions and progress messages.
- `session_record.py` saves each sequence of activity to its own folder under `SESSIONS_DIR`. A folder holds `session.json`, `app.log`, `events.jsonl`, the screenshots the model saw in `images/` and each utterance as a wav in `audio/`. A new folder starts when activity comes after `SESSION_IDLE_S` seconds with no task running.
- `voice/microphone.py` captures and converts audio and separates utterances at pauses.
- `voice/transcription.py` keeps Whisper loaded and transcribes utterances in order.
- `panel/panel.py` updates the display on the main thread and passes user input to the app.
- `panel/Input.qml` displays the microphone, transcript, text field, question and Stop button.
- `panel/Notifications.qml` displays the stack of updates, errors and final answers.

### Dependencies

Only `app.py` connects the panel, voice input, Dexter adapter and agent. It passes the selected adapter to `desktop.py`. A later port adds its own module next to `adapters/mac.py`, such as `adapters/windows.py`, that selects its adapter at startup. The Mac release includes no placeholder ports.

The task uses the conversation, model, reply validator and desktop worker. The worker accepts validated actions and returns frames and execution results. It never calls the model. Dexter alone owns the action queue. The agent imports no window, audio or operating system code.

The panel and voice input do not import each other. Both deliver text to the same task. Stop bypasses the text queue. The task blocks further actions immediately and requests Dexter cancellation off the panel thread.

Tests mirror the source files. The app test covers typed and spoken steering and both Stop controls. The panel test loads both windows. The dependency test checks that shared modules load without private packages or Mac integration.

### Platform support

Ship the Mac app first. Share the interface, microphone capture, transcription, conversation and Dexter batch logic across Mac, Windows and Linux. Build and test only the Mac integration for the first release.

Use [PySide6](https://doc.qt.io/qt-6/supported-platforms.html) with [Qt Quick](https://doc.qt.io/qt-6/qtquick-index.html) for the panel and feedback bubbles. Keep the panel compact. Show a microphone control, a short status or transcript and Stop. Expand for typing or a question. Keep settings and debug information out of the panel.

Use the focus behavior and tests in vla-harness as references. Showing a bubble must leave the target app active. Only an explicit request to type gives the input field focus. Return focus to the target app before Dexter resumes.

Select the Dexter adapter and register global shortcuts at startup. Keep operating system imports, permission checks and window placement there. Install only the Dexter adapter package for the current system. Use `MacAdapter` from `dexter-adapter-mac` first. Later ports can select `WindowsAdapter`, `X11Adapter` or `WaylandAdapter` without changing the agent.

On the Mac, use the shortcut handling from voice-desktop with `pynput`. Before shipping on Wayland, verify [global keyboard access](https://pynput.readthedocs.io/en/latest/limitations.html) and [panel positioning](https://doc.qt.io/qt-6/application-windows.html). Test both Stop controls on each supported desktop.

### Controls

A floating input bubble sits at the top center of the screen. A global shortcut toggles listening. The bubble shows microphone state, the latest transcript and any open question. Muting leaves the task running.

Keep a Stop button visible and clickable during execution. Pressing Escape twice within one second invokes the same command from any app, including while editing the input field. Count separate physical presses and ignore key repeat. Keep the listening shortcut separate.

Stop ends the current task and leaves the panel open. Immediately block new actions for that task and call `session.stop` directly, independently of transcription, model requests and progress reports. Cancel pending work and discard late replies and transcripts. Close the Dexter session and release held input. Show any failure to stop. Require fresh user input to start another task.

### Voice and steering

Keep panel updates on the main thread. Capture the microphone with [QAudioSource](https://doc.qt.io/qtforpython-6/PySide6/QtMultimedia/QAudioSource.html). Convert the stream to 16 kHz mono samples. Use [webrtcvad-wheels](https://pypi.org/project/webrtcvad-wheels/) to detect speech and pauses. Load local Whisper once with [pywhispercpp](https://github.com/absadiki/pywhispercpp) and transcribe utterances in order off the main thread.

Send typed text and completed transcripts through one input queue. The first message starts a task. Later messages go to the agent as answers or new instructions. Speech detection, transcription and message delivery never pause or cancel Dexter.

Give the agent new messages in order with the latest frame and batch state. If a model request is in flight, include them in the next turn without waiting for the batch to finish. The agent decides whether to continue unchanged, edit pending steps, add actions or stop the batch. Stopping a batch lets the agent continue the task from a fresh screenshot.

### Agent and feedback

Use one model. Keep the conversation and remove old screenshots. Adapt only the desktop logic needed for conversation, reply validation, progress checks and user turns from steel-agent. Keep the execution queue in Dexter.

Describe the available actions and their argument schemas in a short prompt. Use the pointer guidance from [Dexter’s public guide](../../dexter/plugins/dexter/skills/plan-with-the-vla/SKILL.md) with the app’s action names. Validate the entire reply before dispatch. Return action results and the latest screenshot to the model.

The app handles `ask` and `say`. The agent uses `ask` when it needs an answer before proceeding. Show the question and any options once desktop actions have stopped. Match the answer to the open question and resume from a fresh screenshot.

A `say` message leaves the batch running. Show it as a caption beside the cursor during pointer work. Stack other updates, final answers and visible errors downward from the top right. Feedback bubbles never take focus or intercept desktop clicks.

Use `confirm` inside a batch before sending, publishing, paying, deleting or overwriting data. The agent identifies the risk. Dexter enforces the wait. For example, draft the email, then queue `confirm` with the question “Send this draft to Alex?” and the single action that presses Send. The action belongs inside `confirm` so an edit cannot remove the question alone.

### Model connection

Use any OpenAI-compatible Chat Completions endpoint that accepts [screenshots](https://docs.litellm.ai/docs/completion/vision) and returns structured text. This includes a [LiteLLM gateway](https://docs.litellm.ai/docs/proxy/user_keys). Native tool calling is optional.

- `OPENAI_BASE_URL` sets the base address including any path prefix such as `/v1`.
- `OPENAI_API_KEY` holds the endpoint key or LiteLLM virtual key.
- `OPENAI_MODEL` selects the exact model name or gateway alias.
- `OPENAI_MODEL_PARAMS` holds extra request fields as a JSON object such as `{"temperature":0.2,"max_tokens":1024}`.

Pass extra fields through unchanged on every request. Reject malformed settings and attempts to override `model` or `messages`. Show provider errors without exposing secrets. Never silently drop parameters or switch models. Stop the batch and show an error if a reply fails validation.

Before the first task, show the model and endpoint. Explain that transcripts and screenshots go to that endpoint. Audio stays on the Mac. Dexter receives screen images and pointer instructions through a separate connection.

### Desktop worker

Import `dexter_client` directly from Dexter’s pinned `public-client-api` branch. Open one session per task with the adapter selected at startup. Use `DEXTER_SERVER_URL` and an optional `DEXTER_API_KEY` for the selected server. Users can run Dexter locally on the Mac or on a self-hosted server.

Offer `pointer`, `click`, `drag`, `move`, `scroll`, `type`, `press_key` and `wait`. Convert image coordinates with `Frame.point` on the frame the model saw. Discard coordinate actions if the display changes.

Submit whole batches with `session.submit`. Use `EndRule.STATUS` for pointer instructions. Check the pointer result inside the action. Raise an action error on timeout or an impossible result so Dexter holds the queue before the next step. Preserve cancellation as a stop.

Read `session.report` off the main thread. Use `batch.edit` for pending steps and inspect both accepted changes and refusals. Check for partial effects before retrying. Verify completion against a fresh screenshot. End the task if Dexter reports mouse takeover.

### Public release boundary

Keep this repo private on GitHub at Steelman-Labs/open-skydive with no license for now. Dexter is the only submodule. Use its public clone address for release.

Review each function copied into `src/open_skydive/agent/`. Exclude private prompts, browser tools, the batch player, separate planner, service protocols, tracing and internal pointer code. Keep the import restrictions on private packages.

Earlier commits contain a private repository address. Prepare the public release from a reviewed snapshot with fresh history. Keep local history intact.

### Invariants

- IV1. Only Dexter queues and executes desktop actions.
- IV2. No late reply or transcript can restart a stopped task.
- IV3. Each utterance reaches its intended task or question at most once.
- IV4. No desktop action runs while a question is open.
- IV5. A progress bubble leaves the target app focused.
- IV6. Only the configured model endpoint receives the model key.
- IV7. Every decision and progress check uses the selected model and parameters.
- IV8. A failed pointer instruction holds dependent steps before they run.
- IV9. A refused edit never causes an accepted step to run twice.
- IV10. User messages leave the running batch unchanged until the agent decides otherwise.
- IV11. Both Stop controls work without a model response.
- IV12. The agent, voice pipeline and panel load without importing any Mac framework directly.

### Principles

- PC1. Keep the agent small enough to review for public release.
- PC2. Use Dexter’s reported state as the source of truth for execution.

### Assumptions

- AS1. The demo Mac can transcribe speech while the selected Dexter server runs.

### Unknowns

- UK1. Measure the delay from each Stop control to the last desktop input during a real batch.
- UK2. Check whether screen capture includes the bubbles on the demo Mac.
- UK3. Measure the time from the end of speech to the agent receiving the transcript during a batch.

## Plan

Use one shared dependency setup, then ten component assignments and one app integration assignment in parallel. Start integration tests while the components are being built. Verify typed steering before enabling live voice. Keep the approved file tree.

### Assignment rules

Use three Claude Opus leads for design review and integration. Assign each phase after PH1 to a separate Sonnet 5.5 implementer. The coordinator handles the initial dependency commit. Leads review the work as it lands and send defects to the owner. They do not write competing versions.

| Lead | Reviews | First integration check |
| --- | --- | --- |
| Agent | PH2 to PH5 and PH11 | Deliver a correction during a model request and inspect the next request. |
| Desktop | PH6 and PH7 | Stop a drag with typing queued and verify input release. |
| App | PH8 to PH10 and PH12 | Connect both input paths and verify focus, feedback and Stop. |

Start from the approved plan commit in `.worktrees/`. Use one integration branch and separate worktrees for independent writers. Start each implementation branch from the same dependency commit. Initialize the pinned submodule in each checkout. Give each worktree its own environment. Check available disk before provisioning them. Share the package cache and limit concurrent installs if needed. Keep real credentials out of worker checkouts.

Every assignment includes the design goal, its useless outcomes, the phase, its interfaces and the file ownership below. Write the failing behavior test first. Use local fixtures for unfinished peers. Never add production stubs. If a peer import is needed, test the combined commits in the integration checkout as soon as both exist. Keep interface changes with their producer and notify every consumer.

### Interfaces

Paths below are relative to the repository root. New files start at line 1. The signatures name public calls only. The dependency commit is the only required common starting point.

Use the tracked paths at Dexter pull request 15, commit `bebd32f`. The client lives in `dexter/src/client/dexter_client/`, the protocol in `dexter/src/interfaces/` and the Mac adapter in `dexter/src/adapters/mac/dexter_adapter_mac/`. Test fixtures live in `dexter/tests/client/`. Ignore leftover directories from older checkouts.

- IF1 [blocks] The installed project supplies the same dependencies, test tools and package paths to every worker. Resolve these once before branching to avoid conflicting edits to the project manifest.
- IF2 `Settings.load() -> Settings` reads the six existing environment fields plus `WHISPER_MODEL_PATH` and `LISTEN_SHORTCUT`. Expose lowercase field names, parsed model parameters and secret key fields.
- IF3 `parse_reply(text: str) -> Reply` validates one decision. `reply_schema() -> dict` describes that same schema. The decision kinds are `submit`, `edit`, `continue`, `stop_batch`, `ask`, `say` and `finish`. Submit carries actions. Edit carries replacements or additions in `set` and identifiers in `remove`. Each action has a session-unique `id` and `tool`. Replacement preserves the pending identifier. Ask carries text and optional choices. Say and finish carry text.
- IF4 `Conversation.add_user(text: str, question_id: str | None) -> None`, `add_reply(text: str) -> None` and `messages(state: str, jpeg: bytes) -> list[dict]` keep ordered text and attach the latest image. The task supplies the prompt and generated schema at construction.
- IF5 `Model.complete(messages: list[dict]) -> str` is asynchronous. It takes model settings at construction and returns the complete text for validation. A provider error has no usable reply.
- IF6 `Desktop(adapter: Adapter, address: ServerAddress)` exposes `open()`, `observe() -> Observation`, `apply(reply: Reply, observation: Observation)`, `stop_batch()` and `close()`. Calls are synchronous off the main thread. An observation keeps the actual frame, batch status, active and pending identifiers, results and refusals. It exposes `state: str` and `jpeg: bytes` for the conversation. Stop can run while observation waits.
- IF7 `Task(desktop: Desktop, model: Model, conversation: Conversation)` exposes `send(text: str, question_id: str | None)`, asynchronous `run()` and thread-safe `stop()`. Run yields events for progress, question, answer accepted, finish, stop and error. Events carry text, optional question identifier and choices. Stop invalidates the task synchronously and schedules desktop cancellation independently.
- IF8 `Mac.start(shortcut: str, toggle: Callable, stop: Callable)`, `place(panel: QWindow, notices: QWindow)`, `restore_focus()` and `close()` own native integration. `Mac.adapter` provides the Dexter adapter. Dispatch callbacks onto the app thread.
- IF9 `Microphone.start()` and `stop()` control capture. Emit `utterance(bytes)` with complete 16 kHz mono signed 16-bit samples and `error(str)` for failures.
- IF10 `Transcriber(model_path: Path).transcribe(pcm: bytes) -> str` runs serially on one background worker. The caller retains the task and question identity with each pending transcription.
- IF11 `Panel.show()`, `set_listening(active: bool)`, `set_transcript(text: str)`, `set_question(text: str, choices: list[str])`, `notify(text: str)` and `set_running(active: bool)` update the two windows. Signals are `submitted(str)`, `toggle_requested()`, `stop_requested()` and `quit_requested()`. Empty question text clears the question. Expose both windows for placement.

### Shared examples

The reply owner supplies these examples as tests. The desktop and task owners use the same inputs to verify that an edit affects only pending actions.

```json
{"kind":"submit","actions":[{"id":"a","tool":"pointer","instruction":"Click the title field"},{"id":"b","tool":"type","text":"Draft"}]}
{"kind":"edit","set":[{"id":"b","tool":"type","text":"Agenda"}],"remove":[]}
{"kind":"continue"}
{"kind":"stop_batch"}
{"kind":"ask","text":"Which title should I use?","choices":["Draft","Agenda"]}
{"kind":"say","text":"The title field is open."}
{"kind":"finish","text":"The title is Agenda."}
```

Each line represents a separate reply. A task may submit additional steps to an active batch using an edit with new identifiers. A question identifier comes from the task. The app preserves it with the answer.

### PH1 — Prepare the shared build

- Modify `pyproject.toml:9-24,64-91` and `tests/test_dependencies.py:1-7`. Keep the three Dexter path sources at `bebd32f`. Restrict the Mac adapter and native dependencies to Mac installations.
- Declare direct dependencies for the approved panel, speech and model transport. Include PySide6, pywhispercpp, webrtcvad-wheels, NumPy, httpx, Pydantic and pynput on Mac. Add pytest-qt for panel tests.
- Register `open-skydive` at `open_skydive.app:main`. Package the prompt and both windows. Keep private import checks. Verify installed package origins and adapter imports after a fresh sync.
- Commit `Prepare the Mac build and shared desktop dependencies`. Covers IV12 and PC1.

### PH2 — Settings

- Modify `.env.example:1-6`. Create `src/open_skydive/settings.py:1` and `tests/test_settings.py:1`. Implement IF2 and document the local model path and listening shortcut. Start with the demo’s right Option tap.
- Test nested parameter types, reserved fields, invalid addresses, missing files and secret redaction. Avoid reading credentials during import.
- Commit `Validate app settings before opening the desktop`. Covers IV6 and IV7.

### PH3 — Replies and guidance

- Create `src/open_skydive/agent/reply.py:1`, `src/open_skydive/agent/prompt.md:1` and `tests/agent/test_reply.py:1`. Implement IF3. Match the eight desktop actions in the design. Use frame pixels, key lists, scroll notches and wait seconds. Validate the whole decision before dispatch.
- Test a valid multi-action reply, a malformed final action, duplicate identifiers, conflicting edits and unknown actions. Check all prompt examples against the schema.
- Commit `Define the agent decisions and desktop action schema`. Covers IV1, IV9 and PC1.

### PH4 — Conversation

- Create `src/open_skydive/agent/conversation.py:1` and `tests/agent/test_conversation.py:1`. Implement IF4. Adapt only the turn and screenshot handling needed for desktop input.
- Test ordered corrections, answers tied to the right question, preserved text and removal of superseded screenshots.
- Commit `Keep ordered conversation turns with the current screen`. Covers IV3 and PC1.

### PH5 — Model requests

- Create `src/open_skydive/agent/model.py:1` and `tests/agent/test_model.py:1`. Implement IF5 with the configured Chat Completions address. Preserve its path prefix and arbitrary request fields.
- Inspect outgoing requests with a local mock transport. Test two aliases, nested parameters, image content, delayed cancellation, invalid replies and redacted errors. No external calls.
- Commit `Send configurable multimodal model requests`. Covers IV6 and IV7.

### PH6 — Dexter execution

- Create `src/open_skydive/desktop.py:1` and `tests/test_desktop.py:1`. Implement IF6 against `dexter/src/client/dexter_client/`. Map frame points, keyboard actions, submissions, edits and one report reader. Keep the submodule unchanged.
- Use the existing pointer action with status completion. Check its return inside the action before Dexter advances. Test impossible, timeout, cancellation and success with the real player and fake desktop. Check partial edit refusal, display changes, takeover, close and input release.
- Commit `Run and revise desktop batches through Dexter`. Covers IV1, IV8, IV9, IV11 and PC2.

### PH7 — Mac integration

- Create `src/open_skydive/adapters/mac.py:1` and `tests/adapters/test_mac.py:1`. Implement IF8 using `dexter_adapter_mac.MacAdapter`. Surface missing permissions, place the windows and restore the target application before input resumes.
- Test shortcut taps, modifier combinations, key repeat, two physical Escape presses within one second, listener cleanup and focus restoration. Use a controllable clock.
- Commit `Connect Mac permissions, window placement and global controls`. Covers IV5, IV11, IV12 and UK2.

### PH8 — Speech capture

- Create `src/open_skydive/voice/microphone.py:1` and `tests/voice/test_microphone.py:1`. Implement IF9. Convert supported device formats and preserve partial audio frames across callbacks.
- Feed small audio fixtures at different chunk boundaries. Test silence, two utterances, muting mid-utterance, permission failure and device loss. No live microphone in automated tests.
- Commit `Capture speech continuously and separate utterances`. Covers IV3, IV10, IV12 and AS1.

### PH9 — Local transcription

- Create `src/open_skydive/voice/transcription.py:1` and `tests/voice/test_transcription.py:1`. Implement IF10. Load one local model and return utterance text without writing recordings.
- Test sample conversion, model reuse, empty output and visible inference errors with a local stand-in. Leave real speed checks to integration.
- Commit `Transcribe speech locally with one Whisper instance`. Covers IV3, IV12, AS1 and UK3.

### PH10 — Panel and feedback

- Create `src/open_skydive/panel/panel.py:1`, `src/open_skydive/panel/Input.qml:1`, `src/open_skydive/panel/Notifications.qml:1` and `tests/panel/test_panel.py:1`. Implement IF11. Keep Stop reachable while the input field or question is open.
- Load both windows in tests. Check signal delivery, question options, transcript updates, notice order and focus. Render the real panel for user confirmation of fine placement.
- Commit `Show voice controls, questions and stacked updates`. Covers IV4, IV5, IV11, IV12 and UK2.

### PH11 — Task decisions

- Create `src/open_skydive/agent/task.py:1` and `tests/agent/test_task.py:1`. Implement IF7. Process input and progress without waiting for batch completion. Keep one model decision in flight and send messages received during it on the next turn.
- Exercise continue, edit, add, stop batch, ask, say and finish with scripted decisions. Test a delayed response after manual Stop, stale edits, partial typing, a pending question and takeover. A model stop preserves the task. Manual Stop ends it.
- Commit `Let the agent steer active batches and honor immediate Stop`. Covers IV1 to IV4, IV9 to IV11 and PC2.

### PH12 — Integration and Mac demo

- Create `src/open_skydive/app.py:1` and `tests/test_app.py:1`. Modify `README.md:3-24`. Implement `main()`, `App.submit(text: str)`, `toggle_listening()`, `stop()` and `quit()`. Construct one task per run and connect the panel and shortcuts to the same Stop path.
- Keep Qt on the main thread. Run the task loop off that thread. Run transcription in order with the identity captured for each utterance. Reject stale results after Stop even if a new task has started.
- First verify the real agent and Dexter player with typed input, a scripted model and a fake desktop. Then add recorded speech, panel events and shutdown. Test that Stop works during a pending model call and releases all input.
- Document startup, model settings, microphone and desktop permissions, controls and data flow. Build a wheel and verify the installed command loads the prompt and windows outside the checkout.
- Commit `Connect typed steering and immediate Stop`, then `Connect voice and verify the Mac demo`. Covers IV1 to IV12, PC1, PC2, AS1 and UK1 to UK3.

### Follow-up work after integration

Run the next three phases in parallel. The agent lead reviews speculative planning. The app lead reviews captions. The desktop lead reviews confirmation. The integration owner connects all three in `app.py` and owns `tests/test_app.py`.

### PH13. Plan while the user speaks

- Update `voice/microphone.py` and `voice/transcription.py` to produce partial transcripts during pauses with the loaded Whisper model.
- Use [Opendive’s starting values](https://github.com/the-ternellius/OPENDIVE/blob/2fa89ca6c49ade94b5cea9733e96d4d37d226447/harness/src/opendive/agent.py#L49-L51) of three words and at least 350 ms between draft requests.
- In `agent/speculation.py`, use the configured model and current screenshot to draft the first turn only while idle.
- Cancel superseded drafts and give final transcription priority.
- Reuse a draft only for the same utterance, matching final words and unchanged desktop context.
- Send a mismatch through the normal first turn without waiting for the old request.
- Keep drafts out of conversation history and execute only a plan based on the final transcript.
- Discard drafts on mute, Stop or typed input and keep steering on the existing final transcript path.
- Test reuse, changed final words, stale screens and late responses with a scripted endpoint.
- Compare time to first action and request count on the same recorded speech with planning enabled and disabled.

### PH14. Show captions beside the cursor

- Add `panel/Caption.qml` and route `say` through `panel/panel.py` using the cursor position at delivery.
- Keep the caption beside the work location and inside the active display without covering the target.
- Replace the previous caption and clear it on task end or Stop.
- Test that each message appears once and clicks reach the target app without focus changes.
- Render captions near each screen edge for placement review on the Mac.

### PH15. Queue permission requests

- Add `confirm` to `agent/reply.py` and `agent/prompt.md` with a step id, a specific question and one desktop action.
- Require the question to identify the effect and target before the agent submits or edits the batch.
- Implement the wait in `desktop.py` as a Dexter action that responds to Stop.
- Show the question in `panel/Input.qml` only when Dexter reaches that step.
- Keep `agent/task.py` ready for steering while the desktop waits.
- Accept only an explicit user approval for the current request by voice, text or button.
- Restore focus and verify the target before running the approved action once.
- On rejection, discard the remaining batch and return control to the agent.
- Invalidate approval on Stop, a changed target or a replaced request.
- Test a draft email with a fake desktop and the real Dexter player.
- Verify that no send occurs before approval, after rejection, on unrelated speech or after either Stop control.
- Verify that a late approval cannot authorize a different recipient.

### Initial implementation interface graph

```text
PH1 -> IF1 @ pyproject.toml, tests/test_dependencies.py
PH2 IF1 -> IF2 @ .env.example, src/open_skydive/settings.py, tests/test_settings.py
PH3 IF1 -> IF3 @ src/open_skydive/agent/reply.py, src/open_skydive/agent/prompt.md, tests/agent/test_reply.py
PH4 IF1 -> IF4 @ src/open_skydive/agent/conversation.py, tests/agent/test_conversation.py
PH5 IF1, IF2 -> IF5 @ src/open_skydive/agent/model.py, tests/agent/test_model.py
PH6 IF1, IF3 -> IF6 @ src/open_skydive/desktop.py, tests/test_desktop.py
PH7 IF1 -> IF8 @ src/open_skydive/adapters/mac.py, tests/adapters/test_mac.py
PH8 IF1 -> IF9 @ src/open_skydive/voice/microphone.py, tests/voice/test_microphone.py
PH9 IF1 -> IF10 @ src/open_skydive/voice/transcription.py, tests/voice/test_transcription.py
PH10 IF1 -> IF11 @ src/open_skydive/panel/panel.py, src/open_skydive/panel/Input.qml, src/open_skydive/panel/Notifications.qml, tests/panel/test_panel.py
PH11 IF1, IF3, IF4, IF5, IF6 -> IF7 @ src/open_skydive/agent/task.py, tests/agent/test_task.py
PH12 IF1, IF2, IF3, IF4, IF5, IF6, IF7, IF8, IF9, IF10, IF11 -> @ src/open_skydive/app.py, tests/test_app.py, README.md
```

### Integration and release checks

The coordinator gathers reviewed commits on the integration branch. Keep main untouched until the user chooses to merge. With limited slots, prioritize PH3, PH6 and PH11 for the typed demo. Start PH2, PH4 and PH5 next. The app owner can start with scripted inputs while waiting for the real components. Only the combined checkout can pass integration.

Run the shared tests, import checks and pre-commit checks on the combined checkout. Confirm all imports resolve inside that checkout. Test the packaged app in a clean environment. Use the verification cases below to decide whether the demo works. Report offline results separately from live evidence.

### Risks and rollback

- RK1. An upstream adapter rename can break imports, so verify the pinned tree and installed package paths before dispatch.
- RK2. The desktop can advance before a progress report arrives, so prove the pointer failure holds typing inside Dexter’s player.
- RK3. Concurrent worktrees can exhaust disk space, so measure one fresh checkout and environment before scaling.
- RK4. A delayed result can arrive during the next task, so test Stop followed immediately by new input.
- RK5. Live model requests can incur charges and affect the real desktop, so reserve them for an authorized run on a clear display.

This is the first app release. No existing app consumers require migration. If a phase fails integration, keep its commit off the release branch and return the failing test to its owner. Preserve the working commits and Dexter pin. Defer Windows and Linux integration, publication and changes to Dexter itself.

## Verification

TDD: yes for model requests, input routing, batch changes, cancellation and feedback order.

Check that the shared interface and speech packages resolve for Python 3.13 on Apple silicon and on 64-bit Intel or AMD machines running Windows or Linux. Verify microphone capture, transcription latency, focus and Stop on a real Mac before launch.

Use Dexter’s real player and a fake desktop. Follow a pointer instruction with typing. Check that a timeout or impossible result leaves the text untouched. Check that success allows typing exactly once. Test a partial edit refusal.

Deliver a transcript while the model response is delayed. Verify the current batch continues. Test separate replies that leave the batch alone, edit it and stop it. Confirm each transcript reaches the agent once.

Test the button and double Escape separately during a drag, typing, transcription, a delayed model request and an open question. Check that queued steps never run, held input is released and late results cannot restart work. Check that a single Escape and key repeat do not trigger Stop.

Use a local test endpoint to inspect the request path, authorization, model alias, screenshot and nested parameters. Change only settings to target a second endpoint. Test a refused key, unsupported parameters and malformed replies. Check that errors expose no secrets.

Install and run tests from a clean checkout without private credentials, sibling repos or cached private packages. Check release files, dependencies and history for private addresses and unneeded code.

For the live demo, dictate a heading and list in a scratch document. Change the list during execution and verify the result. Answer a question by voice. Check that updates leave the document focused and that mouse takeover ends the task.

## Verify

Evidence from live runs on the user's Mac at 1f43389, with dexter at 982195c. The runs were driven through the panel as a user would: clicks on the orb's keyboard button, text typed into the panel field, and screenshots taken with `screencapture`. TextEdit's text and fonts were read back with AppleScript.

- Task 1 passed. The task was to write a two-line note in TextEdit after asking for the friend's name. The question showed, the typed answer "Sam" was accepted, a cursor caption announced the start, the note was typed and the task finished with a notice.
- Task 2 passed. The task was to make line 1 bold and line 2 italic. While the first batch played, the steer "Also add a third line that says: See you Friday." was typed into the panel. The agent worked it into the batch. TextEdit read back Helvetica-Bold, Helvetica-Oblique and a third line "See you Friday.". The third line also came out bold italic, which was not asked for.
- Memory passed. Task 2 acted on the note from task 1 without being told which note.
- Hover passed. With TextEdit in front, the keyboard button and the state tooltip appear on hover.
- Stop passed. The Stop button ended a running batch within a second.
- Model turns took 2 to 6 s through the Responses API, with the reasoning carried from turn to turn.
- Suite: 937 passed, with ty, lint-imports and pre-commit clean.

Failures found on the way and fixed:
- Dexter pressed shortcut letters by the active layout. Under the Russian layout every letter became key code 0, so cmd+b arrived as cmd+a. Dexter now presses letters by their US key, the same as its Windows adapter.
- Typing a steer in the panel took keyboard focus while Dexter played. Every Dexter step now waits while the panel field is open, and focus returns to the target app on submit.
- The agent trusted Dexter's own "complete" report. It now keeps a plan and marks an item done only when a screenshot shows it.

## Conclusion

### Deviations from plan

- Interfaces gained names that the plan did not list: `load_prompt`, `Panel.set_model`, `Panel.close`, `Model.aclose`, `ActionRefused`, `InputMonitoringMissing` and `FocusError`. The pinned names are in the phase briefs, and each one closes a gap found while building or reviewing.
- PH1 installs the full `pyside6` package, because Qt Multimedia ships in its add-ons and not in `pyside6-essentials`.
- `Desktop.observe` waits at most 1 s for Dexter news, so a spoken steer reaches the next model turn within about a second plus the model time.
- `desktop.py` sends frames at the display's point size, capped by Dexter's MCP image limits. The agent can set `look` to get an enlarged frame of one area.
- The model request has no timeout. Stop cancels it, and the plan gives no value.

### Hands-off decisions

- make: size Medium, and design and plan stood as approved by the user.
- make: integration branch `open-skydive` in `.worktrees/open-skydive` from `5080f3f`, plus one branch and worktree per phase from the PH1 commit `900cf3d`.
- uexecute: the coordinator wrote PH1, and Sonnet implementers wrote PH2 to PH12. Three Opus leads reviewed the Agent, Desktop and App groups and sent defects back to the owners.
- uexecute: implementers committed on their own phase branches, and the coordinator merged each one into the integration branch with `--no-ff`.
- uexecute: PH4, PH9 and PH10 were committed while the architecture ratchet flagged a new package with one file. The combined tree passes the ratchet.

- live test: every Dexter step waits while the panel field is open, then focus returns to the target app and the batch plays on. Holding only key steps failed live, because a Dexter click took focus from the field.
- live test: the dexter pin points to 982195c on the local dexter branch `mac-us-shortcut-keys`. That branch is not pushed. Push it to dexter before anyone else clones this pin.
- live test: the model call moved to the Responses API with reasoning carried between turns, as steel-agent does. The plan item practice and the pointer rules follow steel-agent's single-model prompt, reworded.

### Deferred (needs user input)

- Planning while the user speaks never runs. Its capture was removed because it starved Dexter's capture, so a draft has no frame. Either remove it, or keep a Dexter session open while the user speaks.
- The Dock shows python3.13 when the app runs through `uv run`. The in-process rename only fixes the app menu. A small `.app` bundle wrapper is the proposed fix.
- Before a key or typing step, the agent does not check that the app in front is still the target. In one run, a missed click activated the terminal, and the key steps after it went there.

- Dexter's public guide states the wrong placement for a new id in an edit. A new id goes next to the first rewritten id, not after the queue. The fix belongs in Dexter first.
