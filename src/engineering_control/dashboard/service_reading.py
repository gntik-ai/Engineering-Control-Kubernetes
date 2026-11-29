"""Reading a project's services from the files that deploy it, and keeping the list.

The reading is of the default branch of the project's own repository and of a repository
named after it for its deployment (or the one the administrator names). What the files
say is installed goes on the project's list by itself; nothing has to be typed. A
service the administrator took off stays off, and one they added stays. One a later
reading no longer finds leaves the list, unless a replacement was said of it: that one
is kept and marked.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import service_detect, services
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    active_project,
)
from engineering_control.db.models import (
    ProjectDeployment,
    ProjectRecord,
    ProjectService,
    ServiceReplacement,
)
from engineering_control.github_app import GitHubApp, GitHubAppError

# A reading older than this is made again by itself.
EVERY: Final = timedelta(hours=24)
FETCHES: Final = 8


def _row(db: Session, project: ProjectRecord) -> ProjectDeployment:
    row = db.scalar(select(ProjectDeployment).where(ProjectDeployment.project_id == project.id))
    if row is None:
        row = ProjectDeployment(project_id=project.id, state="never")
        db.add(row)
        db.flush()
    return row


shown = services.service_reading_shown


async def _files(github: GitHubApp, repository: str, branch: str) -> tuple[str, dict[str, str]]:
    """The commit of the branch, and the text of every file of it that says what is
    installed."""
    token = await github.repository_token(repository, {"contents": "read"})
    try:
        head = await github.workspace_head(repository, branch, token=token)
        if head is None:
            return "", {}
        commit, tree = head
        entries, truncated = await github.workspace_tree(
            repository, tree, token=token, recursive=True
        )
        if truncated:
            raise GitHubAppError(f"{repository} is too large to be read at once")
        wanted = [
            (str(entry["path"]), str(entry["sha"]))
            for entry in entries
            if entry.get("type") == "blob"
            and entry.get("mode") != "120000"
            and int(entry.get("size") or 0) <= service_detect.MAX_BYTES
            and service_detect.wanted(str(entry["path"]))
        ]
        # The charts first: what cannot be read for being too much is the rest.
        wanted.sort(key=lambda pair: (service_detect.wanted(pair[0]) != "chart", pair[0]))
        gate = asyncio.Semaphore(FETCHES)

        async def fetch(path: str, sha: str) -> tuple[str, str]:
            async with gate:
                return path, await github.workspace_blob(repository, sha, token=token)

        texts = dict(
            await asyncio.gather(
                *(fetch(path, sha) for path, sha in wanted[: service_detect.MAX_FILES])
            )
        )
        return commit, texts
    finally:
        await github.revoke(token)


class ServiceReading:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def choose(self, name: str, repository: str | None) -> dict[str, Any]:
        """Name the repository a project is deployed from, or leave the looking to the
        platform with none."""
        cleaned = (repository or "").strip().strip("/")
        if cleaned and (cleaned.count("/") != 1 or " " in cleaned or len(cleaned) > 200):
            raise ProjectInvalid("Name a repository as owner/name.")
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row = _row(db, project)
            row.repository, row.updated_at = cleaned or None, datetime.now(UTC)
            return shown(db, project)

    def due(self, now: datetime | None = None) -> list[str]:
        """The projects whose services were never read, or not for a day."""
        now = now or datetime.now(UTC)
        with self.sessions() as db:
            return [
                str(name)
                for name, read_at, sources in db.execute(
                    select(ProjectRecord.name, ProjectDeployment.read_at, ProjectDeployment.sources)
                    .outerjoin(ProjectDeployment, ProjectDeployment.project_id == ProjectRecord.id)
                    .where(ProjectRecord.archived_at.is_(None), ProjectRecord.paused_at.is_(None))
                    .order_by(ProjectRecord.name)
                )
                if read_at is None
                or (read_at if read_at.tzinfo else read_at.replace(tzinfo=UTC)) < now - EVERY
                or any(source.get("rules") != service_detect.RULES for source in sources or [])
            ]

    def _plan(self, name: str) -> tuple[str, str, str | None, dict[str, str], set[str]]:
        with self.sessions() as db:
            project = active_project(db, name)
            if not project.source_repository:
                raise ProjectConflict("The project has no repository to read.")
            row = db.scalar(
                select(ProjectDeployment).where(ProjectDeployment.project_id == project.id)
            )
            taken = {
                str(repository).casefold()
                for repository in db.scalars(
                    select(ProjectRecord.source_repository).where(
                        ProjectRecord.archived_at.is_(None)
                    )
                )
                if repository
            }
            return (
                project.source_repository,
                project.default_branch or "main",
                row.repository if row else None,
                services._folders(db, project.id),
                taken,
            )

    def _failed(self, name: str, detail: str) -> dict[str, Any]:
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row = _row(db, project)
            row.state, row.detail, row.read_at = "failed", detail[:600], datetime.now(UTC)
            row.updated_at = datetime.now(UTC)
            return shown(db, project)

    def _keep(
        self,
        name: str,
        detected: list[service_detect.Detected],
        sources: list[dict[str, Any]],
        components: dict[str, str],
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            known = {
                str(row.name).casefold(): row
                for row in db.scalars(
                    select(ProjectService).where(ProjectService.project_id == project.id)
                )
            }
            seen: set[str] = set()
            added = 0
            for entry in detected:
                seen.add(entry.name.casefold())
                found = {"evidence": entry.evidence, "gone": False, "read_at": now.isoformat()}
                row = known.get(entry.name.casefold())
                if row is None:
                    paths = [components[entry.name]] if entry.name in components else []
                    db.add(
                        ProjectService(
                            project_id=project.id,
                            name=entry.name[:80],
                            kind=entry.kind,
                            aliases=services.clean_aliases(entry.aliases, entry.name),
                            paths=paths,
                            confirmed_at=now,
                            found=found,
                        )
                    )
                    added += 1
                    continue
                edited = bool((row.found or {}).get("edited"))
                row.found, row.updated_at = {**found, "edited": edited}, now
                if not edited:
                    row.kind = entry.kind
                # One the administrator took off stays off; anything else found is on.
                if row.dismissed_at is None and row.confirmed_at is None:
                    row.confirmed_at = now
                have = {str(alias).casefold() for alias in row.aliases or []}
                more = [alias for alias in entry.aliases if alias.casefold() not in have]
                if more:
                    row.aliases = services.clean_aliases([*(row.aliases or []), *more], row.name)
            gone = 0
            said = set(db.scalars(select(ServiceReplacement.service_id)))
            for key, row in known.items():
                if key in seen or not row.found:
                    continue
                if row.id not in said:
                    # The list is what the files say: what they no longer name leaves it.
                    db.delete(row)
                    gone += 1
                elif not row.found.get("gone"):
                    # But one a replacement was said of is kept, and marked.
                    row.found = {**row.found, "gone": True, "gone_at": now.isoformat()}
                    row.updated_at = now
                    gone += 1
            mine = _row(db, project)
            mine.state, mine.detail, mine.read_at = "read", None, now
            mine.sources, mine.updated_at = sources, now
            db.flush()
            return {**shown(db, project), "added": added, "gone": gone, "found": len(detected)}

    async def read(self, name: str, github: GitHubApp | None) -> dict[str, Any]:
        """Read what is installed from the files that deploy the project, and keep the
        list by it."""
        own, branch, chosen, components, taken = await asyncio.to_thread(self._plan, name)
        if github is None:
            raise ProjectConflict("Configure the GitHub App to read the repository.")
        try:
            reachable = {entry.full_name.casefold(): entry for entry in await github.repositories()}
            if chosen:
                if chosen.casefold() not in reachable:
                    raise GitHubAppError(
                        f"The GitHub App cannot read {chosen}. Install it on that repository."
                    )
                others = [chosen] if chosen.casefold() != own.casefold() else []
            else:
                others = service_detect.beside(
                    own,
                    [entry.full_name for entry in reachable.values()],
                    taken - {own.casefold()},
                )
            found: list[service_detect.Found] = []
            detected: dict[str, service_detect.Detected] = {}
            sources = []
            for repository in [own, *others]:
                entry = reachable.get(repository.casefold())
                at = branch if repository == own else (entry.default_branch if entry else "main")
                commit, texts = await _files(github, repository, at)
                found = service_detect.read(texts)
                listed = service_detect.services(
                    found, dict(services.KNOWN), components, repository, own.split("/")[-1]
                )
                for service in listed:
                    known = detected.get(service.name.casefold())
                    if known is None:
                        detected[service.name.casefold()] = service
                    else:
                        known.evidence += service.evidence
                        have = {alias.casefold() for alias in known.aliases}
                        known.aliases += [a for a in service.aliases if a.casefold() not in have]
                sources.append(
                    {
                        "repository": repository,
                        "branch": at,
                        "commit": commit,
                        "files": len(texts),
                        "services": len(listed),
                        "rules": service_detect.RULES,
                    }
                )
        except GitHubAppError as error:
            return await asyncio.to_thread(self._failed, name, str(error))
        ordered = sorted(detected.values(), key=lambda entry: entry.name.casefold())
        return await asyncio.to_thread(self._keep, name, ordered, sources, components)

    def counts(self, name: str) -> int:
        with self.sessions() as db:
            project = active_project(db, name)
            return int(
                db.scalar(
                    select(func.count())
                    .select_from(ProjectService)
                    .where(
                        ProjectService.project_id == project.id,
                        ProjectService.confirmed_at.is_not(None),
                        ProjectService.dismissed_at.is_(None),
                    )
                )
                or 0
            )
