# Contributing

Contributions are welcome via pull requests against `main`.

## Local Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Required Quality Checks

Every pull request must pass all checks locally and in CI:

```bash
ruff check src tests
mypy --strict src tests
pytest -v
bedrock-rag-eval --dataset examples/golden_eval_set.jsonl
```

## Engineering Conventions

- Keep each source module under `src/` concise (`<= 220` lines) and single-responsibility.
- Use `decimal.Decimal` for all token pricing, budget caps, and evaluation ratios.
- Add failure-mode tests for every bug fix or governance rule change.
- Use Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
