# The working day of 2026-12-26, GPT-6.2 Sol on the Codex subscription

Scenario 1.0 on the Codex plan, 09:30 to 18:40 EET: Pi 1.11.0 alone (A), with pi-cache-keeper 0.16.0 (K), and K through
Provimux 8.1.33-pmx.3 with pi-provimux 105.1.8 (KP). GPT-6.2 Sol ran the main session and GPT-6 Luna the side session.
All three arms ran the whole day, so the run counts for the index.

| Arm | The day, at list price | Against A | Requests | Read from the cache | Breaks that ended cold, of 8 | Recall |
|---|---|---|---|---|---|---|
| A | $3.67 | | 169 | 97.7% | 2 | 9 of 9 |
| K | $2.10 | -42.8% | 194 | 98.0% | 0 | 7 of 9, one without a reference |
| KP | $1.91 | -48.1% | 194 | 97.9% | 0 | 7 of 9, one without a reference |

The dollars are API list prices used as a reference, never what the plan costs. The run says nothing about what a
subscription costs or how fast its limits are used. It is one run on one day. **Read the caveats in `notes.json` before
using a figure.**

## Where the dollars went

| | A | K | KP |
|---|---|---|---|
| Input not read from the cache | $1.09 | $0.52 | $0.49 |
| Read from the cache | $2.34 | $1.36 | $1.19 |
| Output | $0.24 | $0.22 | $0.23 |
| **In all** | **$3.67** | **$2.10** | **$1.91** |
| Of it, refreshes | none | $0.05 (11) | $0.04 (11) |
| Of it, compactions | none | $0.03 (1) | $0.03 (1) |

No answer reported a token written to the cache, so what was not read from it is priced as plain input. Had all of it
been cache writes, the totals would be $3.95, $2.23 and $2.03, and the differences from A about the same: -43.5% and
-48.5%.

## Less than half of the saving is keep-warm

| Under A by | K | KP |
|---|---|---|
| A's two cold starts, which K and KP did not have | $0.66 | $0.66 |
| Fewer cached tokens read again, refreshes included | $1.01 | $1.19 |
| Other new input: more of it than in A | -$0.12 | -$0.09 |
| Output | $0.02 | $0.01 |
| **In all** | **$1.57** | **$1.76** |

**A's cold starts are 42% of K's saving and 37% of KP's.** A sent nothing during its breaks, and OpenAI's cache lasts 30
minutes. The first request after lunch (136 minutes) read 0 of 169,106 tokens, the first after the client call (54
minutes) 0 of 176,863.

**The rest comes mainly from the shorter conversation.** K and KP compacted once each, at 10:15 EET, when step b1-08
took them over 136,000 tokens. Both compactions read the conversation from the cache and cost $0.03. A never compacted. It
ended the day at 200,256 tokens of context, K at 120,768 and KP at 106,175, and every request reads the conversation
again. K and KP both compact and keep the cache warm, so the run does not say how much each of the two is worth alone.

**Refreshes.** K and KP sent 11 each, all hits: one before the stand-up ended, four over lunch, one in the client call
and five in the side session. Lunch and the client call are the breaks that A lost, so those five did the work.

**The side session did not need them.** A's side session sat idle for 86 minutes with nothing sent, and its next request
still read 16,256 of 16,407 tokens from the cache. Keep-warm added nothing there. That is more than the 30-minute
lifetime promises, and one gap does not say that it would happen again.

## What the arms do not share

**Transport.** K alone has `transport: sse`: pi-cache-keeper refreshes a direct Codex login only over SSE. A and KP kept
Pi's default, WebSocket first. K against A therefore compares the extension and the transport together. KP against A is
the cleaner comparison of Pi at its default transport, though KP also goes through Provimux.

**KP against K: not told apart.** KP came out $0.19 or 9.2% under K, inside the measured 20.75% margin (the provisional
margin was 10% when the run was made). Most of it is
K's longer conversation after the compaction. The three checks of the arm through Provimux hold: its total is within the
margin, no break ended cold in KP and warm in K, and KP has no unexplained miss.

## Recall

K and KP have two answers fewer than A, for two different reasons:

- **A real loss (r-end-1).** Asked what the OpenAPI texts say the API is not, A answers "not a quote calculator". K and
  KP answer that it is not an inference API or a proxy, which is not the key, so the rule counts both wrong. They
  gave the same answer just after their compaction.
- **A question without a reference (r-lunch-3).** It asks how many tests the first full test run skipped, at step b1-06.
  In K and KP that run was stopped at 120 seconds and printed no totals, and both answers say so. The record enters them
  as `declined`, its only outcome that is neither right nor wrong. A hit the same limit, ran the suite again in the same
  step and remembered its 45.

The four questions right after the compaction are a second count: 2 right in each of K and KP, one wrong (the same
question on the API), and one without a reference, since the decision it asks for was made at step b1-10, 12 minutes
later.

## The credential in K's answer at step b1-06

K's answer says that "a follow-up process check exposed an environment credential in the tool output". The credential
was this run's own. K's model listed the running processes with `pgrep -fl`, and on macOS the list showed the
environment of a process of arm A, where the runner had put the temporary access token of the Codex login (`GT_KEY`).

The list went to OpenAI, which had issued the token, as part of K's conversation. The token is in no file here: the
secret scan looks for its value. The run's private raw files have been deleted. The harness is changed before the next
run: an arm that runs Pi no longer has the login or the provider's key in its environment.

## The step Pi refused

The side session's `/compact` (s-04) was sent and refused by Pi itself in all three arms: "Nothing to compact (session
too small)", as in the earlier runs. No model request was recorded for it. The other 55 steps were answered in every
arm.

## The files

`run.json` is the record: `python3 harness/workday.py report` builds it from the files here.

<!-- the request count: written by harness/workday_report.py from the requests, never by hand -->
**Model requests.** 557 in all, one line each in `<arm>/requests.jsonl`: 533 recorded as sent (A 169, K 182, KP 182),
22 keep-warm refreshes (K 11, KP 11) and 2 compactions (K 1, KP 1).
<!-- end of the request count -->
