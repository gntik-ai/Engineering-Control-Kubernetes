"""How the reading of a fix does on fixes of the past.

A measurement is a group of runs (see ``Runs.start_weighing_measure``): for each closed
bug chosen, its own fix read against its report, and the fix of another closed bug read
against the same report. Each run reads as a fix of today is read: the reader of the
other subscription with its four questions and their passages, the decision model's
number on what the reader passed, and the third model where that stays in doubt.

What is counted is what the runs left: nothing is stored beside them, so a measurement
is there for as long as its runs are.

What the numbers do not say. The other bug's fix is a change that was merged and is
good code; it only is not the fix of this bug. A reader that passes it reads badly, but
turning it down is easy: it says that not everything is passed, not how a near miss
would fare. Changes that were tried for a bug and not taken would say that, and where
GitHub has them they are counted with the fixes, and not read here.
"""

from __future__ import annotations

from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import bug_fixes, review_settings
from engineering_control.dashboard.project_records import active_project
from engineering_control.db.models import SandboxRun, SandboxStep
from engineering_control.sandbox.runs import ACTIVE, WEIGHING_BUGS_CEILING

FLOW: Final = "measure-weighing"
KINDS: Final = ("own", "other")


def _flow_of(run: SandboxRun) -> str:
    return str(((run.data or {}).get("flow") or {}).get("key") or "")


def case_of(run: SandboxRun, steps: list[SandboxStep]) -> dict[str, Any]:
    """What one run of a measurement came to: what the reader said, what the decision
    model's number was, and what the third model said."""
    measure = (run.data or {}).get("measure") or {}
    last: dict[str, SandboxStep] = {}
    for step in steps:
        last[step.name] = step
    review, third = last.get("review"), last.get("third")
    # Weighed after a pass, or beside what the reader turned down.
    weigh = last.get("weigh") or last.get("weigh_beside")
    read = ((review.output or {}).get("read") or {}) if review is not None else {}
    reader = None
    if review is not None and review.state == "succeeded":
        reader = "pass" if review.outcome == "passed" else "changes"
    elif review is not None and review.state == "failed":
        reader = "stopped" if review.outcome == "rejected" else "failed"
    weighed = (weigh.output or {}) if weigh is not None and weigh.state == "succeeded" else {}
    said = (third.output or {}) if third is not None and third.state == "succeeded" else {}
    return {
        "run": str(run.id),
        "kind": measure.get("kind"),
        "bug": measure.get("bug"),
        "fix_of": measure.get("fix_of"),
        "pull": measure.get("pull"),
        "state": run.state,
        "detail": run.detail,
        "reader": reader,
        "answers": {
            name: entry.get("answer") for name, entry in (read.get("answers") or {}).items()
        },
        "unsupported": list(read.get("unsupported") or []),
        # How often the reader was asked: twice where a passage was not in the change.
        "asked": sum(step.name == "review" for step in steps),
        "number": weighed.get("number"),
        "weighed": weigh.outcome if weigh is not None and weigh.state == "succeeded" else None,
        "third": third.outcome if third is not None and third.state == "succeeded" else None,
        "third_decision": said.get("decision"),
    }


def counted(cases: list[dict[str, Any]], sure: float) -> dict[str, Any]:
    """Of the runs of one kind that ended with the reader's word: how many it said are
    the bug's fix, how many it passed, how many the decision model was sure of, and how
    many went on without the administrator as a fix of today would."""
    read = [case for case in cases if case["reader"] in ("pass", "changes", "stopped")]
    passed = [case for case in read if case["reader"] == "pass"]
    # Every fix that was read is weighed, whatever its reader said of it.
    weighed = [case for case in read if isinstance(case["number"], int | float)]
    return {
        "runs": len(cases),
        "read": len(read),
        # The reader's two answers that say the change is the bug's fix, whatever else
        # it asks for: it removes the cause, and the test is the bug's.
        "a_fix": sum(
            case["answers"].get("cause") == "removes_the_cause"
            and case["answers"].get("test") == "is_the_bugs"
            for case in read
        ),
        "passed": len(passed),
        "weighed": len(weighed),
        "sure": sum(case["number"] >= sure for case in weighed),
        # Sound by the decision model, or passed by the third reader.
        "on": sum(
            case["weighed"] in ("sound", "unweighed") or case["third"] == "passed"
            for case in passed
        ),
        "third_asked": sum(case["third"] is not None for case in passed),
        "asked_twice": sum(case["asked"] > 1 for case in read),
        "unsupported": sum(bool(case["unsupported"]) for case in read),
        "numbers": sorted(round(float(case["number"]), 2) for case in weighed),
    }


class WeighingMeasures:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def shown(self, name: str) -> dict[str, Any]:
        """What the Bugs page says of how a fix is read: the models the project names,
        how many past fixes the reading can be measured on, and the measurement made
        last, run by run and counted."""
        with self.sessions() as db:
            project = active_project(db, name)
            models = review_settings.fix_models(db, project.id)
            runs = [
                run
                for run in db.scalars(
                    select(SandboxRun)
                    .where(SandboxRun.project_id == project.id, SandboxRun.kind == "flow")
                    .order_by(SandboxRun.created_at.desc(), SandboxRun.id)
                    .limit(400)
                )
                if _flow_of(run) == FLOW
            ]
            group = ((runs[0].data or {}).get("measure") or {}).get("group") if runs else None
            mine = [
                run for run in runs if ((run.data or {}).get("measure") or {}).get("group") == group
            ]
            steps: dict[Any, list[SandboxStep]] = {}
            if mine:
                for step in db.scalars(
                    select(SandboxStep)
                    .where(SandboxStep.run_id.in_([run.id for run in mine]))
                    .order_by(SandboxStep.position)
                ):
                    steps.setdefault(step.run_id, []).append(step)
            cases = [case_of(run, steps.get(run.id, [])) for run in reversed(mine)]
            sure = float(models["sure"])
            numbers = bug_fixes.numbers(db, project.id)

            def named(role: Any) -> dict[str, str] | None:
                if isinstance(role, dict):
                    return {"provider": role["provider"], "model": role["model"]}
                return {"provider": role[0], "model": role[1]} if role else None

            return {
                "models": {
                    "decision": named(models["decision"]),
                    "third": named(models["third"]),
                    "sure": round(sure * 100, 2),
                    "why": models["why"],
                },
                "fixes": numbers,
                "can_measure": bool(project.source_repository) and numbers["with_commit"] >= 2,
                "most": min(WEIGHING_BUGS_CEILING, numbers["with_commit"]),
                "measurement": {
                    "started_at": mine[-1].created_at.isoformat(),
                    "under_way": sum(run.state in ACTIVE for run in mine),
                    "cases": cases,
                    "counted": {
                        kind: counted([case for case in cases if case["kind"] == kind], sure)
                        for kind in KINDS
                    },
                }
                if mine
                else None,
            }
