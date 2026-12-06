# Changelog

All notable changes to this project are documented in this file.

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
