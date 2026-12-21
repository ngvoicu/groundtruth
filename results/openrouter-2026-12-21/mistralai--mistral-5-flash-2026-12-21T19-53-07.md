# mistralai--mistral-5-flash

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `mistralai/mistral-5-flash`
- Started 2026-12-21T19:53:07.962Z, finished 2026-12-21T20:18:18.592Z · status **stopped-early**
- Probe 0.3.5 · run salt `gc9teji3` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×65
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2708 cached, re-send 2560/2708 → warm

**Lifetime: <2.5m – 5m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 2 | 3 |
| 5m | 0 | 3 |
| 7.5m | 3 | 3 |
| 10m | 1 | 3 |
| 15m | 2 | 3 |
| 20m | 0 | 3 |
| 25m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "mistralai/mistral-5-flash",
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
  "prompt_cache_key": "groundtruth-gc9teji3-<sample>"
}
```
