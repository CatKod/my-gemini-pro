# R4: Parallel Independent Gemini Fan-Out Architecture

## Findings

1. **Gemini Web Client RPC Concurrency is Artificially Constrained by Anti-Abuse WAFs**: The consumer web interface at `gemini.google.com` communicates via Google's internal `batchexecute` RPC envelope (`/_/BardChatUi/data/batchexecute` wrapping `streamGenerateContent`). While Google does not publish a static per-IP rate limit for the web client, concurrent programmatic requests from the same client IP trigger automated abuse heuristics: HTTP 429 throttling, CAPTCHA challenges (`/sorry/Index`), or server-side cookie invalidation (`__Secure-1PSIDTS` rotation). Reverse-engineered implementations require strict single-thread worker pools with jittered token-bucket delays rather than true parallel execution.  
   *Source*: [https://ai.google.dev/gemini-api/docs/rate-limits](https://ai.google.dev/gemini-api/docs/rate-limits) and GitHub Gemini web reverse-engineering studies.

2. **Per-Account Web Quotas are Independent but Shared Host State is Fragile**: The 4 verified Google AI Pro accounts (`kimperiod0126`, `meobo930`, `reigin483`, `yarho3155`) maintain independent backend credit allowances (~48,223 credits remaining per account). However, in `MyGeminiWebMcp` (C#/.NET), they share a single `HttpClient` and host process state. As measured on 2026-11-19, background tasks (`SessionKeepAlive` sending `fullJar: true`) trigger Google's session-binding checks (`CookieMismatch`), causing transient 302 redirects across all accounts. If an account encounters a transient failure or unselectable model, `AccountPool.cs` locks it into an in-RAM cooldown (`FailureCooldown` = 10 min, `AuthFailureCooldown` = 60 min).  
   *Source*: Derived from `FACTS.md` (Sections A, B, C, F.3, F.5).

3. **Antigravity CLI (`agy`) Provides True Multiplexed Concurrency via Dynamic Workflows**: The Antigravity CLI lane operates over enterprise/developer infrastructure backed by two independent quota pools supporting 6–8 concurrent parallel calls. Using the dynamic workflow engine (`run_workflow`), agents execute via the `parallel(items, fn)` primitive. Each worker runs in an isolated, asynchronous execution context with deterministic scheduling, structured JSON schema enforcement, and zero dependency on browser session cookies, DBSC hardware TPM keys, or reverse-engineered RPCs.  
   *Source*: [https://antigravity.google/docs/rules-workflows](https://antigravity.google/docs/rules-workflows) and [https://antigravity.google/docs/cli/features](https://antigravity.google/docs/cli/features).

4. **"Excessive Token Consumption" is an Orchestrator Context Leakage Problem**: In tool-calling architectures (e.g., Cursor Claude Opus/Sonnet or parent coordinators), calling `gemini_chat` dumps the raw JSON payload—including the multi-thousand-word evaluation text—directly into the orchestrator's conversation history. Calling 4 parallel reviews inline injects 8,000–16,000 tokens into the prompt context on step 1, forcing the orchestrator to pay recurring prompt token costs on every subsequent interaction. In contrast, subagent/workflow execution encapsulates child context: workers write their evaluations to disk and return only lightweight status/schema objects (~100 tokens), eliminating orchestrator context bloat.  
   *Source*: Derived from `FACTS.md` (Section G) and [https://antigravity.google/docs/rules-workflows](https://antigravity.google/docs/rules-workflows).

5. **Target Document Discrepancy & Ingestion Constraints**: The deliverable to evaluate is not a `.docx` file, but a Google Sheets tab (`ソリューションインタビューサマリ`, spreadsheet ID `1r7snITCBE5S0K1w6gVIBk7cTYVpIzgC-EisZHxMRddA`, sheetId `258480512`). `gemini_chat` only accepts local file attachments; it cannot read Google Sheets URLs. Converting tabular interview grids to binary `.docx` or raw `.xlsx` introduces unnecessary file-parsing latency and LLM attention degradation. Extracting grid values into a cleanly structured Markdown table (`.md`) maximizes semantic attention and token efficiency across all models.  
   *Source*: Derived from `FACTS.md` (Section G) and [https://cloud.google.com/vertex-ai/docs/quotas](https://cloud.google.com/vertex-ai/docs/quotas).

---

## Concurrency Analysis

| Evaluation Dimension | Gemini Web MCP Lane (`MyGeminiWebMcp`) | Antigravity CLI Lane (`agy` / `run_workflow`) |
|---|---|---|
| **True Parallelism** | **Pseudo-parallel / High Risk of Serialization**. Single shared `HttpClient` process; simultaneous streams from one IP risk Google GFE edge 429s, CAPTCHAs, or `CookieMismatch`. | **Native True Parallelism**. 6–8 concurrent streams natively multiplexed across 2 independent quota pools via `parallel(items, fn)`. |
| **Quota Unit** | Consumer Google AI Pro Allowance (~48,384 credits/account on rolling 5-hour/weekly windows). Zero marginal dollar cost, but fragile. | API / Dedicated Developer Quota (RPM/TPM per pool). Highly predictable with explicit concurrency ceilings. |
| **Wall-Clock for 4 Reviews** | **120s – 360s+** (if serialized or delayed to evade WAF; up to 901s if an account hits an unselectable model hang). | **15s – 30s** (all 4 evaluations execute simultaneously; wall-clock bounded by the single slowest reviewer). |
| **Orchestrator Token Cost** | **Severe Leakage** (8,000–16,000 tokens returned directly into parent conversation history, multiplying downstream prompt costs). | **Zero Context Leakage** (Reviewers write directly to disk artifacts; parent receives only compact JSON schema handles < 200 tokens). |
| **Failure Isolation** | **Poor**. Failure in one account can trigger in-RAM cooldowns (10m/60m) or keep-alive race conditions that transiently break all 4 accounts (302 mystery). | **Strict & Isolated**. Individual worker exceptions are isolated; `parallel()` supports clean cancellation or per-item exception guards. |
| **Authentication Stability** | **High Fragility**. Requires DBSC Chrome profiles, CDP cookie harvesting, extension bridges, and periodic `mcp-sync`. | **High Stability**. Native API authentication; no browser sessions, cookies, or DPAPI stores involved. |

---

## Recommended Architecture

The recommended architecture is **Option (a): Pure Antigravity Dynamic Workflow (`run_workflow`)**, with optional downstream export to `.docx` via `office-mcp-server` (`word_from_markdown`).

### Step-by-Step Execution Plan

```
[Google Sheets Tab]
       │
       ▼ (1) Ingestion via google-sheets MCP: get_values
[scratch/solution_interview_summary.md]
       │
       ▼ (2) Dynamic Fan-Out via run_workflow: parallel()
 ┌────────────────┬────────────────┬────────────────┬────────────────┐
 │ Reviewer 1     │ Reviewer 2     │ Reviewer 3     │ Reviewer 4     │
 │ (Problem-Fit)  │ (Architecture) │ (MVP Scope)    │ (Methodology)  │
 └───────┬────────┴───────┬────────┴───────┬────────┴───────┬────────┘
         ▼                ▼                ▼                ▼
   [eval-1.md]      [eval-2.md]      [eval-3.md]      [eval-4.md]
         └────────────────┬────────────────┘
                          ▼ (3) Synthesis Agent (agy: gemini-3.8-flash-high)
                [consolidated_evaluation.md]
                          │
                          ▼ (4) office-mcp-server: word_from_markdown
                [ITSS_Solution_Evaluation.docx]
```

1. **Step 1: Tabular Data Ingestion & Sanitization**
   - **Tool**: `google-sheets` MCP -> `get_values`  
     *Parameters*: `spreadsheet_id="1r7snITCBE5S0K1w6gVIBk7cTYVpIzgC-EisZHxMRddA"`, `range="'ソリューションインタビューサマリ'!A1:Z100"`.
   - **Action**: Transform the 2D value grid into a compact, clean Markdown table preserving interview columns (e.g., Customer Segment, Stated Problem, Solution Hypothesis, Validation Feedback, Pivot Indicators).
   - **Persistence**: Save to `scratch/solution_interview_summary.md`.

2. **Step 2: Concurrent 4-Way Reviewer Fan-Out**
   - **Tool**: `run_workflow`
   - **Action**: Execute an orchestration script that launches 4 parallel agents via `parallel()` targeting model tier `"flash"` or `"pro"` (`gemini-3.8-flash-high`).
   - **Schema Return**: Each agent is instructed to write its full evaluation to `scratch/eval-<persona>.md` and return a strict JSON schema:
     ```json
     {
       "type": "object",
       "properties": {
         "reviewer": { "type": "string" },
         "status": { "type": "string" },
         "artifact_path": { "type": "string" },
         "critical_score_100": { "type": "number" },
         "top_red_flags": { "type": "array", "items": { "type": "string" } }
       },
       "required": ["reviewer", "status", "artifact_path", "critical_score_100", "top_red_flags"]
     }
     ```
   - **Outcome**: The parent orchestrator only ingests ~250 tokens total while 4 comprehensive evaluations land on disk simultaneously in ~20 seconds.

3. **Step 3: Executive Meta-Synthesis**
   - **Tool**: `agent` (within `run_workflow` or single agy turn).
   - **Action**: Reads the 4 discrete evaluation artifacts, resolves conflicting assessments, and compiles `scratch/consolidated_evaluation.md` containing an Executive Summary, Consolidated Risk Heatmap, and Actionable Remediation Roadmap.

4. **Step 4: Formal Deliverable Generation (Packaging)**
   - **Tool**: `office-mcp-server` -> `word_from_markdown` (or `mcp_office-mcp_word_create_document`).
   - **Action**: Convert `consolidated_evaluation.md` into `ITSS_Solution_Evaluation.docx` to fulfill the user's requirement for a formatted Word document deliverable.

*(Note on Gemini Web MCP's role: If the user specifically mandates consuming Google AI Pro consumer subscription credits, Gemini Web MCP (`gemini_chat`) should be used strictly as a single-turn sequential synthesizer in Step 3, pinned to one verified healthy account (`account="kimperiod0126"`). It must never be used for the 4-way parallel fan-out).*

---

## Reviewer Prompt Decomposition

To guarantee non-overlapping, high-value evaluations of the Japanese ITSS `ソリューションインタビューサマリ` tab, the analysis is partitioned across 4 orthogonal dimensions:

### Reviewer 1: Problem-Solution Fit & Customer Validation Critic
* **Role / Persona**: Lead Product Discovery Specialist & Lean Startup Coach.
* **Evaluation Angle**: Customer desirability and pain severity. Does the interview evidence support genuine demand, or is the team suffering from confirmation bias? Are stated customer problems urgent ("hair-on-fire") or merely mild inconveniences?
* **Prompt Brief**:
  > "You are an expert Lean Startup and Customer Discovery critic. Review the interview summary strictly to evaluate Problem-Solution Fit. Inspect each interview row: (1) Identify confirmation bias or leading interpretations in the group's summary. (2) Contrast stated user pain points against the proposed feature set. (3) Flag invalidated hypotheses where user responses were polite or lukewarm rather than committed. Generate a validation score (0-100), an evidence audit table, and the top 3 invalidated assumptions. Write your analysis to `scratch/eval-1-problem-solution-fit.md`."
* **Expected Output Artifact**: `eval-1-problem-solution-fit.md` (Validation Scorecard, Hypothesis Status Matrix [Validated / Inconclusive / Invalidated], User Quotation Audit).

### Reviewer 2: Technical Feasibility & Architectural Risk Auditor
* **Role / Persona**: Chief Systems Architect & ITSS Technical Advisor.
* **Evaluation Angle**: Engineering feasibility and technical scope boundaries. Can the proposed solution architecture be realistically implemented and verified within the semester constraints by a student development team?
* **Prompt Brief**:
  > "You are a Chief Software Architect auditing an ITSS project proposal. Evaluate the technical implications of the interview findings and proposed solution. Identify: (1) Unrealistic technical assumptions (e.g., real-time processing, third-party API dependencies with prohibitive auth/pricing, complex AI pipeline overengineering). (2) Latency, data privacy, and security bottlenecks implied by the interviewees' constraints. (3) Realistic vs. unfeasible student scope. Produce an engineering risk matrix and specific technical simplifications. Write your analysis to `scratch/eval-2-technical-feasibility.md`."
* **Expected Output Artifact**: `eval-2-technical-feasibility.md` (Technical Risk Matrix, Architecture Bottleneck Breakdown, Dependency Red Flags).

### Reviewer 3: MVP Scope & Feature Prioritization Strategist
* **Role / Persona**: Agile Product Manager & Release Train Engineer.
* **Evaluation Angle**: Scope discipline and Minimum Viable Product (MVP) definition. What features must be ruthlessly cut from the proposal based on direct interview feedback?
* **Prompt Brief**:
  > "You are a ruthless Agile Product Manager. Review the solution interview summary to establish strict scope boundaries. (1) Cross-reference every proposed solution feature against direct interview demand. (2) Separate core value proposition features from extraneous 'nice-to-have' bloat. (3) Construct a strict MoSCoW prioritization table (Must-have, Should-have, Could-have, Won't-have) tailored for a 4-week iteration delivery. Write your analysis to `scratch/eval-3-mvp-scope-prioritization.md`."
* **Expected Output Artifact**: `eval-3-mvp-scope-prioritization.md` (MoSCoW Prioritization Table, Immediate Feature Cut List, 4-Week Milestone Scope).

### Reviewer 4: Research Methodology & Academic Rubric Auditor
* **Role / Persona**: ITSS Academic Course Auditor & Empirical Research Reviewer.
* **Evaluation Angle**: Rigor of the interview methodology, sample diversity, questioning bias, and compliance with university project assessment criteria.
* **Prompt Brief**:
  > "You are an Academic Course Auditor evaluating the empirical research rigor of this ITSS solution interview summary. Assess: (1) Sample size and demographic/role diversity (is the sample skewed towards friends/students rather than actual domain stakeholders?). (2) Question formulation bias (evidence of closed or leading questions). (3) The integrity of the audit trail connecting raw interviewee statements to final team conclusions. (4) Compliance with academic software engineering evaluation rubrics. Provide an audit rubric score and concrete remedial interview steps. Write your analysis to `scratch/eval-4-methodology-rigor.md`."
* **Expected Output Artifact**: `eval-4-methodology-rigor.md` (Methodological Compliance Rubric, Sampling Bias Analysis, Actionable Research Recommendations).

---

## Risks

1. **Google Sheets OAuth & Scope Invalidation**:
   - *Risk*: The `google-sheets` MCP tool requires active OAuth tokens. If token permissions expire or the account lacks read access to sheet `1r7snITCBE5S0K1w6gVIBk7cTYVpIzgC-EisZHxMRddA`, programmatic extraction will fail.
   - *Mitigation*: Verify read access upfront via `get_spreadsheet`. If OAuth is unavailable, fallback to exporting the tab directly via authenticated browser session to CSV (`https://docs.google.com/spreadsheets/d/<id>/export?format=csv&gid=258480512`).

2. **Language Nuance & Semantic Hallucination (Japanese -> English/Vietnamese)**:
   - *Risk*: The source sheet tab is in Japanese (`ソリューションインタビューサマリ`). Technical nuances, colloquial Japanese business idioms, or indirect negative feedback (e.g., 「検討します」 meaning soft rejection) can be misinterpreted as validation by generic prompts.
   - *Mitigation*: Inject explicit linguistic guidance into all reviewer prompts: instruct the models to evaluate Japanese customer interview responses with cultural awareness of soft-refusal idioms and output evaluations in structured Vietnamese/English.

3. **Antigravity CLI Quota Saturation under Burst Concurrency**:
   - *Risk*: If the two Antigravity quota pools are simultaneously running background tasks or external workflows, firing 4 heavy parallel prompts could hit pool limits and trigger temporary 429 throttling.
   - *Mitigation*: Pin workflow agents to `gemini-3.8-flash-high` (which has higher throughput limits) rather than heavy reasoning models, and configure workflow execution with exponential backoff retries.

4. **Accidental Keep-Alive Poisoning of the Gemini Web Pool**:
   - *Risk*: If an operator or script invokes `gemini_chat` or `gemini_check` during the workflow run, the C# `SessionKeepAlive` process may issue a `fullJar: true` request, triggering `CookieMismatch` on Google's auth servers and putting accounts into 10–60 minute RAM lockout.
   - *Mitigation*: Isolate execution entirely from the `MyGeminiWebMcp` process. Do not issue commands to `my-geminiweb-mcp.exe` while performing automated evaluations.

5. **Dynamic Workflow Schema Return Violation**:
   - *Risk*: If a subagent in `parallel()` fails to call its `finish` tool or produces a malformed JSON schema response, `run_workflow` cancels all sibling tasks immediately.
   - *Mitigation*: Provide explicit schema definitions, keep the return schema minimal (file path and scalar metrics only), and instruct agents to persist their bulk findings to disk before invoking `finish`.
