"""POST /api/chat: passes the student's message to the AgentCore agent.

Request:  {"message": "...", "session_id": "<optional, from a previous response>"}
Response: {"answer": "...", "sources": [...], "session_id": "..."}

API Gateway only lets a request through with a valid Cognito token, and passes the
token's claims in requestContext.authorizer.jwt.claims. The agent session is keyed by
the user's id plus the browser's session id, so nobody can continue someone else's chat.
"""

import base64
import json
import logging
import os
import re
import uuid

import boto3

AGENT_RUNTIME_ARN = os.environ["AGENT_RUNTIME_ARN"]
MAX_MESSAGE_CHARS = 1000
# The browser's part of the session id; the user id (36 chars) is put in front of it,
# and AgentCore accepts 33-100 characters in total.
SESSION_ID = re.compile(r"^[A-Za-z0-9-]{8,60}$")

log = logging.getLogger()
log.setLevel(logging.INFO)
agentcore = boto3.client("bedrock-agentcore")


def _response(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json; charset=utf-8"},
        "body": json.dumps(body, ensure_ascii=False),
    }


def handler(event, context):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    user_id = claims.get("sub")
    if not user_id:  # API Gateway should never let this through
        return _response(401, {"error": "Not signed in."})

    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        return _response(400, {"error": "Body must be JSON."})

    message = str(body.get("message") or "").strip()
    if not message:
        return _response(400, {"error": "Message is empty."})
    if len(message) > MAX_MESSAGE_CHARS:
        return _response(400, {"error": f"Message is longer than {MAX_MESSAGE_CHARS} characters."})

    session_id = body.get("session_id")
    if not isinstance(session_id, str) or not SESSION_ID.match(session_id):
        session_id = str(uuid.uuid4())
    log.info("chat from user %s, session %s", user_id, session_id)

    try:
        result = agentcore.invoke_agent_runtime(
            agentRuntimeArn=AGENT_RUNTIME_ARN,
            qualifier="DEFAULT",
            runtimeSessionId=f"{user_id}-{session_id}",
            contentType="application/json",
            accept="application/json",
            payload=json.dumps({"prompt": message}).encode("utf-8"),
        )
        reply = json.loads(result["response"].read())
    except Exception:
        log.exception("agent invocation failed")
        return _response(502, {"error": "The assistant is not available right now.", "session_id": session_id})

    if "error" in reply:
        log.error("agent returned an error: %s", reply["error"])
        return _response(502, {"error": reply["error"], "session_id": session_id})

    return _response(200, {
        "answer": reply.get("answer", ""),
        "sources": reply.get("sources", []),
        "session_id": session_id,
    })
