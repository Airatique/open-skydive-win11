# Conversation history and progress checks

Keep long tasks responsive. Verify the final screen as soon as Dexter finishes. A shorter prompt fails the goal if it loses a correction or repeats an action.

## History compression

Use the provider's input token count for each accepted reply. Above `COMPACT_TOKENS`, summarize complete exchanges older than the newest `KEEP_TURNS`. Start with 150000 tokens and four exchanges. Set the threshold below the selected model's context limit with room for the next screenshot and reply.

Run one summary request at a time on the same model while Dexter continues. Preserve the goal, constraints, corrections, progress, decisions, errors, values and remaining work. Replace only the original prefix. Keep permission state and action identifiers outside the summary. Invalidate outdated drafts. Keep history on failure and show the error. Stop cancels pending work.

## Progress checks

Watch the active batch through Dexter's progress snapshot at the configured observation interval. Keep a single reader for reports. When execution finishes during a progress check, cancel that request and immediately read the final results and screen. Discard late replies. Preserve held batches, user instructions and initial action streams.

## Verification

Use a scripted model and a local Dexter player. Force repeated compression and check the next request, including a correction received during compression. End a batch during a delayed check and verify that no late edit can start another action. Test Stop during both operations.
