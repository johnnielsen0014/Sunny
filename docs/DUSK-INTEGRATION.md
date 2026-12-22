# Dawn to Dusk: how coding work flows

You ask Sunny on Dawn for coding work. Sunny sends it to Dusk, follows it, and shows you the result. Nothing is merged or deployed.

```
You -> Sunny's page on Dawn -> Claude (Agent SDK, subscription login)
    -> policy gate and approvals -> coding_* tools -> WorkerClient
    -> HTTPS 8443, pinned certificate and token -> Dusk worker -> draft PR on GitHub
```

## What happens when you ask for coding work

1. Claude recognises the coding request. Its system prompt names Dusk, the allowed repositories (from `[worker] repos`), and the rule that coding never runs on Dawn's desktop.
2. Claude calls `coding_submit_task` with full instructions. The policy gate checks the call.
3. Sunny refuses the request on Dawn if the emergency stop is on or the repository is not allowed.
4. Otherwise Sunny records the job in its own database and sends it to Dusk.
5. Claude replies with the job id and ends its turn. Watching the job costs no Claude usage.
6. A background loop asks Dusk for its job list every `poll_seconds` (default 10). It updates each record, and the header shows **Working** or **Working, N queued** from Dusk's real counts.
7. When a job finishes, Sunny writes one notice into the task's history and shows a card in the right-hand column until you dismiss it. The card shows:
   - the tests result, with failures in red even when a draft PR was opened;
   - the draft PR link;
   - "no files changed" when Dusk changed nothing;
   - Dusk's summary, labelled as unverified.

## Reliability

- **Retries:** a retry, a reconnect or a repeated tool call in the same task uses the same idempotency key, so Dusk never makes a second job.
- **Dusk offline when you submit:** the request is kept as **Not sent**, with a **Send again** button. Sunny never falls back to doing the coding on Dawn.
- **Losing contact later:** this never marks a job failed and never resubmits it. The record waits, and is brought up to date when Dusk answers again.
- **Restarts:** after a Sunny restart or a Dawn reboot, open jobs are picked up from the database. Notices are not repeated.

## Cancelling and STOP

- **Cancel job** (on the card) and `coding_cancel_task` (for Claude) both ask Dusk to cancel. They report **cancelled** only when Dusk's own record says so.
- If Dusk can't be reached, the header shows **Attention required**, and Sunny sends the cancel request again once Dusk answers.
- Cancelling a Sunny task also cancels its open Dusk jobs.
- **Emergency STOP** blocks new submissions and asks Dusk to cancel every open job. Cancelling stays possible while the stop is on.

## Already there, corrected, and new

| | |
|---|---|
| Already there | `WorkerClient`, the six coding tools and their policy names, TLS pinning, the token from Credential Manager, allowlists on both machines, the worker's idempotency |
| Corrected | The cancel tool was blocked by the emergency stop. The answer from a no-change job (`result.summary`) was lost. Tool text still said T14. The idempotency key ignored the task, so the same request asked again days later returned the old job. Raw worker errors went to Claude. A bad certificate file stopped Sunny from starting. |
| New | Job tracking in Sunny's database, the background monitor, finish notices, confirmed cancellation, STOP cancelling remote jobs, the Dusk section of the system prompt, job cards, the jobs panel (click the header), Working and queued states, retry of unsent jobs |

## Live acceptance test (after you approve deployment)

1. Update Dawn with the one-line updater in [DEPLOY-DAWN.md](DEPLOY-DAWN.md).
2. In Sunny's page, type: *Ask Dusk to inspect the Sunny repository README and tell me its first heading. Do not change any files, create a branch, open a pull request or deploy anything.*
3. A **Dusk coding job** card with the real job id appears on the right, and the header shows **Working**.
4. Without you doing anything else, a **Completed** card appears with "No files were changed" and Dusk's answer.
5. Click **Dusk** in the header to see its log and the list of all jobs. Restart Sunny and check that the job is still there.
