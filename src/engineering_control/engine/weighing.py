"""A fix weighed: what the reader of a fix says in a fixed shape, checked against the
change, and what a decision model's number says of it.

The reader of a fix answers four named questions, each with the passage of the change
its answer rests on. The platform checks that the passage is in the change, as quotes
are checked in the Reviews: an answer that rests on words the change does not have is
not taken. Nothing here asks a model; it reads what models said.
"""

from __future__ import annotations

from typing import Any, Final

from engineering_control.sandbox import deliver

# The fewest characters a passage has to have to be checked: a brace is in every change.
PASSAGE_LEAST: Final = 12
PASSAGE_KEPT: Final = 600
# The questions in the words the console and the agents after it are told them in.
ASKED: Final[dict[str, str]] = {
    "cause": "Does the change remove the cause of the bug, or hide its symptom?",
    "test": "Is the test the bug's: does it fail for the bug's reason without the fix?",
    "scope": "Does the change change more than the fix needs?",
    "breaks": "What could the change break?",
}
SAID: Final[dict[str, str]] = {
    "removes_the_cause": "it removes the cause",
    "hides_the_symptom": "it hides the symptom",
    "neither": "it does neither",
    "is_the_bugs": "the test is the bug's",
    "is_not_the_bugs": "the test is not the bug's",
    "no_test": "the change has no test",
    "what_the_fix_needs": "it changes what the fix needs",
    "more_than_the_fix_needs": "it changes more than the fix needs",
    "nothing_seen": "nothing it could break was seen",
    "could_break_something": "it could break something",
}
# The answers that need no passage: nothing in a change shows what is not in it. A
# change that neither removes the cause nor hides the symptom does not touch the bug.
NO_PASSAGE: Final = frozenset({"no_test", "what_the_fix_needs", "nothing_seen", "neither"})
# The answers a reader that passes a fix cannot give: the fix does not fix.
NOT_A_FIX: Final = frozenset({"hides_the_symptom", "neither", "is_not_the_bugs"})


def plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def change_texts(diff: str) -> dict[str, str]:
    """The words of a change, file by file: the lines of its diff without the marks that
    say added, removed or unchanged, and without the lines that only say where."""
    texts: dict[str, list[str]] = {}
    path = ""
    body = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            # ``diff --git a/x b/x``: the second name, until a line says it better.
            path = line.rsplit(" b/", 1)[-1].strip() if " b/" in line else ""
            body = False
            texts.setdefault(path, [])
            continue
        if not body:
            if line.startswith("+++ "):
                named = line[4:].strip()
                if named != "/dev/null":
                    renamed = named[2:] if named[:2] in ("a/", "b/") else named
                    texts[renamed] = texts.pop(path, []) if renamed != path else texts[path]
                    path = renamed
                continue
            if line.startswith("@@"):
                body = True
            continue
        if line.startswith("@@"):
            continue
        if line[:1] in "+- ":
            texts.setdefault(path, []).append(line[1:])
    return {name: "\n".join(lines) for name, lines in texts.items()}


def unmarked(passage: str) -> str:
    """The passage without the mark a diff puts before each of its lines. A reader that
    copies a line out of the change as the diff shows it copies its ``+`` or ``-`` too,
    and the change's own text is kept without them."""
    return "\n".join(line[1:] if line[:1] in ("+", "-") else line for line in passage.splitlines())


def within(passage: str, text: str) -> bool:
    """Whether the passage is in the text, as written but for case and spacing, and
    for the marks of a diff before its lines."""
    whole = plain(text)
    for candidate in (passage, unmarked(passage)):
        said = plain(candidate).strip("\"'“”‘’` ")
        if len(said) >= PASSAGE_LEAST and said in whole:
            return True
    return False


def read(answer: dict[str, Any], diff: str, *, complete: bool = True) -> dict[str, Any]:
    """The reader's four answers, each with whether its passage is in the change.

    ``found`` is true or false, or none where the answer needs no passage or the change
    was cut when it was collected and the passage is not in what was kept: that cannot
    be told then. ``unsupported`` names the questions whose passage is not in the
    change; ``against`` the ones whose answer says the change is not a fix; ``beside``
    the ones that say it does more than fix or could break something."""
    texts = change_texts(diff)
    whole = "\n".join(texts.values())
    answers: dict[str, dict[str, Any]] = {}
    unsupported: list[str] = []
    against: list[str] = []
    beside: list[str] = []
    for name, known in deliver.FIX_QUESTIONS.items():
        given = answer.get(name)
        entry: dict[str, Any] = given if isinstance(given, dict) else {}
        said = str(entry.get("answer") or "")
        if said not in known:
            said = ""
        written = str(entry.get("passage") or "")
        passage = " ".join(written.split())[:PASSAGE_KEPT]
        file = str(entry.get("file") or "").strip()[:400]
        found: bool | None
        if said in NO_PASSAGE:
            found = None
        elif within(written, whole):
            found = True
        else:
            found = False if complete else None
        if not said or found is False:
            unsupported.append(name)
        if said in NOT_A_FIX:
            against.append(name)
        elif said and said != known[0] and said not in NO_PASSAGE:
            beside.append(name)
        answers[name] = {
            "answer": said,
            "file": file,
            "passage": passage,
            "why": " ".join(str(entry.get("why") or "").split())[:1500],
            "found": found,
        }
    return {
        "answers": answers,
        "unsupported": unsupported,
        "against": against,
        "beside": beside,
    }


def flags(read_answers: dict[str, Any]) -> list[str]:
    """Why a fix its reader passed is still in doubt, in words."""
    answers = read_answers["answers"]
    told = [
        f"{SAID.get(answers[name]['answer'], 'no answer')} ({name})"
        for name in read_answers["beside"]
    ]
    told += [
        f"the passage for “{name}” is not in the change" for name in read_answers["unsupported"]
    ]
    return told


def as_findings(read_answers: dict[str, Any]) -> list[dict[str, str]]:
    """What the reader's answers ask of the maker, where it gave no finding itself."""
    answers = read_answers["answers"]
    return [
        {
            "severity": "major",
            "file": answers[name]["file"],
            "description": f"{ASKED[name]} The reader says "
            f"{SAID.get(answers[name]['answer'], 'nothing')}: {answers[name]['why']}",
        }
        for name in (*read_answers["against"], *read_answers["beside"])
    ]


def told(read_answers: dict[str, Any]) -> str:
    """The four answers on a line each, as the step and the agents after it are told."""
    lines = []
    for name, entry in read_answers["answers"].items():
        where = (
            ""
            if entry["found"] is None
            else " (its passage is in the change)"
            if entry["found"]
            else " (its passage is NOT in the change)"
        )
        lines.append(
            f"- {ASKED[name]} {SAID.get(entry['answer'], 'No answer')}{where}. {entry['why']}"
        )
    return "\n".join(lines)


def number(decision: dict[str, Any]) -> float | None:
    """The one number a decision model's answers come to for "this change fixes this bug
    and breaks nothing": the lesser of how sure it is that it fixes and how sure that it
    does not break. None where the model's answers do not hold together."""
    fixes, breaks = decision.get("fixes"), decision.get("breaks")
    if not isinstance(fixes, int | float) or isinstance(fixes, bool):
        return None
    if not isinstance(breaks, int | float) or isinstance(breaks, bool):
        return None
    if not (0 <= fixes <= 1 and 0 <= breaks <= 1):
        return None
    weighed = min(float(fixes), 1.0 - float(breaks))
    # What it chose in words has to say the same as its numbers.
    if (weighed >= 0.5) != (decision.get("verdict") == "sound"):
        return None
    return round(weighed, 4)


def steps_said(happened: list[dict[str, Any]], tasks: dict[str, str]) -> str:
    """What the run's deterministic checks said, the last time each ran: the tests
    before the change, the bug's test, the tests after the change. ``tasks`` names the
    steps that are such checks, each with what its task is called."""
    last: dict[str, dict[str, Any]] = {}
    for step in happened:
        if step.get("name") in tasks:
            last[str(step["name"])] = step
    return "\n".join(
        f"- {tasks[name]} ({name}): {step.get('outcome') or step.get('state')}. "
        f"{' '.join(str(step.get('detail') or '').split())[:600]}"
        for name, step in last.items()
    )
