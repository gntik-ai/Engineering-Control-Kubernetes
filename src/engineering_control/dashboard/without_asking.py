"""What a project lets the platform and the supervisor do without asking the administrator.

Each for one project. Merging what is green is on until the administrator turns it off;
everything else is off until they turn it on. First what the platform may do with a
change:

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

Then what the supervisor may do in the project by itself (asked for on 10 December 2026:
"give the system more autonomy, so it can automatically create the backlog, resolve
issues, and close epics"). Each lifts one confirmation the administrator would be asked
for; the limits that hold for everything stay as they are (the money of the month, a
queue that pauses after failures in a row, a merge only when the checks are green):

- ``work_unasked``: the supervisor works on the project without being asked. The platform
  looks at the project by rule and, when something waits that nobody took up (a run it
  paused, bugs whose fix can start, a queue that stands, issues in no section), gives the
  supervisor a turn of its own for it (``supervisor/standing.py``).
- ``start_unasked``: the supervisor starts a queue, an item, a run of a section or the
  plan of an Epic in this project without the administrator's confirmation.
- ``bug_unasked``: the supervisor opens a bug it found, says whether an issue is a bug or
  an enhancement and gives a bug its severity without the administrator's confirmation.
  All three write to GitHub: the issue, and a label.
- ``accept_unasked``: an issue that arrives from GitHub is part of the backlog as it
  arrives, without the administrator accepting it first.
- ``close_unasked``: what is finished is closed by the platform, by rule and with no
  model: a User Story that was delivered (every issue of it closed as done), and an Epic
  whose User Stories are all closed. An issue that is still open on GitHub although its
  pull request is merged is closed there, by rule as well; and the supervisor closes an
  issue that is done (its tool ``close_issue``) when it is sure, naming the merged pull
  request, which the platform reads on GitHub first. Nothing is closed as not planned.
- ``set_aside_unasked``: the supervisor closes an issue that was overtaken, or that asks
  for the same as another open issue, when it is sure. Both are closed on GitHub as not
  planned, with the reason in a comment; of two issues the one that is named stays open.

The switches themselves reach nothing: the flows, the rules and the tools read them
where they would wait.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard.project_records import active_project

SETTINGS: Final = ("publish_unasked", "merge_unasked", "amend_unasked", "follow_unasked")
# What the supervisor and the platform may do in the project by themselves.
AUTONOMY: Final = (
    "work_unasked",
    "start_unasked",
    "bug_unasked",
    "accept_unasked",
    "close_unasked",
    "set_aside_unasked",
)


# What holds where the administrator never said: the platform merges what is green.
DEFAULTS: Final = {
    "publish_unasked": False,
    "merge_unasked": True,
    "amend_unasked": False,
    "follow_unasked": False,
    **dict.fromkeys(AUTONOMY, False),
}


def _read(kept: dict[str, Any] | None) -> dict[str, Any]:
    kept = kept or {}
    return {
        **{name: bool(kept.get(name, DEFAULTS[name])) for name in (*SETTINGS, *AUTONOMY)},
        "changed_at": kept.get("changed_at"),
    }


def lets(db: Session, project_id: Any, name: str) -> bool:
    """Whether the project lets that one thing be done without asking."""
    from engineering_control.db.models import ProjectRecord

    project = db.get(ProjectRecord, project_id) if project_id is not None else None
    return bool(project is not None and _read(project.unasked)[name])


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
        **autonomy: bool | None,
    ) -> dict[str, Any]:
        """Keep what the administrator said. ``merge_unasked``, ``follow_unasked`` and
        what the supervisor may do by itself (:data:`AUTONOMY`) left unsaid stay as they
        stand."""
        unknown = set(autonomy) - set(AUTONOMY)
        if unknown:
            raise TypeError(f"Not a setting: {', '.join(sorted(unknown))}")
        with self.sessions() as db:
            project = active_project(db, name)
            stands = _read(project.unasked)
            if merge_unasked is None:
                merge_unasked = stands["merge_unasked"]
            if follow_unasked is None:
                follow_unasked = stands["follow_unasked"]
            project.unasked = {
                "publish_unasked": bool(publish_unasked),
                "merge_unasked": bool(merge_unasked),
                "amend_unasked": bool(amend_unasked),
                "follow_unasked": bool(follow_unasked),
                **{
                    key: bool(stands[key] if autonomy.get(key) is None else autonomy[key])
                    for key in AUTONOMY
                },
                "changed_at": datetime.now(UTC).isoformat(),
            }
            db.commit()
            return {"project": project.name, **_read(project.unasked)}
