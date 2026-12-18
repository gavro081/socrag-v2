"""Run with python -m unittest discover -s tests after installing requirements-test.txt."""

import io
import json
import os
import unittest
import uuid
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import boto3
from botocore.exceptions import EndpointConnectionError
from moto import mock_aws


class ChatHistory(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, AWS_DEFAULT_REGION="eu-north-1",
                                    AGENT_RUNTIME_ARN="test", CONVERSATIONS_TABLE="conversations",
                                    MESSAGES_TABLE="messages"))
        self.enterContext(mock_aws())
        from rag.chat_lambda import handler
        self.chat = handler
        self.enterContext(patch.object(handler, "db", boto3.client("dynamodb")))
        self.agent = self.enterContext(patch.object(handler, "agentcore", Mock()))
        self.sources = [{"title": "Правилник", "score": 0.815, "source_url": "https://example.org/"}]
        self.agent.invoke_agent_runtime.side_effect = self.answer
        self.chats = self.table("conversations", "user_id", "conversation_id")
        self.messages = self.table("messages", "conversation_id", "message_key")

    def table(self, name, pk, sk):
        return boto3.resource("dynamodb").create_table(
            TableName=name, BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in (pk, sk)],
            KeySchema=[{"AttributeName": pk, "KeyType": "HASH"}, {"AttributeName": sk, "KeyType": "RANGE"}],
        )

    def answer(self, **kwargs):
        reply = {"answer": "Одговор", "sources": self.sources}
        return {"response": io.BytesIO(json.dumps(reply).encode())}

    def send(self, message="Прашање", session=None, turn=None, user="student", expected=200):
        event = {"routeKey": "POST /api/chat",
                 "requestContext": {"authorizer": {"jwt": {"claims": {"sub": user}}}},
                 "body": json.dumps({"message": message, "session_id": session,
                                     "turn_id": turn or str(uuid.uuid4())})}
        result = self.chat.handler(event, None)
        self.assertEqual(result["statusCode"], expected, result)
        return json.loads(result["body"])

    def history(self, session=None, method="GET", user="student", expected=200, cursor=None):
        route = f"{method} /api/conversations" + ("/{id}" if session else "")
        event = {"routeKey": route, "pathParameters": {"id": session},
                 "requestContext": {"authorizer": {"jwt": {"claims": {"sub": user}}}},
                 "queryStringParameters": {"cursor": cursor} if cursor is not None else None}
        result = self.chat.handler(event, None)
        self.assertEqual(result["statusCode"], expected, result)
        self.assertEqual(result["headers"]["cache-control"], "no-store")
        return json.loads(result["body"])

    def feedback(self, session, turn_id, body, user="student", expected=200):
        event = {
            "routeKey": "POST /api/conversations/{id}/turns/{turn_id}/feedback",
            "pathParameters": {"id": session, "turn_id": turn_id},
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": user}}}},
            "body": json.dumps(body),
        }
        result = self.chat.handler(event, None)
        self.assertEqual(result["statusCode"], expected, result)
        self.assertEqual(result["headers"]["cache-control"], "no-store")
        return json.loads(result["body"])

    def test_list_all_pages_and_owner_isolation(self):
        self.history(user=None, expected=401)
        self.assertEqual(self.history()["conversations"], [])
        first = self.send("First")["session_id"]
        second = self.send("Second")["session_id"]
        other = self.send("Private", user="other")["session_id"]
        self.send("More", first)
        with patch.object(self.chat, "PAGE_SIZE", 1):
            summaries = self.history()["conversations"]
        self.assertEqual([c["conversation_id"] for c in summaries], [first, second])
        self.assertEqual(summaries[0]["title"], "First")
        self.assertNotIn("version", summaries[0])
        self.assertEqual(self.history(user="other")["conversations"][0]["conversation_id"], other)
        for method in ("GET", "DELETE"):
            self.history(first, method, user=None, expected=401)
            self.assertEqual(self.history(other, method, expected=404),
                             self.history(str(uuid.uuid4()), method, expected=404))
        self.send(session=other, expected=404)
        self.assertEqual(len(self.history(other, user="other")["messages"]), 2)

    def test_ordered_pages_and_delete(self):
        session = self.send("First")["session_id"]
        self.send("Second", session)
        keep = self.send("Keep")["session_id"]
        with patch.object(self.chat, "PAGE_SIZE", 3):
            page = self.history(session)
            self.assertTrue(page["next_cursor"])
            more = self.history(session, cursor=page["next_cursor"])
            self.assertIsNone(more["next_cursor"])
            rows = page["messages"] + more["messages"]
            self.assertEqual([r["content"] for r in rows], ["First", "Одговор", "Second", "Одговор"])
            self.assertEqual(rows[-1]["sources"], self.sources)
            self.history(session, cursor="", expected=400)
            self.assertTrue(self.history(session, "DELETE")["deleted"])
        self.history(session, expected=404)
        self.history(session, "DELETE", expected=404)
        self.send(session=session, expected=404)
        self.assertEqual([m["conversation_id"] for m in self.messages.scan()["Items"]], [keep, keep])
        self.assertEqual(self.chats.scan()["Count"], 1)
        self.assertEqual(self.agent.invoke_agent_runtime.call_count, 3)

    def test_resume_partial_delete(self):
        session = self.send()["session_id"]
        write = self.chat.db.transact_write_items

        def interrupt(**kwargs):
            write(**kwargs)
            raise EndpointConnectionError(endpoint_url="mock")

        with patch.object(self.chat, "PAGE_SIZE", 1), patch.object(
                self.chat.db, "transact_write_items", side_effect=interrupt), self.assertLogs(self.chat.log):
            self.history(session, "DELETE", expected=503)
        self.assertEqual(self.messages.scan()["Count"], 1)
        self.assertEqual(self.history()["conversations"], [])
        self.history(session, expected=404)
        self.send(session=session, expected=404)
        self.history(session, "DELETE", user="other", expected=404)
        self.history(session, "DELETE")
        self.assertEqual(self.messages.scan()["Count"], 0)
        self.assertEqual(self.chats.scan()["Count"], 0)

    def test_answer_arrives_after_deletion(self):
        session = self.send()["session_id"]

        def delete_before_reply(**kwargs):
            self.history(session, "DELETE")
            return self.answer()

        self.agent.invoke_agent_runtime.side_effect = delete_before_reply
        self.send("Late", session, expected=409)
        self.assertEqual(self.messages.scan()["Count"], 0)
        self.assertEqual(self.chats.scan()["Count"], 0)

    def test_two_turns_and_lost_first_response(self):
        turn = str(uuid.uuid4())
        first = self.send(turn=turn)
        session = first["session_id"]
        self.send("Follow up", session)
        self.assertEqual(self.send(turn=turn), first)
        self.send("Changed", session, turn, expected=409)
        self.assertEqual(self.agent.invoke_agent_runtime.call_count, 2)
        chat, = self.chats.scan()["Items"]
        self.assertEqual(chat["title"], "Прашање")
        self.assertEqual(chat["user_id"], "student")
        self.assertGreaterEqual(chat["updated_at"], chat["created_at"])
        rows = sorted(self.messages.scan()["Items"], key=lambda r: r["message_key"])
        self.assertEqual([r["role"] for r in rows], ["user", "assistant"] * 2)
        self.assertEqual([r["content"] for r in rows], ["Прашање", "Одговор", "Follow up", "Одговор"])
        for row in rows[1::2]:
            self.assertEqual(row["sources"][0]["title"], "Правилник")
        self.assertEqual(first["sources"], self.sources)

    def test_context_window_excludes_failed_and_current_turns(self):
        session = self.send("Old")["session_id"]
        self.send("Recent", session)
        turn = str(uuid.uuid4())
        self.agent.invoke_agent_runtime.side_effect = TimeoutError()
        with self.assertLogs(self.chat.log):
            self.send("Failed", session, turn, expected=502)
        self.agent.invoke_agent_runtime.side_effect = self.answer
        with patch.object(self.chat, "HISTORY_TURNS", 1):
            self.send("Later", session)
        payload = json.loads(self.agent.invoke_agent_runtime.call_args.kwargs["payload"])
        self.assertEqual([t["question"] for t in payload["history"]], ["Recent"])
        self.assertEqual(set(payload["history"][0]), {"turn_id", "question", "answer"})
        self.send("Failed", session, turn)
        payload = json.loads(self.agent.invoke_agent_runtime.call_args.kwargs["payload"])
        self.assertEqual([t["question"] for t in payload["history"]], ["Old", "Recent"])
        with patch.object(self.chat, "HISTORY_CHARS", 3):
            self.send("Next", session)
        self.assertEqual(json.loads(self.agent.invoke_agent_runtime.call_args.kwargs["payload"])["history"], [])

    def test_follow_up_with_warm_and_restored_strands_agent(self):
        from rag.agent import agent
        self.enterContext(patch.object(agent, "_sessions", {}))
        self.enterContext(patch.object(agent, "STUB_MODE", False))
        kb = self.enterContext(patch.object(agent, "kb_client"))
        prompts = []

        # Exercise Strands' real message handling and tool loop. Only the model
        # stream and knowledge base responses are simulated.
        async def stream(model, messages, *args, **kwargs):
            block = messages[-1]["content"][0]
            yield {"messageStart": {"role": "assistant"}}
            if "toolResult" in block:
                text = block["toolResult"]["content"][0]["text"]
                yield {"contentBlockDelta": {"delta": {"text": text.splitlines()[-1] + "\nSOURCES: S1"}}}
                reason = "end_turn"
            else:
                dialogue = [(m["role"], b["text"]) for m in messages for b in m["content"] if "text" in b]
                prompts.append(dialogue)
                query = "пракса" if "пракса" in dialogue[0][1] else "испити"
                yield {"contentBlockStart": {"start": {"toolUse": {
                    "toolUseId": str(uuid.uuid4()), "name": "search_faculty_documents"}}}}
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps({"query": query})}}}}
                reason = "tool_use"
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": reason}}

        def invoke(**kwargs):
            response = agent.invoke(json.loads(kwargs["payload"]), SimpleNamespace(session_id=kwargs["runtimeSessionId"]))
            return {"response": io.BytesIO(json.dumps(response).encode())}

        self.enterContext(patch.object(agent.BedrockModel, "stream", stream))
        self.agent.invoke_agent_runtime.side_effect = invoke
        question, follow_up = "Каде се пријавува пракса?", "А до кога?"
        for cold in (False, True):
            with self.subTest(cold=cold):
                kb.retrieve.return_value = {"retrievalResults": [
                    {"metadata": {"title": "Правилник", "source_url": "https://example.org/old"},
                     "content": {"text": "Во службата."}}]}
                session = self.send(question)["session_id"]
                runtime = agent._sessions["student-" + session].current
                self.send("Испити?", user="other")
                if cold:
                    agent._sessions.clear()
                kb.retrieve.return_value = {"retrievalResults": [
                    {"metadata": {"title": "Правилник", "source_url": "https://example.org/new"},
                     "content": {"text": "До петок."}}]}
                reply = self.send(follow_up, session)
                self.assertEqual(agent._sessions["student-" + session].current is runtime, not cold)
                self.assertEqual(reply["answer"], "До петок.")
                self.assertEqual(kb.retrieve.call_args.kwargs["retrievalQuery"]["text"], "пракса")
                self.assertEqual(reply["sources"][0]["source_url"], "https://example.org/new")
                self.assertEqual(reply["sources"][0]["excerpt"], "До петок.")
                self.assertEqual([text for role, text in prompts[-1] if role == "user"], [question, follow_up])
                if cold:
                    self.assertEqual(prompts[-1], [("user", question), ("assistant", "Во службата."),
                                                   ("user", follow_up)])
        self.assertEqual(kb.retrieve.call_count, 6)

        # The runtime finished, but Lambda never received the reply. The
        # retry must discard that uncommitted turn before asking again.
        def lost_response(**kwargs):
            invoke(**kwargs)
            raise TimeoutError()

        turn = str(uuid.uuid4())
        self.agent.invoke_agent_runtime.side_effect = lost_response
        with self.assertLogs(self.chat.log):
            self.send("Каде?", session, turn, expected=502)
        self.agent.invoke_agent_runtime.side_effect = invoke
        self.send("Каде?", session, turn)
        self.assertEqual([text for role, text in prompts[-1] if role == "user"],
                         [question, follow_up, "Каде?"])

    def test_missing_and_foreign_chat(self):
        session = self.send()["session_id"]
        foreign = self.send(session=session, user="other", expected=404)
        self.assertEqual(foreign, self.send(session=str(uuid.uuid4()), expected=404))
        self.assertTrue(foreign["new_chat"])
        self.send(user=None, expected=401)
        self.send(session="invalid", expected=400)
        self.agent.invoke_agent_runtime.assert_called_once()
        self.assertEqual(self.messages.scan()["Count"], 2)

    def test_failure_and_retry(self):
        turn = str(uuid.uuid4())
        self.agent.invoke_agent_runtime.side_effect = TimeoutError()
        with self.assertLogs(self.chat.log, level="ERROR"):
            failed = self.send(turn=turn, expected=502)
        question, = self.messages.scan()["Items"]
        self.assertEqual(question["status"], "failed")
        self.agent.invoke_agent_runtime.side_effect = self.answer
        self.send(session=failed["session_id"], turn=turn)
        self.assertEqual([r["status"] for r in self.messages.scan()["Items"]], ["completed"] * 2)

    def test_interrupted_invocation_and_pending_retry(self):
        turn = str(uuid.uuid4())
        self.agent.invoke_agent_runtime.side_effect = SystemExit()
        with self.assertRaises(SystemExit):
            self.send(turn=turn)
        question, = self.messages.scan()["Items"]
        self.assertEqual(question["status"], "pending")
        self.send(turn=turn, expected=409)
        self.agent.invoke_agent_runtime.assert_called_once()
        chat, = self.chats.scan()["Items"]
        chat["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        self.chats.put_item(Item=chat)
        self.agent.invoke_agent_runtime.side_effect = self.answer
        self.send(turn=turn)
        self.assertEqual(self.messages.scan()["Count"], 2)

    def test_concurrent_first_send(self):
        turn = str(uuid.uuid4())
        save = self.chat._save

        def competing_save(chat, question, answer=None):
            with patch.object(self.chat, "_save", save):
                self.send(turn=turn)
            save(chat, question, answer)

        with patch.object(self.chat, "_save", competing_save):
            self.send(turn=turn, expected=409)
        self.agent.invoke_agent_runtime.assert_called_once()
        self.assertEqual(self.messages.scan()["Count"], 2)

    def test_new_turn_after_abandoned_request(self):
        self.agent.invoke_agent_runtime.side_effect = SystemExit()
        with self.assertRaises(SystemExit):
            self.send()
        chat, = self.chats.scan()["Items"]
        chat["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        self.chats.put_item(Item=chat)
        self.agent.invoke_agent_runtime.side_effect = self.answer
        self.send("Different question", session=chat["conversation_id"])
        rows = sorted(self.messages.scan()["Items"], key=lambda r: r["message_key"])
        self.assertEqual([r["status"] for r in rows], ["failed", "completed", "completed"])

    def test_agent_error_is_not_an_answer(self):
        self.agent.invoke_agent_runtime.side_effect = None
        self.agent.invoke_agent_runtime.return_value = {"response": io.BytesIO(b'{"error":"internal"}')}
        with self.assertLogs(self.chat.log, level="ERROR"):
            result = self.send(expected=502)
        self.assertNotIn("internal", result["error"])
        question, = self.messages.scan()["Items"]
        self.assertEqual((question["role"], question["status"]), ("user", "failed"))

    def test_feedback_answer_and_sources_rating(self):
        turn = str(uuid.uuid4())
        reply = self.send("Колку пати?", turn=turn)
        session = reply["session_id"]
        self.assertEqual(reply["turn_id"], turn)

        # Save answer rating, then source relevance; both persist together.
        res1 = self.feedback(session, turn, {"rating": "up"})
        self.assertEqual(res1["feedback"]["rating"], "up")
        self.assertIn("updated_at", res1["feedback"])

        res2 = self.feedback(session, turn, {"sources_correct": False})
        self.assertEqual(res2["feedback"]["rating"], "up")
        self.assertIs(res2["feedback"]["sources_correct"], False)

        # Returned by GET /api/conversations/{id}.
        messages = self.history(session)["messages"]
        self.assertEqual(messages[1]["feedback"]["rating"], "up")
        self.assertIs(messages[1]["feedback"]["sources_correct"], False)

        # Clearing both fields removes feedback cleanly.
        self.feedback(session, turn, {"rating": None, "sources_correct": None})
        messages = self.history(session)["messages"]
        self.assertNotIn("feedback", messages[1])

        # Validation, auth, and owner isolation.
        self.feedback(session, turn, {}, expected=400)
        self.feedback(session, turn, {"rating": "maybe"}, expected=400)
        self.feedback(session, turn, {"sources_correct": "yes"}, expected=400)
        self.feedback(session, turn, {"rating": "up"}, user=None, expected=401)
        self.feedback(session, turn, {"rating": "up"}, user="other", expected=404)
        self.feedback(session, str(uuid.uuid4()), {"rating": "up"}, expected=404)
        self.feedback(session, "not-a-uuid", {"rating": "up"}, expected=404)

    def test_chat_mode_forwarding_and_validation(self):
        event = {
            "routeKey": "POST /api/chat",
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "student"}}}},
            "body": json.dumps({"message": "Објасни рекурзија", "turn_id": str(uuid.uuid4()), "mode": "helper"}),
        }
        res = self.chat.handler(event, None)
        self.assertEqual(res["statusCode"], 200, res)
        forwarded = json.loads(self.agent.invoke_agent_runtime.call_args.kwargs["payload"])
        self.assertEqual(forwarded["mode"], "helper")

        bad = {**event, "body": json.dumps({"message": "Hi", "turn_id": str(uuid.uuid4()), "mode": "unknown"})}
        self.assertEqual(self.chat.handler(bad, None)["statusCode"], 400)
