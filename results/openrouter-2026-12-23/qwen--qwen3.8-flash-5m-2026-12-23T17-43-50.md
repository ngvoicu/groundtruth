# qwen--qwen3.8-flash-5m

- Endpoint: `https://openrouter.ai/api/v1` · format `messages` · model `qwen/qwen3.8-flash` · ttl `5m`
- Started 2026-12-23T17:43:50.426Z, finished 2026-12-23T17:54:05.620Z · status **stopped-early**
- Probe 0.3.7 · run salt `2onyze7i` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 56 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×56
- Request: `POST /messages` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id per-sample · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, anthropic-version `2023-06-01`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2904 cached, re-send 2886/2904 → warm · cached share 99.4% · output tokens: priming 16, re-send 16

**Lifetime: 2.5m – 7.5m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 1 | 3 |
| 7.5m | 0 | 3 |
| 10m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "qwen/qwen3.8-flash",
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
  "session_id": "groundtruth-2onyze7i-<sample>"
}
```
