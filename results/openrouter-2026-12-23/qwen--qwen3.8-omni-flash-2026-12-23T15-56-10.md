# qwen--qwen3.8-omni-flash

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `qwen/qwen3.8-omni-flash`
- Started 2026-12-23T15:56:10.854Z, finished 2026-12-23T16:26:30.126Z · status **stopped-early**
- Probe 0.3.7 · run salt `8b4t4ghe` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 68 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×68
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2917 cached, re-send 1792/2917 → warm · cached share 61.4% · output tokens: priming 13, re-send 13

**Lifetime: 2.5m – 15m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 2 | 3 |
| 7.5m | 1 | 3 |
| 10m | 1 | 3 |
| 15m | 0 | 3 |
| 20m | 1 | 3 |
| 25m | 0 | 3 |
| 30m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "qwen/qwen3.8-omni-flash",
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
  "prompt_cache_key": "groundtruth-8b4t4ghe-<sample>"
}
```
