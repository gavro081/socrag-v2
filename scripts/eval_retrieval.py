#!/usr/bin/env python3
"""Run rag/eval/questions.json against the Knowledge Base, and optionally the agent.

Retrieval (no chat model needed, only Titan embeddings):
    python scripts/eval_retrieval.py
  For each answerable question, shows where the expected document ranks in the top 5
  results, then hit@1 / hit@5 per script (Cyrillic vs Latin). For unanswerable
  questions it shows the best score, to see how "no answer" looks in scores.

Answers (needs the chat model; read them by hand against expected_answer):
    python scripts/eval_retrieval.py --answers
"""

import argparse
import json
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path

import boto3

REGION = "eu-north-1"
QUESTIONS = Path(__file__).resolve().parents[1] / "rag" / "eval" / "questions.json"
TOP_K = 5
ANSWER_PAUSE = 20  # seconds between questions sent to the agent


def stack_outputs(stack: str) -> dict:
    cfn = boto3.client("cloudformation", region_name=REGION)
    outputs = cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
    return {o["OutputKey"]: o["OutputValue"] for o in outputs}


def document_name(result: dict) -> str:
    uri = result.get("location", {}).get("s3Location", {}).get("uri", "")
    return uri.rsplit("/", 1)[-1]


def eval_retrieval(env: str, questions: list[dict]) -> None:
    kb_id = stack_outputs(f"RagKbStack-{env}")["KnowledgeBaseId"]
    client = boto3.client("bedrock-agent-runtime", region_name=REGION)
    hits = defaultdict(lambda: {"n": 0, "at1": 0, "at5": 0})

    print(f"{'id':4} {'script':8} {'rank':>4} {'top':>6}  question")
    for q in questions:
        results = client.retrieve(
            knowledgeBaseId=kb_id,
            retrievalQuery={"text": q["question"]},
            retrievalConfiguration={"vectorSearchConfiguration": {"numberOfResults": TOP_K}},
        )["retrievalResults"]
        top = results[0]["score"] if results else 0.0
        if not q["answerable"]:
            print(f"{q['id']:4} {q['script']:8} {'n/a':>4} {top:6.3f}  {q['question']}  [unanswerable, top doc: {document_name(results[0]) if results else '-'}]")
            continue
        names = [document_name(r) for r in results]
        rank = names.index(q["expected_document"]) + 1 if q["expected_document"] in names else None
        stats = hits[q["script"]]
        stats["n"] += 1
        stats["at1"] += rank == 1
        stats["at5"] += rank is not None
        print(f"{q['id']:4} {q['script']:8} {rank or '-':>4} {top:6.3f}  {q['question']}")

    print()
    for script, s in sorted(hits.items()):
        print(f"{script:8}  hit@1 {s['at1']}/{s['n']}   hit@{TOP_K} {s['at5']}/{s['n']}")


def eval_answers(env: str, questions: list[dict]) -> None:
    runtime_arn = stack_outputs(f"RagAppStack-{env}")["AgentRuntimeArn"]
    client = boto3.client("bedrock-agentcore", region_name=REGION)
    for i, q in enumerate(questions):
        if i:
            time.sleep(ANSWER_PAUSE)  # an answer takes 2-3 model calls; the quota is 10 a minute
        response = client.invoke_agent_runtime(
            agentRuntimeArn=runtime_arn,
            qualifier="DEFAULT",
            runtimeSessionId=str(uuid.uuid4()),  # fresh session: no history between questions
            contentType="application/json",
            accept="application/json",
            payload=json.dumps({"prompt": q["question"]}).encode("utf-8"),
        )
        reply = json.loads(response["response"].read())
        print(f"=== {q['id']} ({q['script']}) {q['question']}")
        print(f"expected: {q['expected_answer']}")
        print(f"answer:   {reply.get('answer') or reply.get('error')}")
        print(f"sources:  {', '.join(s['title'] for s in reply.get('sources', [])) or '-'}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--answers", action="store_true", help="also ask the deployed agent each question")
    args = parser.parse_args()

    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))["questions"]
    eval_retrieval("dev", questions)
    if args.answers:
        print()
        eval_answers("dev", questions)
    return 0


if __name__ == "__main__":
    sys.exit(main())
