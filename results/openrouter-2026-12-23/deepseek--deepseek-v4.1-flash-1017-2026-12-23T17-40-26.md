# deepseek--deepseek-v4.1-flash-1017

- Endpoint: `https://openrouter.ai/api/v1` · format `responses` · model `deepseek/deepseek-v4.1-flash-1017`
- Started 2026-12-23T17:40:26.519Z, finished 2026-12-23T19:40:37.659Z · status **completed**
- Probe 0.3.7 · run salt `dtxk7byt` · 3 replicas per age · prompt_cache_key per sample
- POSTs sent 86 · cap 87 · refused before dispatch 0
- Reply headers (every answered request): x-cpa-auth-kind `(absent)` ×86
- Request: `POST /responses` · body extra none · prefix ~2500 tokens · max output 16 · stream off · session_id none · warm at 0.5 of the prompt cached
- Headers: content-type `application/json`, authorization (value not recorded), x-api-key (value not recorded)
- Control: prime 0/2496 cached, re-send 2432/2496 → warm · cached share 97.4% · output tokens: priming 13, re-send 3

**Lifetime: 7.5m – 1h**

| Age | Warm | Checks |
|---|---|---|
| 2.5m | 3 | 3 |
| 5m | 3 | 3 |
| 7.5m | 3 | 3 |
| 10m | 2 | 3 |
| 15m | 3 | 3 |
| 20m | 2 | 3 |
| 25m | 3 | 3 |
| 30m | 3 | 3 |
| 40m | 3 | 3 |
| 50m | 2 | 3 |
| 1h | 0 | 3 |
| 75m | 2 | 3 |
| 90m | 1 | 3 |
| 2h | 2 | 3 |

Request body (one sample):

```json
{
  "model": "deepseek/deepseek-v4.1-flash-1017",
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
  "prompt_cache_key": "groundtruth-dtxk7byt-<sample>"
}
```
