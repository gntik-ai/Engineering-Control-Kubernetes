"""What a project's runs are given beyond the sandbox image, from one run to the next.

A run that shows that its sandbox lacks something the platform knows how to add is given
it, for that run. The project then keeps the name, and its next runs are given the same
after their installation, before any step has to find the lack again. The administrator
sees what is kept on the project's page, takes an entry away, or adds one by its name.

Only names of the platform's list are kept (:data:`provide.CATALOGUE`). Commands of
somebody's own writing belong to the project's installation commands.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    active_project,
)
from engineering_control.db.models import ProjectRecord
from engineering_control.engine import provide


def _entries(project: ProjectRecord) -> list[dict[str, Any]]:
    kept = project.sandbox_additions
    return [dict(entry) for entry in kept if isinstance(entry, dict)] if kept else []


def keep(
    project: ProjectRecord, keys: list[str], *, by: str, why: str, run: str | None = None
) -> list[str]:
    """Keep those names for the project's runs. Returns the ones that were not kept
    before. The caller's transaction writes it."""
    entries = _entries(project)
    has = {str(entry.get("key")) for entry in entries}
    new = [key for key in keys if key in provide.CATALOGUE and key not in has]
    new = new[: max(0, provide.AT_MOST - len(entries))]
    if new:
        now = datetime.now(UTC).isoformat()
        project.sandbox_additions = [
            *entries,
            *(
                {
                    "key": key,
                    "since": now,
                    "by": by[:16],
                    "why": " ".join(why.split())[:300],
                    "run": run,
                }
                for key in new
            ),
        ]
    return new


def _read(project: ProjectRecord) -> dict[str, Any]:
    kept = []
    for entry in _entries(project):
        known = provide.CATALOGUE.get(str(entry.get("key")))
        if known is None:
            continue
        kept.append(
            {
                "key": known.key,
                "title": known.title,
                "adds": known.adds,
                "since": entry.get("since"),
                "by": entry.get("by"),
                "why": entry.get("why"),
                "run": entry.get("run"),
            }
        )
    has = {entry["key"] for entry in kept}
    return {
        "project": project.name,
        "kept": kept,
        "can_add": [
            {"key": known.key, "title": known.title, "adds": known.adds}
            for known in provide.CATALOGUE.values()
            if known.key not in has
        ],
    }


class SandboxAdditions:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def of(self, name: str) -> dict[str, Any]:
        with self.sessions() as db:
            return _read(active_project(db, name))

    def add(self, name: str, key: str) -> dict[str, Any]:
        """Give the project's next runs something of the platform's list."""
        if key not in provide.CATALOGUE:
            known = ", ".join(sorted(provide.CATALOGUE))
            raise ProjectInvalid(
                f"{key[:40]} is not something the platform adds by itself: {known}"
            )
        with self.sessions() as db:
            project = active_project(db, name)
            if not keep(project, [key], by="administrator", why="Added on the project's page."):
                raise ProjectConflict("The project's runs are given that already")
            db.commit()
            return _read(project)

    def remove(self, name: str, key: str) -> dict[str, Any]:
        """The project's next runs are not given it any more. A run that shows the lack
        again is given it again, and the project keeps it again."""
        with self.sessions() as db:
            project = active_project(db, name)
            entries = _entries(project)
            left = [entry for entry in entries if str(entry.get("key")) != key]
            if len(left) == len(entries):
                raise ProjectConflict("The project's runs are not given that")
            project.sandbox_additions = left or None
            db.commit()
            return _read(project)
