# z-ai--glm-5.3

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `z-ai/glm-5.3`
- Started 2026-12-23T17:40:42.207Z, finished 2026-12-23T18:00:52.031Z · status **stopped-early**
- Probe 0.3.7 · run salt `j6bfgyzu` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 62 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×62
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2628 cached, re-send 2624/2628 → warm · cached share 99.9% · output tokens: priming 14, re-send 16

**Lifetime: 5m – 15m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 2 | 3 |
| 10m | 3 | 3 |
| 15m | 0 | 3 |
| 20m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "z-ai/glm-5.3",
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
  "prompt_cache_key": "groundtruth-j6bfgyzu-<sample>"
}
```
