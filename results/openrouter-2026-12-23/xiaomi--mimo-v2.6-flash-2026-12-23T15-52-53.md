# xiaomi--mimo-v2.6-flash

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `xiaomi/mimo-v2.6-flash`
- Started 2026-12-23T15:52:53.712Z, finished 2026-12-23T16:13:02.849Z · status **stopped-early**
- Probe 0.3.7 · run salt `ym4l91r6` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 62 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×62
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2832 cached, re-send 2816/2832 → warm · cached share 99.4% · output tokens: priming 14, re-send 15

**Lifetime: <2.5m – 15m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 1 | 3 |
| 5m | 1 | 3 |
| 7.5m | 1 | 3 |
| 10m | 2 | 3 |
| 15m | 0 | 3 |
| 20m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "xiaomi/mimo-v2.6-flash",
  "input": [
    {
      "role": "developer",
      "content": [
        {
          "type": "input_text",
          "text": "<prefix: about 2500 tokens of words filler, one per sample>"
        }
      ]
    },
    {
      "role": "user",
      "content": [
        {
          "type": "input_text",
          "text": "Reply with the single word OK."
        }
      ]
    }
  ],
  "max_output_tokens": 16,
  "store": false,
  "stream": false,
  "prompt_cache_key": "groundtruth-ym4l91r6-<sample>"
}
```
