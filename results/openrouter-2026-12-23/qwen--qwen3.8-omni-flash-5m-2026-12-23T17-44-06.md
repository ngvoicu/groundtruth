# qwen--qwen3.8-omni-flash-5m

- Endpoint: `https://openrouter.ai/api/v1` · format `messages` · model `qwen/qwen3.8-omni-flash` · ttl `5m`
- Started 2026-12-23T17:44:06.303Z, finished 2026-12-23T18:09:30.879Z · status **stopped-early**
- Probe 0.3.7 · run salt `s9ceu0x8` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 65 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×65
- Request: `POST /messages` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id per-sample · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, anthropic-version `2023-06-01`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2932 cached, re-send 1792/2932 → warm · cached share 61.1% · output tokens: priming 13, re-send 13

**Lifetime: 2.5m – 10m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 1 | 3 |
| 7.5m | 1 | 3 |
| 10m | 0 | 3 |
| 15m | 2 | 3 |
| 20m | 0 | 3 |
| 25m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "qwen/qwen3.8-omni-flash",
  "max_tokens": 16,
  "stream": false,
  "system": [
    {
      "type": "text",
      "text": "<prefix: about 2500 tokens of words filler, one per sample>",
      "cache_control": {
        "type": "ephemeral",
        "ttl": "5m"
      }
    }
  ],
  "messages": [
    {
      "role": "user",
      "content": "Reply with the single word OK."
    }
  ],
  "session_id": "groundtruth-s9ceu0x8-<sample>"
}
```
