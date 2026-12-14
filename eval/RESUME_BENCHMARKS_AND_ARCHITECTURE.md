# ProbeAI — Verified Benchmarks, Metrics & Architecture Reference (Resume Master Pack)

> **Purpose:** Consolidated, FAANG-calibrated engineering reference for **ProbeAI** (AI-powered technical interview & career prep platform). All metrics below are **directly measured** from codebase inspection and `eval/metrics/` benchmark artifacts (no fabricated numbers, no phase-by-phase noise).
>
> **How to use this document:** Every engineering proof point is tagged with **`[BACKEND]`**, **`[AI]`**, or **`[BACKEND] [AI]`** so downstream resume writers can generate tailored bullets for **AI Software Developer** and **AI Engineer** roles without violating truthfulness or overclaiming scope.

---

## 1. System Architecture & Tech Stack

### 1.1 High-Level Architecture

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Frontend SPA (React + TypeScript/JSX + Vite 8 + Tailwind CSS v4 + Radix UI)  │
│  ├─ AI Interview Room (REST / WebSocket token streaming / Live PCM Voice)    │
│  ├─ Multimodal Client Hooks (16k/24k PCM Audio + face-api.js + Whiteboard)   │
│  └─ Monaco Code Editor + Isolated Web Worker Sandbox (Pyodide v0.27.4 WASM)  │
└───────────────────────────────────────┬──────────────────────────────────────┘
                                        │ HTTPS (REST/JWT) & WebSockets
                                        ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ Async Backend (FastAPI 0.165 + Uvicorn 0.55 + Python 3.13.2)                 │
│  ├─ 83 HTTP operations (9 domain routers) + 2 WebSocket endpoints (85 total) │
│  ├─ Auth & Services: JWT + Google OAuth, ATS Resume PDF/DOCX, SM-2, Roadmap  │
│  ├─ Concurrency & Durability:                                                │
│  │    ├─ DistributedSessionLock (Redis Lua → MongoDB TTL Lease → asyncio)    │
│  │    └─ AsyncMongoCheckpointSaver (LangGraph BaseCheckpointSaver)           │
│  ├─ Agentic Core (LangGraph 1.2.24 — 14-Node Cyclic StateGraph):             │
│  │    ├─ Human-in-the-loop interrupt()/resume + mid-turn command routing     │
│  │    ├─ 3 Round-Specialized Pydantic Critics + JSON Repair + CPU Fallback   │
│  │    └─ Adaptive Policy Engine (difficulty & topic progression)             │
│  └─ Telemetry: OpenTelemetry spans + LangSmith flag + JSONL/CSV MetricsLogger│
└──────────────────────────┬───────────────────────────────┬───────────────────┘
                           │                               │
                           ▼                               ▼
┌───────────────────────────────────────┐ ┌────────────────────────────────────┐
│ Persistence (MongoDB Atlas + Beanie)  │ │ LLM & Voice (google-genai 3.6.1)   │
│  └─ 20 Document models + Checkpoints  │ │  ├─ gemini-3.5-flash-lite (Text)   │
└───────────────────────────────────────┘ │  └─ gemini-3.8-live (Audio WS)     │
                                          └────────────────────────────────────┘
```

### 1.2 Verified Tech Stack by Layer

| Layer | Technologies & Implementation Details | Primary Code Locations |
|---|---|---|
| **Agentic Orchestration `[AI]`** | **LangGraph `1.2.24`** 14-node cyclic `StateGraph` (`ask_opening`, `wait_for_answer` via `interrupt()`, `give_hint`, `skip_to_next_topic`, `pause_session`, `behavioral_critic`, `system_design_critic`, `dsa_technical_critic`, `decide`, `ask_harder`, `ask_easier_or_hint`, `ask_same`, `switch_topic`, `finish`); cross-session `CandidateMemory` + resume-aware topic planning | `backend/ai/graph.py`, `backend/ai/nodes.py`, `backend/ai/service.py`, `backend/ai/resume_context.py` |
| **LLM Critics & Voice `[AI]`** | **Google GenAI SDK (`google-genai 3.6.1`)** async client (`v1beta`, retry options): `gemini-3.5-flash-lite` for Pydantic-validated evaluation (`BehavioralStarOutput`, `SystemDesignCriticOutput`, `DSATechnicalCriticOutput`), JSON fence/repair (`_try_repair_json`), and token streaming; `gemini-3.8-live` bidirectional WebSocket audio (`16 kHz` PCM16 input, `24 kHz` PCM output + dual transcription) | `backend/core/gemini_service.py`, `backend/ai/critics.py`, `backend/ai/live_voice.py` |
| **Backend & API `[BACKEND]`** | **Python `3.13.2`**, **FastAPI `0.165.0`**, **Uvicorn `0.55.0`**, **Pydantic v2** (`2.14.4` / `pydantic-settings 2.16.3`), **85 total routes** (`83` HTTP ops across `9` routers + `2` WebSockets), JWT (`python-jose`, `bcrypt`, `RevokedToken` revocation) + Google OAuth | `backend/app.py`, `backend/core/config.py`, `backend/routers/*.py`, `backend/auth/*.py` |
| **Persistence & Locking `[BACKEND]`** | **MongoDB (`pymongo 4.20.2` Async + `beanie 2.2.0` ODM, TLS via `certifi`)** with **20 Beanie `Document` models**; custom `AsyncMongoCheckpointSaver` (with operator-injection validation + `InMemorySaver` fallback); `DistributedSessionLock` (Redis Lua atomic release → MongoDB TTL lease → `asyncio.Lock`) | `backend/core/database.py`, `backend/models/documents.py`, `backend/ai/checkpointer.py`, `backend/ai/locks.py` |
| **Observability & Career Services `[BACKEND] [AI]`** | **OpenTelemetry (`opentelemetry-api 1.45.2`)** spans (`trace_ai_span`), LangSmith env toggle, JSONL/CSV per-turn `MetricsLogger`; `pypdf` / `python-docx` resume extraction; `ReportLab` / `xhtml2pdf` + Jinja2 ATS PDF generation; `200` coding problems (`43` verified automated harnesses); SM-2 spaced repetition | `backend/ai/telemetry.py`, `backend/ai/metrics.py`, `backend/services/*.py`, `backend/data/*.py` |
| **Frontend & WASM Sandbox `[BACKEND]`** | **React + TypeScript/JSX**, **Vite `8`**, **Tailwind CSS `v4`**, **Radix UI / shadcn**, **Monaco Editor**, **Recharts**, **Framer Motion**; client-side **Pyodide (`v0.27.4`) WebAssembly** + JS/TS Web Workers (`pyodideWorker.ts`, `jsWorker.ts`, `tsWorker.ts`); `face-api.js` presence telemetry; `SystemDesignWhiteboard.tsx` | `frontend/package.json`, `frontend/src/App.jsx`, `frontend/src/lib/sandbox/*.ts`, `frontend/src/hooks/*.ts` |

---

## 2. `[BACKEND]` Verified Engineering Benchmarks & Metrics

### 2.1 Real-Time Streaming & Tail-Latency Optimization `[BACKEND] [AI]`
* **WebSocket Token Streaming TTFT:** Under paced live LLM execution (`gemini-3.5-flash-lite` + MongoDB Atlas, `n = 30` non-finish turns), WebSocket streaming achieved **`509.98 ms` p50** (**`708.26 ms` p95**) server-side generation Time-to-First-Token (`ttft_ms`).
* **34.9% Lower p95 Tail Latency vs. REST:** Across `n = 36` live turns per transport (`6` full 6-turn interviews each, `0.00%` fallback, `0` errors), WebSocket achieved **`3,341.88 ms` p95** total turn latency (`2,579.43 ms` p50, `4,202.11 ms` max) vs. **`5,130.97 ms` p95** for REST (`2,512.16 ms` p50, `5,633.25 ms` max).
* **End-to-End Bottleneck Transparency:** Client-side WebSocket E2E TTFT measured `2,575.86 ms` p50 (`3,569.68 ms` p95) because the synchronous critic node (`1,373.62 ms` median eval) completes before question streaming begins.
* *Source:* `eval/metrics/runs/phase2/paced_latency_summary.json`, `eval/metrics/runs/phase2/phase2_results.md`

### 2.2 API Throughput, Concurrency & Async Resource Efficiency `[BACKEND]`
* **Authenticated Read Throughput & Stability:** Against a remote MongoDB Atlas replica set (over WAN), `GET /users/me` (JWT verification + user lookup) sustained **`99.12 RPS` median** (`81.59 ms` p50, `281.97 ms` p95, `391.63 ms` p99) at `10` concurrency and **`0.00%` error rate across `9,000` requests** (`3,000` requests each at `10`, `50`, and `100` concurrency).
* **Dashboard & Heavy Catalog Endpoints:** `GET /ai-interview/history` and `GET /coding/problems` (200-problem catalog + user solve/bookmark state) maintained **`0.00%` error rate at `10` and `50` concurrency** (`3,000` requests/tier; `182.81 ms` and `262.28 ms` p50 at `10` concurrency) and **`>= 99.93%` success at `100` concurrency** (`2,999/3,000` and `2,998/3,000`).
* **Concurrent Multi-Turn Session Reliability:** At `50` concurrent 6-turn REST interview sessions (`3` runs × `50` sessions = `900` total turns on deterministic fallback), achieved **`100%` session completion (`50/50`) and `0.00%` turn error rate (`900/900` turns)**.
* **Low Event-Loop CPU & Memory Footprint:** Under that heaviest `50`-session concurrent REST load, a single `uvicorn` worker consumed only **`7.21%` median single-core CPU** (`26.18%` median peak, `< 3%` of 12 logical CPUs) and **`240.00 MB` median RAM** (`240.52 MB` peak)—proving the FastAPI/PyMongo async event loop was not CPU/RAM-bound and isolating remote Atlas WAN round-trips as the primary latency bottleneck.
* *Source:* `eval/metrics/runs/phase3/phase3_results.md`, `eval/metrics/runs/phase3/phase3_summary.json`

### 2.3 Fault Tolerance, Rate Limiting & Deterministic Fallback `[BACKEND] [AI]`
* **Zero-Crash Graceful Degradation Under Upstream Outages:** Across `30` live interview sessions (`180` turns) subjected to `64` upstream Gemini API failures (`41` HTTP `429 RESOURCE_EXHAUSTED` + `23` HTTP `503 UNAVAILABLE`), the platform completed **`180/180` turns with `0` failed runs and `0` missing/duplicate telemetry records** by failing over automatically to deterministic rule-based critics.
* **Sub-Millisecond Fallback Compute Path:** Benchmarked deterministic CPU critics (`dsa_technical`, `behavioral`, `system_design`) and async policy routing (`decide` node) over `2,000` runs each at **`0.0108–0.0446 ms` p50** (`0.0119–0.0557 ms` p95), keeping end-to-end REST + remote MongoDB Atlas fallback turn latency at **`432.28 ms` p50** (`819.03 ms` p95, `n = 54`).
* **Rate-Limiting Stabilization:** Introducing a `SlidingWindowRateLimiter` (`<= 10 calls/min`, `1.5 s` min gap) eliminated upstream throttling, achieving **`0.00%` fallback rate and `0` API errors** across `144` consecutive live interview turns (`72` adaptivity + `72` paced latency) and `60/60` golden evaluations.
* *Source:* `eval/metrics/runs/phase0/phase0_results.md`, `eval/metrics/runs/phase1/phase1_results.md`, `eval/metrics/runs/phase2/phase2_results.md`

### 2.4 Client-Side WebAssembly Code Execution Sandbox `[BACKEND]`
* **Zero-Server-Compute Sandboxed Execution:** Implemented in-browser Python (`Pyodide v0.27.4` WASM) and JS/TS test execution isolated inside dedicated Web Workers, eliminating backend RCE attack surface and server sandbox compute costs across `43` automated test-harness coding problems (within a `200`-problem catalog).
* **Sub-1.5s Cached Worker Boot & Sub-ms Execution:** Across `10` consecutive fresh browser page loads (`Two Sum`), HTTP-cached Web Worker initialization + test suite execution (`Runs 2–10`) completed in **`1,474.9 ms` p50** (`1,400.9–2,161.8 ms` range), with **`0.5 ms` p50** (`0.3–0.8 ms`) inner Python execution time and **`0` errors** (`10/10` runs; pooled `10`-run p50 including uncached first CDN fetch: `1,567.5 ms`).
* *Source:* `eval/metrics/runs/phase4/pyodide_cold_start.json`, `eval/metrics/runs/phase4/phase4_results.md`

### 2.5 Automated Testing & Code Coverage `[BACKEND] [AI]`
* **Core AI Engine Test Coverage:** Achieved **`89.45%` line coverage** (`1,662 / 1,858` statements across `13` production modules in `backend/ai/`) backed by `96` automated `pytest` cases (`96 passed` in clean & coverage runs; `1` intermittent live-WS `TestClient` teardown `CancelledError` observed in stress triage), plus `22` automated golden rubric calibration & monotonicity assertions (`1.32 s`).
* *Source:* `eval/metrics/runs/phase0/phase0_results.md`

---

## 3. `[AI]` Verified AI, Evaluation & Agentic Benchmarks & Metrics

### 3.1 Human–LLM Scoring Alignment on Real Candidate Data `[AI]`
* **Strong Rank & Categorical Agreement:** On a blind evaluation of **`n = 25` real candidate answers** extracted from MongoDB across `5` interview round types (`technical`, `resume_grill`, `dsa`, `hr`, `behavioral`), LLM critic scores (`gemini-3.5-flash-lite`) achieved:
  * **Spearman rank correlation ($\rho$):** **`0.9675`**
  * **Cohen's $\kappa$ (3-band: weak `<45` / borderline `45–69` / strong `>=70`):** **`0.8042`**
  * **Exact 3-band agreement:** **`88.00%` (`22 / 25`)** — including **`100%` (`12/12`) on `weak`**, **`100%` (`7/7`) on `strong`**, **`11/11` on `technical`**, **`3/3` on `dsa`**, and **`2/2` on `hr`**
  * **Mean Absolute Error (MAE):** **`7.20` points** on a `0–100` scale (`human_mean = 44.20`, `model_mean = 43.00`)
* *Source:* `eval/metrics/runs/phase2/human_agreement_summary.json`, `eval/metrics/runs/phase2/phase2_results.md`

### 3.2 Agentic State-Machine Policy & Adaptive Difficulty Control `[AI] [BACKEND]`
* **Zero-Violation Adaptive Policy Execution:** Tested the 14-node cyclic LangGraph state machine (`decide` node + round-specialized critics) across **`12` complete 6-turn sessions (`72` live Gemini turns)** spanning `technical`, `behavioral`, and `system_design` rounds with simulated strong/weak personas starting at `medium` difficulty:
  * **`0` policy violations** across all **`72/72` turns** (`0%` fallback, `0` API errors).
  * **`100%` (`12/12`) expected trajectory transitions:** `6/6` strong sessions escalated `medium → hard` strictly after two consecutive scores `>= 70`; `6/6` weak sessions stepped down `medium → easy` strictly after two consecutive scores `< 40`.
* *Caveat for truthfulness:* Candidate answers in this adaptivity probe were generated by simulated Gemini personas (`gemini-3.5-flash-lite`), not live human users.
* *Source:* `eval/metrics/runs/phase2/adaptivity_summary.json`, `eval/metrics/runs/phase2/phase2_results.md`

### 3.3 Multi-Pass Golden Rubric Calibration & Error Analysis `[AI]`
* **Multi-Pass Consistency & Strong-Tier Precision:** Across `3` independent evaluation passes on `20` golden rubric cases (`60` total evaluations across `5` round types), `gemini-3.5-flash-lite` achieved **`100.00%` (`15/15`) accuracy on `strong` answers** (`87.80` mean score), **`100.00%` accuracy and `3/3` monotonic ordering** (`weak < borderline < strong`) on `behavioral`, `hr`, and `system_design` rounds, and **`83.33%` overall 3-band accuracy** (`[80.0%–85.0%]`).
* **Quantified Calibration Gap (Interview Talking Point):** Borderline accuracy was `60.0%` (`9/15`) and DSA `50.0%` (`0/3` ordering passes) because Gemini scored two concise borderline DSA/technical answers lacking auxiliary space Big-O at `75–85`, whereas the deterministic rubric capped them at `49–56` (`+29` pt divergence)—highlighting an actionable prompt-penalization target for space-complexity omissions.
* *Source:* `eval/metrics/runs/phase2/golden_summary.json`, `eval/metrics/runs/phase2/phase2_results.md`

### 3.4 Structured Output Schema Reliability `[AI] [BACKEND]`
* **Zero JSON Schema Failures:** With Pydantic-typed critic outputs (`BehavioralStarOutput`, `SystemDesignCriticOutput`, `DSATechnicalCriticOutput`) and lightweight JSON repair (`_try_repair_json`), achieved **`0.00%` JSON repair rate** and **`0.00%` fallback rate** across **`204` paced live Gemini calls** (`60` golden evaluations + `72` adaptivity turns + `72` latency turns).
* *Source:* `eval/metrics/runs/phase2/phase2_results.md`, `eval/metrics/runs/phase1/phase1_analysis.json`

### 3.5 Real-Time Multimodal Voice Streaming (`gemini-3.8-live`) `[AI] [BACKEND]`
* **Sub-Second Speech Time-to-First-Audio (TTFA):** Over `4` live WebSocket sessions (`20` active question turns + `4` closing turns, `0` errors) bridging the LangGraph critic/generator into `gemini-3.8-live` (`24 kHz` PCM audio streaming), achieved **`824.66 ms` p50** (**`931.66 ms` p95**, `656.15–938.35 ms` range) speech TTFA.
* **End-to-End Turn-to-First-Audio:** Full pipeline from candidate answer submission (`text_answer`) through LangGraph evaluation (`3,378.64 ms` p50) to first `24 kHz` PCM audio chunk measured **`4,214.79 ms` p50** (**`5,029.47 ms` p95**, `17–99` audio chunks/turn, median `47`).
* *Caveat for truthfulness:* Inputs were submitted as `text_answer` messages over the live WebSocket endpoint to isolate LangGraph + TTS audio generation latency (excluding live microphone VAD end-of-turn latency).
* *Source:* `eval/metrics/runs/phase4/live_voice_summary.json`, `eval/metrics/runs/phase4/phase4_results.md`

### 3.6 Hybrid Resume Skill Extraction (Precision vs. Recall Trade-Off) `[AI]`
* **Benchmarked Against Verified Ground Truth (`128` gold skills across `N = 3` sample PDFs):**
  * **Gemini Structured Extractor (`extract_resume_sections_structured`):** **`100.00%` precision** (`0` false positives across `86` true positives), `67.19%` recall, **`0.8037` F1**.
  * **Deterministic NLP/Regex Fallback (`extract_resume_sections`):** `86.55%` precision (`16` FPs), **`80.47%` recall**, **`0.8340` F1**.
* **Engineering Takeaway:** Quantified complementary behavior—zero-hallucination precision from structured LLM extraction paired with high-recall deterministic fallback when LLM calls are unavailable. *(Scope note: `N = 3` sample resumes from one candidate.)*
* *Source:* `eval/metrics/runs/phase4/resume_f1_summary.json`, `eval/metrics/runs/phase4/phase4_results.md`

### 3.7 LLM Token & Cost Unit Economics `[AI] [BACKEND]`
* **Per-Interview Cost Instrumentation:** Measured exact SDK `response.usage_metadata` across complete `6`-turn (`12`-call) `technical` interviews on `gemini-3.5-flash-lite` (standard paid-tier pricing: `$0.30/1M` input, `$2.50/1M` output; `0` thinking/cached tokens):
  * **REST session:** `7,613` total tokens (`5,589` prompt + `2,024` output) → **`$0.0067` per interview** (**`$6.74` per 1,000 interviews**).
  * **WebSocket session:** `8,385` total tokens (`6,061` prompt + `2,324` output) → **`$0.0076` per interview** (**`$7.63` per 1,000 interviews**).
* *Source:* `eval/metrics/runs/phase4/cost_summary.json`, `eval/metrics/runs/phase4/phase4_results.md`

---

## 4. Role-Targeting Guide (For Downstream Resume Writers)

### Version 1: **AI Software Developer** (Focus: Production Systems, Streaming, Concurrency, Sandboxing, Testing)
Emphasize **`[BACKEND]`** and **`[BACKEND] [AI]`** metrics:
1. **Architecture:** FastAPI + PyMongo Async/Beanie + 14-node cyclic LangGraph state machine (`AsyncMongoCheckpointSaver`, Redis/MongoDB `DistributedSessionLock`), `85` REST/WS endpoints.
2. **Streaming & Tail Latency:** WebSocket token streaming achieving `510 ms` p50 (`708 ms` p95) server TTFT and cutting p95 turn latency by `34.9%` vs. REST (`3.34 s` vs. `5.13 s`).
3. **Resilience & Concurrency:** `180/180` zero-crash turns under `64` upstream `429`/`503` errors via `0.01–0.04 ms` deterministic fallback; `99.12 RPS` (`0%` errors across `9,000` auth reads) and `50` concurrent 6-turn sessions (`0%` errors) at `< 8%` single-core CPU / `240 MB` RAM.
4. **WASM Code Sandbox & Testing:** Client-side Pyodide (`v0.27.4`) Web Worker sandbox (`1.47 s` p50 cached boot, `0.5 ms` Python exec, `43` test harnesses); `89.45%` line coverage across `backend/ai/`.

### Version 2: **AI Engineer** (Focus: Evals, Human Alignment, Agentic Control, Multimodal Voice, Cost)
Emphasize **`[AI]`** and **`[AI] [BACKEND]`** metrics:
1. **Agentic Graph & Critics:** 14-node cyclic LangGraph `StateGraph` with round-specialized Pydantic critics (`BehavioralStarOutput`, `SystemDesignCriticOutput`, `DSATechnicalCriticOutput`), achieving `0%` JSON repair / `0%` fallback across `204` paced live LLM calls.
2. **Human-Evaluated Scoring Quality:** Blind evaluation on `n = 25` real candidate answers achieving **Spearman $\rho = 0.9675$**, **Cohen's $\kappa = 0.8042$**, **`88%` exact 3-band agreement**, and **`7.20`-pt MAE**; calibrated across `60` golden rubric checks (`100%` strong accuracy, `100%` behavioral/HR/system-design monotonic ordering).
3. **Zero-Violation Policy & Multimodal Voice:** `0` policy violations across `72/72` live turns (`12/12` sessions) in adaptive difficulty transitions; `gemini-3.8-live` WebSocket audio pipeline achieving `825 ms` p50 (`932 ms` p95) speech TTFA (`4.21 s` p50 turn-to-audio).
4. **Extraction Trade-offs & Unit Economics:** Hybrid resume parsing benchmarked at `100%` precision (`0.804` F1, Gemini) vs. `80.5%` recall (`0.834` F1, rule-based); instrumented full 6-turn interviews at **`$0.0067–$0.0076` per session** (`$6.74–$7.63 / 1K` sessions).

---

## 5. Guardrails — Excluded Metrics & Scope Caveats (Do Not Misstate)

* **Do NOT cite `docs/results.md` (`6.3–9.4 ms` latency):** That older report ran with `HAS_GEMINI=False` in-memory `TestClient` (zero LLM inference, zero DB round-trips).
* **Do NOT cite REST double-submit protection (`task4_double_submit.json`):** Load testing revealed `POST /ai-interview/respond` uses blocking `acquire(wait=True)` without an idempotency key, processing duplicate concurrent submits sequentially (`100` duplicate turns per `50` sessions) rather than returning `409` (only WebSocket uses non-blocking `try_acquire()`).
* **Do NOT cite `25`+ concurrent WebSocket stability:** `WS N=25` Run 3 experienced `24.67%` turn timeouts (`25` `TimeoutError`s); `REST` held `0.00%` errors through `N=50` concurrent sessions.
* **Do NOT cite raw LOC (`18,892` / `22,394`) or `66.83%` whole-backend coverage:** Low-signal or dragged down by non-AI auxiliary modules (`9%–13.8%` coverage on roadmap/job-matching/PDF modules). Cite `89.45%` coverage specifically on `backend/ai/`.
* **Do NOT omit key experimental scopes if asked in technical interviews:**
  * Human agreement sample size is `n = 25` real answers; adaptivity probe (`72` turns) used simulated Gemini personas; resume F1 (`128` gold skills) is across `N = 3` sample PDFs; live voice latency (`n = 20` active turns) used `text_answer` triggers; load tests ran on a single `uvicorn` worker against remote MongoDB Atlas over WAN.
