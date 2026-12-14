# Presentation feedback: why do tool, memory and ledger runs vary, and why is tool + memory worse?

Feedback from the Milestone 3 presentation:

> Check the trajectories. With ledger, memory and tool together there is high variance between runs (one
> very good, one very bad). Do the tool and the ledger give opposite signals, so the agent gets confused? Or
> is it the overhead of a longer context, with the ledger and the tool doing the same job? And why does
> combining tool and memory make it worse?

This folder answers that from the Milestone 3 trajectories alone. No new agent runs were made.

- Trajectories: `M3-UI-FIX/tasks/slack-clone-course/jobs/<run>/*/agent/mini-swe-agent.trajectory.json`
- Per-rule re-check results (Jiahao's checks, 244 rules): `m3-work/rechecks/<run>.txt`
- Scripts: `traj.py` (loads runs, classifies every step), `timeline.py <run>...` (tool/ledger/hold timeline),
  `stats2.py` (per-run table), `recheck_diff.py` (rule-level memory vs tool + memory diff)

Run names: `all1`/`all2` = All three (tool + memory + ledger), `tm1`/`tm2` = tool + memory, `mem1`/`mem2` = memory
only, `ml1`/`ml2` = memory + ledger, `fin1`/`fin2` = memory + submit check (final setup).

## Short answer

1. **Yes, the tool and the ledger give opposite signals, and the agent resolves the conflict the same way
   every time: it trusts the tool and treats the ledger as paperwork.** What decides whether a run ends up good
   or bad is *when* the conflict shows up and *what the agent changes in the app* while it tries to satisfy
   the ledger. All three 1 got the conflict late and closed the ledger without touching the code (152/244).
   All three 2 got it early. It did real tests, found real bugs, and patched them late. One patch broke
   message posting, and the agent never noticed before it submitted (99/244).
2. **It is not mainly longer context.** The prompts are trimmed, so their size stays about the same.
   Turning on the tool and the ledger adds about 0.9k tokens to a typical prompt of about 45k (2%). Tool +
   memory runs have the same median prompt as memory-only runs.
3. **Tool + memory is worse than memory because the tool takes over the job memory was doing.** With the
   tool on, the agent (a) answers memory's "you are not done" hold by re-running the tool, (b) writes tool
   scores into its notes instead of what it tested itself, and (c) writes half as many of its own negative
   tests. The apps then gain on the rules the tool probes and lose on the ones it does not probe. That is
   classic "teaching to the test".

## 1. Opposite signals between the tool and the ledger

The tool (`api-coverage`) reports a pass rate over its 116 probes. The ledger reports how many of its
108 rules the agent has closed with evidence. In both All-three runs the two disagree for a long stretch:

| Run | Score | Steps where the tool was fully green while more than 50 ledger rules were open | Agent thoughts that call the ledger "bookkeeping", "matcher", "evidence labelling" |
| --- | --- | --- | --- |
| All three 1 | 152 | 59 of 167 (from step 94) | 9 |
| All three 2 | 99 | 29 of 209 (from step 135) | 7 |

The agent's own words show which signal it trusts (All three 1, step 154, right after the ledger hold):
*"The implementation is complete and the sampler is fully green, but the ledger requires explicit rule
evidence."* All three 2, step 185: *"The remaining ledger entries are bookkeeping gaps rather than observed
failures."* The agent never reads an open ledger rule as possibly missing behaviour. It reads it as a
labelling problem.

Memory adds a third voice. Its hold says "you have used only 13 of 50 minutes, test what is untested". The
tool says 116/116. In the All-three runs the first move after a memory hold was to re-run `api-coverage`
(see the "after hold" column in section 3).

### Why one run is good and the other bad

Timelines (`python3 timeline.py all1 all2`):

**All three 1 (152).**
- Tool fully green by 13 min.
- Memory holds at 13, 16 and 21 min. The agent re-runs the tool and edits its notes.
- The ledger hold comes only at 24 min. At that point the ledger is 5/108.
- The agent then spends 13 steps (25–26 min) writing "evidence" scripts that run the green tool and print
  labelled lines the ledger matcher accepts. The ledger goes 5 → 68 → 95 → 108/108.
- **No app code changed after the last green tool run (step 152)**, so the submitted app is the last
  verified one.

**All three 2 (99).**
- The ledger work starts at 9 min, right after the first memory hold.
- The agent writes its own lifecycle tests to close ledger rules. These found **real bugs the tool missed**:
  - `PATCH /api/users/me` dropped the connection (step 143).
  - Uploaded files could not be fetched (step 152: *"a genuine gap hidden by the sampler"*).

  That is the ledger working as intended.
- But the fixes are monkey-patches layered on the request handlers (`post_final` → `post2` →
  `_oldpost`), made at 17–21 min with repeated restarts.
- At step 167 (21 min) it patches the message `POST` path to check `file_ids` ownership. From then on, every
  message post times out:
  - step 168 (own test)
  - steps 172, 173, 176 (`api-coverage` hits the 30 s command limit 3 times, so the tool can no longer
    give any verdict)
  - steps 183, 190, 201 (ledger scripts)
- The agent blames stale processes and client-side broken pipes (22 "stale"/`EADDRINUSE` mentions in this
  run against 8 in All three 1). It writes in step 192: *"the 'timeouts' are client-side broken pipes ...
  not server crashes"*.
- It keeps closing ledger rules on the paths that still work, with ledger hold 2 at 28 min, and submits.
- Its notes still say *"no sampler failures remain"*.
- The re-check confirms it: *"post message got 0"* (no response) breaks most of B, C, D and E. B is 14/54
  and D is 6/22.

So the high variance is not noise. When the ledger and the tool disagree, the agent does one of two things:
1. Games the ledger cheaply and changes nothing (safe, but the ledger adds nothing).
2. Takes the ledger seriously, edits the app late, and loses its only end-to-end signal, because the tool
   times out on a broken app.

Which one happens depends on when the ledger hold lands relative to memory's holds. The setting has no
mechanism that says "re-verify after every late change". The ledger's evidence rule is about labels, not
about the current state of the app.

## 2. Is it the extra context?

| Run | Score | Instruction tokens at step 1 | Mean prompt (tokens) | Median prompt | Memory block (chars) | Share of observation text from tool + ledger |
| --- | --- | --- | --- | --- | --- | --- |
| mem1 / mem2 | 145 / 156 | 8,171 | 43k / 46k | 45k / 47k | 1,570 / 1,660 | 0% |
| tm1 / tm2 | 146 / 134 | 8,597 | 46k / 36k | 47k / 37k | 686 / 1,368 | 18% / 28% |
| all1 / all2 | 152 / 99 | 9,098 | 45k / 53k | 45k / 55k | 695 / 968 | 32% / 35% |
| ml1 / ml2 | 101 / 91 | 8,670 | 55k / 50k | 50k / 50k | 1,774 / 1,163 | 16% / 18% |
| fin1 / fin2 | 156 / 165 | 8,384 | 37k / 44k | 36k / 45k | 888 / 902 | 0% |

- **The prompt text is not the issue.** The tool and ledger instructions add 0.4k–0.9k tokens to the first
  prompt. That is about 2% of a typical later prompt.
- **Trimming keeps prompt size about the same.** Memory keeps only the newest 8 steps in full. Tool +
  memory 1 has the same median prompt as memory only 2 (47k) and scores lower.
- **All three 2 does have larger prompts (mean 53k against 45k).** But this is a result of its failure,
  not a cause: the long ledger scripts and tracebacks came after the breakage at step 167.
- **What the tool does crowd out is the notes.** The memory block, which is the content of `NOTES.md`, is
  about half as large when the tool is on (686–1,368 chars against 1,570–1,660).

So "the ledger and the tool do the same job, so it is just overhead" is half right. They overlap in
purpose. But the cost is in steps and attention, not in prompt size: 24–44 tool runs and 13–33 ledger
commands per run, about a quarter to a third of all observation text.

## 3. Why tool + memory is worse than memory alone

**(a) The tool answers memory's hold for the agent.** The memory hold asks the agent to compare the contract
with its notes and test what is untested. First 5 actions after each memory hold:

| Run | After hold 1 | After hold 2 | After hold 3 |
| --- | --- | --- | --- |
| mem1 | notes, edits | edits | notes, edits |
| mem2 | notes, other | – | – |
| tm1 | **coverage**, other, edit, **coverage** | notes, edits | – |
| tm2 | **coverage**, edit, other | edits | other, edit, **coverage**, submit |
| all1 | **coverage**, edit, ledger | **coverage**, edit | other, edits |
| all2 | **coverage**, other, edit | **coverage**, ledger ×3 | – |

With memory alone, a hold leads to rewriting the notes and new work. With the tool, it leads to "run the tool,
it is green". The hold loses its force.

**(b) The notes turn into a copy of the tool's score.** Final `NOTES.md` of memory only 2: ten "Verified …"
lines, one per contract area, each from the agent's own requests. Tool + memory 1: *"api-coverage: 116/116 OK
... api-coverage --resilience: 120/120 OK"*. All three 2: *"Remaining work is ledger verification
bookkeeping; no sampler failures remain."* Memory only works if the notes hold the agent's own picture of what
it has checked. With the tool on, they hold the tool's picture.

**(c) The agent writes fewer of its own tests, especially negative ones.** Own test commands are requests
written by the agent, not `api-coverage` or ledger:

| Run | Own test commands | ... that expect a 400/403/404/409/423 | ... that touch roles or join modes | `api-coverage` runs |
| --- | --- | --- | --- | --- |
| mem1 / mem2 | 71 / 102 | 27 / 37 | 9 / 12 | 0 / 0 |
| tm1 / tm2 | 65 / 50 | 14 / 18 | 5 / 3 | 44 / 24 |
| fin1 / fin2 | 62 / 89 | 12 / 32 | 3 / 17 | 0 / 0 |

**(d) The rule-level result shows "teaching to the test".** `recheck_diff.py` lists rules that passed in
*both* memory-only apps and failed in *both* tool + memory apps, and the reverse:

- **16 rules memory got and tool + memory lost.**
  - 11 are never probed by `api-coverage`:
    - 8 role/permission negatives (admin changing another admin or the owner, stranger joining an
      invite-only workspace, member joining a private channel, invalid `join_mode`, invalid role, PATCH
      of a non-member, old owner after transfer)
    - idempotent leave and pin
    - IRC `PING` with a token
  - The other 5 are probed only for status code and envelope, not for detail (2 MiB upload, download
    headers, unpin list, empty `/me`, connection kept open after `421`).
- **5 rules tool + memory got and memory lost.** All 5 are rules the tool does probe: `mention_count`,
  read state, member creating an invitation → 403, private messages for members only, and the IRC bridge
  while `:8001` is killed.

The tool raises the score on what it measures and lowers it on what it doesn't, because it replaces the
agent's own broader testing. Its 116 probes cover only part of the 244 re-check rules. That is why "116/116"
still meant 146/244.

## What this means for Milestone 4 (improvements from this feedback)

- **The final setup already avoids the conflict.** Memory + submit check (156 / 165) has one checker, run by
  the harness, which the agent cannot re-run or game. The agent keeps writing its own tests (fin2: 89 own
  test commands, 32 negative ones, 17 on roles).
- Candidate changes that follow directly from this analysis. Each is cheap to test with the same two-repeat
  design:
  1. **Keep the notes the agent's own.** The memory hold could ask for "list 3 contract rules you have *not*
     tested with your own requests", and the harness could refuse notes lines that only quote a checker
     score.
  2. **Re-verify after late edits.** If the app code changed after the last clean check, the submit check
     should run again before a submit is let through. All three 2 broke the app after its last clean
     check and submitted it.
  3. **Make a timeout a failure, not a missing signal.** In All three 2 the probe timing out was the only
     symptom of the broken message path. The submit check should report "probe timed out" as `DOWN` on the
     routes it did not reach, not as no information.
  4. **Point the agent at what the checker does *not* cover.** For example, the submit hold names the
     contract areas outside the probe set (roles negatives, idempotence, IRC details), so passing the probes
     is never read as "done".
