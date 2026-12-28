#!/usr/bin/env python3
"""Local browser preview server for SocRAG (no deployment, no live S3/DynamoDB writes).

Serves the real frontend (`rag/frontend/`) on http://127.0.0.1:8787, auto-signs you
in as a local staff user, runs the real local `rag/agent/agent.py` against the dev
Bedrock Knowledge Base, and runs the real PDF/PPTX/metadata pipeline for `/upload.html`
into `.local-uploads/` (without modifying live S3 or triggering a live KB sync).

Usage:
    source .venv/bin/activate
    python scripts/dev_server.py
    # Then open http://127.0.0.1:8787  (and http://127.0.0.1:8787/upload.html)
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urlparse

import boto3

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "rag" / "frontend"
LOCAL_UPLOADS = ROOT / ".local-uploads"
REGION = "eu-north-1"
DEFAULT_MODEL = "eu.anthropic.claude-haiku-4-5-20251001-v1:0"

sys.path.insert(0, str(ROOT / "rag" / "agent"))
sys.path.insert(0, str(ROOT / "rag" / "docs_lambda"))


def _resolve_kb_id(explicit: str | None) -> str:
    if explicit:
        return explicit
    if os.environ.get("KNOWLEDGE_BASE_ID"):
        return os.environ["KNOWLEDGE_BASE_ID"]
    cf = boto3.client("cloudformation", region_name=REGION)
    outputs = cf.describe_stacks(StackName="RagKbStack-dev")["Stacks"][0]["Outputs"]
    return {o["OutputKey"]: o["OutputValue"] for o in outputs}["KnowledgeBaseId"]


def _make_local_jwt() -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps({
        "sub": "local-dev-user",
        "email": "local-dev@finki.ukim.mk",
        "name": "Local Dev (Staff)",
        "cognito:groups": ["staff"],
        "exp": int(time.time()) + 86400,
    }).encode()).decode().rstrip("=")
    return f"{header}.{payload}."


# In-memory store for conversations, messages, and feedback.
CONVERSATIONS: dict[str, dict] = {}
MESSAGES: dict[str, list[dict]] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _handle_upload(data: dict, model_id: str) -> tuple[int, dict]:
    import document_processor as docs_handler  # noqa: PLC0415

    filename = data.get("filename") or ""
    if not re.fullmatch(r"[^/\\:\x00-\x1f\x7f]+\.(md|txt|pdf|pptx)", filename, re.I):
        return 400, {"error": "Unsupported filename. Use .md, .txt, .pdf, or .pptx."}
    ext = Path(filename).suffix.lower()
    out_filename = filename if ext == ".md" else f"{Path(filename).stem}.md"
    doc_type = data.get("doc_type") or "administrative"
    if doc_type not in {"administrative", "educational"}:
        return 400, {"error": "Invalid doc_type."}
    user_title = " ".join(str(data.get("title") or "").split()).strip()
    user_url = str(data.get("authority_url") or "").strip()
    if user_url and not re.match(r"^https://\S+$", user_url):
        return 400, {"error": "Source URL must start with https://"}
    auto_metadata = bool(data.get("auto_metadata"))

    if ext in {".pdf", ".pptx"}:
        raw = base64.b64decode(data.get("content_base64") or "")
        if not raw:
            return 400, {"error": "Empty file."}
        original_bytes = raw
        body, sample = (
            docs_handler._extract_pdf_bytes(raw)
            if ext == ".pdf"
            else docs_handler._extract_pptx_bytes(raw)
        )
        if not body:
            return 400, {"error": "No extractable text found (images/diagrams are skipped)."}
        header_str = ""
    else:
        raw_text = str(data.get("content") or "")
        if not raw_text.strip():
            return 400, {"error": "Empty document."}
        original_bytes = raw_text.encode("utf-8")
        match = docs_handler.HEADER.match(raw_text) if ext == ".md" else None
        header_str = match.group(1) if match else ""
        body = raw_text[match.end():].strip() if match else raw_text.strip()
        sample = body[:6000]

    attrs = docs_handler.attributes_for(out_filename, header_str)
    had_title = bool(header_str and "title:" in header_str)
    if auto_metadata and not header_str:
        os.environ["MODEL_ID"] = model_id
        os.environ["REGION"] = REGION
        drafted = docs_handler._draft_metadata(filename, sample)
        docs_handler._apply_draft(attrs, drafted, had_header_title=False)
    if user_title:
        attrs["title"] = user_title
    elif not had_title and attrs.get("title") == Path(out_filename).stem:
        attrs["title"] = Path(out_filename).stem.replace("-", " ").replace("_", " ").strip()
    if user_url:
        attrs["source_url"] = user_url
    elif "source_url" not in attrs:
        attrs["source_url"] = f"/api/docs/download?file={quote(f'staff-{filename}', safe='')}"
    attrs["doc_type"] = doc_type

    LOCAL_UPLOADS.mkdir(parents=True, exist_ok=True)
    (LOCAL_UPLOADS / "originals").mkdir(parents=True, exist_ok=True)
    stem = f"staff-{out_filename}"
    (LOCAL_UPLOADS / stem).write_text(body + "\n", encoding="utf-8")
    (LOCAL_UPLOADS / f"{stem}.metadata.json").write_text(
        json.dumps({"metadataAttributes": attrs}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (LOCAL_UPLOADS / "originals" / f"staff-{filename}").write_bytes(original_bytes)
    print(f"[local upload] wrote .local-uploads/{stem} ({len(body)} chars), attrs={attrs}")
    return 200, {
        "filename": out_filename,
        "title": attrs.get("title", out_filename),
        "doc_type": doc_type,
        "sync_status": "local_preview_only (saved to .local-uploads/, not live S3)",
    }


def make_handler(agent_mod, model_id: str):
    local_jwt = _make_local_jwt()

    class DevHandler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, content_type: str):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: dict):
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json")

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self):
            path = urlparse(self.path).path
            if path in {"/", "/index.html"}:
                self._send(200, (FRONTEND / "index.html").read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/upload.html":
                self._send(200, (FRONTEND / "upload.html").read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/shared.css":
                self._send(200, (FRONTEND / "shared.css").read_bytes(), "text/css; charset=utf-8")
                return
            if path == "/config.json":
                self._send_json(200, {"authDomain": "", "clientId": "local-dev"})
                return
            if path == "/session.js":
                base = (FRONTEND / "session.js").read_text(encoding="utf-8")
                seed = (
                    f'\nif (!store.get("id-token")) {{\n'
                    f'  store.set("id-token", {json.dumps(local_jwt)});\n'
                    f'  store.set("access-token", {json.dumps(local_jwt)});\n'
                    f'}}\n'
                )
                self._send(200, (base + seed).encode("utf-8"), "application/javascript; charset=utf-8")
                return
            if path == "/api/docs/download":
                name = (parse_qs(urlparse(self.path).query).get("file") or [""])[0]
                target = LOCAL_UPLOADS / "originals" / name
                if not name or "/" in name or "\\" in name or not target.is_file():
                    self._send_json(404, {"error": "Document not found."})
                    return
                self._send_json(200, {"url": f"/local-originals/{quote(name, safe='')}"})
                return
            if path.startswith("/local-originals/"):
                name = unquote(path.removeprefix("/local-originals/"))
                target = LOCAL_UPLOADS / "originals" / name
                if not name or "/" in name or "\\" in name or not target.is_file():
                    self._send(404, b"Not found", "text/plain")
                    return
                import document_processor as docs_handler  # noqa: PLC0415
                ctype = docs_handler.CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
                self._send(200, target.read_bytes(), ctype)
                return
            if path == "/api/conversations":
                items = sorted(CONVERSATIONS.values(), key=lambda c: c["updated_at"], reverse=True)
                self._send_json(200, {"conversations": items})
                return
            m = re.fullmatch(r"/api/conversations/([^/]+)", path)
            if m:
                cid = m.group(1)
                if cid not in CONVERSATIONS:
                    self._send_json(404, {"error": "Conversation not found."})
                    return
                self._send_json(200, {
                    "conversation": CONVERSATIONS[cid],
                    "messages": MESSAGES.get(cid, []),
                })
                return
            self._send(404, b"Not found", "text/plain")

        def do_DELETE(self):
            path = urlparse(self.path).path
            m = re.fullmatch(r"/api/conversations/([^/]+)", path)
            if m:
                cid = m.group(1)
                CONVERSATIONS.pop(cid, None)
                MESSAGES.pop(cid, None)
                self._send_json(200, {"deleted": cid})
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                data = self._read_json()
            except Exception:
                self._send_json(400, {"error": "Invalid JSON"})
                return

            if path == "/api/chat":
                message = str(data.get("message") or "").strip()
                if not message:
                    self._send_json(400, {"error": "Message is required."})
                    return
                cid = data.get("session_id") or str(uuid.uuid4())
                turn_id = data.get("turn_id") or str(uuid.uuid4())
                mode = data.get("mode") or "administrative"
                if mode not in {"administrative", "helper"}:
                    self._send_json(400, {"error": "Invalid mode."})
                    return
                now = _now_iso()
                if cid not in CONVERSATIONS:
                    CONVERSATIONS[cid] = {
                        "conversation_id": cid,
                        "title": message[:60],
                        "created_at": now,
                        "updated_at": now,
                    }
                    MESSAGES[cid] = []
                else:
                    CONVERSATIONS[cid]["updated_at"] = now

                history = []
                msgs = MESSAGES[cid]
                for i in range(0, len(msgs) - 1, 2):
                    if msgs[i]["role"] == "user" and msgs[i + 1]["role"] == "assistant":
                        history.append({
                            "turn_id": msgs[i]["turn_id"],
                            "question": msgs[i]["content"],
                            "answer": msgs[i + 1]["content"],
                        })
                reply = agent_mod.invoke(
                    {"prompt": message, "history": history[-6:], "turn_id": turn_id, "mode": mode},
                    SimpleNamespace(session_id=cid),
                )
                if reply.get("error"):
                    self._send_json(502, {"error": reply["error"]})
                    return
                MESSAGES[cid].append({
                    "role": "user", "content": message, "turn_id": turn_id, "created_at": now,
                })
                MESSAGES[cid].append({
                    "role": "assistant",
                    "content": reply.get("answer", ""),
                    "sources": reply.get("sources", []),
                    "turn_id": turn_id,
                    "created_at": _now_iso(),
                })
                self._send_json(200, {
                    "answer": reply.get("answer", ""),
                    "sources": reply.get("sources", []),
                    "session_id": cid,
                    "turn_id": turn_id,
                })
                return

            m = re.fullmatch(r"/api/conversations/([^/]+)/turns/([^/]+)/feedback", path)
            if m:
                cid, turn_id = m.group(1), m.group(2)
                msgs = MESSAGES.get(cid)
                if msgs is None:
                    self._send_json(404, {"error": "Conversation not found."})
                    return
                target = next(
                    (msg for msg in msgs if msg["role"] == "assistant" and msg.get("turn_id") == turn_id),
                    None,
                )
                if not target:
                    self._send_json(404, {"error": "Turn not found."})
                    return
                fb = dict(target.get("feedback") or {})
                if "rating" in data:
                    if data["rating"] is None:
                        fb.pop("rating", None)
                    elif data["rating"] in {"up", "down"}:
                        fb["rating"] = data["rating"]
                    else:
                        self._send_json(400, {"error": "Invalid rating."})
                        return
                if "sources_correct" in data:
                    if data["sources_correct"] is None:
                        fb.pop("sources_correct", None)
                    elif isinstance(data["sources_correct"], bool):
                        fb["sources_correct"] = data["sources_correct"]
                    else:
                        self._send_json(400, {"error": "Invalid sources_correct."})
                        return
                fb.pop("updated_at", None)
                if fb:
                    fb["updated_at"] = _now_iso()
                    target["feedback"] = fb
                else:
                    target.pop("feedback", None)
                print(f"[local feedback] conv={cid[:8]} turn={turn_id[:8]} -> {target.get('feedback')}")
                self._send_json(200, {"turn_id": turn_id, "feedback": target.get("feedback") or {}})
                return

            if path == "/api/docs/uploads":
                status, payload = _handle_upload(data, model_id)
                self._send_json(status, payload)
                return

            self._send_json(404, {"error": "Not found"})

    return DevHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SocRAG frontend + local agent on localhost.")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--model", default=os.environ.get("MODEL_ID", DEFAULT_MODEL))
    parser.add_argument("--kb-id", default=None)
    args = parser.parse_args()

    os.environ["KNOWLEDGE_BASE_ID"] = _resolve_kb_id(args.kb_id)
    os.environ["MODEL_ID"] = args.model
    os.environ["REGION"] = REGION

    import agent as agent_mod  # noqa: PLC0415

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(agent_mod, args.model))
    print(f"SocRAG local preview running at http://127.0.0.1:{args.port}/")
    print(f"  Upload page: http://127.0.0.1:{args.port}/upload.html  (saves to .local-uploads/, does NOT touch live S3)")
    print(f"  Model: {args.model}  |  KB: {os.environ['KNOWLEDGE_BASE_ID']}")
    print("  Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
