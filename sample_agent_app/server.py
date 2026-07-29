"""Lightweight Python Web Server for Enterprise AI Chat Web App.

Serves static files (index.html, style.css, app.js) and proxies API requests
to Model Router Gateway.

Usage:
    python3 sample_agent_app/server.py
"""

import http.server
import json
import os
import socketserver
import urllib.request
import urllib.error

PORT = int(os.environ.get("APP_PORT", "3000"))
GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://localhost:8080")
APP_DIR = os.path.dirname(os.path.abspath(__file__))


class CustomAppHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=APP_DIR, **kwargs)

    def do_POST(self):
        if self.path.startswith("/v1/chat/completions"):
            # Proxy request to Model Router Gateway
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)

            target_url = f"{GATEWAY_URL.rstrip('/')}/v1/chat/completions"
            headers = {
                "Content-Type": "application/json",
                "x-test-identity": "demo-user@nithin-usbaws-aiml-solns-demos.iam.gserviceaccount.com"
            }

            try:
                req = urllib.request.Request(
                    target_url,
                    data=body,
                    headers=headers,
                    method="POST"
                )
                with urllib.request.urlopen(req, timeout=25) as resp:
                    resp_data = resp.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resp_data)))
                    self.end_headers()
                    self.wfile.write(resp_data)
            except urllib.error.HTTPError as http_err:
                err_body = http_err.read()
                self.send_response(http_err.code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_body)))
                self.end_headers()
                self.wfile.write(err_body)
            except Exception as err:
                err_bytes = json.dumps({"error": str(err)}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_bytes)))
                self.end_headers()
                self.wfile.write(err_bytes)
        else:
            self.send_error(404, "Endpoint not found")

    def do_GET(self):
        if self.path == "/":
            self.path = "/index.html"
        return super().do_GET()


if __name__ == "__main__":
    print(f"Starting Enterprise AI Chat Server on http://0.0.0.0:{PORT}")
    print(f"Proxying requests to Model Router Gateway: {GATEWAY_URL}")
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("0.0.0.0", PORT), CustomAppHandler) as httpd:
        httpd.serve_forever()
