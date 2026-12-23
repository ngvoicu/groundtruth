# deepseek--deepseek-v4-flash-vision-exp

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `deepseek/deepseek-v4-flash-vision-exp`
- Started 2026-12-23T15:55:10.163Z, finished 2026-12-23T15:55:14.706Z · status **no-observable-cache** (an immediate re-send was not served from cache)
- Probe 0.3.7 · run salt `woq4pqk7` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 2 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×2
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2602 cached, re-send 0/2602 → cold · cached share 0.0% · output tokens: priming 16, re-send 16

**Lifetime: no checks**

| Age | Warm | Checks |
|---|---|---|

Request body (one sample):

```json
{
  "model": "deepseek/deepseek-v4-flash-vision-exp",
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
  "prompt_cache_key": "groundtruth-woq4pqk7-<sample>"
}
```
