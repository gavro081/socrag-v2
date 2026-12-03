"""The SocRAG agent, served by AgentCore Runtime (POST /invocations, GET /ping on port 8080).

Request:  {"prompt": "How many times can I retake an exam?"}
Response: {"answer": "...", "sources": [{"title", "source_url", "score", "excerpt"}]}

Environment:
    KNOWLEDGE_BASE_ID  Knowledge Base to search
    MODEL_ID           Bedrock model or inference profile id
    STUB_MODE          "true" -> echo the question without calling any model
    REGION             AWS region (default eu-north-1)

Run locally against the real Knowledge Base:
    KNOWLEDGE_BASE_ID=... MODEL_ID=... STUB_MODE=false python agent.py
    curl -s localhost:8080/invocations -H 'content-type: application/json' -d '{"prompt": "..."}'
"""

import logging
import os

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent, tool
from strands.models import BedrockModel

REGION = os.environ.get("REGION", "eu-north-1")
KNOWLEDGE_BASE_ID = os.environ.get("KNOWLEDGE_BASE_ID", "")
MODEL_ID = os.environ.get("MODEL_ID", "eu.anthropic.claude-haiku-4-5-20251001-v1:0")
STUB_MODE = os.environ.get("STUB_MODE", "false").lower() == "true"
RESULTS_PER_SEARCH = 5

SYSTEM_PROMPT = """\
You answer questions from students of FINKI (Faculty of Computer Science and Engineering, \
Ss. Cyril and Methodius University in Skopje) about the faculty's rules and procedures.

Rules:
- Before answering any question about rules, deadlines, grades, exams or procedures, call \
search_faculty_documents. The documents are in Macedonian Cyrillic, so write search queries \
in Macedonian Cyrillic. If the question is in Latin-script Macedonian (for example \
"kolku pati mozam da polagam ispit"), convert it to Cyrillic for the search. You may search \
more than once with different wording.
- Answer only from the search results. If they do not contain the answer, say that you could \
not find it in the faculty documents and suggest asking the Student Office \
(Студентска служба). Never guess a rule, number or deadline.
- Name the document and, when there is one, the article (Член) each rule comes from.
- If a search result has a NOTE, tell the student what it says, because it means the rule \
may be out of date.
- Reply in the language and script of the question: Cyrillic Macedonian -> Cyrillic, \
Latin-script Macedonian -> Latin script, English -> English.
- Keep answers short and direct.
"""

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("socrag.agent")

app = BedrockAgentCoreApp()
kb_client = boto3.client("bedrock-agent-runtime", region_name=REGION)

# One agent per session: AgentCore keeps a session on the same instance, so the
# conversation history survives between messages of the same chat.
_sessions: dict[str, tuple[Agent, list[dict]]] = {}


def _format_results(results: list[dict], sources: list[dict]) -> str:
    if not results:
        return "No matching passages found."
    blocks = []
    for i, result in enumerate(results, 1):
        metadata = result.get("metadata", {})
        title = metadata.get("title", "unknown document")
        source_url = metadata.get("source_url", "")
        text = result["content"]["text"]
        score = round(result.get("score", 0.0), 3)
        header = f"[{i}] {title} (relevance {score})"
        note = metadata.get("assistant_note")
        if note:
            header += f"\nNOTE: {note}"
        blocks.append(f"{header}\n{text}")
        if not any(s["title"] == title for s in sources):
            sources.append({"title": title, "source_url": source_url, "score": score,
                            "excerpt": text[:300]})
    return "\n\n---\n\n".join(blocks)


def _new_agent() -> tuple[Agent, list[dict]]:
    sources: list[dict] = []

    @tool
    def search_faculty_documents(query: str) -> str:
        """Search FINKI's official administrative documents (study rules, exam rules,
        grading scale, procedures). Returns the most relevant passages with their
        document titles.

        Args:
            query: What to look for, written in Macedonian Cyrillic.
        """
        response = kb_client.retrieve(
            knowledgeBaseId=KNOWLEDGE_BASE_ID,
            retrievalQuery={"text": query},
            retrievalConfiguration={
                "vectorSearchConfiguration": {"numberOfResults": RESULTS_PER_SEARCH}
            },
        )
        log.info("search %r -> %d results", query, len(response["retrievalResults"]))
        return _format_results(response["retrievalResults"], sources)

    agent = Agent(
        model=BedrockModel(model_id=MODEL_ID, region_name=REGION, temperature=0.2),
        system_prompt=SYSTEM_PROMPT,
        tools=[search_faculty_documents],
        callback_handler=None,
    )
    return agent, sources


@app.entrypoint
def invoke(payload: dict, context) -> dict:
    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        return {"error": "Empty prompt."}

    if STUB_MODE:
        return {"answer": f"[stub mode, no model called] You asked: {prompt}", "sources": []}

    session_id = getattr(context, "session_id", None) or "local"
    if session_id not in _sessions:
        _sessions[session_id] = _new_agent()
    agent, sources = _sessions[session_id]
    sources.clear()

    try:
        result = agent(prompt)
    except Exception as exc:  # surface model/permission errors to the caller in this PoC
        log.exception("agent failed")
        return {"error": f"{type(exc).__name__}: {exc}"}
    return {"answer": str(result).strip(), "sources": list(sources)}


if __name__ == "__main__":
    app.run()
