# elorian--glimpse

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `elorian/glimpse`
- Started 2026-12-23T17:41:45.630Z, finished 2026-12-23T18:11:56.973Z · status **stopped-early**
- Probe 0.3.7 · run salt `jwpp60f2` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 68 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×68
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/3091 cached, re-send 1600/3091 → warm · cached share 51.8% · output tokens: priming 16, re-send 16

**Lifetime: 15m – 25m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 3 | 3 |
| 15m | 3 | 3 |
| 20m | 1 | 3 |
| 25m | 0 | 3 |
| 30m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "elorian/glimpse",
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
  "prompt_cache_key": "groundtruth-jwpp60f2-<sample>"
}
```
