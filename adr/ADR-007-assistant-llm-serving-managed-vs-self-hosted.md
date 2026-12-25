# ADR-007: Managed LLM with a secondary provider for the assistant (self-hosting sized but deferred)

- **Status:** Accepted
- **Date:** 2026-12-21
- **Scope:** Generation model behind the LLM Gateway for the Refund & Policy Assistant
- **Principles:** P1, P3, P4, P5

## Context

ADR-001 chose a managed API for low-volume marketing copy. The assistant is different: it is customer-facing, has a latency target (P95 time to first token ≤ 1.5 s), and runs about 72k turns/day with seasonal peaks (such as White Friday) near 12 turns/s. Prompts carry redacted policy text and order status, never raw identities.

## Options

| | **A. Managed API (KSA endpoint) + secondary provider** | **B. Self-hosted 8B-class model on vLLM** | **C. Self-hosted 70B-class model** |
|---|---|---|---|
| Monthly cost (Section C sizing) | ≈ $3.5k in tokens | 2–3 × 48 GB GPUs (throughput-bound) ≈ $2.2–3.3k + on-call time | 8+ GPUs, far above budget |
| Arabic answer quality | Best available | Usually weaker for 8B models (to be measured on our golden set) | Good |
| Outage handling | Fail over to the second vendor | We own HA and capacity | We own HA and capacity |
| Residency (P1) | KSA endpoint + DPA, redacted prompts | Fully in our VPC | Fully in our VPC |
| Time to production | Days | Weeks | Months |

## Decision

**Option A.** The gateway routes to a pinned model snapshot at the primary provider and fails over to a second provider, then to extractive answers if both are down. The self-hosted path is sized now (Section C: about 34 GB per replica for weights plus KV cache, and about 3 GPUs at the seasonal peak because prefill throughput, not memory, is the limit), so we can switch quickly if conditions change.

## Consequences

- **Positive:** best quality, no GPU operations, and an outage plan with two independent vendors.
- **Negative:** token spend grows with traffic, and the vendor can deprecate a model snapshot. Pinning plus the eval gate catches behaviour changes before they reach customers.
- **Revisit when:** volume passes ~3× today (self-hosting becomes clearly cheaper), a regulator requires all inference in-country with no managed endpoint, or an open model matches the golden-set scores.
