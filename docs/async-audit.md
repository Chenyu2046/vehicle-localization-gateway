# Audit logging in real runs

Both the compatibility stream (stdout) and optional VLG2 accounting file
(`VLG_AUDIT_CSV`) are produced by one writer thread per process. An ingress
callback copies a small typed record into a preallocated ring; it does not
format numbers, write to a stream, or wait for free slots. The queue mutex
serializes producers (this is **not** a lock-free logger).

| Setting | Behavior |
| --- | --- |
| `VLG_AUDIT_CAPACITY` | Fixed records, default 16,384. Use a smaller value only to test overload. |
| `VLG_STRICT_AUDIT=0` | If the queue is full, drop the audit event and increment the drop counter. Never block delivery to free a backlog. |
| `VLG_STRICT_AUDIT=1` | Any drop contaminates the experiment. A fence or shutdown fails, even if later writes succeeded. |
| Any mode | A closed pipe or disk error is reported. The app does not silently declare the run valid. |

`deploy/verify.sh` forces strict mode; compare input/output identities from
CSV, not just exit status. The forced phase-1 kill sends the marker only
after the last 55 source records pass the writer fence and regular files
are synced. An unexpected mid-stream kill can lose unflushed events;
a fence **after** sending does not close the window between transport acceptance and the source writing its receipt.

The live-kill runner therefore enables `VLG_OFFER_JOURNAL`: it fsyncs an identity-bearing offer *before* each transport handoff and writes the normal `send` confirmation *after* it returns. On an actual SIGKILL, a matching ordered prefix may leave at most one last offered-but-unconfirmed identity. The auditor checks whether that exact identity appeared downstream and records it separately; it never equates an offer with a successful send. A missing journal, missing prefix record or extra tail fails closed. `tests/inflight_provider_test.py` holds the real transport at this exact window for a two-frame regression. The extra durability cost is for fault experiments; normal sources do not fence every offer by default.

Termination stops ingress, settles pending slots, joins publishing, then
drains the writer with a three-second budget before destroying DDS. Fences
wait for the submission watermark at entry. Queue drops and write failures
are separate. Slow pipes have timed nonblocking writes where supported;
even a permanently wedged OS sink cannot hold application shutdown
indefinitely: timeout returns failure, and the worker retains ownership
of its sinks until it returns or the process exits. This failure is **not**
reported as a flushed archive. Unit tests inject exhaustion, concurrent
senders, a permanently waiting sink and a reader disappearing.
