# anthropic--claude-opus-5.5-1h

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `anthropic/claude-opus-5.5`
- Started 2026-12-23T17:39:23.484Z, finished 2026-12-23T18:54:50.056Z · status **stopped-early**
- Probe 0.3.7 · run salt `9g6duucw` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 86 · cap 93 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×86
- Request: `POST /responses` · body extra `{"cache_control":{"type":"ephemeral","ttl":"1h"}}` · prefix ~2500 tokens · max output 16 · stream off · session_id per-sample · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/4305 cached, re-send 4301/4305 → warm · cached share 99.9% · output tokens: priming 4, re-send 4

**Lifetime: 1h – 65m**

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
| 40m | 3 | 3 |
| 50m | 3 | 3 |
| 1h | 3 | 3 |
| 65m | 0 | 3 |
| 75m | 0 | 3 |

Request body (one sample):

```json
{
  "model": "anthropic/claude-opus-5.5",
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
  "prompt_cache_key": "groundtruth-9g6duucw-<sample>",
  "session_id": "groundtruth-9g6duucw-<sample>",
  "cache_control": {
    "type": "ephemeral",
    "ttl": "1h"
  }
}
```
