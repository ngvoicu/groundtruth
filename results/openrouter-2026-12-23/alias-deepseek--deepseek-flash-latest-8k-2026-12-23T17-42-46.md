# alias-deepseek--deepseek-flash-latest-8k

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `~deepseek/deepseek-flash-latest`
- Started 2026-12-23T17:42:46.816Z, finished 2026-12-23T19:42:59.940Z · status **completed**
- Probe 0.3.7 · run salt `cd1ncufi` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 86 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×86
- Request: `POST /responses` · body extra none · prefix ~8000 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/7985 cached, re-send 7680/7985 → warm · cached share 96.2% · output tokens: priming 10, re-send 10

**Lifetime: ≥ 2h (never fully cold; warm through 2.5m)**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 2 | 3 |
| 7.5m | 3 | 3 |
| 10m | 3 | 3 |
| 15m | 3 | 3 |
| 20m | 2 | 3 |
| 25m | 2 | 3 |
| 30m | 3 | 3 |
| 40m | 2 | 3 |
| 50m | 3 | 3 |
| 1h | 2 | 3 |
| 75m | 3 | 3 |
| 90m | 1 | 3 |
| 2h | 1 | 3 |

Request body (one sample):

```json
{
  "model": "~deepseek/deepseek-flash-latest",
  "input": [
    {
      "role": "developer",
      "content": [
        {
          "type": "input_text",
          "text": "<prefix: about 8000 tokens of words filler, one per sample>"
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
  "prompt_cache_key": "groundtruth-cd1ncufi-<sample>"
}
```
