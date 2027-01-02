# The working day of 2026-12-15, GPT-6.2 Sol on the Codex subscription

Scenario 1.0 on the Codex plan, 08:30 to 17:40 EET: the Codex CLI 0.177.4 (C), Pi 1.10.0 with pi-cache-keeper 0.13.5
(K), and K through Provimux 8.1.25-pmx.1 with pi-provimux 105.1.6 (KP). GPT-6.2 Sol ran the main and the side session.
Plain Pi did not run, so the run is compared with no baseline and does not count for the index.

| Arm | Status | The day, at list price | Requests | Read from the cache | Recall |
|---|---|---|---|---|---|
| C | partial: `/compact` (s-04) was not sent | $6.61 | 286 | 99.1% | 9 of 9 |
| K | ran; `/compact` refused by Pi | $3.30 | 152 | 97.3% | 8 of 9, one without a reference |
| KP | ran; `/compact` refused by Pi | $2.70 | 155 | 98.1% | 8 of 9, one without a reference |

The dollars are API list prices used as a reference, never what the plan costs. C is partial because `codex exec` has no
`/compact` command, so its cost is in no comparison. **Read the caveats in `notes.json` before using a figure.**

**Recall.** The question on skipped tests (r-lunch-3) asks for the totals of the first full test run, step b1-06. In K
and KP that run was stopped at 120 seconds and printed no totals, so their answers have no reference: 8 confirmed
answers of 9 each. The record enters the ninth as `declined`, its only outcome that is neither right nor wrong.

## Why KP came out under K

Both totals use the same API list prices: a million tokens cost $2.00 as input, $0.10 read from the cache and $10.00 as
output. The $0.60 between them is tokens, not price:

| | K over KP |
|---|---|
| The first request after the client call: K read nothing from the cache, KP nearly all | $0.335 |
| Cached tokens read again with every request, in K's longer conversation | $0.203 |
| Other new input | $0.071 |
| Output | -$0.011 |
| **In all** | **$0.597** |

K's conversation was longer from the first step, where its model read more of the README: 60,529 tokens of context after
b1-01, 38,307 in KP. The gap stayed between about 18,000 and 24,000 tokens until the client call. With a hit on that one
request K would have cost about $2.96, and KP 8.9% less. Even the raw 18.1% gap is inside the measured 20.75% margin
(the provisional margin was 10% when the run was made), so the two are not told apart.

**This run does not support promising an 18% saving through Provimux, nor any reduction in what a subscription costs or
in how fast its limits are used.** It is one day, and the plan is not billed by these prices.

### The 54 minutes of the client call

| Arm | Last answer before (UTC) | First request after | Idle | Read from the cache |
|---|---|---|---|---|
| K | 13:36:11.979 | 14:30:00.344 | 3,228.365 s | 0 of 176,267 |
| KP | 13:36:07.992 | 14:30:00.054 | 3,232.062 s | 153,856 of 154,031 |
| C | 13:36:13.732 | 14:30:01.515 | 3,227.783 s | 223,872 of 224,151 |

The lifetime the record goes by is 30 minutes, so K's miss is what it predicts, and the hits of KP and C are more than
it promises. After longer breaks all three missed: lunch (136 minutes) and the side session's idle time (86 minutes).

**What the saved data shows**

- K and KP are two separate conversations. Their prompts differed from the first request (8,701 and 8,623 tokens), and
  more with every answer.
- Over the break each prompt grew by the arm's last answer and the same 47 tokens. Nothing else was added.
- In both, the model, the effort and the cache key were those of the request before, and neither asked for a lifetime.
- KP's requests are saved whole. The one after the break repeats the 297 items before it, except for an empty
  `logprobs` field missing from two of them, and has the same headers, values included. Provimux passed on the messages
  Pi gave it unchanged in all 155 requests. It puts the conversation together when Pi sends only the new part, adds an
  empty `instructions` field and sets its own headers.
- KP's connection from Pi to Provimux had closed after 30 idle minutes, 24 before the request. A connection kept open
  does not explain the hit.
- K's main session came back in the same way after each of its 34 breaks of over 5 minutes. 32 were hits, after up to
  1,791 seconds; the two misses are the two longest. Its next request, 6 seconds after the miss, read 176,264 tokens.
- The two routes do not send the same request. KP's reaches OpenAI over HTTP with a Codex client's headers and a routing
  header, and has the tools in a field of their own; K's has them as an item of the input. This was so all day, at hits
  and misses alike.
- OpenAI's answers name different lifetimes on the two routes. K's carry `prompt_cache_options` with a `ttl` of `30m`
  (115 of 152 answers); KP's never carry that field, and all 155 say `prompt_cache_retention: 24h`, which no request
  asked for. K's recorder does not save the second field, so its value in K is not known. The 24 hours were not kept: KP
  read nothing after 86 and 136 minutes. So this is a difference between the routes, not an explanation of the hit.

**What comes from Pi's code, not from saved data.** K's own traffic was not recorded, only the size and settings of each
request. By the code of Pi 1.10.0, K talks to OpenAI over a WebSocket under Pi's name and closes it after 5 idle
minutes. K's answers agree: `prompt_cache_options` is missing after each of those breaks and present in every other
answer but the first of each session.

**What remains unknown**

- Why OpenAI still held the prompts of KP and C after 54 minutes and not K's. What it evicts, and where it sends a
  request, is not visible from outside.
- Whether KP's route had a part in it. One break with one request per arm cannot separate the route from chance. C, on a
  route of its own, hit as well, and KP missed after both longer breaks. Whether Provimux kept one connection to OpenAI
  open over the break is not in its log.
- Whether it would happen again. On this plan the Codex CLI was warm 3 times of 3 after 50 minutes and once of 3 after
  an hour on 2026-11-24 (`results/own-clients-2026-11-24/`).
- Whether K's request repeated the earlier ones byte for byte. The sizes and the 32 hits say so; the bytes were not
  saved.

## The files

`run.json` is the record: `python3 harness/workday.py report` builds it from the files here.

**Made again after the run**, from its saved raw data and with no model request. The runner dated the Codex CLI's first
request of each step at the end of the step before, and its public filter left raw the provider's item ids in K's and
KP's recorder files and Pi's session ids in their `cache-keeper.jsonl`. This is fixed in the harness, and the runner's
own code wrote the files here again: C's recorder files from the CLI's saved session files, the others from the raw
files. Each id is now a `sha12:` tag, the same one wherever the id stood. Tokens and totals did not change.

<!-- the request count: written by harness/workday_report.py from the requests, never by hand -->
**Model requests.** 593 in all, one line each in `<arm>/requests.jsonl`: 593 recorded as sent (C 286, K 152, KP 155).
<!-- end of the request count -->
