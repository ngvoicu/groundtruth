# particle-ai--particle-1

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `particle-ai/particle-1`
- Started 2026-12-23T15:57:26.861Z, finished 2026-12-23T16:27:34.715Z · status **failed** (quota or rate refusal, not retried: HTTP 429: {"error":{"message":"Provider returned error","code":429,"metadata":{"raw":"particle-ai/particle-1 is temporarily rate-limited upstream. Please retry shortly, or add your own provider key to use your own limits: https://openrouter.ai/workspaces/default/byok","provider_name":"Particle AI","is_byok":f)
- Probe 0.3.7 · run salt `4fmxwut8` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 68 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×67
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2561 cached, re-send 2304/2561 → warm · cached share 90.0% · output tokens: priming 13, re-send 3

**Lifetime: 2.5m – 25m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 2 | 3 |
| 7.5m | 1 | 3 |
| 10m | 2 | 3 |
| 15m | 2 | 3 |
| 20m | 2 | 3 |
| 25m | 0 | 3 |
| 30m | 0 | 2 |

Request body (one sample):

```json
{
  "model": "particle-ai/particle-1",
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
  "prompt_cache_key": "groundtruth-4fmxwut8-<sample>"
}
```
