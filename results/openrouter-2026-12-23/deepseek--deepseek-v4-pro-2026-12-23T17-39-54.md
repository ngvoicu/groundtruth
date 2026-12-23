# deepseek--deepseek-v4-pro

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `deepseek/deepseek-v4-pro`
- Started 2026-12-23T17:39:54.965Z, finished 2026-12-23T18:30:14.934Z · status **stopped-early**
- Probe 0.3.7 · run salt `80yf96e3` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 74 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×74
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2470 cached, re-send 2304/2470 → warm · cached share 93.3% · output tokens: priming 16, re-send 16

**Lifetime: 5m – 10m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 1 | 3 |
| 10m | 0 | 3 |
| 15m | 2 | 3 |
| 20m | 1 | 3 |
| 25m | 2 | 3 |
| 30m | 1 | 3 |
| 40m | 0 | 3 |
| 50m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "deepseek/deepseek-v4-pro",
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
  "prompt_cache_key": "groundtruth-80yf96e3-<sample>"
}
```
