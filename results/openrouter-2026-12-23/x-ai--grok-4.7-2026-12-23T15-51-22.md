# x-ai--grok-4.7

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `x-ai/grok-4.7`
- Started 2026-12-23T15:51:22.948Z, finished 2026-12-23T16:11:53.112Z · status **stopped-early**
- Probe 0.3.7 · run salt `ptc6b8fa` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 62 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×62
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 1152/3516 cached, re-send 3456/3516 → warm · cached share 98.3% · output tokens: priming 31, re-send 46

**Lifetime: 2.5m – 15m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 2 | 3 |
| 7.5m | 3 | 3 |
| 10m | 3 | 3 |
| 15m | 0 | 3 |
| 20m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "x-ai/grok-4.7",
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
  "prompt_cache_key": "groundtruth-ptc6b8fa-<sample>"
}
```
