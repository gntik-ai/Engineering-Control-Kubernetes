"""Cut-over and retirement of a service that was replaced, and taking a replacement back
(S6 of docs/design/replaced-services.md).

**The proof of a retirement** is a search of the repository for every word that names the
service: code, charts, documents, pipelines, dashboards, alerts. It is GitHub's code
search over the default branch, asked once for each word; no model is asked. A service is
retired when the search finds nothing, or when every place it still finds was accepted by
the administrator as it is. The places that are left can be proposed as Issues, one for
each folder, in the project that has the service.

**Taking a replacement back** undoes every batch that was carried out for it, the newest
first, takes off what was said of each record, and withdraws the statement.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import services
from engineering_control.dashboard.planning import PlanningRecords
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
    active_project,
)
from engineering_control.dashboard.service_carry import ServiceCarry
from engineering_control.db.models import (
    ConnectionEvent,
    ProjectRecord,
    ServiceBatch,
    ServiceMark,
)
from engineering_control.github_app import GitHubApp, GitHubAppError

# A search older than this does not prove anything any more.
FRESH: Final = timedelta(hours=24)
# The most removals proposed at one press, one for each folder.
MOST: Final = 20
SHOWN: Final = 300


def _folder(path: str) -> str:
    """Where a file lies, as the removal is grouped: its first two folders."""
    parts = path.split("/")
    return "/".join(parts[:2]) if len(parts) > 2 else (parts[0] if len(parts) > 1 else ".")


class ServiceRetire:
    def __init__(
        self, sessions: sessionmaker[Session], planning: PlanningRecords, carry: ServiceCarry
    ) -> None:
        self.sessions = sessions
        self.planning = planning
        self.carry = carry

    @staticmethod
    def _own(db: Session, project: ProjectRecord, key: UUID) -> tuple[Any, Any, str]:
        for row, service, _pattern, by in services.guards(db, project.id):
            if row.id == key:
                return row, service, by
        raise ProjectNotFound(str(key))

    @staticmethod
    def _standing(row: Any, now: datetime) -> dict[str, Any]:
        """What the last search found, what of it is accepted, and whether it proves
        that the service is gone."""
        search = row.retirement_search or None
        accepted = set(row.retirement_accepted or [])
        places = list((search or {}).get("places") or [])
        left = [place for place in places if place["path"] not in accepted]
        at = datetime.fromisoformat(search["at"]) if search else None
        stale = at is not None and now - at > FRESH
        why_not = None
        if row.stage not in ("cut_over", "retired"):
            why_not = "A service is retired after its cut-over. Change the stage first."
        elif search is None:
            why_not = "Search the repository first."
        elif search.get("error"):
            why_not = f"The last search did not finish: {search['error']}"
        elif stale:
            why_not = "The last search is older than a day. Search again."
        elif search.get("more"):
            why_not = (
                "The search found more places than it could read: remove what it shows, "
                "then search again."
            )
        elif left:
            why_not = (
                f"{len(left):,} {'place' if len(left) == 1 else 'places'} of the repository "
                "still name it. Remove them, or accept each as it is."
            )
        return {
            "searched_at": search["at"] if search else None,
            "repository": (search or {}).get("repository"),
            "words": (search or {}).get("words") or [],
            "error": (search or {}).get("error"),
            "more": bool((search or {}).get("more")),
            "stale": stale,
            "found": len(places),
            "accepted": len(places) - len(left),
            "left": len(left),
            "places": [
                {**place, "accepted": place["path"] in accepted, "folder": _folder(place["path"])}
                for place in places[:SHOWN]
            ],
            "proposed": list((search or {}).get("proposed") or []),
            "can_retire": why_not is None and row.stage != "retired",
            "why_not": why_not,
        }

    def shown(self, name: str, key: UUID) -> dict[str, Any]:
        with self.sessions() as db:
            project = active_project(db, name)
            row, service, by = self._own(db, project, key)
            batches = db.scalar(
                select(ServiceBatch.id)
                .where(ServiceBatch.replacement_id == key, ServiceBatch.state == "applied")
                .limit(1)
            )
            return {
                "replacement": str(key),
                "service": service.name,
                "by": by,
                "stage": row.stage,
                "retired": row.stage == "retired",
                "carried_out": batches is not None,
                **self._standing(row, datetime.now(UTC)),
            }

    async def search(self, name: str, key: UUID, github: GitHubApp | None) -> dict[str, Any]:
        """Search the repository's default branch for every word that names the service.
        What it finds replaces the last search; what was accepted before stays accepted
        where it is found again."""

        def read() -> tuple[str, list[str]]:
            with self.sessions() as db:
                project = active_project(db, name)
                _row, service, _by = self._own(db, project, key)
                if not project.source_repository:
                    raise ProjectConflict("The project has no repository to search.")
                words = [str(word) for word in (service.aliases or [service.name])]
                return project.source_repository, [word for word in words if '"' not in word]

        repository, words = await asyncio.to_thread(read)
        if github is None:
            raise ProjectConflict("Configure the GitHub App to search the repository.")
        places: dict[str, list[str]] = {}
        more, error = False, None
        try:
            token = await github.repository_token(repository, {"contents": "read"})
            try:
                for word in words:
                    paths, total = await github.search_code(repository, word, token=token)
                    more = more or total > len(paths)
                    for path in paths:
                        places.setdefault(path, []).append(word)
            finally:
                await github.revoke(token)
        except GitHubAppError as failed:
            error = str(failed)

        def keep() -> dict[str, Any]:
            with self.sessions.begin() as db:
                project = active_project(db, name, lock=True)
                row, _service, _by = self._own(db, project, key)
                before = row.retirement_search or {}
                row.retirement_search = {
                    "at": datetime.now(UTC).isoformat(),
                    "repository": repository,
                    "words": words,
                    "places": [{"path": path, "words": places[path]} for path in sorted(places)],
                    "more": more,
                    "error": error,
                    "proposed": list(before.get("proposed") or []),
                }
                row.retirement_accepted = [
                    path for path in (row.retirement_accepted or []) if path in places
                ]
                row.updated_at = datetime.now(UTC)
                return self._standing(row, datetime.now(UTC))

        return await asyncio.to_thread(keep)

    def accept(self, name: str, key: UUID, paths: list[str], accepted: bool) -> dict[str, Any]:
        """Accept places of the repository as they are, or take that back."""
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row, _service, _by = self._own(db, project, key)
            known = {place["path"] for place in (row.retirement_search or {}).get("places") or []}
            if not set(paths) <= known:
                raise ProjectInvalid("That is no place the last search found.")
            have = set(row.retirement_accepted or [])
            have = have | set(paths) if accepted else have - set(paths)
            row.retirement_accepted = sorted(have)
            row.updated_at = datetime.now(UTC)
            return self._standing(row, datetime.now(UTC))

    def propose(self, name: str, key: UUID) -> dict[str, Any]:
        """Propose the removals as Issues in the project that has the service: one for
        each folder that still names it, once."""
        with self.sessions() as db:
            project = active_project(db, name)
            row, service, by = self._own(db, project, key)
            stands = self._standing(row, datetime.now(UTC))
            if not stands["searched_at"]:
                raise ProjectConflict("Search the repository first.")
            done = set(stands["proposed"])
            groups: dict[str, list[str]] = {}
            for place in stands["places"]:
                if not place["accepted"] and place["folder"] not in done:
                    groups.setdefault(place["folder"], []).append(place["path"])
            service_name = service.name
        if not groups:
            raise ProjectConflict("Every place that is left has its removal proposed already.")
        written = []
        for folder, paths in sorted(groups.items())[:MOST]:
            text = (
                f"{by} replaced {service_name}. These files still name it:\n\n"
                + "\n".join(f"- `{path}`" for path in paths[:80])
                + (f"\n- and {len(paths) - 80} more" if len(paths) > 80 else "")
                + f"\n\nRemove what is only there for {service_name}, and change what has to "
                f"use {by} instead. Done when a search of this folder for {service_name} "
                "finds nothing."
            )
            where = "the root of the repository" if folder in (".", "") else folder
            title = f"Remove {service_name} from {where}"
            self.planning.save(name, "issues", title, text, [])
            written.append(folder)
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row, _service, _by = self._own(db, project, key)
            search = dict(row.retirement_search or {})
            search["proposed"] = sorted({*(search.get("proposed") or []), *written})
            row.retirement_search = search
        return {"written": len(written), "folders": written}

    def retire(self, name: str, key: UUID) -> dict[str, Any]:
        """Retire the service: it leaves the project's list. Only when the search shows
        that nothing names it, or every place that does was accepted."""
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row, service, _by = self._own(db, project, key)
            stands = self._standing(row, datetime.now(UTC))
            if row.stage == "retired":
                raise ProjectConflict("The service is retired already.")
            if not stands["can_retire"]:
                raise ProjectConflict(str(stands["why_not"]))
            row.stage, row.updated_at = "retired", datetime.now(UTC)
            service.retired_at = datetime.now(UTC)
            db.add(
                ConnectionEvent(
                    connection_id=row.connection_id,
                    message=f"The replacement of {service.name} is retired: the search of the "
                    f"repository found {stands['found']:,} "
                    f"{'place' if stands['found'] == 1 else 'places'}, "
                    f"{stands['accepted']:,} accepted as they are.",
                )
            )
            return {"id": str(key), "stage": "retired"}

    async def take_back(self, name: str, key: UUID, github: GitHubApp | None) -> dict[str, Any]:
        """Reverse a replacement: every batch carried out for it is taken back, the
        newest first; what was said of each record comes off; and the statement is
        withdrawn. What cannot be put back is kept and listed."""

        def batches() -> list[UUID]:
            with self.sessions() as db:
                project = active_project(db, name)
                row, _service, _by = self._own(db, project, key)
                if row.stage == "retired":
                    raise ProjectConflict(
                        "The service is retired: what was removed from the repository is "
                        "not put back from here."
                    )
                return list(
                    db.scalars(
                        select(ServiceBatch.id)
                        .where(ServiceBatch.replacement_id == key, ServiceBatch.state == "applied")
                        .order_by(ServiceBatch.decided_at.desc())
                    )
                )

        undone, kept = 0, []
        for batch in await asyncio.to_thread(batches):
            result = await self.carry.undo(name, batch, github)
            for line in result["lines"]:
                if line["state"] == "undone":
                    undone += 1
                elif line["state"] == "kept":
                    kept.append({"title": line["title"], "detail": line["detail"]})

        def withdraw() -> None:
            with self.sessions.begin() as db:
                project = active_project(db, name, lock=True)
                row, service, _by = self._own(db, project, key)
                db.execute(delete(ServiceMark).where(ServiceMark.replacement_id == key))
                row.withdrawn_at = datetime.now(UTC)
                db.add(
                    ConnectionEvent(
                        connection_id=row.connection_id,
                        message=f"The replacement of {service.name} was taken back: "
                        f"{undone:,} {'change was' if undone == 1 else 'changes were'} undone.",
                    )
                )

        await asyncio.to_thread(withdraw)
        return {"id": str(key), "undone": undone, "kept": kept, "withdrawn": True}
