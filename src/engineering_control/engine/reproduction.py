"""Whether a bug shows on staging: the script an agent writes, and what counts.

An agent finds out whether a bug shows on the project's staging and leaves one script
that says so by itself. What the agent believes is not what decides: the platform runs
the script twice more, without the agent, and reads how each run ended. That reading is
plain code, the same for the same runs.

The script ends one of two ways, by its last line and its exit code:

    BUG SHOWS: <what was seen>            exit code 3
    BUG DOES NOT SHOW: <what was seen>    exit code 0

Anything else (another code, no such line, a run that did not end in time) says the
script could not find out. Only two runs that both say the bug shows, with the same
line, count as showing it: a line that changes between runs is not a reason, and a
script that shows the bug once in two is not a reproduction.
"""

from __future__ import annotations

from typing import Any, Final

FOLDER: Final = "/workspace/.run/staging"
SCRIPT: Final = f"{FOLDER}/reproduce.cjs"
SHOWS: Final = "BUG SHOWS:"
NOT: Final = "BUG DOES NOT SHOW:"
SHOWS_CODE: Final = 3
# How long one run of the script may take when the platform runs it again.
RUN_SECONDS: Final = 300
SCRIPT_CHARACTERS: Final = 60_000
OUTCOMES: Final = ("shows", "does_not_show", "cannot_tell")
SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer", "summary", "observed", "tried", "missing"],
    "properties": {
        "answer": {"type": "string", "enum": list(OUTCOMES)},
        "summary": {"type": "string"},
        # What was seen on staging, in a sentence.
        "observed": {"type": "string"},
        # What was tried, step by step.
        "tried": {"type": "array", "items": {"type": "string"}, "maxItems": 30},
        # What the report would have to say for the bug to be shown; empty otherwise.
        "missing": {"type": "string"},
    },
}

CONTRACT: Final = (
    f"Leave one script at {SCRIPT} that anyone can run again with node and that says by "
    "itself whether the bug shows.\n"
    "- It reaches staging through the browser set up for this sandbox "
    "(require('sandbox-browser')). For calls to the application's API use the browser "
    "context's own request (const context = await browser.newContext(); await "
    "context.request.get(...)), which goes the same way out; nothing else in the sandbox "
    "reaches the application.\n"
    "- It reads the address from APPLICATION_URL and the test identity from the two "
    "files. It never prints the password, a token or a cookie.\n"
    f'- Its last line on standard output is exactly one of two. "{SHOWS} <what was '
    f'seen>" with exit code {SHOWS_CODE}, when the bug shows. "{NOT} <what was seen '
    'instead>" with exit code 0, when it does not. What follows the colon is one line '
    "and holds nothing that changes from run to run: no time, no id, no random name.\n"
    "- It judges only what it makes happen itself, in that run. A call, a run, a record or "
    "a log line that was there before stays as it was once the bug is fixed, so it shows "
    "nothing: read it to learn, never to decide. When the bug cannot be made to happen "
    "anew, for want of a right or because it comes by chance, the script could not find "
    "out.\n"
    "- Any other ending means the script could not find out: let an error it did not "
    "expect end it with another code.\n"
    "- It creates what it needs under names of its own, removes what it created, and "
    "changes nothing else on staging. Run again from the start, it gives the same last "
    "line.\n"
    "Run it yourself before you answer. The platform then runs it twice more without "
    "you, and only a script that says the bug shows both times, with the same line, "
    "counts as showing it."
)


def ended(command: dict[str, Any]) -> tuple[str, str]:
    """How one run of the script ended: ``shows``, ``does_not_show`` or ``unknown``, and
    the line that says so or why nothing is known."""
    lines = [line.strip() for line in str(command.get("stdout") or "").splitlines()]
    last = next((line for line in reversed(lines) if line), "")
    code = command.get("exit_code")
    if command.get("timed_out"):
        return "unknown", "It did not end in time."
    if code == SHOWS_CODE and last.startswith(SHOWS) and last[len(SHOWS) :].strip():
        return "shows", last[:500]
    if code == 0 and last.startswith(NOT):
        return "does_not_show", last[:500]
    if code == 97:
        return "unknown", "No script was left where it was to be."
    said = f" Its last line: {last[:200]}" if last else ""
    return "unknown", f"It ended with code {code} and neither of the two lines.{said}"


def judged(said: str, runs: list[dict[str, Any]]) -> tuple[str, str, list[dict[str, str]]]:
    """What the two runs come to, whatever the agent said: the outcome, why, and how
    each run ended."""
    how = [ended(run) for run in runs]
    shown = [{"ended": kind, "line": line} for kind, line in how]
    kinds = [kind for kind, _line in how]
    lines = {line for _kind, line in how}
    if len(how) >= 2 and all(kind == "shows" for kind in kinds) and len(lines) == 1:
        return "shows", next(iter(lines)), shown
    if len(how) >= 2 and all(kind == "shows" for kind in kinds):
        return (
            "cannot_tell",
            "The script said the bug shows both times, but not with the same line, so "
            "what it saw is not one thing: " + " / ".join(sorted(lines)),
            shown,
        )
    if len(how) >= 2 and all(kind == "does_not_show" for kind in kinds):
        if said == "cannot_tell":
            return "cannot_tell", "The agent could not tell, and its script shows no bug.", shown
        return "does_not_show", how[0][1], shown
    if said == "cannot_tell" and all(kind == "unknown" for kind in kinds):
        return "cannot_tell", "The agent could not tell whether the bug shows.", shown
    told = "; ".join(f"run {place}: {line}" for place, (_kind, line) in enumerate(how, start=1))
    return (
        "cannot_tell",
        "Run again by the platform, the script did not say the same thing twice, so it "
        f"shows nothing: {told or 'it was not run.'}",
        shown,
    )


def after(runs: list[dict[str, Any]]) -> tuple[str, str, list[dict[str, str]]]:
    """What two runs of the kept script say once the fix is deployed: ``gone`` where
    both say the bug does not show, ``shows`` where both say it shows, and ``unsure``
    for anything else. With why, and how each run ended."""
    how = [ended(run) for run in runs]
    shown = [{"ended": kind, "line": line} for kind, line in how]
    kinds = [kind for kind, _line in how]
    if len(how) >= 2 and all(kind == "does_not_show" for kind in kinds):
        return "gone", how[0][1], shown
    if len(how) >= 2 and all(kind == "shows" for kind in kinds):
        return "shows", " / ".join(sorted({line for _kind, line in how})), shown
    told = "; ".join(f"run {place}: {line}" for place, (_kind, line) in enumerate(how, start=1))
    return (
        "unsure",
        "The script did not say the same thing twice, so it tells nothing of the fix: "
        f"{told or 'it was not run.'}",
        shown,
    )
