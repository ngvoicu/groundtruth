# nvidia--nemotron-3.5-super-vl

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `nvidia/nemotron-3.5-super-vl`
- Started 2026-12-23T17:40:10.711Z, finished 2026-12-23T19:40:20.441Z · status **completed**
- Probe 0.3.7 · run salt `ycpbttwu` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 86 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×86
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2843 cached, re-send 2816/2843 → warm · cached share 99.1% · output tokens: priming 16, re-send 13

**Lifetime: ≥ 2h (never fully cold; warm through <2.5m)**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 2 | 3 |
| 5m | 2 | 3 |
| 7.5m | 2 | 3 |
| 10m | 1 | 3 |
| 15m | 2 | 3 |
| 20m | 2 | 3 |
| 25m | 2 | 3 |
| 30m | 3 | 3 |
| 40m | 2 | 3 |
| 50m | 1 | 3 |
| 1h | 2 | 3 |
| 75m | 2 | 3 |
| 90m | 2 | 3 |
| 2h | 2 | 3 |

Request body (one sample):

```json
{
  "model": "nvidia/nemotron-3.5-super-vl",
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
  "prompt_cache_key": "groundtruth-ycpbttwu-<sample>"
}
```
