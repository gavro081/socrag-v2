#!/usr/bin/env python3
"""Serve rag/frontend/ on http://localhost:8000 against the shared dev environment, so
frontend changes can be tried before they go to main. No packages needed beyond the
standard library and boto3.

    python scripts/frontend_local.py

- The page's files come straight from rag/frontend/, so reload the browser after an edit.
- /config.json (the Cognito sign-in settings) is fetched from the deployed dev site.
- /api/* is forwarded to the dev site, which forwards it to the real API. So sign-in, the
  allowlist, the agent and the quota are all the shared ones.

Sign-in works because the dev Cognito client allows http://localhost:8000/ as a callback.
"""
import sys
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "rag" / "frontend"
PORT = 8000  # must match LOCAL_FRONTEND_URL in infra/rag_app_stack.py
REGION = "eu-north-1"


def site_url() -> str:
    cfn = boto3.client("cloudformation", region_name=REGION)
    outputs = cfn.describe_stacks(StackName="RagAppStack-dev")["Stacks"][0]["Outputs"]
    return next(o["OutputValue"] for o in outputs if o["OutputKey"] == "SiteUrl").rstrip("/")


SITE = site_url()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FRONTEND), **kwargs)

    def do_GET(self):
        if self.path.split("?")[0] == "/config.json" or self.path.startswith("/api/"):
            return self._forward()
        return super().do_GET()

    def do_POST(self):
        self._forward_api()

    def do_DELETE(self):
        self._forward_api()

    def _forward_api(self):
        if self.path.startswith("/api/"):
            return self._forward()
        self.send_error(404)

    def _forward(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() in ("authorization", "content-type", "accept")}
        request = urllib.request.Request(SITE + self.path, data=body, headers=headers,
                                         method=self.command)
        try:
            with urllib.request.urlopen(request, timeout=35) as response:
                status, data, ctype = response.status, response.read(), response.headers.get("Content-Type")
        except urllib.error.HTTPError as exc:
            status, data, ctype = exc.code, exc.read(), exc.headers.get("Content-Type")
        self.send_response(status)
        self.send_header("Content-Type", ctype or "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def main() -> int:
    print(f"Serving {FRONTEND.relative_to(ROOT)} at http://localhost:{PORT}  (API and sign-in: {SITE})")
    ThreadingHTTPServer(("localhost", PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
