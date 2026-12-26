"""Weighted BM25 over pre-tokenized fields, shared by persisted and transient corpora."""

import hashlib
import math
import re
from collections import defaultdict
from dataclasses import dataclass

# Dotted and hyphenated identifiers used to match a phrase of adjacent tokens.
_WORD = re.compile(r"[^\W_]+")


def phrase(text):
    return tuple(hashlib.sha256(word.encode()).digest() for word in _WORD.findall(text.lower()))


def document(fields):
    """Return total token count and positions, keeping field boundaries for phrase matching."""
    length = 0
    found = defaultdict(list)
    for column, field in enumerate(fields):
        tokens = phrase(field)
        length += len(tokens)
        for i, term in enumerate(tokens):
            found[term, column].append(i)
    return length, found


@dataclass
class Corpus:
    count: int
    total_length: int
    lengths: dict[int, int]
    postings: dict[bytes, dict[tuple[int, int], list[int]]]

    @classmethod
    def from_texts(cls, rows):
        lengths = {}
        postings = defaultdict(dict)
        for rid, fields in rows.items():
            length, found = document((fields,) if isinstance(fields, str) else fields)
            lengths[rid] = length
            for (term, col), positions in found.items():
                postings[term][rid, col] = positions
        return cls(len(rows), sum(lengths.values()), lengths, postings)

    def frequencies(self, words, weights):
        counts = defaultdict(float)
        for (rid, col), positions in self.postings.get(words[0], {}).items():
            count = len(positions)
            if len(words) > 1:
                starts = set(positions)
                for step, term in enumerate(words[1:], 1):
                    locations = self.postings.get(term, {}).get((rid, col), ())
                    starts.intersection_update(pos - step for pos in locations)
                    if not starts:
                        break
                count = len(starts)
            if count:
                counts[rid] += count * (weights[col] if weights and col < len(weights) else 1)
        return counts

    def rank(self, phrases, eligible_ids, limit, weights=None):
        if not self.total_length:
            return []
        allowed = set(eligible_ids) if eligible_ids is not None else None
        avg_length = self.total_length / self.count
        scores = defaultdict(float)
        for words in phrases:
            frequencies = self.frequencies(words, weights)
            # IDF and mean length use the account's full corpus, as in the original ranking.
            n = len(frequencies)
            idf = math.log((self.count - n + 0.5) / (n + 0.5))
            if idf <= 0:
                idf = 1e-6
            for rid, freq in frequencies.items():
                if allowed is None or rid in allowed:
                    length = self.lengths[rid]
                    scores[rid] += idf * (
                        (freq * 2.2) / (freq + 1.2 * (0.25 + 0.75 * length / avg_length))
                    )
        return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]
