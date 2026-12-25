"""What a failed check of GitHub's said, cut to the failure.

A job's log is long and the failure is a few lines of it. Nothing here asks a model: the
lines that say an error, with what stands around them, and what led up to the step that
failed are kept, and the files those lines name are listed. The agent that repairs is
given that, as material.
"""

from __future__ import annotations

import re
from typing import Any, Final

# What GitHub Actions puts before every line, and what terminals colour with.
_STAMP: Final = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+Z ")
_COLOUR: Final = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# The line with which GitHub Actions says a step failed.
_STEP_FAILED: Final = "##[error]"
# Words a line that tells of a failure has. Case matters: "error" alone is in too many
# lines that tell of none ("0 errors").
_TELLS: Final = re.compile(
    r"##\[error\]|\bError\b|\bERROR\b|\berror:|\bFAIL\b|\bFAILED\b|\bfailed\b|"
    r"^not ok\b|AssertionError|Traceback \(most recent call last\)|\bpanic:|"
    r"\bException\b|✗|✖|×"
)
# Lines around one that tells, and lines before the step's failure.
AROUND: Final = 3
BEFORE_FAILURE: Final = 60
TELLING_LINES: Final = 80
# A path as logs write one: at least one directory, a file with an extension, and
# perhaps the line.
_PATH: Final = re.compile(
    r"(?<![\w./:@-])((?:[\w.@-]+/)+[\w.@-]+\.[A-Za-z][A-Za-z0-9]{0,5})(?::(\d+))?"
)
_NOT_THE_PROJECTS: Final = ("node_modules/", "site-packages/", "/usr/", "home/runner/", ".cache/")
FILES_KEPT: Final = 20


def lines_of(log: str) -> list[str]:
    """The log's lines without GitHub's time before each and without colours."""
    return [_COLOUR.sub("", _STAMP.sub("", line)).rstrip() for line in log.splitlines()]


def cut(log: str, limit: int) -> str:
    """The lines of a log that tell of the failure, in their order, with the lines
    around each and what led up to the step that failed. Where that is longer than
    ``limit`` characters, its end is kept: a run sums up what failed last."""
    lines = lines_of(log)
    kept: set[int] = set()
    telling = [index for index, line in enumerate(lines) if _TELLS.search(line)]
    for index in telling[-TELLING_LINES:]:
        kept.update(range(max(0, index - AROUND), min(len(lines), index + AROUND + 1)))
    failed = next((i for i, line in enumerate(lines) if line.startswith(_STEP_FAILED)), None)
    if failed is not None:
        kept.update(range(max(0, failed - BEFORE_FAILURE), failed + 1))
    if not kept:
        # Nothing in it reads as a failure: its end is what there is.
        kept.update(range(max(0, len(lines) - BEFORE_FAILURE), len(lines)))
    said: list[str] = []
    last = -1
    for index in sorted(kept):
        if last >= 0 and index > last + 1:
            said.append("[…]")
        said.append(lines[index])
        last = index
    text = "\n".join(said).strip()
    if len(text) > limit:
        text = "[…]\n" + text[-limit:].split("\n", 1)[-1]
    return text


def files(read: list[dict[str, Any]]) -> list[str]:
    """The project's files the failures name, the ones a check pointed at first and then
    by how often the logs name them."""
    pointed: list[str] = []
    counted: dict[str, int] = {}
    for entry in read:
        for annotation in entry.get("annotations") or []:
            path = str(annotation.get("path") or "")
            if path and not path.startswith(".github") and path not in pointed:
                pointed.append(path)
        for found in _PATH.finditer(str(entry.get("log") or "")):
            path = found.group(1)
            while path.startswith("./"):
                path = path[2:]
            if any(part in path for part in _NOT_THE_PROJECTS) or path.startswith(".github"):
                continue
            counted[path] = counted.get(path, 0) + 1
    by_count = sorted(counted, key=lambda path: (-counted[path], path))
    return [*pointed, *(path for path in by_count if path not in pointed)][:FILES_KEPT]


def of_the_base(read: list[dict[str, Any]], moved: list[str]) -> list[str]:
    """The files the failures name that the branch changed since the pull request parted
    from it. GitHub checks both together, so such a file is not in the pull request's own
    checkout, or not as the check had it."""
    return [
        path
        for path in moved
        if not path.startswith(".github")
        and any(
            path == str(annotation.get("path") or "")
            for entry in read
            for annotation in entry.get("annotations") or []
        )
        or any(
            re.search(rf"(?:^|[\s'\"`(\[/]){re.escape(path)}(?![\w-])", str(entry.get("log") or ""))
            for entry in read
            if "/" in path
        )
    ]


def told(
    number: int,
    read: list[dict[str, Any]],
    named: list[str],
    *,
    not_the_changes: bool,
    base: str,
    left: list[str],
    base_unread: str = "",
) -> str:
    """What the agent that repairs is told: which checks failed on the pull request,
    whether they fail without the change too, and what each said."""
    names = ", ".join(str(entry.get("name")) for entry in read)
    parts = [f"GitHub's checks failed on pull request #{number}: {names}."]
    if not_the_changes:
        parts.append(
            f"The same checks fail on {base} without this change: the failure is not this "
            "change's. It is repaired all the same, apart from the change."
        )
    elif base_unread:
        parts.append(base_unread)
    if left:
        parts.append(
            "These fail as well and are not to be repaired in this round: " + ", ".join(left) + "."
        )
    for entry in read:
        parts.append(f"## {entry.get('name')}")
        for annotation in (entry.get("annotations") or [])[:20]:
            where = str(annotation.get("path") or "")
            if annotation.get("line"):
                where += f":{annotation['line']}"
            parts.append(f"- {where}: {annotation.get('message')}".replace("- : ", "- "))
        if entry.get("log"):
            parts.append("The log, cut to the failure:\n" + str(entry["log"]))
        elif entry.get("why"):
            parts.append(f"Its log could not be read: {entry['why']}")
    if named:
        parts.append("Files the failures name: " + ", ".join(named))
    return "\n\n".join(parts)


def commit_message(number: int, jobs: list[str], *, not_the_changes: bool, base: str) -> str:
    """How the commit of a repair says what it repairs, and whose the failure was."""
    names = ", ".join(jobs[:5]) or "GitHub's checks"
    if not_the_changes:
        return (
            f"Repair {names}: red on {base} as well\n\n"
            f"These checks fail on {base} without the change of pull request #{number}. "
            "This commit repairs them apart from that change."
        )
    return f"Repair {names}\n\nGitHub's checks failed on pull request #{number}; this repairs them."
