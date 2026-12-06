# Security Policy

## Reporting a Vulnerability

Please do not open public GitHub issues for security vulnerabilities.
Report security concerns privately to `engineering@codeninety.com` with:

- Affected package version and execution mode (`sandbox` or `live`)
- Minimal reproduction steps or failing test case
- Potential impact on IAM boundaries, PII redaction, budget enforcement, or guardrail checks

We acknowledge reports within 2 business days and publish coordinated patches for confirmed issues.

## Security Design Guarantees

- **Zero Credential Sandbox:** Default `BEDROCK_MODE=sandbox` requires no AWS credentials or network calls.
- **Fail-Closed Live Validation:** Placeholder Knowledge Base or Guardrail IDs are rejected before creating `boto3` clients.
- **No Raw Prompt Persistence:** The bounded audit ring buffer stores SHA-256 parameter digests and `Decimal` USD spend only.
- **Pre-Flight Cost Cap:** Calls projected to exceed `BEDROCK_MAX_SESSION_USD` raise `BedrockBudgetError` before reaching AWS Bedrock.
