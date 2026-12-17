# Agentic Lending Platform (formerly "LendFlow AI")

End-to-end agentic lending platform demonstrating how **MongoDB Atlas**, **LangGraph**, and **Voyage AI** work together to automate the full mortgage lifecycle — from application intake through loan servicing.

---

## Solution Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              FRONTEND (Next.js 15)                         │
│                                                                             │
│   ┌──────────────┐  ┌────────────────────┐  ┌───────────────────────────┐  │
│   │  Borrower    │  │  Loan Officer      │  │  Demo Flow               │  │
│   │  Portal      │  │  Dashboard         │  │  (6 Scenes)              │  │
│   │              │  │                    │  │                           │  │
│   │ • Selection  │  │ • Queue (WebSocket)│  │ • Origination            │  │
│   │ • Form+Valid │  │ • Activity (SSE)   │  │ • Underwriting           │  │
│   │ • Status(SSE)│  │ • HITL Review      │  │ • Approval               │  │
│   │ • Your docs  │  │ • Total-Time Card  │  │ • Closing                │  │
│   │ • Assistant  │  │ • Decision Summary │  │ • Funding                │  │
│   │   chat +     │  │ • Tech Rail        │  │ • Servicing              │  │
│   │   Gen UI     │  │                    │  │                           │  │
│   └──────┬───────┘  └────────┬───────────┘  └───────────────────────────┘  │
│          │                   │                                              │
│          └───────────┬───────┘                                              │
│                      │  REST / SSE / WebSocket                              │
│              ┌───────┴────────┐                                             │
│              │ Custom Server  │  server.mjs — WebSocket proxy for K8s      │
│              │ (http-proxy)   │  /api/* upgrade → backend sidecar           │
│              └───────┬────────┘                                             │
└──────────────────────┼─────────────────────────────────────────────────────┘
                       │
┌──────────────────────┼─────────────────────────────────────────────────────┐
│                      ▼       BACKEND (FastAPI)                             │
│                                                                             │
│   ┌──────────────────────────────────────────────────────────────────────┐  │
│   │                    LangGraph Agent Pipeline                          │  │
│   │                                                                      │  │
│   │   ┌────────────┐     ┌──────────────────────────┐                   │  │
│   │   │ Supervisor │────▶│ Parallel Gather           │                  │  │
│   │   │ (routing)  │◀────│  ├─ doc_verifier          │                  │  │
│   │   │            │     │  └─ credit_puller          │                  │  │
│   │   │ Bounded    │     └──────────────────────────┘                   │  │
│   │   │ autonomy   │                │                                   │  │
│   │   │ 4 modes:   │     ┌──────────▼───────────┐                      │  │
│   │   │ observe    │     │ Loan App Agent       │                      │  │
│   │   │ suggest    │     │ • Doc verify          │                      │  │
│   │   │ bounded    │     │ • Credit pull         │                      │  │
│   │   │ auto       │     │ • LLM analysis        │                      │  │
│   │   │            │     └──────────┬───────────┘                      │  │
│   │   │ Retry: 3x  │               │                                   │  │
│   │   │ safe_node   │    ┌──────────▼───────────┐                      │  │
│   │   │ wrapper     │    │ Underwriter Agent     │                      │  │
│   │   └─────┬──────┘    │ • 7-stage aggregation  │                      │  │
│   │         │            │ • GDS/TDS + stress test│                      │  │
│   │         │            │ • Policy RAG           │                      │  │
│   │         │            │ • Structured output    │                      │  │
│   │         │            │   (Bedrock tool_use)   │                      │  │
│   │         │            └──────────┬───────────┘                      │  │
│   │         │                       │                                   │  │
│   │         ▼                       ▼                                   │  │
│   │   ┌────────────┐         ┌──────────────┐                          │  │
│   │   │ HITL Gate  │◀────────│ Decision     │                          │  │
│   │   │            │         │ Logic        │                          │  │
│   │   │ interrupt()│         │              │                          │  │
│   │   │ + resume   │         │ • Risk score │                          │  │
│   │   │ via        │         │ • OSFI B-20  │                          │  │
│   │   │ Command()  │         │ • Policy     │                          │  │
│   │   │            │         │   thresholds │                          │  │
│   │   │ MongoDBSaver         └──────────────┘                          │  │
│   │   │ checkpoints│                                                   │  │
│   │   └──────┬─────┘   Officer actions:                                │  │
│   │          │          • Approve (+ conditions)                        │  │
│   │          │          • Decline (+ reason)                            │  │
│   │          │          • Modify & continue (override terms)            │  │
│   │          ▼                                                          │  │
│   │   ┌────────────┐                                                   │  │
│   │   │ COMPLETE   │  Log + set completed_at                           │  │
│   │   └────────────┘                                                   │  │
│   └──────────────────────────────────────────────────────────────────────┘  │
│                                                                             │
│   ┌────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐   │
│   │ Application│  │ Pipeline     │  │ Extraction   │  │ Circuit      │   │
│   │ Agent      │  │ Lock         │  │ Service      │  │ Breaker      │   │
│   │ (Chatbot)  │  │ (TTL-based)  │  │ (Bedrock     │  │              │   │
│   │ SSE stream │  │              │  │  Converse)   │  │              │   │
│   │ Generative │  │              │  │              │  │              │   │
│   │ UI (2 comp)│  │              │  │              │  │              │   │
│   └────────────┘  └──────────────┘  └──────────────┘  └──────────────┘   │
│                                                                             │
│   ┌────────────┐  ┌────────────┐  ┌──────────────┐                       │
│   │ Bedrock    │  │  │  │ Voyage AI     │        │
│   │ Claude     │  │  │  │  Multimodal   │        │
│   │ Haiku 4    │  │  │  │  Embeddings   │        │
│   │ + tool_use │  │  │  │ (multimodal)  │        │
│   └────────────┘  └────────────┘  └──────────────┘                       │
└────────────────────────────────────┬────────────────────────────────────────┘
                                     │
┌────────────────────────────────────┼────────────────────────────────────────┐
│                                    ▼     MONGODB ATLAS                      │
│                                                                             │
│   ┌─────────────┐  ┌──────────────┐  ┌────────────────┐  ┌──────────────┐ │
│   │ Document    │  │ Atlas Vector │  │ Aggregation    │  │ Change       │ │
│   │ Model       │  │ Search       │  │ Framework      │  │ Streams      │ │
│   │             │  │ (Voyage AI)  │  │                │  │              │ │
│   │ applications│  │              │  │ 7-stage risk   │  │ Real-time    │ │
│   │ borrowers   │  │ documents    │  │ scoring        │  │ WebSocket    │ │
│   │ documents   │  │ policies     │  │ pipeline       │  │ SSE feeds    │ │
│   │ credit_rpts │  │              │  │                │  │              │ │
│   │ interventions  └──────────────┘  └────────────────┘  └──────────────┘ │
│   │ conversations│                                                         │
│   └─────────────┘                                                          │
│                                                                             │
│   ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐ │
│   │ Standard     │  │ MongoDBSaver │  │ Pipeline     │  │ HITL Audit   │ │
│   │ Collections  │  │ Checkpoints  │  │ Locks        │  │ Log          │ │
│   │ $setWindow-  │  │              │  │              │  │              │ │
│   │ Fields       │  │ checkpoints  │  │ TTL-based    │  │ Immutable    │ │
│   │ payments     │  │ chkpt_writes │  │ distributed  │  │ officer      │ │
│   │ agent_activity│ │ chkpt_meta   │  │ concurrency  │  │ decisions    │ │
│   └──────────────┘  └──────────────┘  └──────────────┘  └──────────────┘ │
└─────────────────────────────────────────────────────────────────────────────┘
```

## Agent Pipeline Flow

```
                    ┌─────────────────────────────────────────────────┐
                    │                 START                            │
                    └──────────────────────┬──────────────────────────┘
                                           │
                    ┌──────────────────────▼──────────────────────────┐
                    │              SUPERVISOR                          │
                    │                                                  │
                    │  Autonomy Modes:                                 │
                    │  • observe  — pauses before non-terminal nodes  │
                    │  • suggest  — requires officer approval         │
                    │  • bounded  — autonomous + HITL escalation      │
                    │  • auto     — fully autonomous                  │
                    │                                                  │
                    │  Retry: last_error + retry_count < 3 → retry    │
                    │  Blocking: pending blocking interventions →      │
                    │            pause (status=action_required)        │
                    │  Gather: gather_attempts counter prevents loops  │
                    │                                                  │
                    │  Routing:                                        │
                    │  • blocking interventions → complete (paused)    │
                    │  • not gathered → parallel (doc_verifier +      │
                    │                   credit_puller via Send)        │
                    │  • docs not verified → loan_app                 │
                    │  • risk_score null → underwriter                │
                    │  • decision=escalate → hitl_gate                │
                    │  • decision=approve/decline → complete           │
                    └──┬──────────┬────────────┬──────────┬───────────┘
                       │          │            │          │
          ┌────────────▼──┐  ┌───▼─────────┐  │  ┌───────▼───────┐
          │  PARALLEL     │  │ UNDERWRITER │  │  │   COMPLETE    │
          │  GATHER       │  │ AGENT       │  │  │               │
          │               │  │             │  │  │ Log pipeline  │
          │ doc_verifier  │  │ 1. Run 7-   │  │  │ complete      │
          │  + credit_    │  │    stage     │  │  │ Set completed │
          │    puller     │  │    aggreg.   │  │  │ _at timestamp │
          │  (via Send)   │  │ 2. GDS/TDS  │  │  └───────────────┘
          │               │  │ 3. Stress   │  │
          │ → loan_app    │  │    test     │  │
          └───────┬───────┘  │ 4. Policy   │  │
                  │          │    RAG      │  │
          ┌───────▼───────┐  │ 5. Tool use │  │
          │  LOAN APP     │  │    (struct  │  │
          │  AGENT        │  │    output)  │  │
          │               │  │ 6. Decision │  │
          │ 1. Fetch docs │  │ 7. Persist  │  │
          │ 2. Verify IDs │  │    metrics  │  │
          │ 3. Pull credit│  └──────┬──────┘  │
          │ 4. LLM analyze│         │         │
          │ 5. Update     │         │    ┌────▼──────────┐
          │    status     │         │    │  HITL GATE    │
          └───────┬───────┘         │    │               │
                  │                 │    │ interrupt()   │
                  │                 │    │ ──► pause     │
                  └────► SUPERVISOR ◄───│               │
                                        │ Officer:      │
                                        │ • approve     │
                                        │ • decline     │
                                        │ • modify +    │
                                        │   continue    │
                                        │   (override   │
                                        │    terms →    │
                                        │    re-gather  │
                                        │    + re-      │
                                        │    underwrite)│
                                        │               │
                                        │ resume via    │
                                        │ Command()     │
                                        └───────────────┘
```

## Where MongoDB Shines

| Capability                | How It's Used                                                                                                                     | Grade |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------- | ----- |
| **Document Model**        | Loan applications, interventions, and conversations grow through lifecycle stages — one document per entity, no schema migrations | A     |
| **Atlas Vector Search**   | Policy RAG via Voyage AI multimodal embeddings (voyage-multimodal-3.5) — `queryVector` with pre-computed embeddings               | A     |
| **Aggregation Framework** | 7-stage risk scoring pipeline ($match→$lookup×2→$addFields×3→$project); $setWindowFields rolling-window payment/EWS analytics     | A     |
| **Change Streams**        | Real-time WebSocket queue + SSE status/activity feeds, labeled in UI                                                              | A     |
| **MongoDBSaver**          | LangGraph checkpoint persistence for HITL interrupt/resume across restarts                                                        | A     |

## BIAN Data Model Alignment

The staging build aligns this demo with the **BIAN banking data model** (BIAN spec `v4_34`). Everything above the persistence layer — services, agents, routes, the HTTP API, and the frontend — keeps this demo's native snake_case shape; only what crosses the storage boundary is translated into BIAN camelCase.

- **One consolidated database.** `DATABASE_NAME` selects the single `leafy_bank_bian` database that holds both the umbrella BIAN banking records and this demo's agentic infrastructure. The LangGraph-managed `checkpoints` collections are handled separately by MongoDBSaver.
- **Collection-name indirection.** `db/collections_config.py` is the single source of truth for physical collection names. Every logical collection resolves through `coll()` / `NAMES` and is overridable at runtime via `COLL_<LOGICAL>` env vars (e.g. `COLL_PAYMENTS=loanRepayments`) — so a migration step renames a collection with **zero code edits**, defaulting to today's exact names when no env override is set.
- **Translate at the storage boundary (Playbook Option A).** `db/storage_mapping.py` and `db/bian_field_maps.py` translate whole documents and query keys between the runtime snake_case shape and the BIAN storage shape on every read/write. The translation is a round-trip guarantee: `from_storage(c, to_storage(c, doc)) == doc`, pinned by `tests/test_bian_mapping.py` against fixtures cut from the migration output (`tests/fixtures/migrated_bian_samples.json`).
- **Representative mappings:**

| Logical (snake_case, runtime)                     | BIAN storage (camelCase)                                                        |
| ------------------------------------------------- | ------------------------------------------------------------------------------- |
| `applications.application_id`                     | `applications.loansId`                                                          |
| `gds_ratio`, `tds_ratio`, `stress_gds`, `stress_tds`, `ltv`, `risk_score`, `risk_tier`, `primary_credit_score`, `decision_reasoning`, `status_detail` | nested `assessment.*` record (e.g. `assessment.grossDebtServiceRatio`, `assessment.riskScore`) |
| `status_history`                                  | `maintenance.statusHistory`                                                     |
| `borrower_ids` (flat customer refs)               | `[{ "customerId": "CUST-…", "role": "PRIMARY" \| "CO_APPLICANT" }]`              |

- **Shared party directory.** `customers` is the shared BIAN party directory in `leafy_bank_bian`, owned by the umbrella accounts service — this demo reads and upserts into it but deliberately does not own its indexes. The legacy `borrowers` collection is retired by the migration.

## Tech Stack

| Layer         | Technology                                                                                                           |
| ------------- | -------------------------------------------------------------------------------------------------------------------- |
| Frontend      | Next.js 15 (App Router), React 19, LeafyGreen UI, custom server.mjs (WebSocket proxy for K8s)                        |
| Backend       | FastAPI, LangGraph 0.4+, Python 3.13 (managed by uv)                                                                |
| Database      | MongoDB Atlas — shared `leafy_bank_bian` database (13 standard collections + shared `customers` + 3 LangGraph infra) |
| AI/ML         | AWS Bedrock Claude Haiku 4 (tool_use for structured output), Voyage AI multimodal embeddings (voyage-multimodal-3.5) |                                                              |
| Deployment    | Docker Compose (local), K8s (staging/prod)                                                                    |

## Agent Features

### Structured Output via Tool Use

The underwriter agent uses **Bedrock Converse API with tool definitions** to produce structured JSON analysis:

- Risk factors (array)
- Mitigating factors (array)
- Recommended conditions (array)
- Policy violations with policy_id references
- Confidence score (0-1)
- Narrative summary

### Autonomy Model

Four autonomy modes control agent behavior through the supervisor:

| Mode       | Behavior                                                              |
| ---------- | --------------------------------------------------------------------- |
| `observe`  | Pauses before every non-terminal node for officer review              |
| `suggest`  | Requires explicit officer approval before proceeding                  |
| `bounded`  | Acts autonomously within policy limits; HITL escalation on thresholds |
| `auto`     | Fully autonomous — no human gates                                     |

Default is `bounded`. HITL escalation triggers: high purchase price (>$500K), elevated GDS (>0.36) or TDS (>0.41) ratios, and other configurable thresholds.

### OSFI B-20 Stress Test

Every application is stress-tested at `max(contract_rate + 2%, 5.25%)`. LTV-aware: insured mortgages (LTV > 80%) use tighter limits (GDS 35%, TDS 42%) vs conventional (GDS 39%, TDS 44%). Explicit pass/fail with GDS/TDS at the stress rate. Failure → automatic decline with regulatory reason. Stress metrics (`stress_gds`, `stress_tds`, `stress_rate`, `gds_limit`, `tds_limit`, `is_insured`) are persisted to state and MongoDB.

### Intervention Pipeline

Pipeline agents create typed interventions that surface as borrower-facing action cards in the AI chat:

- `stress_test_failure` — OSFI B-20 stress test failed (blocking)
- `income_data_required` — combined income is zero/missing (blocking)
- `credit_score_required` — primary credit score unavailable (blocking)
- `missing_document` — required document types missing (blocking) — pipeline pauses until borrower uploads
- `credit_data_unavailable` — credit bureau data not retrieved (advisory)
- `document_processing_error` — PDF extraction failed (advisory)
- `additional_info_required` — escalation notification for officer review (advisory)

Interventions include separate `internal_context` (for officer/pipeline use) and `borrower_context` (safe to display in chat). **Blocking interventions pause the pipeline** — the supervisor detects pending blocking interventions and sets status to `action_required`, stopping execution until the borrower resolves them. When the last blocking intervention is resolved, the system auto-triggers `/agent/{id}/re-evaluate` to restart the pipeline. The `InterventionCard` in the chat UI renders "Upload Document" buttons for `missing_document` interventions, calling the demo-upload API endpoint to upload pre-seeded correction PDFs.

### Application Agent (AI Chat)

Context-aware conversational assistant with **Generative UI** — the agent renders interactive React components inline in chat messages alongside text responses:

- **Generative UI Components** — 2 tracking-focused components rendered inline based on conversation context. The borrower sees high-level status only, so rate/affordability/payment/scenario "shopping" tools were removed — the assistant stays about tracking the submitted application:
  - **DocumentChecklist** — real-time status of required vs. submitted documents with progress bar
  - **ClosingTimeline** — post-approval 4-step timeline (rate lock → doc prep → signing → funding)
- **Architecture** — Backend detects components via keyword matching (`UI_TRIGGERS`) with status gates, emits `ui_component` SSE events with structured data, frontend maps to React via `ComponentRegistry`. LLM context injection tells the model which visuals are shown so text complements rather than duplicates.
- **Unified capability catalog** — single `COMPONENTS_CATALOG` (in `chatConstants.js`) drives welcome tiles, capability bar, capabilities panel, pre-render announcement and trigger keywords. Adding a component is one catalog entry.
- **WelcomeCard** — first-message greeting surface with capability tiles (varies for pre-app vs. submitted app), dismissible.
- **Capability Bar** — CSS-grid quick-action tiles with mini SVG icons; newly-unlocked actions animate in (`capabilityUnlock`) as status progresses.
- **Typing-ahead suggestions** — debounced 120ms ranked matcher (`getTypeAheadSuggestions`) surfaces best-matching catalog entries as you type.
- **Proactive "Try" pills** — when the last assistant message references a capability but didn't render it, a suggestion pill invites the borrower to open that component (`getProactiveComponentSuggestion`).
- **Stop button** — send button swaps to Stop while streaming; `abort()` cancels in-flight request via AbortController.
- **Component Announcement** — pre-render strip fades/morphs into the inline component using the `announcementMorph` keyframe.
- **Stage-aware prompt** — response tone and content calibrated by application status (pre-submission, processing, underwriting, review, approved, declined)
- **Tool transparency** — per-tool latency, result counts, source badges ("Your application", "Lending policies"), expandable reasoning disclosure
- **Context strip** — persistent bar showing borrower name, app ID, status, mortgage amount
- **Proactive system messages** — status change notifications injected as centered banners
- **Categorized suggested questions** — `{text, category}` pills with progressive decay (3 → 2 → 1 as conversation grows); intervention-driven questions persist
- Streaming markdown responses via SSE (fenced code blocks + safe `[text](url)` links), intervention cards with document upload, policy RAG citations, conversation persistence, safety filter

### Officer Overrides (HITL)

Officers can:

- **Approve** with optional conditions
- **Decline** with reason (surfaces policy violations in Decision Summary)
- **Modify and re-underwrite** — override loan amount or rate and add conditions. Sends `modify_and_continue` with `overrides` and `conditions` to the backend. A loan-amount override also derives the effective down payment from the unchanged purchase price; the selected rate is used for payments, GDS/TDS, and the stress test. Derived underwriting state resets to force fresh gathering and assessment. The returned outcome is authoritative: the application can approve, decline, or return to HITL when a trigger such as the unchanged purchase-price threshold still applies.
- All decisions carry the reviewing officer's `officer_id` (the seeded Curtis Dean persona) for an immutable audit trail (written to `hitl_audit` collection). `hitl_gate` resolves the officer's name via `get_officer_display()` so the activity log and `status_detail` read "Approved by Curtis Dean (Loan Officer)."
- HITL context is auto-fetched with risk metrics enriched from LangGraph checkpoint state
- Checkpoint validation: backend checks for pending interrupts before resuming; seeded apps without checkpoints get direct status updates

### Pipeline Lock Safety

TTL-based distributed locks in the `pipeline_locks` collection prevent concurrent pipeline execution per application. The `/run` endpoint uses a `lock_released` threading event to prevent double-release between timeout handler and finally block. HITL resume also acquires/releases the lock.

### Error Recovery

- `safe_node` wrapper catches agent errors → writes to state → supervisor retries (up to 3x)
- Node execution timeout (120s default) with `future.cancel()` to prevent thread pool exhaustion
- Bedrock calls retry with exponential backoff (throttle/timeout)
- Transient vs permanent error classification
- Application deduplication prevents double-execution
- Circuit breaker pattern for external service calls
- `atexit` handler shuts down the node executor on process exit

## Demo Screens

### 1. Borrower Portal

Phase-based flow: **profile selection → application form → real-time tracking**. The post-submission experience is deliberately **Amazon-style and agent-free** — the borrower sees high-level status only, and the single "Personal Lending Assistant" is the only AI identity they perceive (the multi-agent pipeline behind the scenes is never surfaced; that transparency lives only on the officer side).

- **Borrower Selection** — 5 seeded profiles (auto-approve, officer review, borderline, decline, doc issue). Cards with stats, narrative, risk factors, pipeline hint badge.
- **Application Form** — co-applicant fields, amortization calculator, validation with LeafyGreen `TextInput`.
- **Your Documents** — high-level panel of submitted documents and their status (the borrower's own information; not a technical document-model viewer).
- **Status Tracker** — Amazon-style tracking with **5 high-level milestones** (Received → In Review → Decision → Closing → Funded). Internal pipeline stages (document verification, credit, underwriting, officer review) all roll up into "In Review". A single "Personal Lending Assistant" status line + an **"Action Needed"** callout surfacing any info the loan officer requested (with document upload). No agent names, activity feed, or underwriting metrics (risk score/tier, GDS/TDS, credit score).
- **Outcome Cards** — ApprovalContextCard (qualitative "Your Application Was Approved"), DeclineCard (plain-language reason + actionable guidance, no ratios/scores), SavingsSummary ("Your Approval Summary" — Approved Rate / Monthly Payment / Loan Amount).
- **AI Chat (Personal Lending Assistant)** — streaming markdown with two inline tracking components (document checklist, closing timeline). Unified `COMPONENTS_CATALOG` drives welcome tiles, capability bar, capabilities popover and trigger keywords. WelcomeCard, typing-ahead suggestions, proactive "Try" pills, Stop/abort, component pre-announcement morph. Source badges, reasoning disclosure. Context strip, proactive status notifications (one per milestone, deduped). Policy RAG citations, intervention cards with document upload.

### 2. Loan Officer Dashboard

Full-featured officer workspace with real-time data flows and human-in-the-loop decisioning, recently redesigned to be **action-first and simplified**: the decision the officer needs to make leads, and the technical depth is available on demand rather than always-on. Dual-rail architecture on the right side. Unlike the borrower, the officer sees **full underwriting detail and the multi-agent pipeline** — all the transparency the borrower view deliberately hides.

- **Officer Identity** — a single seeded loan officer (**Curtis Dean**, "Loan Officer", NMLS #) lives in the `officers` collection, served by `GET /officers/current`. Shown as an `OfficerIdentityCard` (avatar + name + title + NMLS) atop the Agent Rail, and their `officer_id` is sent on every HITL decision.
- **Application Queue** — real-time via WebSocket + Change Stream, filterable and sortable, amber accent on review-needed apps. Pre-populated with the 5 seeded applications plus decorative seed sample apps (`APP-DEMO-*`), so the queue reads as live on load.
- **Total-Time Card** — a persistent processing-time card pinned to the center column. It breaks the end-to-end turnaround time into status stages and **pauses the clock while the case waits on the borrower** (`action_required` — "awaiting borrower · clock paused"), so the elapsed number is the honest regulatory turnaround time, not wall-clock.
- **Application Detail** — borrower info, risk assessment, credit reports, documents. Includes **Pipeline Explorer** (7-stage aggregation viz) and **Document Search** (Atlas Vector Search).
- **Action-First Center Column** — the executing phase leads with the decision the officer must make: while the pipeline is still running the **Pipeline Step Tracker** stays primary; once a decision is pending (HITL) or made (approved/declined), the **HITL Review** or **Decision Summary** becomes the top hero and the pipeline tracker collapses beneath it behind a **"Pipeline progress"** toggle. Larger typography in the middle section for review-focused legibility.
- **Pipeline Step Tracker** — one consolidated, expandable **3-stage tracker** (Origination / Underwriting / Decision Review). Each stage is a collapsible box — collapsed shows a state pill + elapsed time; expanded shows the real sub-steps + live metrics (risk score, GDS/TDS, credit score) — with the active stage auto-expanded. The full **Workflow Canvas** (Canvas 2D engine, parallel `doc_verifier`/`credit_puller` nodes, comet trails, HITL barrier drama) is demoted behind a **"View diagram"** button that opens it in a LeafyGreen Modal. (Replaces the earlier always-on inline canvas, `StageProgressBar`, and `LiveUnderwritingResults` overlay.)
- **Empty-state Architecture Card** — when no application is selected, a 3-column (Origination / Underwriting / Decision) card lists each stage's agents with capability badges.
- **Agent Activity Log** — SSE feed with color-coded left-borders by action type, noise-action filter, deferred status-gated REST fallback, multi-line markdown-aware reasoning, metric summary strip, HITL gate entry, agent transition dividers, pause/resume.
- **Policy Explorer** — Atlas Vector Search with relevance bars, search provenance, term highlighting, HITL auto-search.
- **Portfolio Intelligence** — Payment trends (SVG trend line), severity-tiered EWS cards, events timeline.
- **HITL Review** — leads with an **AI Recommendation hero** (LLM-generated recommended action badge + one-line reason + confidence + suggested conditions, persisted by the underwriter and surfaced via `/hitl/{id}/context`); "Approve as recommended" carries those suggested conditions. The dense underwriting detail (reasoning, the explicit **Threshold Analysis** panel — price / effective GDS / effective TDS / risk tier vs. policy limits — risk table, activity) collapses behind a toggle. Approve/decline/modify with officer overrides and re-underwriting. GDS/TDS limits centralized in `LoanOfficerDashboard/utils.js` (`GDS_LIMIT`, `TDS_LIMIT`).
- **Decision Summary** — provenance chain, audit trail, before/after comparison for modified decisions. Non-auto decisions are attributed ("Reviewed by Curtis Dean").
- **Agent Rail** (320px) — `OfficerIdentityCard` (officer persona) above the branded "AI Agent Layer" header with live pulse and stats, cyan-to-amber border on HITL. Agent events highlight corresponding canvas nodes.
- **Tech Rail** (340px, **collapsed by default** — the MongoDB internals are opt-in, with the choice persisted to `localStorage`; the collapsed strip offers a single expand toggle) — Change Stream console (ops/sec, cross-rail correlation), Aggregation Pipeline visualizer, Document Model inspector.

### 3. Demo Flow

6-scene scripted walkthrough demonstrating the full lending lifecycle.

- **SceneNavBar** — scene navigation pills with progress connectors, capability counter Badge, single-click speed cycle, Play/Pause/Step/Back/Reset controls.
- **WorkflowCanvas** — Canvas 2D engine (21 nodes, 5 shape types) with multi-particle comet trails, layered glow, technology-aware tooltips, and HITL barrier drama. Shared between Demo Flow and Officer Dashboard.
- **AnnotationOverlay** — compact step annotation bar with progress dots, agent name, clickable capability badges with educational popovers, collapsible reasoning text.
- **PipelineDrawer** — slide-out activity log (right edge toggle, Escape to close, `aria-expanded`).
- **Origination** — multi-document extraction (CRA Notice, Bank Statement, Pay Stub) with progressive field reveal, tab switcher with aggregate confidence Badges, Open Banking headline metrics.
- **Underwriting** — risk ring SVG gauge, top-5 factor bars with positive/negative layout, counterfactual explainer, policy-RAG citations panel.
- **Approval** — HITL review card with Badge-based tier indicator, Approve/Modify/Decline controls, collapsible Repayment Schedule and Regulatory Disclosures.
- **Closing** — closing timeline with workflow canvas: approval detection, closing package (TILA, RESPA), compliance checks, e-sign completion.
- **Funding** — disbursement timeline with 4-step document evolution, double-entry accounting table.
- **Servicing** — portfolio stats grid, top-3 Early Warning System signals, live event feed, 4-step renewal intervention card. Real-time data from `/portfolio/stats`. Focus nodes: `$setWindowFields`, `changeStream`, `vectorSearch`, `mongoAtlas` (servicingAgent node retired from canvas).
- **Completion Screen** — full WorkflowCanvas with all nodes completed (green edges, checkmarks), `TechRecap` card with 5 collapsible sections (Performance Stats, Tech Stack, Cross-Lifecycle Intelligence, By the Numbers).

### 4. Renewal Dashboard

Self-contained **Renewal Agent** workflow for existing customers whose term is nearing maturity — independent of the origination pipeline. The agent scans the portfolio, drafts a personalized renewal offer, and auto-renews the loan on e-signature.

- **Renewal Queue** — the Renewal Agent scans for loans maturing within the next 3 months (seeded from the `renewals` collection), listed soonest-first with current rate/payment, maturity date, and days remaining.
- **Offer Generation** — running the agent computes a new rate (current market rate + retention discount), recomputes the payment on the remaining amortization, and shows the reasoning steps with a Bedrock-generated rationale (deterministic fallback when Bedrock is unavailable). The agent's background work now streams **live** to the foreground via `GET /api/renewals/{id}/offer-stream`: each phase appears as it happens — scan → pull market rate + retention discount → recompute payment → draft rationale (a visible AWS Bedrock "drafting…" wait) → persist — with per-step **tech tags** (MongoDB · renewals, Compute · amortization, AWS Bedrock · Claude, MongoDB · agent_activity) and **latency badges**. The non-streamed `POST /api/renewals/{id}/offer` remains as a fallback.
- **E-Signature → Auto-Renew** — "Send to borrower & e-sign" records a (simulated) signature and rolls the offered terms onto the loan, pushing maturity out 5 years. **Re-scan** restores renewed seed loans to `due` so the demo is repeatable.

## Demo Borrower Profiles

5 seeded profiles exercise every pipeline decision path:

| Profile | Pipeline Path | Key Trigger | Province |
|---------|--------------|------------|----------|
| **Marcus & Sofia Delgado** | Officer Review → Approve | Purchase $875K > $500K threshold | AB |
| **Jane & John Doe** | Auto-Approve | Clean credit (798/772), low ratios, < $500K | BC |
| **John Smith** (solo) | Borderline → Officer Escalate | Credit 695 + stress GDS > 36% → Tier C | ON |
| **Bob & Alice Johnson** | Decline | Stress test failure (GDS 68% vs 39% limit) | ON |
| **Sarah Williams** (solo) | Doc Issue → Fix → Approve | Missing paystubs → blocking intervention → upload via chat → re-evaluate | ON |

Each profile has 14 synthetic PDF documents (government ID, employment letter, paystubs, tax notices, bank statements, purchase agreement, investment statements, property docs, mortgage application, utility bills, credit report, car loan, property tax, property inspection) in `docs/synthetic data/<profile-id>/`. PDFs are generated by `backend/scripts/generate_profile_pdfs.py` using `fpdf2`.

Sarah Williams demonstrates the **full intervention resolution loop**: pipeline detects missing paystubs → creates blocking intervention → pipeline pauses (`action_required` status) → borrower sees InterventionCard in chat with "Upload Pay Stubs" button → uploads pre-seeded PDF via demo-upload API → acknowledges intervention → pipeline re-evaluates → auto-approves.

## Prerequisites

- Python 3.13+
- Node.js 22+
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- MongoDB Atlas cluster (M10+ for Change Streams, or M0 without real-time features)
- AWS credentials with Bedrock access (Claude Haiku 4)
- Voyage AI API key (`VOYAGE_API_KEY`) for multimodal embeddings (voyage-multimodal-3.5)
- (Optional) LangSmith API key for observability

## Quick Start

### 1. Backend Setup

```bash
cd backend
cp .env.example .env
# Edit .env with your MongoDB URI, Bedrock model ID, etc.
# If DATABASE_NAME=leafy_bank_bian, also set the COLL_* overrides (see
# "Collection overrides (COLL_*, optional)" under Environment Variables) —
# otherwise reads resolve to plain collection names that don't exist there.

make uv_init && make uv_sync

uv run python -m scripts.create_indexes    # Create collections + indexes
uv run python -m scripts.ingest_pdfs       # Seed 5 borrower profiles (70 PDFs + credit + payments + policies)
uv run uvicorn main:app --host 0.0.0.0 --port 8000
```

### 2. Frontend Setup

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:3000

### 3. Docker

```bash
make build    # Build and start both services
make clean    # Stop and remove containers
```

### 4. Run Tests

```bash
cd backend
uv run pytest    # 132 tests (underwriting math, BIAN storage mapping, interventions, officers, chatbot, circuit breaker, …)
```

## Environment Variables

### Backend (`backend/.env`)

| Variable                   | Required | Description                                      |
| -------------------------- | -------- | ------------------------------------------------ |
| `MONGODB_URI`              | Yes      | MongoDB Atlas connection string                  |
| `DATABASE_NAME`            | Yes      | Database name — `leafy_bank_bian` (shared with the umbrella BIAN banking data) |
| `CHATCOMPLETIONS_MODEL_ID` | Yes      | Bedrock inference profile ARN or model ID        |
| `VOYAGE_API_KEY`           | Yes      | Voyage AI API key for multimodal embeddings      |
| `AWS_REGION`               | No       | AWS region (default: `us-east-1`)                |
| `ORIGINS`                  | No       | CORS origins (default: `http://localhost:3000`)  |
| `CURRENT_5YR_FIXED_RATE`   | No       | Mortgage rate (default: `0.0489`)                |
| `DECLINE_RISK_SCORE`       | No       | Auto-decline threshold (default: `80`)           |
| `ESCALATE_PURCHASE_PRICE`  | No       | HITL escalation threshold (default: `500000`)    |
| `ESCALATE_GDS`             | No       | GDS ratio escalation threshold (default: `0.36`) |
| `ESCALATE_TDS`             | No       | TDS ratio escalation threshold (default: `0.41`) |

### Collection overrides (`COLL_*`, optional)

`leafy_bank_bian` stores this demo's collections under a `lending` prefix and uses BIAN names for shared records. When `DATABASE_NAME` points at `leafy_bank_bian`, set these overrides — without them every read resolves to a plain name that does not exist there and returns empty (e.g. "No documents found").

| Variable | Value | Logical collection |
| --- | --- | --- |
| `COLL_APPLICATIONS` | `loans` | applications |
| `COLL_DOCUMENTS` | `lendingDocuments` | documents |
| `COLL_CREDIT_REPORTS` | `creditReports` | credit_reports |
| `COLL_PAYMENTS` | `loanRepayments` | payments |
| `COLL_UNDERWRITING_POLICIES` | `lendingUnderwritingPolicies` | underwriting_policies |
| `COLL_INTERVENTIONS` | `lendingInterventions` | interventions |
| `COLL_CONVERSATIONS` | `lendingConversations` | conversations |
| `COLL_AGENT_ACTIVITY` | `lendingAgentActivity` | agent_activity |
| `COLL_OFFICERS` | `lendingOfficers` | officers |
| `COLL_HITL_AUDIT` | `lendingHitlAudit` | hitl_audit |
| `COLL_PIPELINE_LOCKS` | `lendingPipelineLocks` | pipeline_locks |
| `COLL_RENEWALS` | `lendingRenewals` | renewals |
| `COLL_DEMO_SESSIONS` | `lendingDemoSessions` | demo_sessions |
| `COLL_BORROWERS` | `customers` | borrowers (retired — folded into customers) |
| `COLL_CUSTOMERS` | `customers` | customers (shared directory) |

Resolver: `backend/db/collections_config.py`. Detailed root-cause + verification steps: [`docs/deployment-and-seeding-guide.md`](docs/deployment-and-seeding-guide.md).

### Frontend (`frontend/.env`)

| Variable                  | Required | Description                                                  |
| ------------------------- | -------- | ------------------------------------------------------------ |
| `NEXT_PUBLIC_BACKEND_URL` | No       | Backend URL for API proxy (default: `http://localhost:8000`) |
| `NEXT_PUBLIC_WS_BASE`     | No       | WebSocket URL (default: auto-detected)                       |

## API Endpoints

### REST (33 endpoints)

| Method | Path                                         | Description                                                                             |
| ------ | -------------------------------------------- | --------------------------------------------------------------------------------------- |
| POST   | `/api/applications`                          | Create loan application (supports demo session isolation via `profile_id` + `demo_session_id`) |
| GET    | `/api/applications`                          | List applications (paginated: `?skip=0&limit=50`)                                       |
| GET    | `/api/applications/{id}`                     | Full application with documents + credit reports                                        |
| GET    | `/api/applications/{id}/documents`           | List documents                                                                          |
| GET    | `/api/applications/{id}/timeline-context`    | Borrower-safe context for StatusTracker (interventions + status history; underwriting metrics excluded) |
| GET    | `/api/applications/{id}/risk-pipeline`       | 7-stage aggregation results + stage descriptions                                        |
| GET    | `/api/documents/{id}`                        | Get single document                                                                     |
| GET    | `/api/documents/{id}/pdf`                    | Serve original PDF                                                                      |
| GET    | `/api/documents/{id}/json`                   | Full MongoDB document JSON                                                              |
| GET    | `/api/documents/debug/pdf-paths`             | Debug: resolved PDF paths per seed profile (demo diagnostics)                          |
| POST   | `/api/applications/{id}/documents/upload`    | Upload + extract document via Bedrock (50MB limit, SHA-256 dedup)                       |
| POST   | `/api/applications/{id}/documents/demo-upload/{doc_type}` | Upload a pre-seeded demo PDF for a doc type (extract + embed)        |
| POST   | `/api/documents/search`                      | Atlas Vector Search across documents (supports `application_id` filter)                 |
| POST   | `/api/policies/search`                       | Atlas Vector Search across policies                                                     |
| POST   | `/api/agent/{id}/run`                        | Trigger agent pipeline (with pipeline lock)                                             |
| POST   | `/api/agent/{id}/re-evaluate`                | Re-run pipeline after blocking interventions resolved                                   |
| POST   | `/api/hitl/{id}/decision`                    | Officer decision (approve/decline/modify + overrides + officer_id)                      |
| GET    | `/api/hitl/{id}/context`                     | HITL review context (application + activity + LangGraph checkpoint enrichment)          |
| GET    | `/api/officers/current`                      | Current reviewing loan officer (seeded singleton — Curtis Dean)                         |
| POST   | `/api/chat/{id}/message`                     | Send chat message to Application Agent                                                  |
| POST   | `/api/chat/{id}/message/stream`              | Streaming chat (SSE with tool_call events + citations in done event)                    |
| GET    | `/api/chat/{id}/history`                     | Chat conversation history                                                               |
| GET    | `/api/chat/{id}/interventions`               | Pending interventions (borrower-safe fields)                                            |
| POST   | `/api/chat/{id}/interventions/{iid}/resolve` | Acknowledge/resolve an intervention (auto-triggers re-evaluate if last blocking)        |
| POST   | `/api/chat/general/message`                  | General chat (pre-application, no app context)                                          |
| GET    | `/api/portfolio/stats`                       | Portfolio-level aggregation (active loans, delinquency)                                 |
| GET    | `/api/portfolio/payments`                    | Payment trends with $setWindowFields                                                    |
| GET    | `/api/portfolio/ews`                         | Early Warning System signals from rolling-window payment analytics (auto-samples a loan_id if none provided) |
| GET    | `/api/portfolio/events`                      | Recent events (payments + agent actions)                                                |
| POST   | `/api/demo/reset`                            | Reset demo state (requires `X-Demo-Reset: confirm` header)                              |
| GET    | `/api/renewals`                              | Renewal Agent scan — loans maturing within 3 months (restores renewed seed loans)      |
| POST   | `/api/renewals/{id}/offer`                   | Run the Renewal Agent — compute new terms + draft the renewal agreement                 |
| POST   | `/api/renewals/{id}/sign`                    | Record e-signature and auto-renew the loan onto the new terms                           |

### SSE (5 endpoints)

| Path                                  | Description                                                                                                            |
| ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| GET `/api/applications/{id}/activity` | Stream activity (Change Stream) — borrower-safe: agent identity stripped, underwriting detail redacted                 |
| GET `/api/applications/{id}/status`   | Stream status changes (Change Stream)                                                                                  |
| GET `/api/agent/{id}/run-stream`      | Combined run + stream (LangGraph astream_events) — used by officer dashboard for workflow progression + HITL detection |
| GET `/api/agent/{id}/stream`          | Activity-only stream with backlog (last 50 events) — used for reconnection after HITL resume                           |
| GET `/api/renewals/{id}/offer-stream` | Live Renewal Agent offer generation — one `step` event per phase (tech tag + per-step latency), then `done` with the full offer |

### WebSocket (1 endpoint)

| Path                      | Description                                                                            |
| ------------------------- | -------------------------------------------------------------------------------------- |
| WS `/api/applications/ws` | Real-time application queue (Change Stream, 15s heartbeat, 60s dead-client detection)  |

## MongoDB Collections (13 demo + shared `customers` + 3 LangGraph infra)

| Collection              | Type            | Purpose                           | Key Feature                                                                    |
| ----------------------- | --------------- | --------------------------------- | ------------------------------------------------------------------------------ |
| `borrowers`             | Retired (BIAN)  | Applicant profiles                | Folded into the shared `customers` party directory by the BIAN migration        |
| `customers`             | Shared (BIAN)   | BIAN party directory              | Owned by the umbrella accounts service in `leafy_bank_bian`; read/upserted by this demo |
| `applications`          | Standard        | Loan state machine                | Status history with audit trail                                                |
| `documents`             | Standard        | Extracted PDF data                | Voyage AI embeddings for vector search                                         |
| `credit_reports`        | Standard        | Credit bureau data                | Per-borrower scoring, sorted by borrower order                                 |
| `underwriting_policies` | Standard        | Policy text for RAG               | Voyage AI embeddings, 15 Canadian mortgage rules                               |
| `conversations`         | Standard        | Application Agent chat history    | Per-application message persistence (borrower PII — separate retention policy) |
| `interventions`         | Standard        | Pipeline-to-borrower action items | Typed interventions with dual context (internal + borrower)                    |
| `hitl_audit`            | Standard        | Officer decision audit log        | Immutable — no update/delete operations, indexed by officer_id                 |
| `officers`              | Standard        | Loan officer identity             | Seeded singleton (Curtis Dean) — the reviewing officer, served by `/officers/current` |
| `pipeline_locks`        | Standard        | Distributed concurrency locks     | TTL-based (600s expiry) to prevent concurrent pipeline execution               |
| `renewals`              | Standard        | Loans nearing maturity            | Powers the standalone Renewal Agent (scan → offer → e-sign → auto-renew)        |
| `payments`              | Standard        | Payment history                   | $setWindowFields rolling 90-day analysis + EWS signals                          |
| `agent_activity`        | Standard        | Agent action log                  | Real-time SSE streaming via Change Stream                                       |
| `checkpoints`           | LangGraph       | Graph state snapshots             | MongoDBSaver interrupt/resume                                                  |
| `checkpoint_writes`     | LangGraph       | Write-ahead log                   | Checkpoint durability                                                          |
| `checkpoints_metadata`  | LangGraph       | Checkpoint metadata               | Graph state metadata                                                           |

## Backend Services

| Service                  | Purpose                                                       |
| ------------------------ | ------------------------------------------------------------- |
| `application_service.py` | CRUD, demo app upsert with session isolation, status updates  |
| `dashboard_service.py`   | Portfolio stats, EWS signals, payment trends, recent events   |
| `document_service.py`    | Document management, PDF path resolution                      |
| `extraction_service.py`  | PDF extraction via Bedrock Converse API (resilient — returns error dict on failure) |
| `embedding_service.py`   | Multimodal embeddings via Voyage AI (voyage-multimodal-3.5)   |
| `vector_search_service.py` | Atlas Vector Search queries for documents and policies      |
| `pipeline_lock.py`       | TTL-based distributed locking for pipeline concurrency        |
| `circuit_breaker.py`     | Circuit breaker pattern for external service calls            |

## Security

- Pre-commit hook scans for secrets (`./setup-hooks.sh`)
- PDF uploads validated (content-type + `%PDF` magic bytes + filename sanitization via PurePosixPath, 50MB limit)
- SHA-256 content deduplication on document uploads
- Route parameter validation (app_id regex, doc_id ObjectId, status enum)
- Doc_type allowlist against extraction prompts
- LLM hallucination guardrails in system prompts
- Safety filtering on streaming chat responses
- Officer identity (`officer_id`) on all HITL decisions with immutable audit log
- Borrower-safe context filtering (no `internal_context` exposed to chat)
- Pipeline lock prevents concurrent execution

## Deployment

### Local Development

```bash
docker compose up    # Frontend :3000, Backend :8000
```

### Kubernetes (Kanopy)

Multi-container pod pattern (frontend + backend sidecar). The frontend custom server (`server.mjs`) proxies WebSocket upgrades on `/api/*` paths to the backend sidecar via `http-proxy`. See [KANOPY_DEPLOYMENT_README.md](KANOPY_DEPLOYMENT_README.md).

Environment configs: `environment/staging-combined.yaml`, `environment/production-combined.yaml`

Features: structured JSON logging, health/readiness probes (`/` and `/ready`), graceful Change Stream shutdown, SSE heartbeat (15s), idempotent data ingestion.

## Git Hooks

```bash
chmod +x setup-hooks.sh && ./setup-hooks.sh
```
