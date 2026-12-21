# deepseek--deepseek-v4.1-flash-1214

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `deepseek/deepseek-v4.1-flash-1214`
- Started 2026-12-21T19:53:42.321Z, finished 2026-12-21T21:53:56.454Z · status **completed**
- Probe 0.3.5 · run salt `pd32x6zz` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×86
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2478 cached, re-send 2432/2478 → warm

**Lifetime: <2.5m – 75m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 2 | 3 |
| 5m | 2 | 3 |
| 7.5m | 2 | 3 |
| 10m | 1 | 3 |
| 15m | 2 | 3 |
| 20m | 1 | 3 |
| 25m | 3 | 3 |
| 30m | 3 | 3 |
| 40m | 3 | 3 |
| 50m | 2 | 3 |
| 1h | 1 | 3 |
| 75m | 0 | 3 |
| 90m | 1 | 3 |
| 2h | 1 | 3 |

Request body (one sample):

```json
{
  "model": "deepseek/deepseek-v4.1-flash-1214",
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
  "prompt_cache_key": "groundtruth-pd32x6zz-<sample>"
}
```
