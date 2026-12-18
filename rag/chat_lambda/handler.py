"""Authenticated chat and conversation history. A turn_id identifies one send across retries."""

import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import os
import uuid

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

AGENT_RUNTIME_ARN = os.environ["AGENT_RUNTIME_ARN"]
CONVERSATIONS = os.environ["CONVERSATIONS_TABLE"]
MESSAGES = os.environ["MESSAGES_TABLE"]
MAX_MESSAGE_CHARS = 1000
PAGE_SIZE = 50
HISTORY_TURNS = 6
HISTORY_CHARS = 12_000
VALID_MODES = {"administrative", "helper"}
# Longer than the Lambda's 29 s timeout. A retry can recover a killed invocation.
PENDING_LIMIT = timedelta(seconds=35)

log = logging.getLogger()
db = boto3.client("dynamodb")
agentcore = boto3.client("bedrock-agentcore", config=Config(
    read_timeout=24, retries={"total_max_attempts": 1},
))


def _response(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"},
        "body": json.dumps(body, ensure_ascii=False, default=float),
    }


def _encode(item):
    return {key: TypeSerializer().serialize(value) for key, value in item.items()}


def _decode(item):
    return {key: TypeDeserializer().deserialize(value) for key, value in item.items()}


def _conversation(key):
    item = db.get_item(TableName=CONVERSATIONS, Key=_encode(key), ConsistentRead=True).get("Item")
    return _decode(item) if item else None


def _summary(chat):
    fields = ("conversation_id", "title", "created_at", "updated_at", "course_id")
    return {field: chat[field] for field in fields if field in chat}


def _list_chats(user_id):
    chats = []
    for page in db.get_paginator("query").paginate(
        TableName=CONVERSATIONS, ConsistentRead=True, Limit=PAGE_SIZE,
        KeyConditionExpression="user_id = :user",
        ExpressionAttributeValues=_encode({":user": user_id}),
    ):
        for item in page["Items"]:
            chat = _decode(item)
            if not chat.get("deleting"):
                chats.append(_summary(chat))
    chats.sort(key=lambda chat: chat["updated_at"], reverse=True)
    return _response(200, {"conversations": chats})


def _read_chat(chat, cursor):
    # Only the sort key comes from the browser. Always scope the query and
    # continuation key to the conversation whose owner we just verified.
    conversation_id = chat["conversation_id"]
    options = {}
    if cursor is not None:
        if not isinstance(cursor, str) or not cursor or len(cursor.encode()) > 1024:
            return _response(400, {"error": "Invalid message cursor."})
        options["ExclusiveStartKey"] = _encode({"conversation_id": conversation_id, "message_key": cursor})
    page = db.query(
        TableName=MESSAGES, ConsistentRead=True, Limit=PAGE_SIZE, ScanIndexForward=True,
        KeyConditionExpression="conversation_id = :chat",
        ExpressionAttributeValues=_encode({":chat": conversation_id}), **options,
    )
    last = _decode(page.get("LastEvaluatedKey", {}))
    return _response(200, {"conversation": _summary(chat),
                           "messages": [_decode(item) for item in page["Items"]],
                           "next_cursor": last.get("message_key")})


def _delete_chat(key, chat):
    # Rotate the version before removing any messages. An in-flight _save
    # still has the old version and cannot commit its answer after this point.
    if not chat.get("deleting"):
        previous = chat["version"]
        chat.update(deleting=True, version=str(uuid.uuid4()))
        db.put_item(TableName=CONVERSATIONS, Item=_encode(chat),
                    ConditionExpression="#v = :old", ExpressionAttributeNames={"#v": "version"},
                    ExpressionAttributeValues=_encode({":old": previous}))

    guard = dict(TableName=CONVERSATIONS, Key=_encode(key),
                 ConditionExpression="#v = :lock", ExpressionAttributeNames={"#v": "version"},
                 ExpressionAttributeValues=_encode({":lock": chat["version"]}))
    # Drain from the beginning. If Lambda stops between batches, another
    # DELETE resumes from the remaining keys with the same deletion version.
    while True:
        page = db.query(
            TableName=MESSAGES, ConsistentRead=True, Limit=PAGE_SIZE,
            KeyConditionExpression="conversation_id = :chat",
            ExpressionAttributeValues=_encode({":chat": key["conversation_id"]}),
            ProjectionExpression="conversation_id, message_key",
        )
        if not page["Items"]:
            break
        deletes = [{"Delete": {"TableName": MESSAGES, "Key": item}} for item in page["Items"]]
        db.transact_write_items(TransactItems=[{"ConditionCheck": guard}, *deletes])
    db.delete_item(**guard)
    return _response(200, {"deleted": True})


def _save_feedback(event, conversation_id, turn_id):
    try:
        raw = event.get("body") or "{}"
        body = json.loads(base64.b64decode(raw) if event.get("isBase64Encoded") else raw)
        if not isinstance(body, dict):
            raise ValueError
        has_rating = "rating" in body
        has_sources = "sources_correct" in body
        if not has_rating and not has_sources:
            raise ValueError
        if has_rating and body["rating"] not in ("up", "down", None):
            raise ValueError
        if has_sources and body["sources_correct"] is not None and not isinstance(body["sources_correct"], bool):
            raise ValueError
    except (ValueError, TypeError):
        return _response(400, {"error": "Invalid feedback payload."})

    rows = _find_turn(conversation_id, turn_id)
    answer = next((row for row in rows if row.get("role") == "assistant"), None)
    if not answer:
        return _response(404, {"error": "This answer is unavailable."})

    feedback = dict(answer.get("feedback") or {})
    feedback.pop("updated_at", None)
    if has_rating:
        if body["rating"] is None:
            feedback.pop("rating", None)
        else:
            feedback["rating"] = body["rating"]
    if has_sources:
        if body["sources_correct"] is None:
            feedback.pop("sources_correct", None)
        else:
            feedback["sources_correct"] = body["sources_correct"]

    if feedback:
        feedback["updated_at"] = datetime.now(timezone.utc).isoformat()
        db.update_item(
            TableName=MESSAGES,
            Key=_encode({"conversation_id": conversation_id, "message_key": answer["message_key"]}),
            UpdateExpression="SET feedback = :fb",
            ConditionExpression="attribute_exists(message_key)",
            ExpressionAttributeValues=_encode({":fb": feedback}),
        )
    else:
        db.update_item(
            TableName=MESSAGES,
            Key=_encode({"conversation_id": conversation_id, "message_key": answer["message_key"]}),
            UpdateExpression="REMOVE feedback",
            ConditionExpression="attribute_exists(message_key)",
        )
    return _response(200, {"turn_id": turn_id, "feedback": feedback})


def _handle_conversation_routes(event, user_id, route):
    if route == "GET /api/conversations":
        return _list_chats(user_id)
    if route not in ("GET /api/conversations/{id}", "DELETE /api/conversations/{id}",
                     "POST /api/conversations/{id}/turns/{turn_id}/feedback"):
        return _response(404, {"error": "Unknown route."})
    missing = _response(404, {"error": "This chat is unavailable."})
    params = event.get("pathParameters") or {}
    try:
        conversation_id = str(uuid.UUID(str(params.get("id"))))
    except ValueError:
        return missing
    key = {"user_id": user_id, "conversation_id": conversation_id}
    chat = _conversation(key)
    if not chat:
        return missing
    if route.startswith("DELETE "):
        return _delete_chat(key, chat)
    if chat.get("deleting"):
        return missing
    if route == "POST /api/conversations/{id}/turns/{turn_id}/feedback":
        try:
            turn_id = str(uuid.UUID(str(params.get("turn_id"))))
        except ValueError:
            return _response(404, {"error": "This answer is unavailable."})
        return _save_feedback(event, conversation_id, turn_id)
    return _read_chat(chat, (event.get("queryStringParameters") or {}).get("cursor"))


def _find_turn(conversation_id, turn_id):
    # Small research chats. Look up just this turn across all pages of the
    # conversation, avoiding a separate index with eventually consistent reads.
    rows = []
    for page in db.get_paginator("query").paginate(
        TableName=MESSAGES, ConsistentRead=True,
        KeyConditionExpression="conversation_id = :chat",
        FilterExpression="turn_id = :turn",
        ExpressionAttributeValues=_encode({":chat": conversation_id, ":turn": turn_id}),
    ):
        rows.extend(_decode(item) for item in page["Items"])
    return rows


def _recent_history(conversation_id, before_key):
    """Read complete pairs newest first, then restore their chronological order."""
    history = []
    remaining = HISTORY_CHARS
    answer = None
    for page in db.get_paginator("query").paginate(
        TableName=MESSAGES, ConsistentRead=True, ScanIndexForward=False, Limit=2 * HISTORY_TURNS,
        KeyConditionExpression="conversation_id = :chat AND message_key < :before",
        FilterExpression="#status = :completed",
        ProjectionExpression="turn_id, #role, #text",
        ExpressionAttributeNames={"#status": "status", "#role": "role", "#text": "content"},
        ExpressionAttributeValues=_encode({":chat": conversation_id, ":before": before_key,
                                           ":completed": "completed"}),
    ):
        for item in page["Items"]:
            row = _decode(item)
            if row["role"] == "assistant":
                answer = row
            elif row["role"] == "user" and answer and row["turn_id"] == answer["turn_id"]:
                remaining -= len(row["content"]) + len(answer["content"])
                if remaining < 0:
                    return history[::-1]
                history.append({"turn_id": row["turn_id"], "question": row["content"],
                                "answer": answer["content"]})
                if len(history) == HISTORY_TURNS:
                    return history[::-1]
                answer = None
    return history[::-1]


def _save(chat, question, answer=None):
    # Serialize changes to this conversation. A competing invocation that read
    # the same version cannot claim the turn or overwrite a newer result.
    previous = chat.get("version")
    chat["version"] = str(uuid.uuid4())
    summary = {"TableName": CONVERSATIONS, "Item": _encode(chat)}
    if previous:
        summary.update(ConditionExpression="#v = :previous",
                       ExpressionAttributeNames={"#v": "version"},
                       ExpressionAttributeValues=_encode({":previous": previous}))
    else:
        summary["ConditionExpression"] = "attribute_not_exists(user_id)"
    writes = [{"Put": summary}, {"Put": {"TableName": MESSAGES, "Item": _encode(question)}}]
    if answer:
        writes.append({"Put": {"TableName": MESSAGES, "Item": _encode(answer),
                               "ConditionExpression": "attribute_not_exists(message_key)"}})
    db.transact_write_items(TransactItems=writes)


def _chat(user_id, session_id, turn_id, message, mode="administrative"):
    # A lost first response leaves the browser without a session_id. Repeating
    # the first turn must resolve to the same server-generated, user-scoped ID.
    conversation_id = session_id or str(uuid.uuid5(uuid.NAMESPACE_URL, f"socrag:{user_id}:{turn_id}"))
    key = {"user_id": user_id, "conversation_id": conversation_id}
    chat = _conversation(key)
    now = datetime.now(timezone.utc)
    session = {"session_id": conversation_id}
    if not chat or chat.get("deleting"):
        if session_id or chat:
            return _response(404, {"error": "This chat is unavailable.", "new_chat": True})
        chat = {**key, "title": " ".join(message.split())[:80], "created_at": now.isoformat()}
        rows = []
    else:
        rows = _find_turn(conversation_id, turn_id)
        if rows and rows[0]["content"] != message:
            return _response(409, {"error": "That turn ID already belongs to another message."})
        if len(rows) == 2:
            return _response(200, {**session, "turn_id": turn_id,
                                   "answer": rows[1]["content"], "sources": rows[1]["sources"]})
        if chat.get("pending_turn"):
            if now - datetime.fromisoformat(chat["updated_at"]) < PENDING_LIMIT:
                return _response(409, {**session, "error": "A reply is still pending. Retry shortly."})
            # The previous Lambda timed out before it could record a failure.
            if chat["pending_turn"] != turn_id:
                stale_rows = _find_turn(conversation_id, chat["pending_turn"])
                if not stale_rows:  # concurrent deletion
                    return _response(404, {"error": "This chat is unavailable.", "new_chat": True})
                stale = stale_rows[0]
                stale["status"] = "failed"
                del chat["pending_turn"]
                _save(chat, stale)

    stamp = now.isoformat()
    question = rows[0] if rows else {
        "conversation_id": conversation_id, "turn_id": turn_id,
        "message_key": f"{stamp}#{turn_id}#0", "role": "user", "content": message,
    }
    question["status"] = "pending"
    # Only existing, owner-verified conversations have history. A retry uses
    # the original question's key so later exchanges cannot leak into its past.
    history = _recent_history(conversation_id, question["message_key"]) if "version" in chat else []
    chat.update(pending_turn=turn_id, updated_at=stamp)
    _save(chat, question)

    try:
        agent_payload = {"prompt": message, "turn_id": turn_id, "history": history}
        if mode != "administrative":
            agent_payload["mode"] = mode
        result = agentcore.invoke_agent_runtime(
            agentRuntimeArn=AGENT_RUNTIME_ARN, qualifier="DEFAULT",
            runtimeSessionId=f"{user_id}-{conversation_id}",
            contentType="application/json", accept="application/json",
            payload=json.dumps(agent_payload, ensure_ascii=False).encode("utf-8"),
        )
        reply = json.loads(result["response"].read(), parse_float=Decimal)
        if "error" in reply or not isinstance(reply.get("answer"), str) or not reply["answer"].strip():
            raise ValueError("Agent returned no answer")
    except Exception:
        log.exception("agent invocation failed")
        del chat["pending_turn"]
        question["status"] = "failed"
        _save(chat, question)
        return _response(502, {**session, "error": "The assistant is not available right now."})

    del chat["pending_turn"]
    chat["updated_at"] = datetime.now(timezone.utc).isoformat()
    question["status"] = "completed"
    answer = {**question, "message_key": question["message_key"][:-1] + "1",
              "role": "assistant", "content": reply["answer"], "sources": reply.get("sources", [])}
    _save(chat, question, answer)
    return _response(200, {**session, "turn_id": turn_id,
                           "answer": answer["content"], "sources": answer["sources"]})


def _send(event, user_id):
    try:
        raw = event.get("body") or "{}"
        body = json.loads(base64.b64decode(raw) if event.get("isBase64Encoded") else raw)
        if not isinstance(body, dict) or not isinstance(body.get("message"), str):
            raise ValueError
        message = body["message"].strip()
        if not 1 <= len(message) <= MAX_MESSAGE_CHARS:
            raise ValueError
        # Older frontends do not send a turn ID.
        turn_id = str(uuid.UUID(str(body["turn_id"]))) if "turn_id" in body else str(uuid.uuid4())
        session_id = body.get("session_id")
        if session_id is not None:
            session_id = str(uuid.UUID(str(session_id)))
        mode = body.get("mode", "administrative")
        if not isinstance(mode, str) or mode not in VALID_MODES:
            raise ValueError
    except (ValueError, TypeError):
        return _response(400, {"error": "Check the message and chat identifiers."})

    return _chat(user_id, session_id, turn_id, message, mode=mode)


def handler(event, context):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    user_id = claims.get("sub")
    if not user_id:
        return _response(401, {"error": "Not signed in."})

    try:
        route = event.get("routeKey", "POST /api/chat")
        if route == "POST /api/chat":
            return _send(event, user_id)
        return _handle_conversation_routes(event, user_id, route)
    except (db.exceptions.TransactionCanceledException, db.exceptions.ConditionalCheckFailedException):
        return _response(409, {"error": "The chat changed. Retry your message."})
    except (BotoCoreError, ClientError):
        log.exception("chat history unavailable")
        return _response(503, {"error": "Chat history is unavailable. Retry shortly."})
