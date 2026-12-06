"""Typed models and tokenization helpers for RAG faithfulness evaluation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

CITE_RE = re.compile(r"\[cite:([A-Za-z0-9_.:-]+)\]")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
WORD_RE = re.compile(r"[a-z0-9]{3,}")

STOPWORDS = frozenset(
    {
        "all", "and", "any", "are", "but", "can", "for", "from", "has", "have",
        "into", "its", "may", "must", "not", "only", "our", "per", "that", "the",
        "their", "this", "use", "used", "using", "via", "will", "with",
    }
)


def content_tokens(text: str) -> set[str]:
    """Extract normalized non-stopword lexical tokens excluding citation tags."""
    cleaned = CITE_RE.sub(" ", text).lower()
    return {tok for tok in WORD_RE.findall(cleaned) if tok not in STOPWORDS}


def split_claims(answer: str) -> list[str]:
    """Split an answer into verifiable sentence-level claims."""
    claims: list[str] = []
    for raw in SENTENCE_SPLIT_RE.split(answer.strip()):
        part = raw.strip()
        if part and not part.startswith("#"):
            claims.append(part)
    return claims


@dataclass(frozen=True)
class ClaimEvaluation:
    """Per-sentence grounding and citation check result."""

    sentence: str
    valid_cited_ids: list[str]
    hallucinated_cited_ids: list[str]
    grounding_overlap: Decimal
    supported: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize claim evaluation with stringified Decimal overlap."""
        return {
            "sentence": self.sentence,
            "valid_cited_ids": list(self.valid_cited_ids),
            "hallucinated_cited_ids": list(self.hallucinated_cited_ids),
            "grounding_overlap": str(self.grounding_overlap),
            "supported": self.supported,
        }


@dataclass(frozen=True)
class EvalReport:
    """Aggregate citation and faithfulness evaluation summary."""

    passed: bool
    faithfulness_score: Decimal
    citation_coverage: Decimal
    avg_retrieval_score: Decimal
    total_claims: int
    valid_citations: list[str]
    hallucinated_citations: list[str]
    unsupported_claims: list[str]
    claim_details: list[ClaimEvaluation] = field(default_factory=list)
    verdict: str = "PASS"

    def to_dict(self) -> dict[str, Any]:
        """Serialize report into JSON-safe dictionary with Decimal strings."""
        return {
            "passed": self.passed,
            "verdict": self.verdict,
            "faithfulness_score": str(self.faithfulness_score),
            "citation_coverage": str(self.citation_coverage),
            "avg_retrieval_score": str(self.avg_retrieval_score),
            "total_claims": self.total_claims,
            "valid_citations": list(self.valid_citations),
            "hallucinated_citations": list(self.hallucinated_citations),
            "unsupported_claims": list(self.unsupported_claims),
            "claim_details": [c.to_dict() for c in self.claim_details],
        }
