"""Tests for citation-grounded RAG faithfulness evaluator and bedrock-rag-eval CLI."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from claude_bedrock_mcp_server.bedrock.models import RetrievedChunk
from claude_bedrock_mcp_server.eval.cli_eval import main as eval_main
from claude_bedrock_mcp_server.eval.faithfulness import FaithfulnessEvaluator


def _sample_chunks() -> list[RetrievedChunk]:
    return [
        RetrievedChunk(
            chunk_id="FIN-SOC2-001",
            text=(
                "Production customer ledgers in AWS must be encrypted at rest with AWS KMS "
                "customer-managed keys rotated every 365 days."
            ),
            score=Decimal("0.9400"),
            source_uri="s3://kb/soc2.md",
        ),
        RetrievedChunk(
            chunk_id="FIN-PCI-003",
            text=(
                "Under PCI-DSS 4.0, primary account numbers must never enter LLM prompts "
                "and deterministic tokenization must execute before model invocation."
            ),
            score=Decimal("0.8800"),
            source_uri="s3://kb/pci.md",
        ),
    ]


def test_evaluator_passes_fully_grounded_cited_answer() -> None:
    evaluator = FaithfulnessEvaluator()
    answer = (
        "Production customer ledgers in AWS require encryption at rest using AWS KMS "
        "customer-managed keys rotated every 365 days [cite:FIN-SOC2-001]. "
        "Primary account numbers require deterministic tokenization before model invocation "
        "[cite:FIN-PCI-003]."
    )
    report = evaluator.evaluate(answer=answer, chunks=_sample_chunks())
    assert report.passed is True
    assert report.hallucinated_citations == []
    assert report.unsupported_claims == []
    assert report.valid_citations == ["FIN-SOC2-001", "FIN-PCI-003"]
    assert report.citation_coverage == Decimal("1.0000")
    assert report.faithfulness_score >= Decimal("0.70")


def test_evaluator_rejects_hallucinated_citation_even_if_text_matches() -> None:
    evaluator = FaithfulnessEvaluator()
    answer = (
        "Production customer ledgers must be encrypted with AWS KMS keys rotated "
        "every 365 days [cite:FIN-INVENTED-999]."
    )
    report = evaluator.evaluate(answer=answer, chunks=_sample_chunks())
    assert report.passed is False
    assert report.hallucinated_citations == ["FIN-INVENTED-999"]
    assert "hallucinated citations" in report.verdict


def test_evaluator_rejects_uncited_and_unsupported_claims() -> None:
    evaluator = FaithfulnessEvaluator()
    answer = (
        "Production customer ledgers require AWS KMS encryption [cite:FIN-SOC2-001]. "
        "All employees receive 30 days of annual vacation."
    )
    report = evaluator.evaluate(answer=answer, chunks=_sample_chunks())
    assert report.passed is False
    assert report.citation_coverage == Decimal("0.5000")
    assert len(report.unsupported_claims) == 1


def test_evaluator_rejects_cited_but_off_topic_claim() -> None:
    evaluator = FaithfulnessEvaluator()
    answer = "Quantum satellites orbit Mars using solar sails [cite:FIN-SOC2-001]."
    report = evaluator.evaluate(answer=answer, chunks=_sample_chunks())
    assert report.passed is False
    assert report.faithfulness_score == Decimal("0.0000")


def test_evaluator_rejects_empty_answer() -> None:
    evaluator = FaithfulnessEvaluator()
    report = evaluator.evaluate(answer="   ", chunks=_sample_chunks())
    assert report.passed is False
    assert report.total_claims == 0


def test_cli_eval_passes_golden_dataset(capsys: object) -> None:
    del capsys
    dataset = Path(__file__).resolve().parent.parent / "examples" / "golden_eval_set.jsonl"
    exit_code = eval_main(["--dataset", str(dataset), "--json"])
    assert exit_code == 0


def test_cli_eval_fails_on_regression_or_missing_dataset(tmp_path: Path) -> None:
    bad_dataset = tmp_path / "regression.jsonl"
    bad_dataset.write_text(
        json.dumps(
            {
                "id": "reg-case",
                "answer": "Completely ungrounded claim without citations.",
                "chunks": [{"chunk_id": "C1", "text": "KMS encryption policy."}],
                "expected_pass": True,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert eval_main(["--dataset", str(bad_dataset)]) == 1
    assert eval_main(["--dataset", str(tmp_path / "missing.jsonl")]) == 1
