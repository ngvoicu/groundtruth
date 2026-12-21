# meta--muse-glimmer-1.5

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `meta/muse-glimmer-1.5`
- Started 2026-12-21T19:52:50.905Z, finished 2026-12-21T20:43:04.114Z · status **stopped-early**
- Probe 0.3.5 · run salt `ias05xsk` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×74
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2747 cached, re-send 2688/2747 → warm

**Lifetime: 5m – 40m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 2 | 3 |
| 10m | 3 | 3 |
| 15m | 3 | 3 |
| 20m | 3 | 3 |
| 25m | 3 | 3 |
| 30m | 2 | 3 |
| 40m | 0 | 3 |
| 50m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "meta/muse-glimmer-1.5",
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
  "prompt_cache_key": "groundtruth-ias05xsk-<sample>"
}
```
