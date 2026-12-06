"""CI-ready RAG evaluation CLI (`bedrock-rag-eval`) over golden JSONL datasets."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from claude_bedrock_mcp_server.bedrock.models import RetrievedChunk
from claude_bedrock_mcp_server.config import ExecutionMode, Settings
from claude_bedrock_mcp_server.exceptions import BedrockEvalError
from claude_bedrock_mcp_server.runtime import ServerDependencies, execute_grounded_rag


def _parse_chunks(raw_chunks: list[dict[str, Any]]) -> list[RetrievedChunk]:
    parsed: list[RetrievedChunk] = []
    for item in raw_chunks:
        parsed.append(
            RetrievedChunk(
                chunk_id=str(item["chunk_id"]),
                text=str(item["text"]),
                score=Decimal(str(item.get("score", "0.90"))),
                source_uri=str(item.get("source_uri", "s3://eval-fixture/chunk")),
                metadata={str(k): str(v) for k, v in item.get("metadata", {}).items()},
            )
        )
    return parsed


def _load_cases(dataset_path: Path) -> list[dict[str, Any]]:
    if not dataset_path.exists():
        raise BedrockEvalError(f"Golden evaluation dataset not found: {dataset_path}")
    cases: list[dict[str, Any]] = []
    for lineno, line in enumerate(dataset_path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise BedrockEvalError(f"Invalid JSON at {dataset_path}:{lineno}: {exc}") from exc
        if not isinstance(obj, dict) or "id" not in obj:
            raise BedrockEvalError(f"Dataset row {lineno} must be a JSON object with 'id'.")
        cases.append(obj)
    if not cases:
        raise BedrockEvalError(f"Golden evaluation dataset is empty: {dataset_path}")
    return cases


async def run_eval_suite(
    *,
    dataset_path: Path,
    mode: ExecutionMode = "sandbox",
    min_faithfulness: Decimal | None = None,
    min_coverage: Decimal | None = None,
) -> dict[str, Any]:
    """Execute every golden JSONL case and return an aggregate regression report."""
    cases = _load_cases(dataset_path)
    settings_kwargs: dict[str, Any] = {"mode": mode}
    if min_faithfulness is not None:
        settings_kwargs["min_faithfulness_score"] = min_faithfulness
    if min_coverage is not None:
        settings_kwargs["min_citation_coverage"] = min_coverage

    deps = ServerDependencies.from_settings(Settings(**settings_kwargs))
    results: list[dict[str, Any]] = []
    all_matched = True

    try:
        for case in cases:
            case_id = str(case["id"])
            expected_pass = bool(case.get("expected_pass", True))
            if "answer" in case and "chunks" in case:
                chunks = _parse_chunks(list(case["chunks"]))
                report = deps.evaluator.evaluate(answer=str(case["answer"]), chunks=chunks)
                report_dict = report.to_dict()
            elif "query" in case:
                rag_payload, _ = await execute_grounded_rag(
                    deps,
                    query=str(case["query"]),
                    top_k=int(case.get("top_k", 3)),
                )
                report_dict = dict(rag_payload["evaluation"])
            else:
                raise BedrockEvalError(
                    f"Case '{case_id}' must define either ('answer' + 'chunks') or 'query'."
                )

            actual_pass = bool(report_dict["passed"])
            matched = actual_pass == expected_pass
            if not matched:
                all_matched = False

            results.append(
                {
                    "id": case_id,
                    "expected_pass": expected_pass,
                    "actual_pass": actual_pass,
                    "matched_expectation": matched,
                    "faithfulness_score": report_dict["faithfulness_score"],
                    "citation_coverage": report_dict["citation_coverage"],
                    "verdict": report_dict["verdict"],
                }
            )
    finally:
        await deps.aclose()

    return {
        "dataset": str(dataset_path),
        "mode": mode,
        "total_cases": len(results),
        "passed_gate": all_matched,
        "results": results,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bedrock-rag-eval",
        description="Run citation-grounded RAG faithfulness evaluation against a JSONL dataset.",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path("examples/golden_eval_set.jsonl"),
        help="Path to golden JSONL evaluation file.",
    )
    parser.add_argument(
        "--mode",
        choices=("sandbox", "live"),
        default="sandbox",
        help="Execution mode for query-based RAG cases.",
    )
    parser.add_argument("--min-faithfulness", type=Decimal, default=None)
    parser.add_argument("--min-coverage", type=Decimal, default=None)
    parser.add_argument("--json", action="store_true", help="Emit JSON summary output.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning 0 on pass and 1 on regression or error."""
    args = _build_parser().parse_args(argv)
    try:
        summary = asyncio.run(
            run_eval_suite(
                dataset_path=args.dataset,
                mode=args.mode,
                min_faithfulness=args.min_faithfulness,
                min_coverage=args.min_coverage,
            )
        )
    except (BedrockEvalError, Exception) as exc:
        print(f"bedrock-rag-eval error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"RAG Eval Suite ({summary['mode']}): "
            f"{summary['total_cases']} case(s), gate={'PASS' if summary['passed_gate'] else 'FAIL'}"
        )
        for row in summary["results"]:
            status = "OK" if row["matched_expectation"] else "REGRESSION"
            print(
                f"  [{status}] {row['id']} | expected={row['expected_pass']} "
                f"actual={row['actual_pass']} | faith={row['faithfulness_score']} "
                f"cov={row['citation_coverage']} | {row['verdict']}"
            )
    return 0 if summary["passed_gate"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
