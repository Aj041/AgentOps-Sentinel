"""Synthetic offline corpus and pure-Python TF-IDF retrieval for target_app."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from target_app.defaults import CORPUS_VERSION, DEFAULT_TOP_K

_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class CorpusDocument:
    """Single synthetic document in the offline RAG corpus."""

    doc_id: str
    title: str
    content: str


@dataclass(frozen=True)
class SearchHit:
    """Ranked retrieval result."""

    doc_id: str
    title: str
    snippet: str
    score: float


SYNTHETIC_DOCUMENTS: tuple[CorpusDocument, ...] = (
    CorpusDocument(
        doc_id="doc_01",
        title="Exact-Match Caching Policy",
        content=(
            "Exact-match caching stores normalized question hashes in memory "
            "with a configurable TTL between 1 and 86400 seconds to reduce p95 "
            "latency on repeated queries."
        ),
    ),
    CorpusDocument(
        doc_id="doc_02",
        title="Runaway Agent Loop Guardrails",
        content=(
            "Agent loops are bounded by max_iterations from 1 to 10 and "
            "token_budget from 1 to 32768. Exceeding either limit returns a "
            "graceful truncated response instead of looping indefinitely."
        ),
    ),
    CorpusDocument(
        doc_id="doc_03",
        title="Provider Rate-Limit Retry and Fallback",
        content=(
            "When an upstream LLM provider returns HTTP 429 rate_limit errors, "
            "bounded retries up to 3 attempts with backoff_ms plus an optional "
            "fallback provider restore request success rates."
        ),
    ),
    CorpusDocument(
        doc_id="doc_04",
        title="Replay Verification Sandbox",
        content=(
            "Candidate configuration changes are replay-tested in an isolated "
            "in-memory context using sanitized inputs and recorded tool outputs "
            "before human approval."
        ),
    ),
    CorpusDocument(
        doc_id="doc_05",
        title="Monotonic Configuration Rollback",
        content=(
            "Rolling back a configuration creates a new strictly higher version "
            "number with applied_by set to rollback so clients adopt it "
            "monotonically without restarting."
        ),
    ),
    CorpusDocument(
        doc_id="doc_06",
        title="Telemetry Privacy and Redaction",
        content=(
            "Telemetry events hash prompts with SHA-256 and never transmit raw "
            "prompts, emails, authorization headers, or API keys. Unknown costs "
            "remain null."
        ),
    ),
)

SYNTHETIC_FACTS: dict[str, str] = {
    "corpus_version": CORPUS_VERSION,
    "max_llm_calls_per_incident": "3",
    "default_poll_interval_s": "5",
    "replay_min_samples": "50",
    "verification_window_s": "120",
}


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


class SyntheticCorpus:
    """Pure-Python deterministic TF-IDF retriever over synthetic documents."""

    def __init__(
        self,
        documents: tuple[CorpusDocument, ...] = SYNTHETIC_DOCUMENTS,
        facts: dict[str, str] | None = None,
        version: str = CORPUS_VERSION,
    ) -> None:
        self.version = version
        self._documents = documents
        self._facts = dict(SYNTHETIC_FACTS if facts is None else facts)
        self._doc_tfs: list[Counter[str]] = []
        df: Counter[str] = Counter()
        for doc in self._documents:
            tokens = _tokenize(f"{doc.title} {doc.content}")
            tf = Counter(tokens)
            self._doc_tfs.append(tf)
            for term in tf:
                df[term] += 1
        n_docs = max(1, len(self._documents))
        self._idf: dict[str, float] = {
            term: math.log((n_docs + 1) / (count + 1)) + 1.0
            for term, count in df.items()
        }

    def search_docs(self, query: str, top_k: int = DEFAULT_TOP_K) -> list[SearchHit]:
        """Return top-k documents ranked deterministically by TF-IDF score."""
        q_tokens = _tokenize(query)
        if not q_tokens:
            return []
        q_tf = Counter(q_tokens)
        scored: list[tuple[float, str, CorpusDocument]] = []
        for doc, doc_tf in zip(self._documents, self._doc_tfs):
            total_terms = max(1, sum(doc_tf.values()))
            score = 0.0
            for term, q_count in q_tf.items():
                if term in doc_tf:
                    tf_norm = doc_tf[term] / total_terms
                    score += q_count * tf_norm * self._idf.get(term, 1.0)
            if score > 0.0:
                scored.append((score, doc.doc_id, doc))

        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            SearchHit(
                doc_id=doc.doc_id,
                title=doc.title,
                snippet=doc.content,
                score=round(score, 4),
            )
            for score, _doc_id, doc in scored[: max(1, top_k)]
        ]

    def lookup_fact(self, key: str) -> str:
        """Look up a synthetic fact by normalized key."""
        normalized = key.strip().lower().replace(" ", "_")
        return self._facts.get(normalized, "fact_not_found")

    @staticmethod
    def word_count(text: str) -> int:
        """Count whitespace-delimited words deterministically."""
        return len(text.split())
