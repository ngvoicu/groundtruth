# meta--muse-wonder

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `meta/muse-wonder`
- Started 2026-12-23T17:40:57.964Z, finished 2026-12-23T19:41:17.238Z · status **completed**
- Probe 0.3.7 · run salt `axsgy1jh` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 86 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×86
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2619 cached, re-send 2548/2619 → warm · cached share 97.3% · output tokens: priming 16, re-send 16

**Lifetime: 20m – 2h**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 3 | 3 |
| 15m | 3 | 3 |
| 20m | 3 | 3 |
| 25m | 2 | 3 |
| 30m | 3 | 3 |
| 40m | 3 | 3 |
| 50m | 3 | 3 |
| 1h | 3 | 3 |
| 75m | 2 | 3 |
| 90m | 1 | 3 |
| 2h | 0 | 3 |

Request body (one sample):

```json
{
  "model": "meta/muse-wonder",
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
  "prompt_cache_key": "groundtruth-axsgy1jh-<sample>"
}
```
