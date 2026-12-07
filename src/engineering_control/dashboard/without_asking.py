"""What a project lets the platform do with a change without asking the administrator.

Three things, each for one project. Merging what is green is on until the administrator
turns it off; the other two are off until they turn them on:

- ``publish_unasked``: a change the reader passed is published as a pull request without
  the administrator being asked first. It holds for the flows that fix a bug or deliver an
  issue, and never for a change that came to the decision in doubt. The scan for secrets
  and the comparison of the tests with before the change stand before it in every case.
- ``merge_unasked``: a pull request that GitHub's checks passed is merged by the platform
  without the administrator's word. On where nothing was ever said: the administrator
  asked for it on 4 December 2026, after a pull request was merged by hand while its
  checks were red. A pull request nothing checked, one a person asked to be changed on
  GitHub, a draft and one that conflicts are never merged without a word.

- ``amend_unasked``: the supervisor may change which steps a run of the project takes (a
  step passed, a task put before another, the run sent back) without the administrator's
  word. Whatever is set, such a change is checked like a flow that is saved, and what
  breaks a rule of every flow is refused.

- ``follow_unasked``: a run that failed after it opened a pull request is taken up again
  by the platform at that pull request, without the administrator's word: GitHub's checks
  are read afresh, what was cancelled is started again, what is green is merged, and what
  is red is repaired while the run has repairs left. Twice at most for a run; after that
  the administrator is asked. Off until the administrator turns it on, because a repair
  that follows spends.

Nothing here reaches GitHub: the flows read it where they would wait.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard.project_records import active_project

SETTINGS: Final = ("publish_unasked", "merge_unasked", "amend_unasked", "follow_unasked")


# What holds where the administrator never said: the platform merges what is green.
DEFAULTS: Final = {
    "publish_unasked": False,
    "merge_unasked": True,
    "amend_unasked": False,
    "follow_unasked": False,
}


def _read(kept: dict[str, Any] | None) -> dict[str, Any]:
    kept = kept or {}
    return {
        **{name: bool(kept.get(name, DEFAULTS[name])) for name in SETTINGS},
        "changed_at": kept.get("changed_at"),
    }


class WithoutAsking:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def of(self, name: str) -> dict[str, Any]:
        """The project's settings: as :data:`DEFAULTS` where nothing was ever said."""
        with self.sessions() as db:
            project = active_project(db, name)
            return {"project": project.name, **_read(project.unasked)}

    def branch_of(self, name: str) -> tuple[str, str]:
        """The repository the project's changes are published to, and the branch they
        are merged into."""
        with self.sessions() as db:
            project = active_project(db, name)
            return str(project.source_repository or ""), str(project.default_branch or "main")

    def save(
        self,
        name: str,
        *,
        publish_unasked: bool,
        merge_unasked: bool | None,
        amend_unasked: bool = False,
        follow_unasked: bool | None = None,
    ) -> dict[str, Any]:
        """Keep what the administrator said. ``merge_unasked`` and ``follow_unasked``
        left unsaid stay as they stand."""
        with self.sessions() as db:
            project = active_project(db, name)
            if merge_unasked is None:
                merge_unasked = _read(project.unasked)["merge_unasked"]
            if follow_unasked is None:
                follow_unasked = _read(project.unasked)["follow_unasked"]
            project.unasked = {
                "publish_unasked": bool(publish_unasked),
                "merge_unasked": bool(merge_unasked),
                "amend_unasked": bool(amend_unasked),
                "follow_unasked": bool(follow_unasked),
                "changed_at": datetime.now(UTC).isoformat(),
            }
            db.commit()
            return {"project": project.name, **_read(project.unasked)}
