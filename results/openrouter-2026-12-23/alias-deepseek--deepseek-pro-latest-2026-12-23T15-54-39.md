# alias-deepseek--deepseek-pro-latest

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `~deepseek/deepseek-pro-latest`
- Started 2026-12-23T15:54:39.713Z, finished 2026-12-23T16:44:50.868Z · status **stopped-early**
- Probe 0.3.7 · run salt `u38gw8mr` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 74 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×74
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2548 cached, re-send 2304/2548 → warm · cached share 90.4% · output tokens: priming 2, re-send 2

**Lifetime: 7.5m – 15m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 2 | 3 |
| 15m | 0 | 3 |
| 20m | 1 | 3 |
| 25m | 3 | 3 |
| 30m | 1 | 3 |
| 40m | 0 | 3 |
| 50m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "~deepseek/deepseek-pro-latest",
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
  "prompt_cache_key": "groundtruth-u38gw8mr-<sample>"
}
```
