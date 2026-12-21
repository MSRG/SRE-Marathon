"""Lexical retrieval, in about sixty lines, because the retrieval is not what is being measured."""

import math
import re
from collections import Counter
from dataclasses import dataclass

K1 = 1.5
"""How fast a term's contribution saturates with repetition."""

B = 0.75
"""How much a document's length discounts it."""

WORD = re.compile(r"[A-Za-z0-9_-]+")

CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
"""Where a run-together name comes apart."""


def tokenize(text: str) -> list[str]:
    """Lowercased terms."""
    terms: list[str] = []
    for word in WORD.findall(text):
        pieces = [piece for piece in CAMEL.split(word) for piece in piece.replace("_", "-").split("-") if piece]
        terms.append(word.lower())
        terms += [piece.lower() for piece in pieces if piece.lower() != word.lower()]
    return terms


@dataclass
class Index:
    """A corpus, ready to be asked a question."""

    documents: list[list[str]]
    lengths: list[int]
    average_length: float
    document_frequency: Counter

    @classmethod
    def build(cls, texts: list[str]) -> "Index":
        documents = [tokenize(text) for text in texts]
        lengths = [len(document) for document in documents]
        frequency: Counter = Counter()
        for document in documents:
            frequency.update(set(document))
        return cls(
            documents=documents,
            lengths=lengths,
            average_length=(sum(lengths) / len(lengths)) if lengths else 0.0,
            document_frequency=frequency,
        )

    def rank(self, query: str, limit: int) -> list[tuple[int, float]]:
        """The best-scoring documents for a query, as (index, score), best first."""
        scores = [(index, self._score(query, index)) for index in range(len(self.documents))]
        ranked = sorted((pair for pair in scores if pair[1] > 0), key=lambda pair: (-pair[1], pair[0]))
        return ranked[:limit]

    def _score(self, query: str, index: int) -> float:
        total = len(self.documents)
        if not total:
            return 0.0
        counts = Counter(self.documents[index])
        length = self.lengths[index] or 1
        score = 0.0
        for term in set(tokenize(query)):
            appearances = counts.get(term, 0)
            if not appearances:
                continue
            containing = self.document_frequency[term]
            idf = math.log(1 + (total - containing + 0.5) / (containing + 0.5))
            normalized = 1 - B + B * length / (self.average_length or 1)
            score += idf * appearances * (K1 + 1) / (appearances + K1 * normalized)
        return score
