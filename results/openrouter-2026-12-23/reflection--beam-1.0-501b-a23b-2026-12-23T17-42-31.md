# reflection--beam-1.0-501b-a23b

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `reflection/beam-1.0-501b-a23b`
- Started 2026-12-23T17:42:31.871Z, finished 2026-12-23T19:42:42.100Z · status **completed**
- Probe 0.3.7 · run salt `0xoeqmcj` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 86 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×86
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2795 cached, re-send 2752/2795 → warm · cached share 98.5% · output tokens: priming 16, re-send 16

**Lifetime: ≥ 2h (never fully cold; warm through <2.5m)**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 2 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 2 | 3 |
| 15m | 3 | 3 |
| 20m | 3 | 3 |
| 25m | 3 | 3 |
| 30m | 3 | 3 |
| 40m | 2 | 3 |
| 50m | 3 | 3 |
| 1h | 3 | 3 |
| 75m | 3 | 3 |
| 90m | 3 | 3 |
| 2h | 3 | 3 |

Request body (one sample):

```json
{
  "model": "reflection/beam-1.0-501b-a23b",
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
  "prompt_cache_key": "groundtruth-0xoeqmcj-<sample>"
}
```
