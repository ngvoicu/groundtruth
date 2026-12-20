"""Private local Gemini fixture. Serve model metadata and relay inference to the real sandboxed gateway."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
import json
import shutil
import urllib.request

import ports


def google_stub(model, posts):
    snapshot = {"contract_version": 3, "dataset_version": "local",
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")}
    source = {"source": "providers.dev", "date": snapshot["generated_at"][:10]}
    reading = {"model": model, "name": model, "access": "api", "modalities": {"input": ["text"], "output": ["text"]},
               "limits": {"input_window": dict(source, value=160000), "max_output": dict(source, value=2000)},
               "effort_levels": ["low"], "apis": ["responses"],
               "price": dict(source, billing=[{"when": {}, "value": "per_use"}])}

    class Google(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            # Real discovery, with a fixture entry and readings for the non-official loopback host.
            if self.path in ("/v1/models", "/v1/models?client_version=pi"):
                with self.forward() as response:
                    body = json.load(response)
                if body.get("gateway_protocol") == 3:
                    body["data"][0]["accounts"][0]["forecast"]["expected"] = f"google/{model}"
            elif self.path == "/v1/provimux/readings/v3/meta":
                body = dict(snapshot, directory={"providers": ["google"], "pi_routes": []})
            elif self.path == "/v1/provimux/readings/v3/readings/google":
                body = {"meta": snapshot, "data": {"provider": "google", "readings": [reading]}}
            else:
                posts.append(False)
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def forward(self, body=None):
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() not in ("host", "connection", "accept-encoding", "content-length")}
            path = self.path if body is None else self.server.responses_path or self.path
            request = urllib.request.Request(self.server.gateway + path, data=body, headers=headers)
            return ports.open_url(request, timeout=15)

        def do_POST(self):
            if self.path in ("/backend-api/codex/responses", "/v1/responses"):
                # Forward Pi's original body (possibly compressed) and the real receipt bytes unchanged.
                with self.forward(self.rfile.read(int(self.headers["Content-Length"]))) as response:
                    self.send_response(response.status)
                    for key, value in response.headers.items():
                        if key.lower() not in ("connection", "transfer-encoding", "content-length"):
                            self.send_header(key, value)
                    self.end_headers()
                    shutil.copyfileobj(response, self.wfile)
                return
            posts.append(False)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if (self.path != f"/v1beta/models/{model}:streamGenerateContent?alt=sse"
                    or self.headers.get_content_type() != "application/json"
                    or body.get("generationConfig", {}).get("thinkingConfig", {}).get("thinkingLevel", "").upper() != "LOW"):
                self.send_error(400)
                return
            posts[-1] = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.end_headers()
            for text in ("O", "K"):
                candidate = {"content": {"role": "model", "parts": [{"text": text}]}}
                chunk = {"modelVersion": model, "candidates": [candidate]}
                if text == "K":
                    candidate["finishReason"] = "STOP"
                    chunk["usageMetadata"] = {"promptTokenCount": 120, "cachedContentTokenCount": 80,
                                              "candidatesTokenCount": 2, "thoughtsTokenCount": 4,
                                              "totalTokenCount": 126}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())

    return Google
