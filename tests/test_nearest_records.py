"""The records nearest to a part of the documentation are found for all records at once.
Found one record at a time, reading falcone's documentation took three quarters of a
minute (28 November 2026). What is found is what was found before: the old way is kept
here, and the two are compared."""

import random
from collections import Counter, defaultdict
from typing import Any

import numpy

from engineering_control.dashboard.coverage_parts import OFFERED, Rec, Records
from engineering_control.dashboard.review_graph import terms


def one_by_one(
    records: Records, title: str, text: str, vector: Any | None
) -> list[tuple[Rec, float | None, int]]:
    """The way it was found until 28 November 2026."""
    shared: Counter[str] = Counter()
    rare = max(15, len(records.rows) // 4)
    for term in sorted(terms({"title": title, "body": text})):
        matches = records.terms.get(term, [])
        if matches and len(matches) <= rare:
            for key in matches:
                shared[key] += max(1, 100 // len(matches))
    by_words = sorted(shared, key=lambda key: (-shared[key], key))
    close: dict[str, float] = {}
    if vector is not None and records.table is not None:
        close = dict(
            zip(records.keys, (float(value) for value in records.table @ vector), strict=True)
        )
    by_meaning = sorted(close, key=lambda key: (-close[key], key))
    joined: dict[str, float] = defaultdict(float)
    for ranking in (by_words, by_meaning):
        for place, key in enumerate(ranking[:30]):
            joined[key] += 1 / (60 + place)
    best = sorted(joined, key=lambda key: (-joined[key], key))[:OFFERED]
    return [(records.rows[key], close.get(key), int(shared.get(key, 0))) for key in best]


def made(count: int, with_vectors: int, seed: int) -> Records:
    """Records with few words between them, so that many share words and many tie."""
    chance = random.Random(seed)  # noqa: S311 - the same data every time, no secret
    words = [f"word{number}" for number in range(60)]
    records = Records.__new__(Records)
    records.rows, records.model = {}, "m"
    vectors: dict[str, Any] = {}
    for number in range(count):
        key = f"{chance.randrange(16**8):08x}-0000-0000-0000-{number:012d}"
        title = " ".join(chance.choice(words) for _ in range(4))
        body = " ".join(chance.choice(words) for _ in range(chance.randrange(0, 30)))
        records.rows[key] = Rec(key, "issues", title, body, None, None, False, "d")
        if number < with_vectors:
            # Coarse numbers, so that two records are often exactly as close as each other.
            raw = numpy.array([chance.randrange(-2, 3) for _ in range(8)], dtype=numpy.float32)
            vectors[key] = raw
    records.terms = defaultdict(list)
    for key, row in records.rows.items():
        for term in terms({"title": row.title, "body": row.text}):
            records.terms[term].append(key)
    records.keys = sorted(vectors)
    records.table = numpy.stack([vectors[key] for key in records.keys]) if vectors else None
    records._place, records._posting, records._ids, records._at = None, None, [], {}
    return records


def test_what_is_found_at_once_is_what_was_found_one_by_one() -> None:
    chance = random.Random(11)  # noqa: S311 - the same data every time, no secret
    words = [f"word{number}" for number in range(60)] + ["unknown", "other"]
    for count, with_vectors in ((0, 0), (1, 1), (40, 0), (200, 120), (600, 600)):
        records = made(count, with_vectors, seed=count)
        for _ in range(60):
            title = " ".join(chance.choice(words) for _ in range(3))
            text = " ".join(chance.choice(words) for _ in range(chance.randrange(0, 40)))
            vector = (
                numpy.array([chance.randrange(-2, 3) for _ in range(8)], dtype=numpy.float32)
                if chance.random() < 0.8
                else None
            )
            assert records.nearest(title, text, vector) == one_by_one(records, title, text, vector)
    # A vector of another length than the records' is not compared, as before.
    records = made(50, 50, seed=3)
    other = numpy.ones(5, dtype=numpy.float32)
    assert records.nearest("word1 word2", "word3", other) == [
        (rec, None, shared)
        for rec, _close, shared in one_by_one(records, "word1 word2", "word3", None)
    ]
