"""What a project lets the platform do with a change without asking the administrator.

Two things, each off until the administrator turns it on, each for one project:

- ``publish_unasked``: a change the reader passed is published as a pull request without
  the administrator being asked first. It holds for the flows that fix a bug or deliver an
  issue, and never for a change that came to the decision in doubt. The scan for secrets
  and the comparison of the tests with before the change stand before it in every case.
- ``merge_unasked``: a pull request that GitHub's checks passed is merged without the
  administrator's word. A pull request nothing checked is never merged without it.

- ``amend_unasked``: the supervisor may change which steps a run of the project takes (a
  step passed, a task put before another, the run sent back) without the administrator's
  word. Whatever is set, such a change is checked like a flow that is saved, and what
  breaks a rule of every flow is refused.

Nothing here reaches GitHub: the flows read it where they would wait.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard.project_records import active_project

SETTINGS: Final = ("publish_unasked", "merge_unasked", "amend_unasked")


def _read(kept: dict[str, Any] | None) -> dict[str, Any]:
    kept = kept or {}
    return {
        **{name: bool(kept.get(name)) for name in SETTINGS},
        "changed_at": kept.get("changed_at"),
    }


class WithoutAsking:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def of(self, name: str) -> dict[str, Any]:
        """The project's settings: off where nothing was ever said."""
        with self.sessions() as db:
            project = active_project(db, name)
            return {"project": project.name, **_read(project.unasked)}

    def save(
        self,
        name: str,
        *,
        publish_unasked: bool,
        merge_unasked: bool,
        amend_unasked: bool = False,
    ) -> dict[str, Any]:
        with self.sessions() as db:
            project = active_project(db, name)
            project.unasked = {
                "publish_unasked": bool(publish_unasked),
                "merge_unasked": bool(merge_unasked),
                "amend_unasked": bool(amend_unasked),
                "changed_at": datetime.now(UTC).isoformat(),
            }
            db.commit()
            return {"project": project.name, **_read(project.unasked)}
