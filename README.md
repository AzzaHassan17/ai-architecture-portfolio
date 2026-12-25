# ai-architecture-portfolio

Deliverables from the **AI Architecture Design** course. Case study: *Marketing Automation System with AI & Agents*.

| Folder | Contents |
|---|---|
| [adr/](adr) | Architecture Decision Records |
| [diagrams/](diagrams) | draw.io diagrams (`.drawio`, with a PNG or `.drawio.html` copy) |
| [docs/](docs) | Wiki pages and notes, one per assignment |
| [governance/](governance) | Architecture principles (machine-readable) |
| [designs/](designs) | Design manifests that the ARB guardrail checks |
| [tools/](tools) | ARB guardrail |
| [capstone/](capstone) | Capstone architecture document and walkthrough slides (PDF) |
| [poc/](poc) | Capstone PoC: runnable Refund & Policy assistant with evals |

## Assignment 1: Governance pack

- Wiki page: [assignment-01-governance-pack.md](docs/assignment-01-governance-pack.md) covers the principles, ADR summary, ARB checklist and guardrail
- Diagram: [Governance Pack](diagrams/Governance%20Pack.drawio)
- ADRs:
  - [ADR-001: Managed LLM API vs self-hosted](adr/ADR-001-managed-llm-api-vs-self-hosted.md)
  - [ADR-002: Vector DB choice](adr/ADR-002-vector-db-choice.md)
  - [ADR-003: Real-time vs batch](adr/ADR-003-realtime-vs-batch-processing.md)
- Automated guardrail: [`tools/arb_guardrail.py`](tools/arb_guardrail.py), which runs on every PR ([workflow](.github/workflows/arb-guardrail.yml))

## Assignment 2: Use-case flow view (abandoned-cart nudge on WhatsApp)

- Diagram: [Abandoned Cart WhatsApp Flow](diagrams/Abandoned%20Cart%20WhatsApp%20Flow.drawio), with page 1 for the chosen option and page 2 for the rejected one
- Notes: [assignment-02-abandoned-cart-whatsapp-flow.md](docs/assignment-02-abandoned-cart-whatsapp-flow.md) (half a page): the two paths, the option comparison and the over-engineering check
- Decision: [ADR-004: Flink event timer + precomputed FBT](adr/ADR-004-abandoned-cart-trigger-flink-timer.md)
- Design manifest: [designs/abandoned-cart-whatsapp.yaml](designs/abandoned-cart-whatsapp.yaml), which passes the guardrail. Checking this design led to a refinement of rule R1: WhatsApp needs phone numbers, so external messaging processors need a lawful basis + DPA rather than redaction

## Capstone: Rawaj AI Platform

A multi-turn Refund & Policy assistant plus real-time personalization for a marketplace in Egypt and Saudi Arabia. It brings together the governance pack, the dual-path flows, the RAG pipeline, the deployment view and the eval plan.

- **Architecture document (Sections A–E):** [capstone/architecture-document.pdf](capstone/architecture-document.pdf)
- **Walkthrough slides:** [capstone/walkthrough-slides.pdf](capstone/walkthrough-slides.pdf)
- **Diagrams** (same component names in all three):
  - [C1 Context](diagrams/C1-Context.drawio) ([PNG](diagrams/C1-Context.png))
  - [C2 Service deployment](diagrams/C2-Service-Deployment.drawio) ([PNG](diagrams/C2-Service-Deployment.png))
  - [C3 Dual path](diagrams/C3-Dual-Path.drawio) ([PNG](diagrams/C3-Dual-Path.png))
- **New ADRs:** [005 Hybrid retrieval](adr/ADR-005-hybrid-retrieval-for-policy-rag.md) · [006 Conversation memory](adr/ADR-006-conversation-memory-sql-hybrid-compaction.md) · [007 LLM serving](adr/ADR-007-assistant-llm-serving-managed-vs-self-hosted.md)
- **PoC:** [poc/](poc), which runs with plain Python and no installs:
  ```bash
  python poc/chat.py --trace          # chat as customer u_1001 (Egypt)
  python poc/evals/run_evals.py       # 24 golden cases + release gate
  ```
- **Demo video:** [Watch on Google Drive](https://drive.google.com/file/d/1MdDhxOT3JefnStj-T4UuLqUhl-fxLnFi/view?usp=sharing)
