# baidu--ernie-light-dt-1.0-intl

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `baidu/ernie-light-dt-1.0-intl`
- Started 2026-12-23T17:41:29.587Z, finished 2026-12-23T17:51:43.632Z · status **stopped-early**
- Probe 0.3.7 · run salt `3jdkvjrx` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 56 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×56
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2638 cached, re-send 2556/2638 → warm · cached share 96.9% · output tokens: priming 16, re-send 16

**Lifetime: <2.5m – 7.5m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 2 | 3 |
| 5m | 3 | 3 |
| 7.5m | 0 | 3 |
| 10m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "baidu/ernie-light-dt-1.0-intl",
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
  "prompt_cache_key": "groundtruth-3jdkvjrx-<sample>"
}
```
