"""Small deterministic TF-IDF passage retriever."""
import math
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "runbooks"
TOKEN = re.compile(r"[a-z0-9_]+")


def retrieve(query: str, limit: int = 3) -> list[dict]:
    if not 1 <= limit <= 5 or len(query) > 500:
        raise ValueError("invalid query")
    terms = Counter(TOKEN.findall(query.lower()))
    if not terms:
        return []
    docs = [(path.stem, path.read_text(encoding="utf-8").strip())
            for path in sorted(ROOT.glob("*.txt"))]
    counts = [Counter(TOKEN.findall(text.lower())) for _, text in docs]
    scores = []
    for (source, passage), words in zip(docs, counts):
        score = sum((1 + math.log(terms[t])) * (1 + math.log(words[t])) *
                    (1 + math.log((1 + len(docs)) / (1 + sum(t in d for d in counts)))) ** 2
                    for t in terms if t in words)
        if score:
            scores.append({"source": source, "passage": passage, "score": round(score, 6)})
    return sorted(scores, key=lambda item: (-item["score"], item["source"]))[:limit]
