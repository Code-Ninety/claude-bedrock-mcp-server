"""Deterministic citation-grounded RAG faithfulness and hallucination evaluator."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from claude_bedrock_mcp_server.bedrock.models import RetrievedChunk
from claude_bedrock_mcp_server.eval.models import (
    CITE_RE,
    ClaimEvaluation,
    EvalReport,
    content_tokens,
    split_claims,
)

_SCORE_QUANT = Decimal("0.0001")


class FaithfulnessEvaluator:
    """Checks citation validity and claim-level lexical grounding against chunks."""

    def __init__(
        self,
        *,
        min_faithfulness_score: Decimal = Decimal("0.70"),
        min_citation_coverage: Decimal = Decimal("0.80"),
        min_claim_overlap: Decimal = Decimal("0.35"),
    ) -> None:
        self._min_faithfulness = min_faithfulness_score
        self._min_coverage = min_citation_coverage
        self._min_claim_overlap = min_claim_overlap

    def evaluate(
        self,
        *,
        answer: str,
        chunks: list[RetrievedChunk],
    ) -> EvalReport:
        """Evaluate answer citations and lexical grounding strictly against retrieved chunks."""
        chunk_map = {chunk.chunk_id: chunk for chunk in chunks}
        avg_retrieval = self._compute_avg_retrieval(chunks)
        claims = split_claims(answer)

        if not claims:
            return EvalReport(
                passed=False,
                faithfulness_score=Decimal("0.0000"),
                citation_coverage=Decimal("0.0000"),
                avg_retrieval_score=avg_retrieval,
                total_claims=0,
                valid_citations=[],
                hallucinated_citations=[],
                unsupported_claims=[],
                claim_details=[],
                verdict="FAIL: empty answer contains no verifiable claims",
            )

        valid_seen: list[str] = []
        hallucinated_seen: list[str] = []
        unsupported: list[str] = []
        details: list[ClaimEvaluation] = []
        overlap_sum = Decimal("0")
        cited_claim_count = 0

        for sentence in claims:
            cited_ids = CITE_RE.findall(sentence)
            valid_ids = [cid for cid in cited_ids if cid in chunk_map]
            bad_ids = [cid for cid in cited_ids if cid not in chunk_map]

            for cid in valid_ids:
                if cid not in valid_seen:
                    valid_seen.append(cid)
            for cid in bad_ids:
                if cid not in hallucinated_seen:
                    hallucinated_seen.append(cid)

            overlap = self._claim_overlap(sentence, valid_ids, chunk_map)
            has_valid_cite = len(valid_ids) > 0 and len(bad_ids) == 0
            if has_valid_cite:
                cited_claim_count += 1

            is_supported = has_valid_cite and overlap >= self._min_claim_overlap
            if not is_supported:
                unsupported.append(sentence)
            overlap_sum += overlap if has_valid_cite else Decimal("0")

            details.append(
                ClaimEvaluation(
                    sentence=sentence,
                    valid_cited_ids=valid_ids,
                    hallucinated_cited_ids=bad_ids,
                    grounding_overlap=overlap,
                    supported=is_supported,
                )
            )

        total = Decimal(len(claims))
        coverage = (Decimal(cited_claim_count) / total).quantize(
            _SCORE_QUANT, rounding=ROUND_HALF_UP
        )
        faithfulness = (overlap_sum / total).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

        passed = (
            len(hallucinated_seen) == 0
            and faithfulness >= self._min_faithfulness
            and coverage >= self._min_coverage
            and len(unsupported) == 0
        )
        verdict = self._build_verdict(
            passed=passed,
            hallucinated=hallucinated_seen,
            unsupported_count=len(unsupported),
            faithfulness=faithfulness,
            coverage=coverage,
        )
        return EvalReport(
            passed=passed,
            faithfulness_score=faithfulness,
            citation_coverage=coverage,
            avg_retrieval_score=avg_retrieval,
            total_claims=len(claims),
            valid_citations=valid_seen,
            hallucinated_citations=hallucinated_seen,
            unsupported_claims=unsupported,
            claim_details=details,
            verdict=verdict,
        )

    @staticmethod
    def _claim_overlap(
        sentence: str,
        valid_ids: list[str],
        chunk_map: dict[str, RetrievedChunk],
    ) -> Decimal:
        if not valid_ids:
            return Decimal("0.0000")
        claim_tokens = content_tokens(sentence)
        if not claim_tokens:
            return Decimal("1.0000")
        cited_tokens: set[str] = set()
        for cid in valid_ids:
            cited_tokens |= content_tokens(chunk_map[cid].text)
        ratio = Decimal(len(claim_tokens & cited_tokens)) / Decimal(len(claim_tokens))
        return ratio.quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def _compute_avg_retrieval(chunks: list[RetrievedChunk]) -> Decimal:
        if not chunks:
            return Decimal("0.0000")
        total = sum((c.score for c in chunks), start=Decimal("0"))
        return (total / Decimal(len(chunks))).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

    def _build_verdict(
        self,
        *,
        passed: bool,
        hallucinated: list[str],
        unsupported_count: int,
        faithfulness: Decimal,
        coverage: Decimal,
    ) -> str:
        if passed:
            return "PASS"
        reasons: list[str] = []
        if hallucinated:
            reasons.append(f"hallucinated citations: {', '.join(hallucinated)}")
        if unsupported_count:
            reasons.append(f"{unsupported_count} unsupported claim(s)")
        if faithfulness < self._min_faithfulness:
            reasons.append(f"faithfulness {faithfulness} < {self._min_faithfulness}")
        if coverage < self._min_coverage:
            reasons.append(f"coverage {coverage} < {self._min_coverage}")
        return "FAIL: " + "; ".join(reasons)
