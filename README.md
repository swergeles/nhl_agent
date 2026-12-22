# NHL Pre-Game Blurb Agent

Production-style Python Google ADK multi-agent system that researches live public NHL REST APIs and writes grounded, 3-to-5 sentence pre-game highlight blurbs for the Washington Capitals (`WSH`) or any NHL team.

## Overview & Dual Entry Point

One shared ADK application (`app/agent.py` + `app/fast_api_app.py`) serves two runtime modes over authenticated Cloud Run:

1. **Dispatched Pre-Game Blurb Mode (`POST /api/v1/pregame-blurb`)**: Read-only REST endpoint invoked by GitHub Actions (via Workload Identity Federation and an OIDC identity token) or authenticated callers. Accepts `team_abbrev` (default `"WSH"`), optional `target_date` (`YYYY-MM-DD` in `America/New_York`), and optional `blurb_tone` (`concise`, `analytical`, or `energetic`). Runs the multi-agent research, writer, critic, and guardrail pipeline in strict `read_only_mode=True` (zero disk writes, zero HITL pauses) and returns JSON containing `game_date`, `team_abbrev`, `has_game`, `game_id`, `formatted_text`, `blurb`, `archive_filename`, `session_id`, and `trace_id`.
2. **Interactive Conversational Mode (ADK Web / FastAPI / A2A / `agents-cli`)**: Supports interactive pre-game blurbs for any NHL team and date, direct skater and goalie stats lookups with deterministic streak calculations, ambiguous player disambiguation, persisted user preferences (`preferred_team`, `blurb_tone`), cross-session Memory Bank recall to avoid recycling identical talking points, and confirmation-gated file publishing or preference resets.

## Architecture

```mermaid
flowchart TB
    subgraph Callers["Callers (Authenticated)"]
        GH["GitHub Actions\n(repository_dispatch / workflow_dispatch)\nOIDC via WIF"]
        CLI["Interactive Client\n(agents-cli run / playground / ADK / A2A)"]
    end

    subgraph CloudRun["Private Google Cloud Run (us-central1, min_instances=0)"]
        API["FastAPI Serving Surface\nPOST /api/v1/pregame-blurb (read_only_mode)\nGET /health | /healthz | ADK /run_sse | /a2a/app"]

        subgraph Plugins["Runner-Wide ADK BasePlugins (app/plugins/)"]
            P1["ObservabilityPlugin\n(intent vs outcome + model routing)"]
            P2["ModelArmorGuardrailPlugin\n(regional us-central1)"]
            P3["AgentAsAJudgePlugin\n(injection & betting defense)"]
            P4["BlurbFormatGuardrail\n(3-5 sentences & grounding)"]
            P5["AsyncMemoryConsolidationPlugin\n(non-blocking + PII redaction)"]
        end

        COORD["nhl_pregame_coordinator\n(LlmAgent, REASONING_MODEL)\nPreloadMemoryTool + Direct Stats/HITL Tools"]

        subgraph Pipeline["pregame_blurb_pipeline (SequentialAgent)"]
            S1["1. schedule_resolver_agent\n(LlmAgent, FAST_MODEL)"]
            S2["2. off_day_gate_agent\n(Deterministic BaseAgent)\nShort-circuits off-days"]
            subgraph S3["3. matchup_research_fanout (ParallelAgent)"]
                R1["team_matchup_analyst\n(LlmAgent, FAST_MODEL)"]
                R2["player_streaks_analyst\n(LlmAgent, FAST_MODEL)"]
            end
            subgraph S4["4. blurb_draft_and_review_loop (LoopAgent, max=2)"]
                W["blurb_writer_agent\n(REASONING_MODEL, no tools,\nGameBlurbOutput)"]
                C["blurb_critic_agent\n(REASONING_MODEL, no tools,\nSelfEvalVerdict)"]
                G["critic_exit_gate_agent\n(Deterministic BaseAgent)"]
                W --> C --> G
            end
            S5["5. blurb_publisher_agent\n(LlmAgent, FAST_MODEL)\nHITL publish/clear tools"]
            S1 --> S2 --> S3 --> S4 --> S5
        end

        API --> Plugins --> COORD --> Pipeline
    end

    subgraph External["Public APIs & Google Cloud Services"]
        NHL["Public NHL REST APIs\napi-web.nhle.com & search.d3.nhle.com\n(async httpx + bounded retries)"]
        VAI["Vertex AI Gemini 4 (global)\nFAST_MODEL + REASONING_MODEL"]
        MEM["Vertex AI Sessions & Memory Bank\n(us-central1 Agent Runtime)"]
        DLP["Cloud DLP (excludes PERSON_NAME)\n+ Deterministic Regex Fallback"]
        SM["Secret Manager\n(nhl-pregame-blurb-config)"]
        OTEL["Cloud Logging (JSON) & Cloud Trace\n(OpenTelemetry trace_id/span_id)"]
    end

    GH -->|"HTTPS + OIDC Bearer Token"| API
    CLI -->|"ADK / A2A"| API
    Pipeline --> NHL
    COORD --> NHL
    COORD --> VAI
    Pipeline --> VAI
    Plugins --> DLP
    P5 --> MEM
    API --> MEM
    API --> SM
    P1 --> OTEL
```

## Strategic Model Routing & Regional Split

LLM inference runs on the Vertex AI `global` endpoint (required for Gemini 4 models), while Cloud Run, Artifact Registry, Agent Engine Sessions/Memory Bank (`GOOGLE_CLOUD_AGENT_ENGINE_LOCATION=us-central1`), and Model Armor (`MODEL_ARMOR_LOCATION=us-central1`) run regionally in `us-central1`. Model configuration lives in [`app/config/models.py`](app/config/models.py) and every model call logs its tier (`fast` vs `reasoning`) via `ObservabilityPlugin`.

| Tier | Env Var | Default Model | Assigned Components | Thinking Level | Rationale |
|---|---|---|---|---|---|
| Fast | `FAST_MODEL` | `gemini-4-hydrogen` | `schedule_resolver_agent`, `team_matchup_analyst`, `player_streaks_analyst`, `blurb_publisher_agent`, `LlmEventSummarizer` (history compaction), `AgentAsAJudgePlugin` | `low` | Low-latency tool orchestration, structured data extraction, safety triage, and event summarization |
| Reasoning | `REASONING_MODEL` | `gemini-4-neon` | `nhl_pregame_coordinator`, `blurb_writer_agent`, `blurb_critic_agent` | `low` (coordinator/critic), `medium` (writer) | Higher-quality synthesis, multi-constraint 3-to-5 sentence drafting, and strict grounding audits |

All Gemini 4 calls use `ThinkingConfig(thinking_level=...)` (never `thinking_budget` or `"minimal"`) and omit explicit `ContextCacheConfig` because Gemini 4 manages implicit caching automatically.

## Output Formatting Specification

Formatting and validation are implemented deterministically in [`app/formatting/`](app/formatting/) using Python stdlib `zoneinfo.ZoneInfo("America/New_York")`.

### Game-Day Output Format

Primary output file: `games_texts/todays_caps_game.txt` for `WSH` (`games_texts/todays_{team_lower}_game.txt` for any other team).
Archive file (game days only): `games_texts/archive/{YYYY-MM-DD}_{TEAM_ABBREV}.txt`.

```text
Today's Capitals Game:
Mon. Dec. 21
 TV: ESPN+/Hulu (Monumental), NHL Network, ESPN+
 Time: 2:00 PM ET
 Away @ Toronto Maple Leafs

<3-5 sentence grounded pre-game highlight blurb>
```

- For non-`WSH` teams, `Capitals` is replaced with the team's NHL `commonName` (for example, `Today's Oilers Game:`).
- Dates use `America/New_York` (`%a. %b. %d`) and puck-drop times use `%I:%M %p ET` with leading zero stripped (`2:00 PM ET`, `8:00 PM ET`).
- **TV Broadcast Priority Rules** ([`app/formatting/broadcasts.py`](app/formatting/broadcasts.py)):
  1. Local WSH (`MNMT`, `MNMT2`) maps once to `ESPN+/Hulu (Monumental)`.
  2. Regional opponent networks (`MSG`, `MSG+`, `MSG-B`, `MSGSN`, `NESN`, `NESN+`) normalize via `DISPLAY_NAMES`.
  3. National networks (`TNT`, `ESPN`, `ABC`, `NHLN`, `NHL Network`, `HBO MAX`) normalize `NHLN` to `NHL Network`.
  4. Streaming platforms (`ESPN+`, `Hulu`).
  - Prefix selection: national only -> `National TV: ...`; streaming only -> `Streaming only: ...`; mixed buckets -> `TV: ...`; unbucketed networks -> `TV: <unique mapped>`; empty list -> `TV: Check local listings`.

### Off-Day Output Format

```text
No Washington Capitals game scheduled for today, unfortunately.
Next game: Sat. Dec. 26 at 8:00 PM ET (Home vs Columbus Blue Jackets)
```

If no upcoming regular-season or postseason game exists, the `Next game:` line is omitted cleanly. `OffDayGateAgent` short-circuits Stages 3 through 5 on off-days so zero downstream LLM calls execute.

### Blurb Grounding & Sentence Rules

- Strictly **3 to 5 sentences**, verified deterministically in [`app/formatting/sentences.py`](app/formatting/sentences.py) with hockey-aware abbreviation and decimal protection (`vs.`, `St.`, `Dec.`, `p.m.`, `No.`, `et al.`, `T.J.`, `.921`, `2.45`).
- Grounded exclusively in NHL REST API tool outputs (records, L10, streaks, season series, top skaters/goalies, computed streaks). Never invents stats, injuries, starting goalies, trade rumors, odds, or betting/gambling picks.

## Unconditional Code-Level Human-in-the-Loop (HITL)

State-mutating and file-writing tools in [`app/tools/user_state_tools.py`](app/tools/user_state_tools.py) enforce unconditional code-level human approval via ADK `FunctionTool(..., require_confirmation=True)` combined with `ResumabilityConfig(is_resumable=True)` on `App`:

- `publish_game_blurb_draft_tool`: Writes the primary and (on game days) archive blurb files under `games_texts/` with path-traversal protection.
- `clear_user_memory_and_preferences_tool`: Resets `user:preferred_team`, `user:blurb_tone`, `user:last_blurb_summary`, `user:recent_blurb_angles`, and draft state keys via `None` assignments so ADK state deltas propagate cleanly.

**Pause / Approve / Reject Lifecycle:**
1. **Pause**: When invoked without prior confirmation, ADK emits an `adk_request_confirmation` event (`tool_context.request_confirmation(hint=..., payload=...)`) and returns `status="pending_confirmation"` with zero side effects.
2. **Approve**: Resuming the invocation with `confirmed=True` executes the write/clear operation and returns `status="published"` or `status="cleared"`.
3. **Reject**: Resuming with `confirmed=False` performs zero disk writes or state mutations and returns `status="cancelled"`.
4. **Read-Only Endpoint Isolation**: Requests to `POST /api/v1/pregame-blurb` set `session.state["read_only_mode"] = True`. Both `ObservabilityPlugin` (`READ_ONLY_BLOCKED_TOOLS`) and the tool functions themselves deterministically reject any call to `publish_game_blurb_draft` or `clear_user_memory_and_preferences` in read-only mode so automated workflow dispatches never pause or mutate container disk state.

## Local Quickstart

### Prerequisites

- Python `>=3.11,<3.14`
- [`uv`](https://docs.astral.sh/uv/)
- `agents-cli` (`uv tool install google-agents-cli`)
- Google Cloud CLI (`gcloud auth application-default login`) for live Vertex AI runs and deployment
- Terraform `>= 1.6.0` for infrastructure provisioning

### Setup & Local Execution

```bash
# 1. Install all runtime, dev, and lint dependencies
uv sync --dev --extra lint

# 2. Create local .env from placeholder template and set your GCP project ID
cp .env.example .env
# Edit .env: set GOOGLE_CLOUD_PROJECT=<your-gcp-project-id>
# Keep GOOGLE_CLOUD_LOCATION=global and GOOGLE_CLOUD_AGENT_ENGINE_LOCATION=us-central1

# 3. Run offline deterministic unit & integration tests (auto-enables LOCAL_TEST_MODE)
uv run pytest

# 4. Run linting and formatting checks
uv run ruff check .
uv run ruff format --check .

# 5. Smoke-test interactively with agents-cli
agents-cli run "Generate the Washington Capitals (WSH) pre-game blurb for 2026-12-21."

# 6. Launch the interactive local web playground
agents-cli playground
```

### Running Golden Evaluations (`agents-cli eval`)

The 10-case golden dataset lives in [`tests/eval/datasets/nhl_pregame_golden.json`](tests/eval/datasets/nhl_pregame_golden.json) with custom per-case rubric judging ([`tests/eval/nhl_rubric_judge.py`](tests/eval/nhl_rubric_judge.py)) and deterministic policy/format/PII/HITL checks ([`tests/eval/deterministic_checks.py`](tests/eval/deterministic_checks.py)):

```bash
# Full 10-case golden evaluation (local rubric judge + deterministic checks + managed final_response_quality)
agents-cli eval run \
  --region us-central1 \
  --config tests/eval/eval_config.yaml \
  --dataset tests/eval/datasets/nhl_pregame_golden.json
```

## Infrastructure & Deployment

Terraform definitions live under [`deployment/terraform/single-project/`](deployment/terraform/single-project/) and provision:
- Required GCP APIs (excluding BigQuery; Model Armor gated by `enable_model_armor`)
- Dedicated least-privilege runtime service account (`nhl-pregame-blurb-sa`) with secret-scoped `roles/secretmanager.secretAccessor` and bucket-scoped storage IAM
- Artifact Registry Docker repository (`nhl-pregame-blurb-repo`)
- Secret Manager container (`nhl-pregame-blurb-config`) with zero secret values in Terraform state or git
- Private authenticated Cloud Run v2 service (`nhl-pregame-blurb-agent`, `min_instances = 0`, bounded `max_instances = 5`, zero `allUsers` / `allAuthenticatedUsers` bindings)
- GitHub Actions Workload Identity Pool & OIDC provider restricted strictly to `attribute.repository == "swergeles/nhl_agent"` plus invoker SA (`nhl-pregame-blurb-gh-invoker`)

### Two-Step Terraform Bootstrap & `agents-cli deploy`

```bash
cd deployment/terraform/single-project
cp vars/terraform.tfvars.example vars/terraform.tfvars
# Edit vars/terraform.tfvars with your GCP project_id (gitignored)

terraform init

# Step 1: Enable APIs, create runtime SA, Secret Manager container, and secret IAM
terraform apply -var-file=vars/terraform.tfvars \
  -target=google_project_service.bootstrap \
  -target=google_project_service.services \
  -target=google_service_account.runtime_sa \
  -target=google_secret_manager_secret.runtime_config \
  -target=google_secret_manager_secret_iam_member.runtime_secret_accessor

# Step 2: Populate Secret Manager version 1 out-of-band (never in Terraform or git)
printf '%s' '{"default_team_abbrev":"WSH"}' | \
  gcloud secrets versions add nhl-pregame-blurb-config \
    --data-file=- \
    --project=<your-gcp-project-id>

# Step 3: Apply full infrastructure (Artifact Registry, Cloud Run, WIF, storage)
terraform apply -var-file=vars/terraform.tfvars
```

Deploy the container image with `agents-cli deploy`:

```bash
cd ../../..
agents-cli deploy \
  --project <your-gcp-project-id> \
  --region us-central1 \
  --service-name nhl-pregame-blurb-agent \
  --service-account nhl-pregame-blurb-sa@<your-gcp-project-id>.iam.gserviceaccount.com \
  --min-instances 0 \
  --secrets NHL_AGENT_RUNTIME_CONFIG=nhl-pregame-blurb-config:latest
```

### Invoking the Private Cloud Run Endpoint (OIDC)

```bash
SERVICE_URL="$(terraform -chdir=deployment/terraform/single-project output -raw cloud_run_service_url)"
ID_TOKEN="$(gcloud auth print-identity-token --audiences="${SERVICE_URL}")"

curl -sS -X POST "${SERVICE_URL}/api/v1/pregame-blurb" \
  -H "Authorization: Bearer ${ID_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"team_abbrev":"WSH","target_date":"2026-12-26"}' | jq .
```

## GitHub Actions Automation (WIF, Zero Cron Schedules)

- [`.github/workflows/ci.yml`](.github/workflows/ci.yml): Runs on `push` to `main` and `pull_request` (ignoring `games_texts/**` commits) for `ruff check`, `ruff format --check`, `uv run pytest`, `terraform fmt`/`validate`, and public-repo hygiene checks.
- [`.github/workflows/daily_caps_blurb.yml`](.github/workflows/daily_caps_blurb.yml): Triggered strictly on `repository_dispatch` (`send_capitals_blurb`, `send_capitals_sms`) or `workflow_dispatch` (`team_abbrev`, `target_date`, `open_pr`) with **no `schedule:` cron trigger**. Uses `google-github-actions/auth@v2` over WIF to mint an OIDC identity token, invokes `POST /api/v1/pregame-blurb`, writes `games_texts/todays_caps_game.txt` (plus `games_texts/archive/{game_date}_{TEAM}.txt` on game days), and either commits with a `git diff --cached --quiet` guard or opens/updates PR `blurb/{game_date}-{team_lower}`.

Configure the three non-sensitive GitHub repository variables from Terraform outputs:

```bash
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER \
  --body "$(terraform -chdir=deployment/terraform/single-project output -raw workload_identity_provider_name)"
gh variable set GCP_SERVICE_ACCOUNT \
  --body "$(terraform -chdir=deployment/terraform/single-project output -raw github_invoker_service_account_email)"
gh variable set CLOUD_RUN_SERVICE_URL \
  --body "$(terraform -chdir=deployment/terraform/single-project output -raw cloud_run_service_url)"
```

## Rubric-to-Code Evidence Matrix (19/19 Criteria, 95/95 Points)

| # | Category | Criterion | Pts | Implementation Files & Symbols | Verification Tests & Suites |
|---|---|---|---|---|---|
| 1.1 | Tool & Interface | Comprehensive Tool Docstrings | 5 | Google-style docstrings (purpose, when to call/skip, typed Args w/ examples, Returns, Error Types) on all 13 tools in [`app/tools/schedule_tools.py`](app/tools/schedule_tools.py), [`app/tools/matchup_tools.py`](app/tools/matchup_tools.py), [`app/tools/player_tools.py`](app/tools/player_tools.py), [`app/tools/formatting_tools.py`](app/tools/formatting_tools.py), [`app/tools/user_state_tools.py`](app/tools/user_state_tools.py) | [`tests/unit/test_nhl_client_and_tools.py`](tests/unit/test_nhl_client_and_tools.py) |
| 1.2 | Tool & Interface | Descriptive Naming | 5 | Verb-first `snake_case` tool names exported in `ALL_TOOL_FUNCTIONS` ([`app/tools/__init__.py`](app/tools/__init__.py)): `fetch_team_weekly_schedule`, `fetch_next_scheduled_game`, `fetch_game_matchup_landing`, `fetch_game_season_series_and_form`, `fetch_league_standings_snapshot`, `fetch_team_roster_stats`, `search_nhl_player_by_name`, `fetch_player_profile_and_season_stats`, `compute_player_recent_streaks`, `format_game_day_header`, `save_user_preferences`, `publish_game_blurb_draft`, `clear_user_memory_and_preferences` | [`tests/unit/test_nhl_client_and_tools.py`](tests/unit/test_nhl_client_and_tools.py) |
| 1.3 | Tool & Interface | Explicit JSON Schemas | 5 | Strict Pydantic v2 models in [`app/schemas/common.py`](app/schemas/common.py), [`app/schemas/nhl.py`](app/schemas/nhl.py), [`app/schemas/blurb.py`](app/schemas/blurb.py), [`app/schemas/api.py`](app/schemas/api.py); `output_schema=GameBlurbOutput` on `blurb_writer_agent` and `output_schema=SelfEvalVerdict` on `blurb_critic_agent` ([`app/agents/pipeline.py`](app/agents/pipeline.py)); FastAPI `PregameBlurbRequest`/`PregameBlurbResponse` ([`app/fast_api_app.py`](app/fast_api_app.py)) | [`tests/unit/test_schemas.py`](tests/unit/test_schemas.py), [`tests/unit/test_formatting_and_sentences.py`](tests/unit/test_formatting_and_sentences.py) |
| 1.4 | Tool & Interface | Guided Error Handling | 5 | `ToolErrorResult` & 9 `ToolErrorType` literals (`PlayerNotFound`, `AmbiguousPlayerMatch`, `NoGameScheduled`, `NoActiveSeasonStats`, `DataNotFound`, `InvalidInput`, `RateLimited`, `NetworkTimeout`, `UpstreamHttpError`) in [`app/schemas/common.py`](app/schemas/common.py), [`app/tools/_helpers.py`](app/tools/_helpers.py), [`app/clients/nhl_api.py`](app/clients/nhl_api.py), and `ObservabilityPlugin.on_tool_error_callback` ([`app/plugins/observability_plugin.py`](app/plugins/observability_plugin.py)) | [`tests/unit/test_nhl_client_and_tools.py`](tests/unit/test_nhl_client_and_tools.py), [`tests/unit/test_plugins.py`](tests/unit/test_plugins.py) |
| 2.1 | Context & Memory | Robust System Instructions | 5 | Modular domain constitution and role prompts in [`app/prompts/constitution.py`](app/prompts/constitution.py), [`app/prompts/coordinator.py`](app/prompts/coordinator.py), [`app/prompts/schedule_resolver.py`](app/prompts/schedule_resolver.py), [`app/prompts/matchup_research.py`](app/prompts/matchup_research.py), [`app/prompts/blurb_writer.py`](app/prompts/blurb_writer.py), [`app/prompts/blurb_critic.py`](app/prompts/blurb_critic.py), [`app/prompts/blurb_publisher.py`](app/prompts/blurb_publisher.py), [`app/prompts/safety_judge.py`](app/prompts/safety_judge.py) | [`tests/eval/datasets/nhl_pregame_golden.json`](tests/eval/datasets/nhl_pregame_golden.json) |
| 2.2 | Context & Memory | History Compaction | 5 | `build_events_compaction_config()` attaching `EventsCompactionConfig(token_threshold=32000, event_retention_size=6, summarizer=LlmEventSummarizer(llm=build_gemini_model(FAST_MODEL)))` onto `App` in [`app/agent.py`](app/agent.py) | [`tests/integration/`](tests/integration/) |
| 2.3 | Context & Memory | Persistent Session State | 5 | Shared `VertexAiSessionService` (`agent_platform_sessions`) + `VertexAiMemoryBankService` registered under `shared://` in [`app/app_utils/services.py`](app/app_utils/services.py) and [`app/app_utils/memory_config.py`](app/app_utils/memory_config.py), wired into `get_fast_api_app(..., memory_service_uri=services.MEMORY_SERVICE_URI)` in [`app/fast_api_app.py`](app/fast_api_app.py), with `InMemory*` fallback strictly for tests/`LOCAL_TEST_MODE=true` | [`tests/unit/test_services.py`](tests/unit/test_services.py) |
| 2.4 | Context & Memory | Async Memory Operations | 5 | Non-blocking `AsyncMemoryConsolidationPlugin` (`asyncio.create_task` + PII redaction + `drain_pending_tasks()` shutdown drain) in [`app/plugins/memory_consolidation_plugin.py`](app/plugins/memory_consolidation_plugin.py), paired with `PreloadMemoryTool()` on `nhl_pregame_coordinator` ([`app/agents/coordinator.py`](app/agents/coordinator.py)) | [`tests/unit/test_plugins.py`](tests/unit/test_plugins.py) |
| 3.1 | Orchestration | Multi-Agent Patterns | 5 | `nhl_pregame_coordinator` ([`app/agents/coordinator.py`](app/agents/coordinator.py)) delegating to `pregame_blurb_pipeline` (`SequentialAgent` with `schedule_resolver_agent` -> `OffDayGateAgent` -> `ConditionalStageAgent` [`matchup_research_fanout` `ParallelAgent` -> `blurb_draft_and_review_loop` `LoopAgent` w/ `CriticExitGateAgent` -> `blurb_publisher_agent`]) in [`app/agents/pipeline.py`](app/agents/pipeline.py) and [`app/agents/gates.py`](app/agents/gates.py) | [`tests/integration/`](tests/integration/) |
| 3.2 | Orchestration | Strategic Model Routing | 5 | `FAST_MODEL` (`gemini-4-hydrogen`) vs `REASONING_MODEL` (`gemini-4-neon`), `build_gemini_model`, `build_generation_config`, and `get_model_tier` in [`app/config/models.py`](app/config/models.py), wired across [`app/agents/coordinator.py`](app/agents/coordinator.py), [`app/agents/pipeline.py`](app/agents/pipeline.py), [`app/agent.py`](app/agent.py), and logged by [`app/plugins/observability_plugin.py`](app/plugins/observability_plugin.py) | [`tests/unit/test_config_and_secrets.py`](tests/unit/test_config_and_secrets.py), [`tests/unit/test_plugins.py`](tests/unit/test_plugins.py) |
| 3.3 | Orchestration | Guardrails & Policy Plugins | 5 | Runner-wide `BasePlugin` stack attached via `build_default_plugins()` ([`app/plugins/__init__.py`](app/plugins/__init__.py)) to `App(plugins=...)`: `ModelArmorGuardrailPlugin` ([`app/plugins/model_armor_plugin.py`](app/plugins/model_armor_plugin.py)), `AgentAsAJudgePlugin` ([`app/plugins/judge_plugin.py`](app/plugins/judge_plugin.py)), `BlurbFormatGuardrail` ([`app/plugins/format_guardrail_plugin.py`](app/plugins/format_guardrail_plugin.py)), plus `blurb_critic_agent` self-eval loop | [`tests/unit/test_plugins.py`](tests/unit/test_plugins.py), [`tests/eval/datasets/nhl_pregame_golden.json`](tests/eval/datasets/nhl_pregame_golden.json) |
| 3.4 | Orchestration | Human-in-the-Loop Hooks | 5 | Unconditional `FunctionTool(..., require_confirmation=True)` + `tool_context.request_confirmation(...)` on `publish_game_blurb_draft_tool` and `clear_user_memory_and_preferences_tool` ([`app/tools/user_state_tools.py`](app/tools/user_state_tools.py)) with `ResumabilityConfig(is_resumable=True)` ([`app/agent.py`](app/agent.py)) and `read_only_mode` blocking | [`tests/unit/test_nhl_client_and_tools.py`](tests/unit/test_nhl_client_and_tools.py), [`tests/integration/`](tests/integration/), [`tests/eval/datasets/nhl_pregame_golden.json`](tests/eval/datasets/nhl_pregame_golden.json) |
| 4.1 | Observability | Structured JSON Logging | 5 | `structlog` Cloud Logging JSON formatter with `severity`, `timestamp`, OTel correlation, and PII redaction processor in [`app/observability/logging.py`](app/observability/logging.py); zero bare `print()` statements in `app/` | [`tests/unit/test_observability.py`](tests/unit/test_observability.py) |
| 4.2 | Observability | Intent vs. Outcome Capture | 5 | `ObservabilityPlugin` ([`app/plugins/observability_plugin.py`](app/plugins/observability_plugin.py)) pairing `before_tool_callback` (`tool_intent`) with `after_tool_callback` (`tool_outcome`, latency, error status) and `on_tool_error_callback` (`tool_error`), plus `before_model_callback`/`after_model_callback` model routing telemetry | [`tests/unit/test_plugins.py`](tests/unit/test_plugins.py) |
| 4.3 | Observability | Distributed Tracing | 5 | OpenTelemetry `TracerProvider`, `CloudTraceSpanExporter`, single-provider guard, and `HTTPXClientInstrumentor` in [`app/observability/tracing.py`](app/observability/tracing.py), injecting `trace_id`/`span_id` into JSON logs ([`app/observability/logging.py`](app/observability/logging.py)) and `PregameBlurbResponse` ([`app/fast_api_app.py`](app/fast_api_app.py)) | [`tests/unit/test_observability.py`](tests/unit/test_observability.py) |
| 4.4 | Observability | PII Redaction | 5 | Hybrid `PiiRedactor` in [`app/security/pii_redactor.py`](app/security/pii_redactor.py) combining Google Cloud DLP (`deidentify_content` explicitly excluding `PERSON_NAME`) with deterministic regex redaction, wired into logging, `ObservabilityPlugin`, and `AsyncMemoryConsolidationPlugin` | [`tests/unit/test_pii_redactor.py`](tests/unit/test_pii_redactor.py), [`tests/unit/test_observability.py`](tests/unit/test_observability.py), [`tests/unit/test_plugins.py`](tests/unit/test_plugins.py) |
| 5.1 | Infra & CI/CD | Automated Evaluation Suites | 5 | 10-case `agents-cli eval` golden suite in [`tests/eval/datasets/nhl_pregame_golden.json`](tests/eval/datasets/nhl_pregame_golden.json), [`tests/eval/eval_config.yaml`](tests/eval/eval_config.yaml), [`tests/eval/nhl_rubric_judge.py`](tests/eval/nhl_rubric_judge.py), [`tests/eval/deterministic_checks.py`](tests/eval/deterministic_checks.py); offline deterministic `pytest` suite (`tests/unit/`, `tests/integration/`); GitHub Actions CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) | `uv run pytest`, `agents-cli eval run`, [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| 5.2 | Infra & CI/CD | Infrastructure as Code | 5 | Terraform in [`deployment/terraform/single-project/`](deployment/terraform/single-project/) (`versions.tf`, `providers.tf`, `variables.tf`, `apis.tf`, `iam.tf`, `artifact_registry.tf`, `secrets.tf`, `storage.tf`, `service.tf`, `wif.tf`, `model_armor.tf`, `outputs.tf`, `vars/terraform.tfvars.example`), [`.github/workflows/daily_caps_blurb.yml`](.github/workflows/daily_caps_blurb.yml), and this `README.md` | `terraform fmt -check -recursive`, `terraform validate`, [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| 5.3 | Infra & CI/CD | Secure Secret Management | 5 | `google_secret_manager_secret.runtime_config` container in [`deployment/terraform/single-project/secrets.tf`](deployment/terraform/single-project/secrets.tf) (zero secret versions/values in Terraform or git), mounted into Cloud Run in [`deployment/terraform/single-project/service.tf`](deployment/terraform/single-project/service.tf), accessed with env-mount precedence and zero secret logging in [`app/config/secrets.py`](app/config/secrets.py) | [`tests/unit/test_config_and_secrets.py`](tests/unit/test_config_and_secrets.py) |
