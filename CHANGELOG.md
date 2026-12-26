# Changelog

All notable changes to this project are documented in this file.

## [1.2.0] - 2026-12-27

### Before you update
- A model that AWS has switched off is now refused before the call, in sandbox mode too. This concerns Claude 3 Haiku, 3.5 Sonnet, 3.5 Haiku, 3.7 Sonnet, Sonnet 4 and Opus 4. If `BEDROCK_MODEL_ID` names one of them, change it.
- The longest answer allowed is now 4096 tokens instead of 1024, so the server sets aside up to four times as much of the cost limit for each call. If `BEDROCK_MAX_SESSION_USD` is below about 0.05, raise it or set `BEDROCK_MAX_TOKENS`.
- The cost shown changes, because the prices now follow the AWS price list.

### Changed
- The default model is Claude Sonnet 5.6 (`us.anthropic.claude-sonnet-5-6`). The old default, Claude Sonnet 4, was switched off by AWS on 14 October 2026. AWS keeps Sonnet 5.6 at least until 21 December 2027.
- `BEDROCK_MAX_TOKENS` is 4096 by default, because Claude 5 models think before they answer and AWS counts the thinking in this limit.
- The server waits up to 300 seconds for an answer instead of 60.

### Added
- Prices for Claude Haiku 4.5, Opus 4.7 and 4.8, and the Claude 5, 5.1, 5.2, 5.5 and 5.6 models that Bedrock offers through Converse, including the higher price of Haiku 5.5 for prompts over 100,000 tokens.
- The 10 percent that AWS adds when a call stays in one geography or region.
- Inference profiles that start with `au.`, `ca.`, `in.` and `jp.` in `BEDROCK_MODEL_ID`.
- When a call is refused, the client reads a short reason instead of only "Error executing tool". The reason holds no prompt text, keys or account numbers.
- The result names a `temperature` that the model did not accept under `ignored_parameters`, and `bedrock_grounded_rag` returns the `stop_reason`.

### Fixed
- Opus 4.5 and 4.6 were counted at three times their price.
- A temperature is only sent to models that accept one. Claude 4.7 and later refused every call before.
- A model version without a price is refused instead of getting the price of an older version.

## [1.1.3] - 2026-12-27

Documentation only, no code changes.

- Rewrote the README in plain words, with a list of what the server does not do and the Docker and conda commands.
- The README and `.env.example` now name a model that Amazon Bedrock still offers. The built-in default, Claude Sonnet 4, was switched off on 14 October 2026, so set `BEDROCK_MODEL_ID` for live use.
- New short description and keywords in `pyproject.toml` and `server.json`.
- The release texts carry keywords and a line that says who maintains the project.

## [1.1.2] - 2026-12-24

### Documentation
- Added a "Running this in production" section to the README. No code changes.

## [1.1.1] - 2026-12-06

### Fixed
- **Inline Guardrail Trace Enablement:** Added `"trace": "enabled"` to `guardrailConfig` in `BedrockGateway.converse_claude()` so live AWS Bedrock populates `response["trace"]["guardrail"]` for `extract_guardrail_reason()`.
- **Single-Pass RAG Guardrails & Redacted Prompt Interpolation:** `execute_grounded_rag()` now passes `apply_aws_guardrail=False` to `execute_retrieve()` (preserving local PII/injection checks without double AWS `apply_guardrail` billing) and interpolates the redacted query into the RAG prompt.
- **Accurate Audit Cost on Fail-Closed Eval:** `BedrockEvalError` carries incurred `cost_usd` when `fail_closed_on_eval=True` triggers after `execute_converse()`, and `run_governed()` records the actual spend instead of `0.000000`.
- **Bounded `top_k` Multi-Page Retrieval:** `BedrockGateway.retrieve_knowledge()` now stops pagination once `len(chunks) >= top_k` and consistently slices `chunks[:top_k]` across multi-page results.

### Documentation
- Updated `docs/adr/ADR-002.md` to reference `reserve_budget()`, `reconcile_reservation()`, and `release_reservation()`.

## [1.1.0] - 2026-12-06

### Fixed
- **Single-Pass Inline Bedrock Guardrails:** `execute_converse()` passes `guardrailConfig` inline to `converse()` instead of invoking `apply_guardrail(INPUT)` and `apply_guardrail(OUTPUT)` around the same call; `converse_claude()` raises `BedrockGuardrailError` with intervention details and trace when `stopReason == "guardrail_intervened"`.
- **Client Timeout & Jitter Hygiene:** Live `boto3` Bedrock clients configure `botocore.config.Config(connect_timeout=10, read_timeout=60, retries={"max_attempts": 1})` so `BedrockGateway._call_with_retry()` owns retry backoff with bounded jitter (`0.0` to `0.25`s).
- **Atomic Budget Reservations:** Replaced TOCTOU pre-flight check + post-call recording with lock-guarded `reserve_budget()`, `reconcile_reservation()`, and `release_reservation()`, including `system_prompt` length in pre-flight estimates and exposing `reserved_usd` in `BudgetStatus`.
- **Luhn PAN, Bearer/JWT & Indirect Injection Defense:** Added Luhn-validated PAN redaction (`[REDACTED_PAN]`), Bearer/JWT token redaction (`[REDACTED_BEARER_TOKEN]`), and `scan_untrusted_context()` over retrieved Knowledge Base chunks before RAG prompt interpolation.
- **Negation & Numeric RAG Faithfulness:** Preserved negation cues and numeric/percentage tokens (`30`, `5%`, `4.0`, `10000`) in `FaithfulnessEvaluator`, flagging `negation_mismatch` and `unsupported_number` claims plus `eval_failed` audit outcomes (`fail_closed_on_eval` optional gate).
- **Dynamic Package Version:** Resolved `__version__` via `importlib.metadata.version("claude-bedrock-mcp-server")` with clean fallback.

## [1.0.0] - 2026-12-06

### Added
- Governed `MCPServer` (`claude-bedrock-mcp-server`) exposing 5 tools: `bedrock_retrieve_knowledge`, `bedrock_converse_claude`, `bedrock_grounded_rag`, `bedrock_evaluate_rag_response`, and `bedrock_get_budget_status`.
- Typed AWS Bedrock gateway (`converse`, `apply_guardrail`, `retrieve`) with bounded `nextToken` pagination (`BEDROCK_MAX_PAGES`), cyclic cursor detection, and exponential-backoff retries on throttling and transient errors.
- Deterministic zero-credential sandbox backend with realistic enterprise finance and compliance Knowledge Base chunks.
- Pre-flight `Decimal` USD session budget ledger (`BEDROCK_MAX_SESSION_USD`) and Claude model pricing table supporting regional inference profiles.
- Dual-layer guardrail enforcer combining recursive PII/AWS-key redaction, deterministic prompt-injection blocking, and optional AWS Bedrock Guardrail delegation.
- Bounded in-memory audit ring buffer (`collections.deque`) with structured JSON stderr output and SHA-256 parameter hashing.
- Citation-grounded RAG faithfulness evaluator and CI-ready `bedrock-rag-eval` CLI over JSONL golden datasets.
- Official MCP Registry `server.json` (`2025-12-11` schema) and GitHub Actions OIDC publish workflows for PyPI and the Official MCP Registry.
