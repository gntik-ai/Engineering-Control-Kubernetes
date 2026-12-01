"""How closed bugs were fixed.

A bug that is closed was fixed by something: a commit, or a pull request that was
merged. GitHub's record of the issue says which, and the platform reads it: what closed
the issue and the files that changed. Nothing is typed, nothing is written to GitHub,
and no model is asked.

What is read is what a new bug is compared with. The fixes of the bugs most like it
say where such a bug was mended before, and the files a past fix changed are what a
ranking of likely files is measured against.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import numpy
import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import ranking
from engineering_control.dashboard.issue_types import bugs_with_optional_stories
from engineering_control.db.models import BacklogItem, BugFix, ProjectRecord, RecordVector
from engineering_control.github_app import GitHubApp, GitHubAppError

LOG = structlog.get_logger(__name__)
# How many closed bugs are read in one pass, and how long before one that could not be
# read is tried again.
PASS: Final = 6
AGAIN_AFTER: Final = timedelta(hours=1)
# Files that say nothing about where a bug is: what a fix of anything touches.
NOT_CODE: Final = (".md", ".lock", ".txt", ".png", ".jpg", ".svg", ".snap")
# How like a bug has to be for its fix to be shown, and how many are.
LIKE: Final = 0.6
SHOWN: Final = 3
FILES_SHOWN: Final = 12


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


def code_paths(files: Any) -> list[str]:
    """The paths of a fix that are code: not what was removed, and not documents."""
    return [
        str(entry["path"])
        for entry in files or []
        if isinstance(entry, dict)
        and entry.get("path")
        and entry.get("status") != "removed"
        and not str(entry["path"]).lower().endswith(NOT_CODE)
    ]


def shown(fix: BugFix) -> dict[str, Any]:
    return {
        "state": fix.state,
        "source": fix.source,
        "pull": fix.pull,
        "sha": fix.sha,
        "title": fix.title,
        "fixed_at": _aware(fix.fixed_at).isoformat() if fix.fixed_at else None,
        "files": list(fix.files or []),
        "detail": fix.detail,
        "read_at": _aware(fix.read_at).isoformat(),
    }


def of(db: Session, items: list[UUID]) -> dict[UUID, dict[str, Any]]:
    """What is known of how these bugs were fixed."""
    if not items:
        return {}
    return {
        fix.item_id: shown(fix)
        for fix in db.scalars(select(BugFix).where(BugFix.item_id.in_(items)))
    }


def numbers(db: Session, project: UUID) -> dict[str, int]:
    """Of the project's closed bugs: how many have a fix that was found, how many have
    a record that names none, how many could not be read, and how many are not read yet."""
    closed = (
        db.scalar(
            select(func.count())
            .select_from(BacklogItem)
            .where(
                BacklogItem.project_id == project,
                BacklogItem.issue_state == "closed",
                BacklogItem.issue_number.is_not(None),
                BacklogItem.id.in_(bugs_with_optional_stories(db, project)),
            )
        )
        or 0
    )
    by_state: dict[str, int] = {
        state: int(count)
        for state, count in db.execute(
            select(BugFix.state, func.count())
            .where(BugFix.project_id == project)
            .group_by(BugFix.state)
        )
    }
    found, none, failed = (int(by_state.get(key, 0)) for key in ("found", "none", "failed"))
    # How many have a pull request that names them and was closed without a merge, and
    # how many have the commit before their fix known: what a reading of a fix is
    # measured on.
    not_taken = with_commit = 0
    for sha, more in db.execute(
        select(BugFix.sha, BugFix.more).where(BugFix.project_id == project, BugFix.state == "found")
    ):
        not_taken += bool((more or {}).get("unmerged"))
        with_commit += bool(sha)
    return {
        "closed": int(closed),
        "found": found,
        "none": none,
        "failed": failed,
        "left": max(int(closed) - found - none - failed, 0),
        "with_commit": with_commit,
        "not_taken": not_taken,
    }


def similar(
    db: Session, project: UUID, item: UUID, *, limit: int = SHOWN, besides: UUID | None = None
) -> list[dict[str, Any]]:
    """The closed bugs most like this one whose fix is known, the closest first: their
    title, what fixed them and the code files that changed. By how close the texts lie
    as the ranking service read them; empty where this bug was not read yet."""
    embedding = ranking.stored_model(db, RecordVector, project)
    if not embedding:
        return []
    vectors = ranking.vectors(db, project, embedding)
    mine = vectors.get(("bug", item))
    if mine is None:
        return []
    fixes = {
        fix.item_id: fix
        for fix in db.scalars(
            select(BugFix).where(BugFix.project_id == project, BugFix.state == "found")
        )
        if fix.item_id not in (item, besides)
        and ("bug", fix.item_id) in vectors
        and code_paths(fix.files)
    }
    if not fixes:
        return []
    keys = list(fixes)
    near = numpy.stack([vectors["bug", key] for key in keys]) @ mine
    closest = [
        (float(near[place]), keys[place])
        for place in numpy.argsort(-near)
        if float(near[place]) >= LIKE
    ][:limit]
    items = {
        row.id: row
        for row in db.scalars(
            select(BacklogItem).where(BacklogItem.id.in_([key for _score, key in closest]))
        )
    }
    found = []
    for score, key in closest:
        fix, bug = fixes[key], items.get(key)
        if bug is None:
            continue
        paths = code_paths(fix.files)
        found.append(
            {
                "number": bug.issue_number,
                "title": bug.title,
                "like": round(score, 3),
                "pull": fix.pull,
                "sha": fix.sha,
                "fix": fix.title,
                "files": paths[:FILES_SHOWN],
                "more_files": max(len(paths) - FILES_SHOWN, 0),
            }
        )
    return found


# How many past fixes a ranking is measured on at most, the last closed first.
MEASURED: Final = 400


def cases(db: Session, project: UUID, limit: int = MEASURED) -> list[dict[str, Any]]:
    """The closed bugs of the project whose fix is known and changed code: what a ranking
    of likely files is measured on. Each with the words of its report and the code files
    its fix changed, the bug closed last first."""
    found = []
    for fix, bug in db.execute(
        select(BugFix, BacklogItem)
        .join(BacklogItem, BacklogItem.id == BugFix.item_id)
        .where(BugFix.project_id == project, BugFix.state == "found")
        .order_by(BacklogItem.github_closed_at.desc(), BacklogItem.id)
    ):
        paths = code_paths(fix.files)
        if not paths:
            continue
        found.append(
            {
                "key": str(bug.id),
                "number": bug.issue_number,
                "title": bug.title,
                "text": ranking.text_of(bug.title, bug.description),
                "fix": paths,
                "pull": fix.pull,
                # The commit of the fix on the base branch, where it is known.
                "sha": fix.sha,
                "url": bug.issue_url,
            }
        )
        if len(found) >= limit:
            break
    return found


class BugFixes:
    """Reads how the closed bugs of every project were fixed, a few at a time."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def due(self, limit: int = PASS) -> list[tuple[UUID, UUID, str, int]]:
        """Closed bugs whose fix was not read yet, or could not be read a while ago: the
        item, its project, its repository and the number of its issue."""
        now = datetime.now(UTC)
        found: list[tuple[UUID, UUID, str, int]] = []
        with self.sessions() as db:
            for project in db.scalars(
                select(ProjectRecord.id).where(
                    ProjectRecord.archived_at.is_(None), ProjectRecord.paused_at.is_(None)
                )
            ):
                rows = db.execute(
                    select(BacklogItem.id, BacklogItem.repository, BacklogItem.issue_number)
                    .outerjoin(BugFix, BugFix.item_id == BacklogItem.id)
                    .where(
                        BacklogItem.project_id == project,
                        BacklogItem.issue_state == "closed",
                        BacklogItem.issue_number.is_not(None),
                        BacklogItem.repository.is_not(None),
                        BacklogItem.id.in_(bugs_with_optional_stories(db, project)),
                        (BugFix.item_id.is_(None))
                        | ((BugFix.state == "failed") & (BugFix.read_at < now - AGAIN_AFTER))
                        # Read before the commit of a merge and the pull requests that
                        # were not taken were kept: read once more.
                        | ((BugFix.state == "found") & BugFix.more.is_(None)),
                    )
                    # What was never read comes before what is read once more.
                    .order_by(
                        BugFix.item_id.is_not(None),
                        BugFix.state == "found",
                        BacklogItem.github_closed_at.desc(),
                        BacklogItem.id,
                    )
                    .limit(limit - len(found))
                ).all()
                found += [(key, project, str(repo), int(number)) for key, repo, number in rows]
                if len(found) >= limit:
                    break
        return found

    def keep(
        self, item: UUID, project: UUID, found: dict[str, Any] | None, problem: str = ""
    ) -> None:
        with self.sessions.begin() as db:
            fix = db.get(BugFix, item)
            if fix is None:
                fix = BugFix(item_id=item, project_id=project, state="none", read_at=_now())
                db.add(fix)
            fix.read_at = _now()
            if problem:
                fix.state, fix.detail = "failed", problem[:300]
                return
            if found is None:
                fix.state, fix.detail = "none", "GitHub's record of the issue names no commit "
                fix.detail += "and no merged pull request."
                fix.source = fix.pull = fix.sha = fix.title = fix.fixed_at = fix.files = None
                return
            fix.state, fix.detail = "found", None
            fix.source, fix.pull, fix.sha = found.get("source"), found.get("pull"), found.get("sha")
            fix.title, fix.fixed_at = found.get("title"), _when(found.get("at"))
            fix.files = list(found.get("files") or [])
            fix.more = {
                "others": list(found.get("others") or []),
                "unmerged": list(found.get("unmerged") or []),
                "read": 2,
            }

    async def read(self, github: GitHubApp, limit: int = PASS) -> int:
        """Read from GitHub how some closed bugs were fixed. How many were read."""
        due = await asyncio.to_thread(self.due, limit)
        for item, project, repository, number in due:
            try:
                found = await github.issue_fix(repository, number)
            except GitHubAppError as error:
                await asyncio.to_thread(self.keep, item, project, None, str(error))
                continue
            await asyncio.to_thread(self.keep, item, project, found)
        return len(due)


def _now() -> datetime:
    return datetime.now(UTC)


async def worker(fixes: BugFixes, github: GitHubApp) -> None:
    """Keep what fixed the closed bugs read: a few at a time, and none while there is
    none to read."""
    while True:
        try:
            read = await fixes.read(github)
        except Exception as error:  # noqa: BLE001 - the next pass tries again
            LOG.warning("bug_fixes_not_read", error=str(error)[:300])
            read = 0
        await asyncio.sleep(20 if read else 300)
