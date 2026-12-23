# mistralai--mistral-large-4-0

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `mistralai/mistral-large-4-0`
- Started 2026-12-23T15:52:08.215Z, finished 2026-12-23T16:17:26.158Z · status **stopped-early**
- Probe 0.3.7 · run salt `j6p6kios` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 65 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×65
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2742 cached, re-send 2560/2742 → warm · cached share 93.4% · output tokens: priming 16, re-send 16

**Lifetime: 5m – 7.5m**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 0 | 3 |
| 10m | 1 | 3 |
| 15m | 1 | 3 |
| 20m | 0 | 3 |
| 25m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "mistralai/mistral-large-4-0",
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
  "prompt_cache_key": "groundtruth-j6p6kios-<sample>"
}
```
