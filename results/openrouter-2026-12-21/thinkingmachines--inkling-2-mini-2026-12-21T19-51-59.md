# thinkingmachines--inkling-2-mini

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `thinkingmachines/inkling-2-mini`
- Started 2026-12-21T19:51:59.749Z, finished 2026-12-21T20:02:08.965Z · status **stopped-early**
- Probe 0.3.5 · run salt `ta41whbh` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×56
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/3220 cached, re-send 3200/3220 → warm

**Lifetime: <2.5m – 7.5m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 2 | 3 |
| 5m | 2 | 3 |
| 7.5m | 0 | 3 |
| 10m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "thinkingmachines/inkling-2-mini",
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
  "prompt_cache_key": "groundtruth-ta41whbh-<sample>"
}
```
