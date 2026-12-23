# thinkingmachines--inkling-2-small

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `thinkingmachines/inkling-2-small`
- Started 2026-12-23T15:55:55.673Z, finished 2026-12-23T17:11:06.973Z · status **stopped-early**
- Probe 0.3.7 · run salt `jq67w03t` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 80 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×80
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/3247 cached, re-send 3200/3247 → warm · cached share 98.6% · output tokens: priming 16, re-send 16

**Lifetime: 2.5m – 5m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 0 | 3 |
| 7.5m | 2 | 3 |
| 10m | 2 | 3 |
| 15m | 2 | 3 |
| 20m | 1 | 3 |
| 25m | 2 | 3 |
| 30m | 0 | 3 |
| 40m | 1 | 3 |
| 50m | 1 | 3 |
| 1h | 0 | 3 |
| 75m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "thinkingmachines/inkling-2-small",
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
  "prompt_cache_key": "groundtruth-jq67w03t-<sample>"
}
```
