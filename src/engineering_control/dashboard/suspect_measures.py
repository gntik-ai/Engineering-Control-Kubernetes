"""How well the ranking of likely files does, measured on bugs whose fix is known.

A run asks the map of a project's code about every closed bug whose fix is known (see
``engine.bench_tasks.SuspectsMeasured``). What it gathered is ranked here as it is for a
new bug, by each way of ranking, and counted: how often a file the fix changed is among
the ten an agent would be given. No model is asked for any of it.

What the number does not say. The code is read as it stands now, with the fixes in it,
so a name a fix added can be found by the words of its own bug. And a bug whose report
names the file is easy for every way of ranking. It is a measure of the ranking against
itself and against the map alone, not of how hard the bugs were.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import bug_fixes, ranking
from engineering_control.dashboard.project_records import active_project
from engineering_control.db.models import (
    BacklogItem,
    ProjectRecord,
    SandboxRun,
    SandboxStep,
    SuspectMeasurement,
)
from engineering_control.engine import suspects
from engineering_control.engine.summaries import Summaries

LOG = structlog.get_logger(__name__)
FLOW: Final = "measure-suspects"
STEP: Final = "gather"
LOOKED_BACK: Final = timedelta(days=30)
# How many of the bugs are kept one by one with a measurement, the worst placed first.
CASES_KEPT: Final = 400


def _flow_of(run: SandboxRun) -> str:
    return str(((run.data or {}).get("flow") or {}).get("key") or "")


def counted(places: list[int | None]) -> dict[str, Any]:
    """Of the places the first file of each fix stands at: on how many bugs, how often
    among the ten, the five, and first; the mean of one over the place; and how often
    the fix's files were not among what the map found at all."""
    bugs = len(places)
    found = [place for place in places if place is not None]
    return {
        "bugs": bugs,
        "in_ten": sum(place <= suspects.GIVEN for place in found),
        "in_five": sum(place <= 5 for place in found),
        "first": sum(place == 1 for place in found),
        "mrr": round(sum(1.0 / place for place in found) / bugs, 4) if bugs else 0.0,
        "not_found": bugs - len(found),
    }


def place_of(order: list[str], fix: list[str]) -> int | None:
    """Where the first of a fix's files stands in an order, counted from one."""
    wanted = set(fix)
    return next((place for place, path in enumerate(order, start=1) if path in wanted), None)


class SuspectMeasures:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions
        self.summaries = Summaries(sessions)

    def due(self) -> list[UUID]:
        """The runs that gathered and ended, and are not measured yet."""
        since = datetime.now(UTC) - LOOKED_BACK
        with self.sessions() as db:
            measured = set(db.scalars(select(SuspectMeasurement.run_id)))
            return [
                run.id
                for run in db.scalars(
                    select(SandboxRun)
                    .where(
                        SandboxRun.kind == "flow",
                        SandboxRun.finished_at.is_not(None),
                        SandboxRun.finished_at >= since,
                    )
                    .order_by(SandboxRun.finished_at)
                )
                if run.id not in measured and _flow_of(run) == FLOW
            ]

    def _gathered(self, run_id: UUID) -> tuple[UUID | None, str, dict[str, Any] | None, str]:
        with self.sessions() as db:
            run = db.get(SandboxRun, run_id)
            if run is None or run.project_id is None:
                return None, "", None, "The run is gone."
            project = db.get(ProjectRecord, run.project_id)
            step = db.scalar(
                select(SandboxStep).where(SandboxStep.run_id == run_id, SandboxStep.name == STEP)
            )
            name = project.name if project is not None else ""
            output = step.output if step is not None and isinstance(step.output, dict) else None
            if run.state != "succeeded" or not output or not output.get("cases"):
                why = (step.detail if step is not None else None) or run.detail
                return run.project_id, name, None, str(why or "The run gathered nothing.")[:300]
            texts = {
                str(key): ranking.text_of(title, body)
                for key, title, body in db.execute(
                    select(BacklogItem.id, BacklogItem.title, BacklogItem.description).where(
                        BacklogItem.id.in_([UUID(case["key"]) for case in output["cases"]])
                    )
                )
            }
            return run.project_id, name, {**output, "texts": texts}, ""

    def _keep(
        self,
        run_id: UUID,
        project: UUID,
        *,
        state: str,
        detail: str = "",
        summary: dict[str, Any] | None = None,
        cases: list[dict[str, Any]] | None = None,
    ) -> None:
        with self.sessions.begin() as db:
            if db.scalar(select(SuspectMeasurement).where(SuspectMeasurement.run_id == run_id)):
                return
            db.add(
                SuspectMeasurement(
                    project_id=project,
                    run_id=run_id,
                    state=state,
                    detail=detail[:300] or None,
                    summary=summary,
                    cases=cases,
                    measured_at=datetime.now(UTC),
                )
            )

    async def measure(self, run_id: UUID, reader: suspects.Reader | None) -> bool:
        """Rank what the run gathered and count. Whether a measurement was written:
        where the ranking service could not be asked, it is tried again later."""
        project, name, gathered, why = await asyncio.to_thread(self._gathered, run_id)
        if project is None:
            return False
        if gathered is None:
            await asyncio.to_thread(self._keep, run_id, project, state="failed", detail=why)
            return True
        cards: dict[str, dict[str, Any]] = gathered.get("files") or {}
        said = await asyncio.to_thread(self.summaries.of, name, list(cards)) if name else {}
        summaries = {path: str(entry.get("summary") or "") for path, entry in said.items()}
        kept: dict[str, Any] = {}
        places: dict[str, list[int | None]] = {}
        listed: list[dict[str, Any]] = []
        gone = 0
        tests_only = 0
        no_code = 0
        for case in gathered["cases"]:
            if not case.get("fix"):
                # Its fix changed tests only, or no code at all, so the code does not
                # say where the bug lay; or the code it changed is no longer where it
                # was. Nothing can find any of them.
                if case.get("tests_only"):
                    tests_only += 1
                elif case.get("no_code"):
                    no_code += 1
                else:
                    gone += 1
                continue
            files = [
                {
                    "path": path,
                    "names": (cards.get(path) or {}).get("names"),
                    "test": bool((cards.get(path) or {}).get("test")),
                    "why": [why_found] if why_found else [],
                }
                for path, _score, why_found in case.get("found") or []
            ]
            text = gathered["texts"].get(case["key"], str(case.get("title") or ""))
            orders = await suspects.ranked(reader, text, files, summaries=summaries, kept=kept)
            mine = {method: place_of(order, case["fix"]) for method, order in orders.items()}
            for method, place in mine.items():
                places.setdefault(method, []).append(place)
            listed.append(
                {
                    "number": case.get("number"),
                    "title": case.get("title"),
                    "fix": case["fix"][:6],
                    "places": mine,
                }
            )
        methods = {method: counted(found) for method, found in places.items()}
        # The way that stood best on these fixes: what a run of this project gives its
        # agent from now on.
        best = suspects.measured_best(methods)
        # The bugs whose fix stood worst first: what there is to learn from.
        listed.sort(key=lambda case: -(case["places"].get(best) or 10_000))
        summary = {
            "methods": methods,
            "best": best,
            "bugs": len(listed),
            "fix_gone": gone,
            "tests_only": tests_only,
            "no_code": no_code,
            "given": suspects.GIVEN,
            "candidates": suspects.CANDIDATES,
            "code_files": int((gathered.get("indexed") or {}).get("code") or 0),
            "with_summaries": sum(bool(text) for text in summaries.values()),
        }
        await asyncio.to_thread(
            self._keep, run_id, project, state="done", summary=summary, cases=listed[:CASES_KEPT]
        )
        return True

    def shown(self, name: str) -> dict[str, Any]:
        """What the Bugs page says of where bugs are looked for: how many closed bugs
        have a fix that is known, the measurement made last, and a run under way."""
        with self.sessions() as db:
            project = active_project(db, name)
            runs = [
                run
                for run in db.scalars(
                    select(SandboxRun)
                    .where(SandboxRun.project_id == project.id, SandboxRun.kind == "flow")
                    .order_by(SandboxRun.created_at.desc())
                    .limit(200)
                )
                if _flow_of(run) == FLOW
            ]
            latest = runs[0] if runs else None
            measured = db.scalar(
                select(SuspectMeasurement)
                .where(SuspectMeasurement.project_id == project.id)
                .order_by(SuspectMeasurement.measured_at.desc())
                .limit(1)
            )
            waits = (
                latest is not None
                and latest.finished_at is not None
                and (measured is None or measured.run_id != latest.id)
            )
            return {
                "fixes": bug_fixes.numbers(db, project.id),
                "can_measure": bool(project.source_repository),
                "methods": dict(suspects.METHODS),
                "run": {
                    "id": str(latest.id),
                    "state": latest.state,
                    "detail": latest.detail,
                    "started_at": latest.created_at.isoformat(),
                    # Gathered, and the console has not ranked and counted it yet.
                    "being_measured": bool(waits),
                }
                if latest is not None
                else None,
                "measurement": {
                    "state": measured.state,
                    "detail": measured.detail,
                    "measured_at": measured.measured_at.isoformat(),
                    # The best way is said from the numbers, also of a measurement
                    # kept before it was the measured one.
                    "summary": {
                        **measured.summary,
                        "best": suspects.measured_best(measured.summary.get("methods") or {})
                        or measured.summary.get("best"),
                    }
                    if measured.summary
                    else measured.summary,
                    "cases": (measured.cases or [])[:40],
                }
                if measured is not None
                else None,
            }


async def worker(measures: SuspectMeasures, reader: suspects.Reader | None) -> None:
    """Measure what the runs gathered, as they end."""
    while True:
        worked = False
        try:
            for run_id in await asyncio.to_thread(measures.due):
                worked = await measures.measure(run_id, reader) or worked
        except Exception as error:  # noqa: BLE001 - the next pass tries again
            LOG.warning("suspects_not_measured", error=str(error)[:300])
        await asyncio.sleep(10 if worked else 60)
