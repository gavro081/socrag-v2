# Persist chat turns in DynamoDB

**Who / when:** Codex, 2026-12-12

## Done

- Added the Conversations and Messages tables to
  [RagAppStack](../../infra/rag_app_stack.py). [Chat Lambda](../../rag/chat_lambda/handler.py)
  checks ownership, saves questions before invoking AgentCore and stores answers with citations.
  The frontend reuses the turn UUID on Retry and offers a new chat for stale IDs.
- Local CDK synthesis confirmed both on-demand tables and table-specific grants.
  All 11 tests passed with mocked AWS services. A Node check simulated browser
  retries, starting a fresh chat and clearing the pending state.

## State now

- Tested locally only. No deployment or live AWS tests. To repeat the suite,
  install `requirements-test.txt` and run `python -m unittest discover -s tests -v`.

## Next / open

- Add API routes to list, read and delete conversations. Agree on retention before real use.

## Watch out

- A retry replays a saved answer. After a hard stop, a pending turn can be
  reclaimed after 35 seconds. If AgentCore finished but the answer never reached
  DynamoDB, retrying may invoke it again. Turn lookup reads the conversation
  partition on each follow-up, a trade-off for small research chats.
