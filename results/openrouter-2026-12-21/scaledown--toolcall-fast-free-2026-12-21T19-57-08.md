# scaledown--toolcall-fast-free

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `scaledown/toolcall-fast:free`
- Started 2026-12-21T19:57:08.152Z, finished 2026-12-21T19:57:08.281Z · status **failed** (HTTP 400: {"error":{"message":"The toolcall model requires a non-empty 'tools' array; it can only respond with a tool choice","code":400,"metadata":{"provider_name":"ScaleDown"}},"user_id":"(redacted)"})
- Probe 0.3.5 · run salt `pek0ufww` · 3 replicas per age · prompt_cache_key per sample
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)

**Lifetime: no checks**

| Age | Warm | Checks |
|---|---|---|

Request body (one sample):

```json
{
  "model": "scaledown/toolcall-fast:free",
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
  "prompt_cache_key": "groundtruth-pek0ufww-<sample>"
}
```
