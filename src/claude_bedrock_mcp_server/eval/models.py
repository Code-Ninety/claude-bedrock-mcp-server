"""Typed models and tokenization helpers for RAG faithfulness evaluation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

CITE_RE = re.compile(r"\[cite:([A-Za-z0-9_.:-]+)\]")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
NUM_RE = re.compile(r"\b\d+(?:,\d{3})*(?:\.\d+)?%?")
WORD_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?%?|\bno\b|[a-z0-9]{3,}")
_NEG_WORD_RE = re.compile(r"[a-z]+(?:'[a-z]+)?")
_SUBCLAUSE_SPLIT_RE = re.compile(r"[,;]|\band\b|\bbut\b")

STOPWORDS = frozenset(
    {
        "all", "and", "any", "are", "but", "can", "for", "from", "has", "have",
        "into", "its", "may", "only", "our", "per", "that", "the",
        "their", "this", "use", "used", "using", "via", "will", "with",
    }
)

NEGATION_CUES = frozenset(
    {
        "no", "not", "never", "neither", "nor", "none", "nobody", "nothing",
        "nowhere", "cannot", "can't", "won't", "don't", "doesn't", "didn't",
        "isn't", "aren't", "wasn't", "weren't", "shouldn't", "wouldn't",
        "couldn't", "mustn't", "without", "prohibit", "prohibited", "prohibits",
        "forbid", "forbidden", "zero",
    }
)


def content_tokens(text: str) -> set[str]:
    """Extract normalized non-stopword lexical and numeric tokens excluding citations."""
    cleaned = CITE_RE.sub(" ", text).lower()
    tokens: set[str] = set()
    for tok in WORD_RE.findall(cleaned):
        normalized = tok.replace(",", "")
        if normalized not in STOPWORDS:
            tokens.add(normalized)
    return tokens


def extract_numbers(text: str) -> set[str]:
    """Extract normalized numbers and percentages excluding citation tags."""
    cleaned = CITE_RE.sub(" ", text).lower()
    return {tok.replace(",", "") for tok in NUM_RE.findall(cleaned)}


def has_negation_cue(text: str) -> bool:
    """Return True if text contains an explicit negation or prohibition cue."""
    cleaned = CITE_RE.sub(" ", text).lower()
    return bool(set(_NEG_WORD_RE.findall(cleaned)) & NEGATION_CUES)


def detect_negation_mismatch(sentence: str, cited_texts: list[str]) -> bool:
    """Detect polarity contradiction between a claim and its best-matching cited sentence."""
    claim_neg = has_negation_cue(sentence)
    claim_tokens = content_tokens(sentence) - NEGATION_CUES
    chunk_sentences = [s for text in cited_texts for s in split_claims(text)]
    if not chunk_sentences or not claim_tokens:
        return False

    scored = [
        (len(claim_tokens & (content_tokens(cs) - NEGATION_CUES)), cs)
        for cs in chunk_sentences
    ]
    max_ov = max(score for score, _ in scored)
    if max_ov == 0:
        return False
    best_sentences = [cs for score, cs in scored if score == max_ov]

    if claim_neg:
        return not any(has_negation_cue(cs) for cs in best_sentences)

    if not any(has_negation_cue(cs) for cs in best_sentences):
        return False

    subclauses = [
        sub.strip() for cs in best_sentences for sub in _SUBCLAUSE_SPLIT_RE.split(cs) if sub.strip()
    ]
    sub_scored = [
        (len(claim_tokens & (content_tokens(sub) - NEGATION_CUES)), has_negation_cue(sub))
        for sub in subclauses
    ]
    sub_scored = [(score, neg) for score, neg in sub_scored if score > 0]
    if not sub_scored:
        return False
    best_sub_ov = max(score for score, _ in sub_scored)
    return all(neg for score, neg in sub_scored if score == best_sub_ov)


def detect_unsupported_numbers(sentence: str, cited_texts: list[str]) -> list[str]:
    """Return sorted numeric/percentage tokens in sentence absent from cited chunk texts."""
    claim_nums = extract_numbers(sentence)
    if not claim_nums:
        return []
    cited_nums: set[str] = set()
    for text in cited_texts:
        cited_nums |= extract_numbers(text)
    return sorted(claim_nums - cited_nums)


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
    failure_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize claim evaluation with stringified Decimal overlap."""
        return {
            "sentence": self.sentence,
            "valid_cited_ids": list(self.valid_cited_ids),
            "hallucinated_cited_ids": list(self.hallucinated_cited_ids),
            "grounding_overlap": str(self.grounding_overlap),
            "supported": self.supported,
            "failure_reasons": list(self.failure_reasons),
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
