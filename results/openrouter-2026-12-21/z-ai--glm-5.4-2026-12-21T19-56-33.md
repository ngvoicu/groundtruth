# z-ai--glm-5.4

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `z-ai/glm-5.4`
- Started 2026-12-21T19:56:33.732Z, finished 2026-12-21T21:11:47.157Z · status **stopped-early**
- Probe 0.3.5 · run salt `f65io68u` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×80
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2643 cached, re-send 2624/2643 → warm

**Lifetime: 7.5m – 1h**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 2 | 3 |
| 15m | 3 | 3 |
| 20m | 3 | 3 |
| 25m | 2 | 3 |
| 30m | 1 | 3 |
| 40m | 2 | 3 |
| 50m | 1 | 3 |
| 1h | 0 | 3 |
| 75m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "z-ai/glm-5.4",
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
  "prompt_cache_key": "groundtruth-f65io68u-<sample>"
}
```
