#!/usr/bin/env python3
"""Run the agent on your machine against the shared dev Knowledge Base and Bedrock, without
deploying. This is how agent and prompt changes are tried before they go to main.

Needs the agent's packages once:  pip install -r rag/agent/requirements.txt

    python scripts/agent_local.py "Колку пати можам да полагам испит?"
    python scripts/agent_local.py --eval q12,q17 --repeat 3     # test questions, 3 runs each
    python scripts/agent_local.py --model eu.anthropic.claude-sonnet-4-6 --eval q17
    python scripts/agent_local.py                                # chat, with follow-ups

Each question on the command line gets a fresh session; in chat mode the session is kept,
so follow-up questions work. Model calls count against the account's quota (10 requests a
minute for Haiku 4.5), so --pause waits between questions (default 20 s).
"""
import argparse
import json
import logging
import os
import sys
import time
import types
import uuid
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parents[1]
REGION = "eu-north-1"
QUESTIONS = ROOT / "rag" / "eval" / "questions.json"
DEFAULT_MODEL = "eu.anthropic.claude-haiku-4-5-20251001-v1:0"


def knowledge_base_id() -> str:
    cfn = boto3.client("cloudformation", region_name=REGION)
    outputs = cfn.describe_stacks(StackName="RagKbStack-dev")["Stacks"][0]["Outputs"]
    return next(o["OutputValue"] for o in outputs if o["OutputKey"] == "KnowledgeBaseId")


def load_agent(model: str):
    os.environ.update(KNOWLEDGE_BASE_ID=knowledge_base_id(), MODEL_ID=model,
                      STUB_MODE="false", REGION=REGION)
    sys.path.insert(0, str(ROOT / "rag" / "agent"))
    try:
        import agent  # noqa: PLC0415 (needs the environment above)
    except ModuleNotFoundError as exc:
        sys.exit(f"Missing package ({exc.name}). Run: pip install -r rag/agent/requirements.txt")
    # Keep the agent's own lines (its search queries, warnings); hide the AWS SDK's.
    logging.getLogger().setLevel(logging.WARNING)
    logging.getLogger("socrag.agent").setLevel(logging.INFO)
    return agent


def ask(agent, question: str, session_id: str, expected: str | None = None, mode: str = "administrative") -> None:
    start = time.time()
    reply = agent.invoke({"prompt": question, "mode": mode}, types.SimpleNamespace(session_id=session_id))
    print(f"\n=== {question}  [{time.time() - start:.1f} s]")
    if expected:
        print(f"expected: {expected}")
    print(reply.get("answer") or f"ERROR: {reply.get('error')}")
    titles = [s["title"] for s in reply.get("sources", [])]
    print(f"sources: {', '.join(titles) or '-'}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("questions", nargs="*", help="questions to ask; none starts a chat")
    parser.add_argument("--eval", help="ids from rag/eval/questions.json, e.g. q12,q17 (or 'all')")
    parser.add_argument("--repeat", type=int, default=1, help="ask each question this many times")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"model or inference profile id (default {DEFAULT_MODEL})")
    parser.add_argument("--mode", choices=["administrative", "helper"], default="administrative",
                        help="agent mode: administrative (default) or helper (lecture slides)")
    parser.add_argument("--pause", type=float, default=20, help="seconds between questions (quota)")
    args = parser.parse_args()

    runs: list[tuple[str, str | None]] = [(q, None) for q in args.questions]
    if args.eval:
        all_questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))["questions"]
        wanted = None if args.eval == "all" else set(args.eval.split(","))
        runs += [(q["question"], q["expected_answer"]) for q in all_questions
                 if wanted is None or q["id"] in wanted]

    agent = load_agent(args.model)
    print(f"model: {args.model}  mode: {args.mode}")

    if not runs:
        session = str(uuid.uuid4())
        print("Chat with the agent (empty line or Ctrl-D to stop). Follow-ups keep the context.")
        while True:
            try:
                question = input("\n> ").strip()
            except EOFError:
                break
            if not question:
                break
            ask(agent, question, session, mode=args.mode)
        return 0

    first = True
    for question, expected in runs:
        for _ in range(args.repeat):
            if not first:
                time.sleep(args.pause)
            first = False
            ask(agent, question, str(uuid.uuid4()), expected, mode=args.mode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
