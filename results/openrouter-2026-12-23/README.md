# OpenRouter: 32 models measured again (2026-12-23)

**State: final.** Cache lifetimes straight at `https://openrouter.ai/api/v1`, no proxy, no pinned company: OpenRouter's
default route. 38 raw files: 33 runs in `observed/manifest.json` and five in its `excluded` list, Qwen's four marked runs
and `~deepseek/deepseek-flash-latest`. Except for the marked runs, each repeats a model measured on 4 or 18 November 2026.

## Results

"Before" is the direct run the new one replaces (Gemini 3.8 Flash: the new run has an 8,000-token prefix and sits beside
`openrouter-direct/R5`); an excluded run replaces nothing. "Warm through" is the oldest age through which every check hit,
the value `observed.json` publishes; "none" = the control or the first age missed. Checks are at minutes after the priming,
3 per age. "Crossed" counts the checks that another company answered than the one primed; the manifest notes name each.

| Model | Control (cached/prompt) | Before | Warm through | First miss | Checks (minutes: warm/all) | Warm checks by company | Crossed |
|---|---|---|---|---|---|---|---|
| `anthropic/claude-opus-5.5` **1-hour marker** | warm 4,301/4,305 | 30 min | 60 min | 65 min | 2.5–60: 3/3, 65–75: 0/3 | Claude Platform on AWS 33/39 | – |
| `baidu/ernie-light-dt-1.0-intl` | warm 2,556/2,638 | 2.5 min | none | 2.5 min | 2.5: 2/3, 5: 3/3, 7.5–10: 0/3 | Baidu 5/12 | – |
| `deepseek/deepseek-v4-flash-vision-exp` | cold 0/2,602 | 5 min | none | control | – | DeepInfra | – |
| `deepseek/deepseek-v4-flash-vision-exp` (2nd control) | cold 0/2,590 | 5 min | none | control | – | DeepInfra | – |
| `deepseek/deepseek-v4-pro` | warm 2,304/2,470 | 2.5 min | 5 min | 7.5 min | 2.5–5: 3/3, 7.5: 1/3, 10: 0/3, 15: 2/3, 20: 1/3, 25: 2/3, 30: 1/3, 40–50: 0/3 | Relace 2/11, Baidu 5/8, SiliconFlow 6/6, Alibaba 0/4, DeepInfra 0/1 | – |
| `deepseek/deepseek-v4.1-flash-1017` | warm 2,432/2,496 | 2.5 min | 7.5 min | 10 min | 2.5–7.5: 3/3, 10: 2/3, 15: 3/3, 20: 2/3, 25–40: 3/3, 50: 2/3, 60: 0/3, 75: 2/3, 90: 1/3, 120: 2/3 | InferenceNet 9/9, Fireworks 4/9, Cohere 7/7, Particle AI 4/6, PrimeIntellect 3/3, Wafer 1/2, ModelRun 2/2, DeepInfra 2/2, Sail Research 0/1, Relace 0/1 | 1 |
| `elorian/glimpse` | warm 1,600/3,091 | none | 15 min | 20 min | 2.5–15: 3/3, 20: 1/3, 25–30: 0/3 | Together 16/24 | – |
| `google/gemini-3.8-flash` | cold 0/7,431 | none | none | control | – | Google | – |
| `ibm-granite/granite-4.2-8b` | warm 2,752/2,794 | 2.5 min | none | 2.5 min | 2.5: 2/3, 5–7.5: 0/3 | CoreWeave 2/9 | – |
| `inclusionai/ling-3.1-flash` | warm 2,752/2,765 | 5 min | none | 2.5 min | 2.5: 1/3, 5: 2/3, 7.5: 1/3, 10–15: 2/3, 20–25: 1/3, 30–40: 0/3 | Ant Digital 10/27 | – |
| `meta/muse-ember` | warm 2,548/2,614 | 15 min | 25 min | 30 min | 2.5–25: 3/3, 30: 2/3, 40: 3/3, 50: 1/3, 60: 2/3, 75–90: 0/3 | Google 28/38, Meta 1/1 | 1 |
| `meta/muse-spark-open` | warm 2,752/2,767 | 7.5 min | 30 min | 40 min | 2.5–30: 3/3, 40–50: 0/3 | BaseTen 23/28, Fireworks 1/1, Together 0/1 | – |
| `meta/muse-wonder` | warm 2,548/2,619 | 2.5 min | 20 min | 25 min | 2.5–20: 3/3, 25: 2/3, 30–60: 3/3, 75: 2/3, 90: 1/3, 120: 0/3 | Google 27/31, Meta 8/11 | 2 |
| `minimax/minimax-m3.1-flash` | warm 2,432/2,474 | 2.5 min | 7.5 min | 10 min | 2.5–7.5: 3/3, 10–25: 2/3, 30: 3/3, 40: 0/3, 50: 2/3, 60–75: 0/3 | ModelRun 16/16, Doubleword 1/10, Venice 2/4, Parasail 2/4, Fireworks 1/1, DigitalOcean 0/1 | 4 |
| `mistralai/mistral-large-4-0` | warm 2,560/2,742 | 7.5 min | 5 min | 7.5 min | 2.5–5: 3/3, 7.5: 0/3, 10–15: 1/3, 20–25: 0/3 | Mistral 8/21 | – |
| `nvidia/nemotron-3.5-super-vl` | warm 2,816/2,843 | 2.5 min | none | 2.5 min | 2.5–7.5: 2/3, 10: 1/3, 15–25: 2/3, 30: 3/3, 40: 2/3, 50: 1/3, 60–120: 2/3 | CoreWeave 23/24, Crusoe 0/8, PrimaLabs 4/8, Together 0/1, BaseTen 0/1 | 2 |
| `openai/gpt-6.2-astra` | warm 2,367/2,370 | 25 min | 30 min | 32.5 min | 2.5–30: 3/3, 32.5–40: 0/3 | OpenAI 24/30 | – |
| `openai/gpt-6.2-sol` | warm 2,397/2,400 | 10 min | 30 min | 32.5 min | 2.5–30: 3/3, 32.5–40: 0/3 | OpenAI 24/30 | – |
| `particle-ai/particle-1` | warm 2,304/2,561 | none | 2.5 min | 5 min | 2.5: 3/3, 5: 2/3, 7.5: 1/3, 10–20: 2/3, 25: 0/3, 30: 0/2 | Particle AI 12/23 | – |
| `qwen/qwen3.8-flash` | warm 1,792/2,895 | 5 min | none | 2.5 min | 2.5–5: 0/3 | Alibaba 0/6 | – |
| `qwen/qwen3.8-flash` **5-minute marker** | warm 2,886/2,904 | – | excluded (2.5 min) | 5 min | 2.5: 3/3, 5: 1/3, 7.5–10: 0/3 | Alibaba 4/12 | – |
| `qwen/qwen3.8-max-0902` | cold 0/2,911 | 30 min | none | control | – | Alibaba | – |
| `qwen/qwen3.8-max-0902` (2nd control) | cold 0/2,925 | 30 min | none | control | – | Alibaba | – |
| `qwen/qwen3.8-max-0902` **5-minute marker** | warm 2,915/2,933 | – | excluded (2.5 min) | 5 min | 2.5: 3/3, 5: 2/3, 7.5–10: 0/3 | Alibaba 5/12 | – |
| `qwen/qwen3.8-omni-flash` | warm 1,792/2,917 | none | 2.5 min | 5 min | 2.5: 3/3, 5: 2/3, 7.5–10: 1/3, 15: 0/3, 20: 1/3, 25–30: 0/3 | Alibaba 8/24 | – |
| `qwen/qwen3.8-omni-flash` **5-minute marker** | warm 1,792/2,932 | – | excluded (2.5 min) | 5 min | 2.5: 3/3, 5–7.5: 1/3, 10: 0/3, 15: 2/3, 20–25: 0/3 | Alibaba 7/21 | – |
| `qwen/qwen4-max` | warm 2,816/2,896 | none | none | 2.5 min | 2.5: 1/3, 5: 3/3, 7.5: 1/3, 10: 2/3, 15: 3/3, 20: 1/3, 25–30: 2/3, 40–50: 0/3 | Alibaba 15/30 | – |
| `qwen/qwen4-max` **5-minute marker** | warm 2,914/2,932 | – | excluded (2.5 min) | 5 min | 2.5: 3/3, 5–7.5: 0/3 | Alibaba 3/9 | – |
| `reflection/beam-1.0-501b-a23b` | warm 2,752/2,795 | 5 min | none | 2.5 min | 2.5: 2/3, 5–7.5: 3/3, 10: 2/3, 15–30: 3/3, 40: 2/3, 50–120: 3/3 | CoreWeave 39/41, BaseTen 0/1 | – |
| `tencent/hy4-flash` | warm 2,560/2,672 | 5 min | none | 2.5 min | 2.5: 2/3, 5: 3/3, 7.5–15: 2/3, 20: 0/3, 25: 1/3, 30–40: 0/3 | Pearl Research 3/12, DeepInfra 6/10, Tencent 3/5 | – |
| `thinkingmachines/inkling-2-small` | warm 3,200/3,247 | none | 2.5 min | 5 min | 2.5: 3/3, 5: 0/3, 7.5–15: 2/3, 20: 1/3, 25: 2/3, 30: 0/3, 40–50: 1/3, 60–75: 0/3 | PrimeIntellect 10/30, Reka 3/3, Together 1/2, Modal 0/1 | – |
| `x-ai/grok-4.7` | warm 3,456/3,516 | 2.5 min | 2.5 min | 5 min | 2.5: 3/3, 5: 2/3, 7.5–10: 3/3, 15–20: 0/3 | xAI 11/18 | – |
| `xiaomi/mimo-v2.6-flash` | warm 2,816/2,832 | none | none | 2.5 min | 2.5–7.5: 1/3, 10: 2/3, 15–20: 0/3 | Inworld 5/18 | – |
| `xiaomi/mimo-v2.6-pro` | warm 2,816/2,821 | 10 min | 7.5 min | 10 min | 2.5–7.5: 3/3, 10: 2/3, 15: 3/3, 20: 2/3, 25: 3/3, 30–40: 0/3 | Inworld 16/22, DeepInfra 2/4, PrimaLabs 1/1 | – |
| `z-ai/glm-5.3` | warm 2,624/2,628 | 2.5 min | 5 min | 7.5 min | 2.5–5: 3/3, 7.5: 2/3, 10: 3/3, 15–20: 0/3 | Wafer 3/8, InferenceNet 2/2, Decart 2/2, Relace 1/1, Pearl Research 0/1, Reka 1/1, Cohere 1/1, Fireworks 1/1, Inceptron 0/1 | – |
| `z-ai/glm-5.3-prime` | warm 2,560/2,624 | 25 min | 120 min | – | 2.5–120: 3/3 | Alibaba 42/42 | – |
| `~deepseek/deepseek-flash-latest` | warm 7,680/7,985 | 2.5 min | excluded (2.5 min) | 5 min | 2.5: 3/3, 5: 2/3, 7.5–15: 3/3, 20–25: 2/3, 30: 3/3, 40: 2/3, 50: 3/3, 60: 2/3, 75: 3/3, 90–120: 1/3 | Perplexity 6/7, Morph 7/7, Particle AI 4/5, Cohere 4/5, Anyscale 2/3, CoreWeave 1/2, Fireworks 2/2, Krea 2/2, PrimeIntellect 2/2, Doubleword 1/1, Sail Research 1/1, Together 0/1, Pareto Inference 0/1, Wafer 0/1, DeepInfra 1/1, InferenceNet 0/1 | 3 |
| `~deepseek/deepseek-pro-latest` | warm 2,304/2,548 | none | 7.5 min | 10 min | 2.5–7.5: 3/3, 10: 2/3, 15: 0/3, 20: 1/3, 25: 3/3, 30: 1/3, 40–50: 0/3 | Inworld 11/15, Wafer 3/10, CoreWeave 0/3, Pearl Research 2/2 | – |

## How to read them

- **Three checks an age are few.** Many of these routes miss at random, so one miss moves "warm through" a long way.
  Reflection Beam hit 39 of 42 checks and is still "none", for one miss at 2.5 minutes.
- **A value holds for the companies that answered.** OpenRouter can send the next session to another one.
- **Cohere's cached counts prove nothing here.** On `deepseek-v4.1-flash-1017` and `~deepseek/deepseek-flash-latest` it
  answered 13 first requests and reported 12 as cached but for one token, although no prompt had been sent before. Its
  checks on those two models are therefore no evidence of a lifetime:
  - `deepseek-v4.1-flash-1017` is published, Cohere's checks included, because they change nothing: every check hit through
    7.5 minutes with or without them, and providers.dev, which pools the ages by hit rate, gives 30 minutes either way.
  - `~deepseek/deepseek-flash-latest` is `excluded`. Pooled by hit rate, Cohere's warm checks raise it from 15 minutes to 30.
    The run of 18 November stays the published one, at 15 minutes by that rule. In the new run every check hit through
    2.5 minutes, or through 15 without Cohere, whose miss at 5 minutes is the first.
  - `glm-5.3`: Cohere's one check (10 minutes, after the first miss) followed a first request with 0 cached tokens: a
    normal hit.
  - Modal answered one sample, on `inkling-2-small`: 0 cached tokens both times.
- **Qwen, with and without a marker.** Unmarked runs asked nothing about caching. Marked runs carry a 5-minute
  `cache_control` on the prefix and use the Messages format: in a trial of two requests each, Responses with the marker
  wrote and read 0 tokens, Messages wrote 2,945 and read them back. All four marked runs are `excluded`: providers.dev
  would file them as a "long" lifetime of their own instead of pooling them with the unmarked runs. The unmarked runs alone
  set the published lifetimes.
  - `qwen4-max`, `qwen3.8-flash`, `qwen3.8-max-0902`: marked, every first request wrote its prefix and every check hit at
    2.5 minutes; at 5 minutes, the lifetime asked, some missed. Unmarked, no request wrote anything and none held through
    2.5 minutes.
  - `qwen3.8-omni-flash`: the marker did nothing, 0 tokens written in 65 replies, so its 2.5 minutes say nothing about a
    5-minute cache. The unmarked run held as long.
- **Two cold controls, no lifetime.** `qwen3.8-max-0902` (unmarked) and `deepseek-v4-flash-vision-exp` read 0 cached tokens
  in two controls on 23 December, each a run of its own. That is no cache seen on this day, not a statement that the model
  does not cache: both cached in November.
- **Claude Opus 5.5** asked for 1 hour: 33 of 33 through 60 minutes, 0 of 6 at 65 and 75. It replaces
  `openrouter-direct/R1h`, the same request, which checked nothing between 30 and 65 minutes.
- **Particle 1** ended on its provider's HTTP 429 at 30 minutes. The first miss, at 5 minutes, came before that.

## Runs not kept here

The day had several passes. A restart on our side cut the first one short and stopped ten runs after 36 of their 42 checks.
They were repeated from the start, and the repeat is the run kept here, whatever it showed. The stopped runs gave:

| Model | Stopped run: warm through | Repeat |
|---|---|---|
| `~deepseek/deepseek-flash-latest` | 20 min | 2.5 min (excluded) |
| `deepseek/deepseek-v4-pro` | 5 min | 5 min |
| `deepseek/deepseek-v4.1-flash-1017` | 5 min | 7.5 min |
| `elorian/glimpse` | 25 min | 15 min |
| `meta/muse-ember` | 2.5 min | 25 min |
| `meta/muse-wonder` | 30 min | 20 min |
| `nvidia/nemotron-3.5-super-vl` | 50 min | none |
| `reflection/beam-1.0-501b-a23b` | 30 min | none |
| `z-ai/glm-5.3` | none | 5 min |
| `z-ai/glm-5.3-prime` | 75 min or more | 120 min |

The two are about two hours apart, which shows how far these values move between runs.

Four models had one cold control in the first pass and a warm one in the repeat: `qwen4-max`, `qwen3.8-flash`,
`ernie-light-dt-1.0-intl` and `granite-4.2-8b`. All four are published as "none" either way. One more try of
`deepseek-v4-flash-vision-exp` ended on an HTTP 429 at its control and measured nothing.

## Method

- Probe 0.3.7 (`src/cli.ts`), standard schedule: a control, then 2.5 minutes to 2 hours, stopping after two ages in a row
  without a hit; 32.5 or 65 minutes added around a documented 30 minutes or 1 hour. `--stop-on-refusal`, no retries.
- One `prompt_cache_key` per sample (Messages: `session_id`), a filler prefix of about 2,500 tokens, 8,000 for Gemini 3.8
  Flash and `~deepseek/deepseek-flash-latest`, 16 output tokens. A check is warm from 50 % of its prompt cached.
- No late check, no failed check. All of the day's replies together cost $8.17 by OpenRouter's own figures, the
  runs not kept here included; the replies of the runs here cost $6.83.

## Files

- `<label>-<start>.json` and `.md`: the probe's result, as written.
- `upstreams.jsonl`: one line per reply, with the company that answered, OpenRouter's attempts, tokens and cost, from
  `GET /api/v1/generation`. That endpoint refuses the ids of Messages replies, so those lines come from the reply itself;
  their ids are written as `sha12:` tags.
- Not here: console and usage logs, and the files of the runs not kept.
