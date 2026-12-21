# recursive--flint-v1.1-free

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `recursive/flint-v1.1:free`
- Started 2026-12-21T19:57:25.392Z, finished 2026-12-21T20:03:47.622Z · status **stopped-early**
- Probe 0.3.5 · run salt `ubwyspzf` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×53
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2215 cached, re-send 2176/2215 → warm

**Lifetime: <2.5m – 2.5m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 0 | 3 |
| 5m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "recursive/flint-v1.1:free",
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
  "prompt_cache_key": "groundtruth-ubwyspzf-<sample>"
}
```
