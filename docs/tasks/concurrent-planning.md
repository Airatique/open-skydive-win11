# Start working during speech and reconcile concurrent model calls

## Context

The last session exposed two separate problems.

- Speech recognition submitted 16 messages, including fragments such as “Um” and “should say”.
- The agent cancelled 27 model calls before the first action.

The first useful instruction was “I need two boxes.” It arrived 10.8 seconds before the last correction. The app cancelled its model call after 1.8 seconds.

The goal is to use that time to work.

## Desired design

One agent owns one plan and one Dexter session. Multiple model calls can think concurrently. Each call proposes a plan and actions. The agent reconciles each proposal before execution.

New speech never cancels a model call. New speech never stops Dexter automatically.

### Example from your session

| Time | Speech | Agent behavior |
|---|---|---|
| 7.0 s | I need two boxes | Start call 1 |
| 8.8 s | One green, one red | Start call 2 with both instructions |
| 11.4 s | The first one should say Alice | Start call 3 with all three instructions |
| 14.5 s | Second one should say Bob | Start call 4 |
| 15.8 s | Call 1 returns, assuming 8.8 s latency | Start drawing the boxes |
| 17.9 s | Actually, make the left one yellow | Start call 5 with the latest screen and execution state |

Call 2 might return with instructions to draw two colored boxes. The agent must recognize that drawing is already underway. It must incorporate the colors without drawing another pair.

If call 5 returns before call 2, the older proposal cannot restore green.

## Architecture

### Final source tree

```text
src/open_skydive/
    app.py
    desktop.py
    settings.py
    session_record.py
    voice/
        endpoint.py
    agent/
        task.py
        plan.py
        conversation.py
        model.py
        reply.py
        prompt.md
```

Only affected files are shown. Remove `agent/speculation.py`.

### Ownership

| File | Responsibility |
|---|---|
| `endpoint.py` | Decide when speech contains a complete instruction |
| `app.py` | Deliver instructions and open Dexter early |
| `task.py` | Schedule concurrent calls and serialize their effects |
| `plan.py` | Own the accepted plan and reconcile proposals |
| `conversation.py` | Preserve ordered instructions and accepted decisions |
| `reply.py` | Define and validate proposals |
| `prompt.md` | Explain how the model proposes changes to existing work |
| `model.py` | Stream independent model requests |
| `desktop.py` | Execute accepted actions and report their actual state |
| `session_record.py` | Record request timing and reconciliation decisions |
| `settings.py` | Own speech and observation settings |

`plan.py` is the only new module. The current agent has no object that owns its accepted plan. The plan exists inside model replies and conversation history.

The speech component remains independent of the model. The plan remains independent of Dexter. The task connects them.

## Invariants

- Every accepted instruction starts a model call without waiting for earlier calls.
- Each call receives all instructions accepted before it starts.
- Every response is accounted for, including late responses.
- Only the task can change the accepted plan or send actions to Dexter.
- A newer instruction takes precedence over an older conflicting instruction.
- A completed action cannot be executed again through an overlapping proposal.
- Only one component reads Dexter reports.
- Stop immediately prevents further execution and cancels outstanding calls.
- Approval remains bound to the exact action and question.
- No task-specific vocabulary enters production code.

## Implementation plan

### Phase 1. Reproduce the failure

Start with failing tests in `tests/agent/test_task.py` and `tests/test_app.py`.

The existing tests explicitly require cancellation when a correction arrives. Replace those expectations with the new behavior.

Use the existing scripted model. Give each request an independent release control so tests can return replies in any order.

Reconstruct the recorded session from `.worktrees/live/tmp/sessions/20261215_044204_76e32a/`.

The first regression test must reproduce this sequence.

1. Submit the first complete instruction.
2. Keep its model call running.
3. Submit two more instructions.
4. Verify that three calls are running.
5. Release the first reply.
6. Verify that Dexter starts before the remaining replies arrive.
7. Release the remaining replies.
8. Verify that the result contains exactly the requested work.

Use simulated time and the existing fake desktop. No paid calls.

### Phase 2. Filter speech and remove drafts

Keep the existing transcription engine, stable-word detection and sentence boundaries.

Change `Utterance` in `voice/endpoint.py` to apply the same completeness check to punctuation, pauses and final updates.

| Speech | Handling |
|---|---|
| Complete instruction | Submit immediately |
| Complete sentence during continuous speech | Submit immediately |
| Standalone hesitation | Ignore |
| Unfinished phrase | Retain until more words arrive |
| Short correction during an active task | Submit at the existing correction threshold |
| Revised transcription | Correct the original instruction |
| Permission answer | Wait for the complete utterance |

Keep unfinished speech across microphone utterance boundaries. A pause must not turn a fragment into an independent instruction.

Use the existing local rules for punctuation, unfinished endings and correction markers. Extend them for isolated filler, dangling references and incomplete predicates. Preserve short answers when a question is open.

If the user stops speaking with an unresolved instruction, request clarification through the existing question mechanism.

Remove the draft machinery.

- Delete `Speculation`, draft claiming and preview requests.
- Remove `_Additions`, `_Claim` and the draft-specific conversation copies.
- Remove `DRAFT_INTERVAL_MS` and `DRAFT_MIN_WORDS` from settings and `.env.example`.
- Start opening Dexter when speech begins.
- Release an unused Dexter session when speech produces no instruction.

Opening Dexter must not require sending partial speech to the model.

### Phase 3. Make the accepted plan explicit

Add `Plan` in `agent/plan.py`.

The plan holds three pieces of state.

| State | Purpose |
|---|---|
| Revision | Identify which accepted plan a call saw |
| Plan items | Describe the desired result and its latest instruction |
| Actions | Associate submitted work with plan items and Dexter progress |

Extend the existing `PlanItem` with a stable `id` and the source instruction identifiers.

Give each top-level desktop action a `plan_item_id`. Keep the existing action identifier for Dexter.

A plan item describes an outcome. Several actions can contribute to one outcome.

For example, the accepted plan after your final correction could contain these items.

| Identifier | Desired outcome |
|---|---|
| `left_box` | A yellow box on the left |
| `right_box` | A red box on the right |
| `left_label` | Alice inside the left box |
| `right_label` | Bob inside the right box |

These are examples for tests. The model creates identifiers for arbitrary tasks.

Update `reply.py` and `prompt.md` together.

- Require a plan when proposing the first actions.
- Require stable identifiers for existing plan items.
- Require actions to reference a valid plan item.
- Require the complete proposed plan whenever its contents change.
- Preserve the existing `submit`, `edit`, `continue`, `stop_batch`, `ask`, `say` and `finish` decisions.

The agent validates identifiers and references before accepting actions.

Dexter remains the source of truth for action progress. The model can mark an outcome complete only after inspecting the screen.

### Phase 4. Run concurrent model calls

Replace the single outstanding request in `Task` with a collection of independent calls.

Each call owns its own state.

| Field | Contents |
|---|---|
| `call_id` | Increasing request number |
| `instruction_seq` | Latest instruction included in the request |
| `base_revision` | Accepted plan revision at launch |
| `observation` | Screenshot and Dexter state seen by the model |
| `messages` | Immutable conversation snapshot |
| `stream` | Actions received from this request |
| `future` | Running model request |

Replace `_await_reply` with an event loop that handles incoming instructions, model output, Dexter reports and Stop.

- Each accepted instruction immediately creates a call.
- Each call includes the complete instructions, accepted plan and current desktop state.
- Model callbacks place their output in the task's event queue.
- Only the task processes that queue and changes shared state.
- Model requests never call Dexter directly.
- A newer request never waits for an older request.

Keep the existing observation interval. Do not start a model call for every Dexter step.

Allow one outstanding progress check for each unchanged execution state. Start final verification when a batch ends, even if an earlier progress check is still running.

A late progress check goes through reconciliation like any other reply.

Remove the cancellation logic based on `_generation`, the shared `_stream` and the shared `_in_flight` list.

### Phase 5. Reconcile proposals before execution

This is the central change.

Each proposal is compared with three things.

1. The accepted plan when the request started.
2. The accepted plan now.
3. Dexter's current execution state.

The difference between the first two tells the agent what changed while the model was thinking.

#### Reconciliation rules

| Situation | Decision |
|---|---|
| No accepted plan exists | Accept the first valid proposal and start execution |
| Proposal matches the current revision | Apply its validated changes |
| Proposal changes an untouched plan item | Apply that change |
| Proposal repeats an accepted change | Record it as already covered |
| Proposal conflicts with a newer accepted instruction | Preserve the newer instruction |
| Proposal rewrites a queued action | Use Dexter's existing edit mechanism |
| Proposal changes a running action | Preserve the actual progress and request corrective steps |
| Proposal changes completed work | Request corrective steps against the current screen |
| Proposal contains unfamiliar identifiers for potentially existing work | Request model reconciliation |
| Proposal refers to an ended batch | Refuse the edit and use the latest screen |

Never compare natural-language instructions with string similarity to decide whether two actions mean the same thing.

#### Model reconciliation

The first concurrent calls can independently invent different identifiers for the same work. Code cannot reliably determine whether those proposals describe the same objects.

When the mapping is ambiguous, start a reconciliation call with the existing model.

It receives:

- All current user instructions.
- The accepted plan.
- The conflicting proposals.
- Completed, running and queued actions.
- The latest screenshot.

It returns a revised plan and only the actions needed to reach it.

Keep one reconciliation call running at a time. Collect additional conflicts while it runs. Reconcile any remaining conflicts against its result.

New user instructions still launch immediately.

Use the same revision checks for reconciliation replies. Never let a reconciliation call overwrite newer work.

#### Example

Call 1 proposes drawing two boxes. Dexter starts drawing.

Call 2 proposes drawing two colored boxes using completely different identifiers.

The task keeps drawing. It sends call 2's proposal for reconciliation with the accepted plan and Dexter progress.

The reconciliation reply adds the missing color changes. It cannot submit another independent drawing batch while the first one runs.

### Phase 6. Preserve action streaming

The current implementation sends completed action objects to Dexter before the full reply arrives. Keep that latency advantage.

Change the response format so the plan precedes the actions.

The task validates the completed plan and the first complete action before allowing a stream to execute.

- The first eligible stream can start execution.
- Other streams continue producing proposals concurrently.
- Only one stream can submit actions directly at a time.
- Each streamed action is recorded against its plan item immediately.
- Recheck the accepted revision before sending each subsequent action.
- When a conflicting correction is accepted, stop forwarding outdated actions from that stream.
- Let the model finish generating its reply and reconcile the remaining proposal.

Keep existing duplicate identifier checks, display validation and action refusal handling.

Use `Desktop.apply_check` for edits against an existing batch. A late edit must never start a replacement batch through `submit_after_end`.

### Phase 7. Preserve conversation and control behavior

Remove the shared `_shown_state` from `Conversation.messages`. Each call owns the state it showed the model.

Store user instructions in arrival order. Record accepted plan changes in execution order with the instruction sequence they address.

Keep rejected and redundant proposals in the session log. Do not present them to the model as actions that happened.

Preserve unconsumed Dexter results until an accepted decision accounts for them. A concurrent call must not consume another call's feedback.

Keep history compression independent of active model calls. Compress only a completed history prefix. Existing request snapshots remain unchanged.

Apply these rules to control decisions.

| Decision | Required condition |
|---|---|
| `ask` | The question still applies to the latest instruction |
| `say` | The information still describes current work |
| `stop_batch` | The targeted batch is still active and the decision remains current |
| `finish` | All accepted instructions are covered and the final screen is verified |
| Approval | The original confirmation is still active |
| Stop | Immediately prevent execution and release held input |

A late reply cannot reopen an answered question, approve an action, finish an outdated task or stop a newer batch.

### Phase 8. Record what happened

Extend `session_record.py` with call identifiers and reconciliation decisions.

Record:

- Instruction accepted.
- Model call started.
- First executable action received.
- Proposal accepted, already covered or sent for reconciliation.
- Plan revision changed.
- Action submitted, edited, started and completed.
- Model call failed or cancelled.
- Final screen verified.

Include the originating call and instruction sequence with each decision.

This allows the timeline to explain why an action happened and which instruction caused it.

## Verification

### Automated tests

| Scenario | Required result |
|---|---|
| Continuous speech | First action starts before speech ends |
| Five overlapping calls | All five run without cancellation |
| All 120 reply orders for five calls | Same final drawing |
| Two proposals with different identifiers for identical work | Exactly two boxes |
| Green arrives after yellow | Yellow remains |
| Correction during streaming | Outdated remaining actions are withheld |
| Correction after execution | Completed work is corrected |
| Batch ends during an edit | No replacement batch starts |
| Model fails after streaming an action | Already executed work remains recorded |
| Compression during concurrent calls | No lost or duplicated instructions |
| Stop during concurrent calls | No further actions and no held input |
| Late approval | No irreversible action |

Run one complete recorded case first. Inspect its full execution history before testing other reply orders.

Use the real Dexter player with the existing fake desktop for execution tests.

Run the repository checks.

```sh
uv run pytest -q
uv run ty check src
uv run lint-imports
uv run pre-commit run --all-files
```

### Manual verification

Positive case. Speak the original boxes task continuously. Verify that drawing begins during speech. Verify two boxes, the correct colors and both labels.

Negative case. Change the requested color several times during execution. Stop while model calls remain active. Verify that no late reply moves the mouse.

Use the existing model and reasoning settings. A paid live run requires separate authorization.

### Acceptance criteria

The implementation passes when it demonstrates all of the following.

- Visible work begins during the recorded speech scenario.
- Speech causes zero model cancellations.
- Every model result has a recorded reconciliation decision.
- No duplicate boxes or labels appear.
- The most recent corrections determine the final screen.
- Stop remains immediate.

Measure first-action latency, correction latency, total calls and reconciliation calls. Starting a model request alone does not count as starting work.

