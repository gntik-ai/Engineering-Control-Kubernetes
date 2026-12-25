"""What a project's runs are given beyond the sandbox image, from one run to the next.

A run that shows that its sandbox lacks something the platform knows how to add is given
it, for that run. The project then keeps the name, and its next runs are given the same
before any step has to find the lack again: a toolchain before the project is installed,
the rest after. The administrator sees what is kept on the project's page, takes an entry
away, or adds one by its name.

Names of the platform's list are kept (:data:`provide.CATALOGUE`), and commands the
supervisor wrote for a run when it asked for them to be kept: those are kept as they were
written, under a name made of what they say, and run again in the next runs.

One thing no run is given by itself: a namespace of the cluster to work in. The
administrator names it here, of those the installation offers, and the sandboxes of the
project's runs are then an account that may act in that namespace and in no other.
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
    project: ProjectRecord,
    keys: list[str],
    *,
    by: str,
    why: str,
    run: str | None = None,
    own: dict[str, Any] | None = None,
) -> list[str]:
    """Keep those names for the project's runs, and with ``own`` the commands and
    settings somebody wrote for a run (title, commands, environment, first). Returns the
    names that were not kept before. The caller's transaction writes it."""
    entries = _entries(project)
    has = {str(entry.get("key")) for entry in entries}
    known = [key for key in keys if key in provide.CATALOGUE and provide.CATALOGUE[key].keep]
    new = [key for key in known if key not in has]
    written: dict[str, dict[str, Any]] = {}
    if own:
        lines = [str(line) for line in own.get("commands") or []]
        settings = " ".join(str(own.get("environment") or "").split())
        name = provide.own_key(lines, settings)
        if (lines or settings) and name not in has:
            written[name] = {
                "title": " ".join(str(own.get("title") or "").split())[:80],
                "commands": lines,
                "environment": settings,
                "first": bool(own.get("first")),
            }
            new.append(name)
    new = new[: max(0, provide.AT_MOST - len(entries))]
    if new:
        now = datetime.now(UTC).isoformat()
        project.sandbox_additions = [
            *entries,
            *(
                {
                    "key": key,
                    **written.get(key, {}),
                    "since": now,
                    "by": by[:16],
                    "why": " ".join(why.split())[:300],
                    "run": run,
                }
                for key in new
            ),
        ]
    return new


def _read(project: ProjectRecord, offered: tuple[str, ...] = ()) -> dict[str, Any]:
    kept = []
    written = {entry["key"]: entry for entry in provide.own_of(project.sandbox_additions)}
    for entry in _entries(project):
        known = provide.CATALOGUE.get(str(entry.get("key")))
        own = written.get(str(entry.get("key")))
        if known is None and own is None:
            continue
        if known is not None:
            shown = {"key": known.key, "title": known.title, "adds": known.adds}
        else:
            assert own is not None
            said = [*own["commands"], *([own["environment"]] if own["environment"] else [])]
            shown = {
                "key": own["key"],
                "title": own["title"] or "Commands written for a run",
                "adds": ("Before the installation: " if own["first"] else "") + " · ".join(said),
            }
        kept.append(
            {
                **shown,
                "since": entry.get("since"),
                "by": entry.get("by"),
                "why": entry.get("why"),
                "run": entry.get("run"),
            }
        )
    has = {entry["key"] for entry in kept}
    return {
        "project": project.name,
        # The namespace of the cluster its sandboxes work in, and the ones the
        # installation offers. One that is no longer offered is given to no sandbox.
        "namespace": {
            "name": project.cluster_namespace,
            "offered": list(offered),
            "in_force": bool(project.cluster_namespace) and project.cluster_namespace in offered,
        },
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

    def of(self, name: str, offered: tuple[str, ...] = ()) -> dict[str, Any]:
        with self.sessions() as db:
            return _read(active_project(db, name), offered)

    def set_namespace(
        self, name: str, namespace: str | None, offered: tuple[str, ...]
    ) -> dict[str, Any]:
        """Give the sandboxes of the project's runs that namespace of the cluster to work
        in, or with None none any more. It holds from the next step that starts. With a
        namespace the project's runs are given kubectl as well."""
        with self.sessions() as db:
            project = active_project(db, name)
            if namespace is not None and namespace not in offered:
                raise ProjectInvalid(
                    f"{namespace[:63]} is not a namespace this installation offers to "
                    "sandboxes" + (f": {', '.join(offered)}" if offered else ": it offers none")
                )
            if project.cluster_namespace == namespace:
                raise ProjectConflict(
                    "The project's sandboxes work there already"
                    if namespace
                    else "The project's sandboxes work in no namespace of the cluster"
                )
            project.cluster_namespace = namespace
            if namespace is not None:
                keep(
                    project,
                    ["kubectl"],
                    by="administrator",
                    why=f"Its sandboxes work in the namespace {namespace} of the cluster.",
                )
            db.commit()
            return {**_read(project, offered), "namespace_set": namespace or "none"}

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
