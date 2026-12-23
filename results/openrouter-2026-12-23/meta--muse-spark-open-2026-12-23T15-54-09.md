# meta--muse-spark-open

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `meta/muse-spark-open`
- Started 2026-12-23T15:54:09.430Z, finished 2026-12-23T16:44:21.764Z · status **stopped-early**
- Probe 0.3.7 · run salt `xk8b16vc` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 74 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×74
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2767 cached, re-send 2752/2767 → warm · cached share 99.5% · output tokens: priming 16, re-send 16

**Lifetime: 30m – 40m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 3 | 3 |
| 15m | 3 | 3 |
| 20m | 3 | 3 |
| 25m | 3 | 3 |
| 30m | 3 | 3 |
| 40m | 0 | 3 |
| 50m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "meta/muse-spark-open",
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
  "prompt_cache_key": "groundtruth-xk8b16vc-<sample>"
}
```
