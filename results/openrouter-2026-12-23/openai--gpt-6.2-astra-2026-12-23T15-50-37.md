# openai--gpt-6.2-astra

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `openai/gpt-6.2-astra`
- Started 2026-12-23T15:50:37.712Z, finished 2026-12-23T16:30:56.673Z · status **stopped-early**
- Probe 0.3.7 · run salt `c7ilytn5` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 77 · cap 93 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×77
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2370 cached, re-send 2367/2370 → warm · cached share 99.9% · output tokens: priming 5, re-send 5

**Lifetime: 30m – 32.5m**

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
| 32.5m | 0 | 3 |
| 40m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "openai/gpt-6.2-astra",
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
  "prompt_cache_key": "groundtruth-c7ilytn5-<sample>"
}
```
