# ADR-006: SQL conversation history with hybrid compaction

- **Status:** Accepted
- **Date:** 2026-12-20
- **Scope:** Multi-turn memory of the Refund & Policy Assistant
- **Principles:** P1, P3, P2

## Context

Customers ask follow-ups ("and for a phone?", "what about that order?"), so the assistant needs memory. A chat averages 4 turns but some run past 15. Sending the whole history every turn grows cost and latency linearly, and old turns can push the policy excerpts out of the prompt. History contains personal data, so it falls under PDPL retention and erasure rules, and support agents need to read it when a chat is escalated.

## Options

| | **A. Send the full history every turn** | **B. Vector "memory" (embed past turns, retrieve similar ones)** | **C. SQL history + hybrid compaction** |
|---|---|---|---|
| Prompt size | Grows every turn | Bounded | Bounded (≤ ~900 tokens) |
| Keeps order ids and the current topic | Yes | Often misses them | Yes, as pinned facts |
| Audit, agent hand-off, erasure | Easy | Hard | Easy (rows keyed by session and user) |
| Extra cost | Tokens | Embedding + vector store | One small summarisation call now and then |

## Decision

**Option C.** Every turn is written to the Conversation Store (Postgres) after PII redaction. The prompt gets three parts: the last 4 turns word for word, a rolling summary of older turns (made by a small model only when older history passes ~600 tokens), and pinned facts that are never summarised away (order id, country, language). Short follow-ups also carry the previous question into retrieval.

## Consequences

- **Positive:** prompt cost per turn stays flat, the facts that matter survive long chats, and agents see the same history the bot saw.
- **Negative:** a summary can drop a detail. The multi-turn golden cases test this, and pinned facts cover the most important ones.
- **Revisit when:** sessions regularly exceed ~30 turns, or Round 2 agents need long-term memory across sessions.
