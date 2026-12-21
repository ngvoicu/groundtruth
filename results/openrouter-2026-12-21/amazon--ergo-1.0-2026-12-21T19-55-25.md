# amazon--ergo-1.0

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `amazon/ergo-1.0`
- Started 2026-12-21T19:55:25.160Z, finished 2026-12-21T21:55:36.495Z · status **completed**
- Probe 0.3.5 · run salt `sk6f8acc` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×86
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2385 cached, re-send 2368/2385 → warm

**Lifetime: 25m – 40m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 3 | 3 |
| 15m | 3 | 3 |
| 20m | 3 | 3 |
| 25m | 3 | 3 |
| 30m | 2 | 3 |
| 40m | 0 | 3 |
| 50m | 1 | 3 |
| 1h | 0 | 3 |
| 75m | 2 | 3 |
| 90m | 1 | 3 |
| 2h | 0 | 3 |

Request body (one sample):

```json
{
  "model": "amazon/ergo-1.0",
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
  "prompt_cache_key": "groundtruth-sk6f8acc-<sample>"
}
```
