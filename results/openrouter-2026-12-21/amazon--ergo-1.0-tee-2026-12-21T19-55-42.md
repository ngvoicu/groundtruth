# amazon--ergo-1.0-tee

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `amazon/ergo-1.0:tee`
- Started 2026-12-21T19:55:42.290Z, finished 2026-12-21T19:55:48.330Z · status **no-observable-cache** (an immediate re-send was not served from cache)
- Probe 0.3.5 · run salt `cmi2zfr1` · 3 replicas per age · prompt_cache_key per sample
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×2
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2390 cached, re-send 0/2390 → cold

**Lifetime: no checks**

| Age | Warm | Checks |
|---|---|---|

Request body (one sample):

```json
{
  "model": "amazon/ergo-1.0:tee",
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
  "prompt_cache_key": "groundtruth-cmi2zfr1-<sample>"
}
```
