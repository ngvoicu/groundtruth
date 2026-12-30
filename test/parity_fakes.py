"""What cache parity's tests share: a Provimux request log as the gateway writes it."""
import json


def http_log(sid, attempts, text=None, t="2026-11-29T16:00:00+02:00"):
    """A Provimux request log of one client request whose upstream was tried `attempts` times, in pinned Provimux's
    order (request_logger_format.go): every attempt's request, then the errors, then every attempt's answer."""
    body = {"model": "gpt-6.2-sol", "input": [{"role": "user", "content": [{"type": "input_text",
                                                                           "text": text or f"probe {sid}"}]}],
            "prompt_cache_key": sid}
    out = (f"=== REQUEST INFO ===\nURL: /v1/responses\nUpstream Transport: http\nTimestamp: {t}\n\n"
           f"=== HEADERS ===\nSession-Id: {sid}\n\n=== REQUEST BODY ===\n{json.dumps(body)}\n\n")
    for n in range(1, attempts + 1):
        out += (f"=== API REQUEST {n} ===\nUpstream URL: https://chatgpt.com/backend-api/codex/responses\n\nHeaders:\n"
                f"Session-Id: {sid}\n\nBody:\n{json.dumps(body)}\n\n")
    for n in range(1, attempts):
        out += "=== API ERROR RESPONSE ===\nHTTP Status: 502\nupstream reset\n\n"
    for n in range(1, attempts + 1):
        if n < attempts:
            out += f"=== API RESPONSE {n} ===\nStatus: 502\nHeaders:\n\nBody:\n{{\"error\": \"reset\"}}\n\n"
        else:
            done = {"type": "response.completed", "response": {"id": "resp_x", "model": "gpt-6.2-sol", "usage": {
                "input_tokens": 100, "input_tokens_details": {"cached_tokens": 0}}}}
            out += f"=== API RESPONSE {n} ===\nStatus: 200\nHeaders:\n\nBody:\ndata: {json.dumps(done)}\n\n"
    return out + "=== RESPONSE ===\nStatus: 200\n\nHeaders:\nX-Provimux-Account: a.standin1\n"
