# minimax--minimax-m4

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `minimax/minimax-m4`
- Started 2026-12-21T19:55:07.927Z, finished 2026-12-21T20:15:19.273Z · status **stopped-early**
- Probe 0.3.5 · run salt `frswv5cj` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×62
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 128/2430 cached, re-send 2304/2430 → warm

**Lifetime: <2.5m – 7.5m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 2 | 3 |
| 5m | 2 | 3 |
| 7.5m | 0 | 3 |
| 10m | 1 | 3 |
| 15m | 0 | 3 |
| 20m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "minimax/minimax-m4",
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
  "prompt_cache_key": "groundtruth-frswv5cj-<sample>"
}
```
