# Changelog

All notable changes to this project are documented in this file.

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
