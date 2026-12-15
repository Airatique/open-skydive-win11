# OpenSkydive

OpenSkydive controls a Mac by voice or typed instructions. The user can correct a task while the model is planning and Dexter is already moving the mouse. Model requests can overlap. One task loop decides which actions reach Dexter.

## How concurrent execution works

Paths below start at `src/open_skydive/`.

1. `voice/` transcribes speech locally with Parakeet. It sends a finished sentence once Parakeet's stable words end it with a period, question mark or exclamation mark. The rest goes out when the user stops speaking. An instruction can reach the task before the user finishes speaking.
2. `app.py` owns the active task and the conversation. Keep the panel, tray and AppKit calls on the main thread. The app runs the task on a separate thread with its own asyncio loop. It sends instructions through the task inbox and receives task events through Qt signals.
3. `agent/task.py` starts one model request for all the instructions that arrived since the last request. It does not wait for earlier replies, but no more than `MAX_MODEL_CALLS` requests run at once. Instructions that arrive while the limit is full join the next request. Each request carries an instruction sequence number, a plan snapshot and a desktop observation. The sequence number identifies how much user input the request saw.
4. `Task._play` observes the desktop and schedules new work before processing one queued model output. Keep decisions about the plan here. Model callbacks queue output. A separate watcher reports step changes to the panel.
5. `desktop.py` converts accepted actions into Dexter batches and edits. Dexter plays the batch while the task continues to observe the screen and process input. Progress and batch completion can trigger another model request.

### When replies arrive out of order

`agent/plan.py` tracks plan revisions, items and actions. Compare each proposal with the snapshot the model saw. Reply order alone cannot tell you which work to keep.

- Accept a valid change to an unaffected item even if another item changed.
- Skip work that the current plan already covers or a newer instruction superseded.
- Send unresolved conflicts back to the model with a fresh observation. Only one request to resolve conflicts runs at a time.
- Ignore outdated control replies such as questions and requests to finish. Finish requires a verified plan and no running, pending or held work or open approval.

### When actions start before the reply ends

`agent/reply.py` extracts complete actions from a partial `submit` reply. The task can start streaming only on the current plan revision with no running or held batch and no other request already streaming actions.

The task sends only new actions. Each accepted portion updates the plan and the request's snapshot. The final reply must preserve the actions already sent. Never replay them after a stream error.

For example, the model sends an action to open a folder. The user corrects the destination while the model is still writing the next action. If the correction changes the plan revision, the task withholds the rest of the old stream. It resolves the conflict before using the remaining proposal.

## Interruptions and shared state

- Match answers and approval decisions to the open question by its id.
- Hold keyboard actions while the user types in the panel. Restore focus before releasing the hold.
- Press Escape twice to stop the task and turn off listening. Stop must release held input and prevent late transcripts from starting another task.
- The conversation survives task completion. Start a new conversation from the tray while idle to clear history.
- `session_record.py` groups activity by idle time independently of conversation history. In `tmp/sessions/` by default, trace `events.jsonl` by `instruction_seq`, then `call_id` and action id. Session folders can contain screenshots, audio and typed text. Keep them private.

## Where Dexter fits

Dexter owns the session implementation, batch player and low-level Mac input. Use the editable packages from the pinned `dexter/` submodule. Change shared behavior in Dexter first.

- `desktop.py` opens and closes the session and coordinates observations, approvals and input holds.
- `pointer.py` handles pointer bounds, timeouts and retries. A press or scroll prevents an automatic retry.
- `adapters/mac.py` handles focus, shortcuts and input monitoring. It requests Dexter permissions through the adapter. The microphone requests its own permission.

To update the pin, fetch in `dexter/` and check out the intended commit there. Run `uv sync`, `uv run pytest` and `uv run lint-imports` from the project root. Stage the pin with `git add dexter` and commit it after the checks pass.

## Working here

- Follow [setup instructions](README.md#quick-start) and [contribution rules](CONTRIBUTING.md). Check settings in `settings.py` and `.env.example`.
- Keep private Steelman packages out of the environment and imports. See the import rules in `pyproject.toml` and the dependency checks in `tests/test_dependencies.py`.
- For concurrency changes, run `uv run pytest tests/agent/test_plan.py tests/agent/test_task.py tests/test_app.py`. Check which actions reached Dexter and which inputs were released.
- A live run sends real mouse and keyboard events. Keep other work off the target screen.
- `uv run python -m open_skydive.bundle` replaces the app bundle in `~/Applications` by default. The launcher depends on this checkout and its virtual environment. It signs the app with the `OpenSkydive Local Signing` certificate from the login keychain, so macOS keeps the app's permissions across rebuilds. `uv run python -m open_skydive.signing` creates that certificate once.
