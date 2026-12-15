# Continuous voice and live steering

Status: planned

Branch: `open-skydive`

Goal: A user can give several instructions without pausing and see Dexter start work before the last sentence ends. A spoken correction changes the visible result in the same conversation. The demo fails if it waits for silence between sentences, stops on every utterance, repeats an action or drops a correction.

## Context

This extends [the desktop app plan](open-skydive.md) after phase 15. The microphone produces partial audio after a 240 ms pause and ends an utterance after about 700 ms of silence. The app disables draft requests because the idle app has no Dexter screenshot.

A correction can wait behind a one second Dexter report and an unfinished model request. The app also drops the conversation when a task finishes.

## Design

### User experience

Say “Draw three rectangles. Make them blue. Actually, green. And put a circle underneath.” in one continuous breath. Dexter can start drawing while the user is still speaking. Blue rectangles can appear temporarily. The final result must show three green rectangles with a circle underneath.

Keep the current interface and hide transcripts. Keep audio on the device. Tell the user before the first task that stable partial text and screenshots go to the configured model endpoint. Early planning can add billable requests.

### Continuous transcription

Keep one loaded Whisper model and one inference at a time. Decode the accumulated speech every 300 ms while the user speaks. Replace any waiting partial with the newest audio. Process final audio in order before pending partials.

Use [local agreement](https://github.com/ufal/whisper_streaming) to find the words shared by two consecutive transcriptions of growing audio. Keep uncertain words for the next update. Preserve audio positions and trim audio only at confirmed segment boundaries.

Track the submitted part of each utterance. Submit each new sentence once. If Whisper changes words already submitted, send the corrected text with the original instruction identity. A repeated phrase at a later audio position is a new instruction.

### Sentence detection

Detect sentence boundaries locally using punctuation, correction markers and incomplete phrases. A sentence can become ready before the microphone detects any silence. Use the following initial timings and round silence thresholds up to whole audio frames.

| Speech | When to submit |
| --- | --- |
| Stable complete sentence | Immediately, even during continuous speech |
| “Make them blue, actually…” | Submit “Make them blue” when the correction marker becomes stable and retain “actually” for the next instruction |
| Short correction without punctuation | After 150 ms of silence |
| Other likely complete instruction without punctuation | After 200 ms of silence |
| Uncertain ending | After 400 ms of silence |
| Unfinished phrase such as “Open the…” | Wait for more words or finalize after 700 ms for clarification |
| Permission response | Evaluate the whole utterance after 700 ms of silence |

Start a fresh decode at a pause when needed to meet the short thresholds. If speech resumes before submission, keep the same utterance. Never execute an incomplete instruction. Ask for clarification if the final phrase still lacks its target.

### Early planning

Plan on stable partial speech for both new tasks and corrections. Open the normal Dexter session early for a new task. Use the active session for steering. Keep one screen capture path.

Start a draft after three stable words. Allow a shorter correction during an active task. Space draft requests at least 350 ms apart and retain the newest pending text. Completed instructions bypass this delay.

Build the draft from a copy of the conversation, the current screenshot and batch state. A draft cannot change history, use a tool or grant permission. On submission, reuse it only if the instruction, conversation, screen and batch still match. Otherwise request a fresh decision. Discard obsolete drafts and release an unused session if speech produces no instruction.

### Interruptible reasoning

Append submitted instructions in order. Invalidate outdated reasoning and request cancellation without waiting for the old reply. Preserve unread desktop results and user messages. Collect current desktop state and request the next decision.

Give each decision a generation number. Check it before adding a reply to history or applying any effect. Discard late replies and errors from obsolete requests. Only committed input can supersede an active decision.

Keep one reader of Dexter reports. Wait up to 50 ms while a batch runs and read immediately when input is pending. Speech leaves Dexter running. Only the agent decides whether to continue, edit, extend or stop the batch.

### Conversation and controls

Keep one conversation for the whole app session. Stop keeps it, and only the tray item “New conversation” clears it. Release desktop resources when idle. The next instruction continues the conversation, so “Make it bigger” still refers to the rectangle just drawn. Route speech already in progress across normal task completion to that conversation.

Muting discards unfinished speech and drafts while the active task continues. The Stop button and double Escape end the task independently of Whisper and the model. Invalidate pending input and requests, stop Dexter and release held input.

Bind voice approval to the permission request open when speech began. Accept only an explicit final answer for the same request. Treat “approve, actually no” as rejection. Never act on a partial approval or transfer approval to a replacement request.

## Plan

Use three Opus leads for voice, agent and integration. Assign each phase from 17 through 23 to a separate Sonnet 5.5 implementer in its own worktree. Each owner writes failing tests first for deterministic behavior and commits the component with its tests.

### Phase 16. Shared contracts and baseline

The integration lead records baseline timings and defines these interfaces before parallel work starts. Keep the existing dependencies and model settings. Put experimental timing values in `.env.example` and load them through `settings.py`.

The types below are committed in their owner files. `Settings.timings` returns one frozen `Timings` with every timing value, and components take it in their constructor.

```python
# agent/conversation.py
@dataclass(frozen=True)
class AudioRange:
    utterance_id: int
    start_s: float
    end_s: float

@dataclass(frozen=True)
class Instruction:
    instruction_id: str
    text: str
    audio: AudioRange | None
    corrects: str | None = None

# voice/transcription.py
@dataclass(frozen=True)
class Word:
    text: str
    start_s: float
    end_s: float

@dataclass(frozen=True)
class SpeechUpdate:
    utterance_id: int
    revision: int
    stable: tuple[Word, ...]
    uncertain: tuple[Word, ...]
    final: bool
    heard_s: float
```

The phases build these interfaces.

```python
class Microphone(QObject):
    speech_started = Signal(int)
    snapshot = Signal(int, bytes)
    silence = Signal(int, int, int)
    finished = Signal(int, bytes)
    error = Signal(str)
    def __init__(self, timings: Timings, parent: QObject | None = None): ...

class Transcriber(QObject):
    updated = Signal(object)
    failed = Signal(str)
    def __init__(self, model_path: Path, vad_model_path: Path, language: str): ...
    def listen(self, utterance_id: int, pcm: bytes) -> None: ...
    def finish(self, utterance_id: int, pcm: bytes) -> None: ...
    def discard(self) -> None: ...
    def close(self) -> None: ...

class Endpoint:
    def __init__(self, timings: Timings): ...
    def begin(self, utterance_id: int, permission_open: bool) -> None: ...
    def update(self, update: SpeechUpdate) -> list[Instruction]: ...
    def pause(
        self, utterance_id: int, silence_ms: int, *, speech_end_ms: int
    ) -> list[Instruction]: ...
    def pending(self, utterance_id: int) -> str: ...
    def discard(self) -> None: ...

class Task:
    def __init__(self, desktop, model, conversation, speculation, timings, *, restore_focus=None): ...
    def send(self, instruction: Instruction, question_id: str | None) -> bool: ...
    def preview(self, text: str) -> None: ...
    def discard_previews(self) -> None: ...
    def stop(self) -> None: ...
    async def run(self) -> AsyncIterator[TaskEvent]: ...

@dataclass(frozen=True)
class DraftContext:
    conversation: Conversation
    state: str
    jpeg: bytes
    key: str

class Speculation:
    def __init__(self, model: Model, timings: Timings, clock: Callable[[], float] = time.monotonic): ...
    def offer(self, text: str, context: DraftContext, active: bool) -> None: ...
    async def claim(self, text: str, key: str) -> ModelReply | None: ...
    def discard(self) -> None: ...

class Conversation:
    def add_instruction(self, instruction: Instruction) -> None: ...
    def fork(self) -> Conversation: ...
    @property
    def version(self) -> int: ...

class Desktop:
    def observe(self, wait_s: float) -> Observation: ...

class Observation:
    @property
    def key(self) -> str: ...
```

- `snapshot` carries all audio of the utterance so far. It fires after each `SNAPSHOT_INTERVAL_MS` of new speech, and once when silence reaches `PAUSE_SNAPSHOT_MS` if audio arrived since the last snapshot.
- `silence` carries the silent milliseconds after each silent frame inside an utterance, and 0 when speech resumes. Its third value is where speech ended, in milliseconds of utterance audio. A pause submits only from a decode whose `heard_s` reaches that point.
- `finished` fires at `END_PAUSE_MS` with the whole utterance.
- `Transcriber.updated` fires from its worker thread. A final update has every word stable.
- `Endpoint.begin` binds the utterance to a permission request open when speech began. For such an utterance the endpoint returns one instruction after the end pause, with the text `approve`, `reject` or the words as spoken.
- `Instruction.corrects` names an earlier instruction whose words Whisper changed. A spoken correction such as “actually, green” is a normal new instruction.
- `Task.send` returns False when the task took nothing because it stopped or is ending. The caller decides where such an instruction goes.
- `Task.preview` serves drafts while the task has no instruction yet. The App creates a task early to open the Dexter session, and stops it if the speech produces no instruction.
- `Observation.key` covers the screen and the batch the model sees, except the seconds counter of the playing step. Results and refusals are read only once, so the task keys them with the lines it carries to the next decision.
- The App owns the conversation and gives it to each new task.

Baseline on the demo Mac, before the change. The recordings are macOS `say` clips of one to six seconds, each played 3 times at real-time pace through the old segmenter and `ggml-large-v3-turbo-q5_0`:

| Measurement | Median | 95th percentile |
| --- | --- | --- |
| Speech onset to the hearing state | 154 ms | 155 ms |
| Speech end to submission | 1513 ms | 1609 ms |
| One Whisper decode | 819 ms | 914 ms |

A large-v3-turbo decode takes about 820 ms at any clip length, because Whisper encodes a fixed 30 second window. A smaller `audio_ctx` breaks its output. `ggml-base.en` decodes the same clip in 90 to 100 ms, and it writes commas where turbo writes sentence periods. With the built-in VAD on, word times still match the original audio. The 300 ms interval and the 350 ms correction target need a small model. The scheduler decodes as often as the model allows, so both models work.

### Phases 17 to 23. Parallel work

Paths are relative to `src/open_skydive/`. Mirror each component in `tests/`. Use fake dependencies against the shared contracts until integration. Local agreement lives in `voice/transcription.py`, because the architecture check blocks a voice package with more than 6.67 files per 1000 code lines.

| Phase | Lead | Owner files | Deliverable |
| --- | --- | --- | --- |
| 17 | Voice | `voice/microphone.py` | Continuous snapshots and pause events |
| 18 | Voice | `voice/transcription.py` | Inference scheduling, stable words, audio trimming and duplicate prevention |
| 19 | Voice | `voice/endpoint.py` | Immediate sentence submission, pause rules, revisions and whole permission responses |
| 20 | Agent | `agent/task.py`, `agent/model.py`, `agent/prompt.md` | Interruptible requests, generation checks and preservation of pending results |
| 21 | Agent | `agent/speculation.py`, `agent/glance.py` | Drafts using the existing session and removal of the disabled capture path |
| 22 | Agent | `agent/conversation.py` | History across completed instructions and isolated draft messages |
| 23 | Integration | `desktop.py` | Responsive observation with one report reader and no lost events |

### Phase 24. Integration

The integration lead owns `app.py`, `tests/test_app.py` and the user guide. Connect streaming and sentence detection first. Then connect interruptible reasoning, conversation history and early planning. Finish with permission handling, mute, Stop and shutdown.

Update tests that currently require corrections to wait behind old requests or discard drafts during execution. Preserve typed input, question routing and immediate Stop. Check the combined app with the project tests, import checks and pre-commit checks.

### Phase 25. Verification

Use recorded speech, a scripted model endpoint and Dexter’s real player with a fake desktop. Then verify visible results in a task chosen by the user on the demo Mac.

| Scenario | Required outcome |
| --- | --- |
| Four instructions with no silence | The first desktop action starts before speech ends |
| “Blue, actually green” | The final result is green even if blue was applied |
| “Open the…” | No premature action |
| Rapid corrections during a delayed request | The replacement starts before the old reply and preserves instruction order |
| Correction during a pointer action | Dexter continues until the agent decides otherwise |
| Matching draft and final instruction | Reuse the draft without a second model call |
| Changed screenshot or batch | Discard the stale draft |
| Revised words and intentionally repeated words | Correct the former and execute the latter once per request |
| Task finishes during speech | The next sentence retains its context |
| Partial approval, changed request or “approve, actually no” | No protected action executes |
| Mute during speech | Unfinished input disappears and existing work continues |
| Either Stop control during any stage | Held input is released and late work cannot restart the task |
| Noise or silence | No unintended task starts |

### Performance targets

Measure median and 95th percentile latency against the same recordings before and after the change. Record model request count, draft reuse, premature submissions and duplicate actions. Use timestamps and instruction identities without logging speech content.

| Measurement | Initial target |
| --- | --- |
| Speech onset to visual feedback | Under 200 ms |
| Continuous transcription interval | 300 ms |
| Stable sentence detection to submission | Under 50 ms |
| End of short spoken correction to submission | Under 350 ms |
| Submission to replacement model request | Under 100 ms |
| Required silence between complete sentences | Zero |

These targets need measurement on the demo Mac. Verify the timing of the first visible action and the final corrected result alongside the latency numbers.

## Verification results

A live run on the demo Mac with the user's own voice worked: instructions spoken without pauses reached the task while speech went on, and a spoken correction replaced the model request in flight.

The replay of the `say` recordings on the final code ran once per clip on each model, in one process with one utterance counter, as in the app. Times are relative to the end of speech.

| Clip | base.en | large-v3-turbo |
| --- | --- | --- |
| four | "Draw 3 rectangles." -4.02 s, "make them blue." -2.61 s, "actually, green" -0.48 s, "and put a circle underneath." +0.21 s | "Draw three rectangles." -2.10 s, "Make them blue." -1.29 s, "Actually, green." +0.33 s, "And put a circle underneath." +1.16 s |
| runon | two instructions split at "actually", -1.40 s and +0.15 s | two instructions split at "actually", +0.01 s and +0.81 s |
| short | "Make it bigger" +0.21 s | "Make it bigger." +0.97 s |
| unfinished | "Open" +0.23 s, because base.en never hears "the" | "Open the..." held until the final, +1.85 s |
| approve_no, permission open | "reject" +0.80 s | "reject" +1.69 s |

- No clip repeats an instruction on either model.
- Speech onset to feedback is 151 ms at the median on both models.
- base.en meets the 350 ms target for a short correction: speech end to last submission has a median of 210 ms and a p95 of 234 ms.
- Turbo misses it: a median of 1063 ms, because a turbo decode takes about 820 ms.
- base.en can mishear an unfinished phrase as a complete one, as with "Open". The prompt then has the agent ask what to open.

Scenario tests: `tests/test_app.py` runs the first-action-during-speech and correction-in-flight scenarios on the real Task with a scripted endpoint. The agent, voice and app suites cover the rest of the table.

### Speech model

Whisper always encodes a 30 s window, so turbo costs about 820 ms per decode at any clip length. The app now uses Parakeet TDT 0.6B v2 on MLX. It encodes only the audio it gets and decodes a clip in 60 to 116 ms. It gives word timings and punctuation.

| Clip | Parakeet | base.en | large-v3-turbo |
| --- | --- | --- | --- |
| four | "Draw three rectangles." -3.45 s, "Make them blue" -1.75 s, "actually, green" -0.78 s, "and put a circle underneath." +0.21 s | first at -4.02 s, last at +0.21 s | first at -2.10 s, last at +1.16 s |
| runon | split at "actually", -1.40 s and +0.15 s | -1.40 s and +0.15 s | +0.01 s and +0.81 s |
| short | "Make it bigger." +0.21 s | +0.21 s | +0.97 s |
| unfinished | "Open the" held until the final, +0.81 s | "Open" sent at +0.23 s | "Open the..." held until the final, +1.85 s |
| approve_no, permission open | "reject" +0.80 s | "reject" +0.80 s | "reject" +1.69 s |

Parakeet meets the 350 ms target for a short correction and holds the unfinished phrase. MLX streams belong to one thread, so the transcriber loads the model on its worker thread.
