# xiaomi--mimo-v2.6-pro

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `xiaomi/mimo-v2.6-pro`
- Started 2026-12-23T15:52:23.393Z, finished 2026-12-23T16:32:34.384Z · status **stopped-early**
- Probe 0.3.7 · run salt `oxe1t1pe` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 71 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×71
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2821 cached, re-send 2816/2821 → warm · cached share 99.8% · output tokens: priming 6, re-send 5

**Lifetime: 7.5m – 30m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 2 | 3 |
| 15m | 3 | 3 |
| 20m | 2 | 3 |
| 25m | 3 | 3 |
| 30m | 0 | 3 |
| 40m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "xiaomi/mimo-v2.6-pro",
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
  "prompt_cache_key": "groundtruth-oxe1t1pe-<sample>"
}
```
