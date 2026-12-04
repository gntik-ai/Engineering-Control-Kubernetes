"""Where a bug most likely is.

Before an agent is asked to fix a bug, the platform ranks the files of the code by how
likely the bug is in them, so that the agent starts from there and not from the top of
the repository. Three readings are put together, none of them a model that is asked:

- the map of the code, in the run's own checkout: the words of the report in paths, in
  what files define and in their text, and what hangs together with the best of them;
- how close the report lies to what each file is, as the ranking service reads texts:
  the file's path, what it defines and, where the project has summaries, its summary;
- the ranking service's second reader, which reads the report and each of the best
  files as a pair.

Each reading orders the files, and the orders are put together by rank: a file that
stands high in several stands high in the result. The same report and the same checkout
give the same ten.
"""

from __future__ import annotations

from typing import Any, Final, Protocol

import numpy

# How many files the map hands over, how many of those the second reader reads as
# pairs, and how many are given to the agent.
CANDIDATES: Final = 40
READ_AS_PAIRS: Final = 24
GIVEN: Final = 10
# What a place in one order is worth in the result (reciprocal rank fusion).
RANK_K: Final = 60.0
CARD: Final = 1200
QUERY: Final = 2400
# The readings, as they are named where a ranking says what it was made from.
WORDS: Final = "words"
MEANING: Final = "meaning"
PAIRS: Final = "pairs"
METHODS: Final = {
    WORDS: "The map of the code alone: words, names and what hangs together",
    MEANING: "With how close the report lies to each file",
    PAIRS: "With the second reader, which reads report and file as a pair",
}


class Reader(Protocol):
    async def embed(self, texts: list[str]) -> tuple[str, list[bytes]]: ...

    async def rerank(self, query: str, documents: list[str]) -> tuple[str, list[float]]: ...


def card(path: str, names: list[str] | None, summary: str | None = None) -> str:
    """A file as the ranking service is given it: where it is, what it defines, and
    what its summary says where it has one."""
    said = [path.replace("/", " / ")]
    if names:
        said.append("Defines: " + ", ".join(str(name) for name in names[:40]))
    if summary:
        said.append(" ".join(summary.split()))
    return "\n".join(said)[:CARD]


def fused(orders: list[list[str]]) -> list[str]:
    """Several orders of the same files put together by rank. A file an order does not
    have counts as below its last."""
    score: dict[str, float] = {}
    for order in orders:
        for place, path in enumerate(order):
            score[path] = score.get(path, 0.0) + 1.0 / (RANK_K + place + 1)
    first = orders[0] if orders else []
    where = {path: place for place, path in enumerate(first)}
    return sorted(score, key=lambda path: (-score[path], where.get(path, len(first)), path))


def _vectors(blobs: list[bytes]) -> Any:
    table = numpy.stack([numpy.frombuffer(blob, dtype=numpy.float32) for blob in blobs])
    norms = numpy.linalg.norm(table, axis=1, keepdims=True)
    return table / numpy.where(norms == 0, 1.0, norms)


async def by_meaning(
    reader: Reader, text: str, cards: dict[str, str], kept: dict[str, Any] | None = None
) -> list[str]:
    """The files in the order of how close each lies to the text. ``kept`` holds the
    vectors of cards that were read before, by their text: many questions about one
    checkout share their files."""
    kept = kept if kept is not None else {}
    new = [said for said in dict.fromkeys(cards.values()) if said not in kept]
    for start in range(0, len(new), 16):
        batch = new[start : start + 16]
        _model, blobs = await reader.embed(batch)
        for said, vector in zip(batch, _vectors(blobs), strict=True):
            kept[said] = vector
    _model, blobs = await reader.embed([text[:QUERY]])
    asked = _vectors(blobs)[0]
    paths = list(cards)
    near = numpy.stack([kept[cards[path]] for path in paths]) @ asked
    return [paths[place] for place in numpy.argsort(-near, kind="stable")]


async def by_pairs(reader: Reader, text: str, cards: dict[str, str], paths: list[str]) -> list[str]:
    """Those files in the order the second reader gives them, reading the text and
    each file as a pair."""
    if not paths:
        return []
    _model, scores = await reader.rerank(text[:QUERY], [cards[path] for path in paths])
    order = sorted(range(len(paths)), key=lambda place: (-scores[place], place))
    return [paths[place] for place in order]


async def ranked(
    reader: Reader | None,
    text: str,
    found: list[dict[str, Any]],
    *,
    summaries: dict[str, str] | None = None,
    kept: dict[str, Any] | None = None,
) -> dict[str, list[str]]:
    """The files the map found, ordered by each way of ranking them: by the map alone,
    with meaning, and with the second reader too. Tests are left to the end: a bug is
    in the code they test, and they come with it. Without a reader, only the first."""
    files = [entry for entry in found if isinstance(entry, dict) and entry.get("path")]
    code = [str(entry["path"]) for entry in files if not entry.get("test")]
    tests = [str(entry["path"]) for entry in files if entry.get("test")]
    orders = {WORDS: code + tests}
    if reader is None or not code or not text.strip():
        return orders
    cards = {
        str(entry["path"]): card(
            str(entry["path"]), entry.get("names"), (summaries or {}).get(str(entry["path"]))
        )
        for entry in files
        if not entry.get("test")
    }
    meaning = await by_meaning(reader, text, cards, kept)
    with_meaning = fused([code, meaning])
    orders[MEANING] = with_meaning + tests
    pairs = await by_pairs(reader, text, cards, with_meaning[:READ_AS_PAIRS])
    orders[PAIRS] = fused([code, meaning, pairs + with_meaning[READ_AS_PAIRS:]]) + tests
    return orders


def best(orders: dict[str, list[str]]) -> tuple[str, list[str]]:
    """The fullest ranking there is, and what it was made from."""
    for method in (PAIRS, MEANING, WORDS):
        if method in orders:
            return method, orders[method]
    return WORDS, []


def measured_best(methods: dict[str, dict[str, Any]]) -> str:
    """The way a measurement found best: the one whose first file of the fix stood
    highest on average (the mean of one over its place). Of equals, the one that asks
    least: the map alone before meaning, meaning before the second reader."""
    ways = [method for method in (WORDS, MEANING, PAIRS) if method in methods]
    if not ways:
        return ""
    return max(ways, key=lambda way: (float(methods[way].get("mrr") or 0.0), -ways.index(way)))


def in_force(orders: dict[str, list[str]], measured: str) -> tuple[str, list[str]]:
    """What a run gives its agent: the files in the order the project's last
    measurement found best. A project that has measured nothing is given the map's own
    order, which asks no service."""
    method = measured if measured in orders else WORDS
    return method, orders.get(method, [])


def said(
    order: list[str], found: list[dict[str, Any]], method: str, limit: int = GIVEN
) -> list[dict[str, Any]]:
    """The files that are given, most likely first, each with why the map found it."""
    by_path = {str(entry.get("path")): entry for entry in found if isinstance(entry, dict)}
    listed = []
    for place, path in enumerate(order[:limit], start=1):
        entry = by_path.get(path, {})
        why = [str(reason) for reason in entry.get("why") or []][:3]
        listed.append({"place": place, "path": path, "why": why, "lines": entry.get("lines", 0)})
    return listed


def note(files: list[dict[str, Any]], alike: list[dict[str, Any]], method: str) -> str:
    """What the agents after this task are told, as a note among the run's notes."""
    lines = [
        "Where the bug most likely is, ranked by the platform from the report "
        f"({METHODS.get(method, method).lower()}). It is where to start reading, not a "
        "finding: the bug may be elsewhere.",
    ]
    for entry in files:
        why = "; ".join(entry["why"]) or "close to the report"
        lines.append(f"{entry['place']}. {entry['path']} ({why})")
    if alike:
        lines.append("")
        lines.append("Bugs like this one that were fixed before, and the files their fix changed:")
        for bug in alike:
            where = f"pull request #{bug['pull']}" if bug.get("pull") else "a commit"
            more = f" and {bug['more_files']} more" if bug.get("more_files") else ""
            lines.append(
                f"- #{bug['number']} {bug['title']} (fixed by {where}): "
                + ", ".join(bug["files"])
                + more
            )
    return "\n".join(lines)
