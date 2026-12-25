# ADR-005: Hybrid retrieval (BM25 + vectors + rerank) for the policy assistant

- **Status:** Accepted
- **Date:** 2026-12-20
- **Scope:** Refund & Policy Assistant, retrieval step
- **Principles:** P3, P4, P5

## Context

Policy questions mix exact terms ("gift card", "25 EGP", "ORD-1002") with loose paraphrases ("can I send back shoes I wore once?"). The corpus is small (about 400 policy documents in Arabic and English, roughly 20k chunks), but the answers have to be exact: the wrong return window is a real cost. Country matters too, since Egypt and KSA have different windows and fees.

## Options

| | **A. Vector search only** | **B. BM25 only (Postgres full-text)** | **C. Hybrid: BM25 ∥ vector, RRF fusion, cross-encoder rerank** |
|---|---|---|---|
| Paraphrases | Good | Weak | Good |
| Exact terms, numbers, ids | Weak | Good | Good |
| Arabic morphology | Depends on the embedding model | Needs normalisation | Both signals help |
| Latency (P95) | ~30 ms | ~20 ms | ~120 ms with rerank |
| Works if the vector index is down | No | Yes | Yes, degrades to BM25 |

## Decision

**Option C.** Both retrievers run in parallel inside the Hybrid Retriever, results are fused with Reciprocal Rank Fusion, and the top 20 are reranked on CPU to 4. A metadata filter keeps only the user's country (plus "ALL") and the currently effective version. BM25 lives in the same Postgres as pgvector (ADR-002), so the hybrid adds no new system.

## Consequences

- **Positive:** exact numbers and paraphrases both retrieve well, and losing the vector index degrades quality instead of taking the assistant down.
- **Negative:** about 90 ms more than vector-only, and two signals to tune. The golden set's retrieval cases guard the fusion weights.
- **Revisit when:** a multilingual embedding model passes the retrieval eval on exact-term cases by itself, or the corpus grows past ~1M chunks.
