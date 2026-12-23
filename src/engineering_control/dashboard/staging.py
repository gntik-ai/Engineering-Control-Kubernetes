"""A project's staging environment: what deploys it, and what is installed there.

The administrator names the application of Argo CD that deploys a project's staging.
Everything else is read from Argo CD, not typed: the revision the cluster is
synchronized to, the images that run and which of them are the project's own, the
version their tags say, and the addresses the application answers on.

The platform reads Argo CD with one account for the installation. Its password is
sealed in the database with the platform's key, as an API key is, and opened only where
Argo CD is asked. It reads. A synchronization is asked for only where the project says
the platform may, and only by the task that waits for a merge to be deployed.

The addresses a sandbox may reach and the test identity one signs in with stay where
they were, with the project's application; what Argo CD says of the addresses is offered
to fill them from.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Final

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control import argo
from engineering_control.argo import ArgoCD, ArgoError
from engineering_control.dashboard import issue_types
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    active_project,
    application_host,
)
from engineering_control.db.models import (
    ArgoConnection,
    BacklogItem,
    BugRecord,
    ProjectEnvironment,
    ProjectRecord,
)
from engineering_control.github_app import BRANCH, FILE_PATH, REPOSITORY_NAME, WORKFLOW
from engineering_control.models.sealing import SealError, seal, unseal

STAGING: Final = "staging"
NO_CONNECTION: Final = (
    "The platform has no sign-in to Argo CD. Connect it on the project's page, under Staging."
)
NO_KEY: Final = "This installation has no key to seal a password with, so one cannot be stored."
# How a merge reaches staging, where the project says so: who writes the version that
# was built to what deploys staging, and how long the whole may take.
WRITERS: Final = ("platform", "other")
# How the version the platform writes names the commit that was built: as the version
# that stands there does, or with one of the prefixes a tag names a commit by, or the
# commit alone.
FORMS: Final = ("same", "sha-", "git-", "commit-", "plain")
RELEASE_MINUTES: Final = 120
RELEASE_MINUTES_FLOOR: Final = 10
RELEASE_MINUTES_CEILING: Final = 240
RELEASE_INPUTS: Final = 10
_INPUT: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,60}$")


class StagingUnknown(Exception):
    """What is installed on staging could not be read, said in words."""


def _when(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _connection(row: ArgoConnection | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "server": row.server,
        "username": row.username,
        "state": row.state,
        "detail": row.detail,
        "checked_at": _when(row.checked_at),
    }


def _environment(row: ProjectEnvironment | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "name": row.name,
        "application": row.application,
        "state": row.state,
        "detail": row.detail,
        "read_at": _when(row.read_at),
        "installed": row.installed,
        # Whether the platform may ask Argo CD to synchronize it.
        "syncs": bool(row.syncs),
        # How a merge reaches it, where the project says so.
        "release": _release(row.release),
    }


def _release(kept: dict[str, Any] | None) -> dict[str, Any] | None:
    """How a merge reaches staging, as it is kept; None where the project says nothing."""
    if not isinstance(kept, dict) or not kept.get("workflow"):
        return None
    return {
        "workflow": str(kept["workflow"]),
        "inputs": {str(k): str(v) for k, v in (kept.get("inputs") or {}).items()},
        "writer": kept.get("writer") if kept.get("writer") in WRITERS else "other",
        "repository": str(kept.get("repository") or ""),
        "branch": str(kept.get("branch") or ""),
        "file": str(kept.get("file") or ""),
        "form": kept.get("form") if kept.get("form") in FORMS else "same",
        "minutes": int(kept.get("minutes") or RELEASE_MINUTES),
        "changed_at": kept.get("changed_at"),
    }


class Staging:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        key: bytes | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.sessions = sessions
        # The platform's key for what it seals: set where the installation has one.
        self.key = key
        self.transport = transport

    # --- the sign-in to Argo CD ----------------------------------------------------------

    def connection(self) -> dict[str, Any] | None:
        with self.sessions() as db:
            return _connection(db.scalar(select(ArgoConnection).limit(1)))

    async def connect(self, server: str, username: str, password: str) -> dict[str, Any]:
        """Keep the sign-in, once Argo CD took it. The password is sealed and is not
        shown again."""
        if self.key is None:
            raise ProjectInvalid(NO_KEY)
        user = username.strip()
        if not user or not password:
            raise ProjectInvalid("A sign-in to Argo CD is a user and a password")
        try:
            address = argo.clean_server(server)
            await ArgoCD(address, user, password, transport=self.transport).sign_in()
        except ArgoError as error:
            raise ProjectInvalid(str(error)) from error
        with self.sessions.begin() as db:
            row = db.scalar(select(ArgoConnection).limit(1).with_for_update())
            if row is None:
                row = ArgoConnection(server=address, username=user, sealed_password="")
                db.add(row)
                db.flush()
            row.server, row.username = address, user[:120]
            row.sealed_password = seal(self.key, row.id, password)
            row.state, row.detail, row.checked_at = "ok", None, datetime.now(UTC)
            return _connection(row) or {}

    def disconnect(self) -> dict[str, bool]:
        """Forget the sign-in. What was read stays as it was read."""
        with self.sessions.begin() as db:
            for row in db.scalars(select(ArgoConnection)):
                db.delete(row)
        return {"connected": False}

    def _client(self) -> ArgoCD:
        with self.sessions() as db:
            row = db.scalar(select(ArgoConnection).limit(1))
            if row is None:
                raise StagingUnknown(NO_CONNECTION)
            if self.key is None:
                raise StagingUnknown(NO_KEY)
            try:
                password = unseal(self.key, row.id, row.sealed_password)
            except SealError as error:
                raise StagingUnknown(
                    "The password of Argo CD cannot be opened with this installation's "
                    "key. Connect Argo CD again."
                ) from error
            return ArgoCD(row.server, row.username, password, transport=self.transport)

    def _checked(self, problem: str | None) -> None:
        with self.sessions.begin() as db:
            row = db.scalar(select(ArgoConnection).limit(1))
            if row is not None:
                row.state = "failed" if problem else "ok"
                row.detail, row.checked_at = problem, datetime.now(UTC)

    # --- a project's staging -------------------------------------------------------------

    def shown(self, name: str) -> dict[str, Any]:
        """The project's staging as the console shows it: what deploys it, what is
        installed, and what Argo CD says of its addresses beside what the sandboxes may
        reach."""
        with self.sessions() as db:
            project = active_project(db, name)
            row = db.scalar(
                select(ProjectEnvironment).where(
                    ProjectEnvironment.project_id == project.id,
                    ProjectEnvironment.name == STAGING,
                )
            )
            found = (row.installed if row is not None else None) or {}
            kept = [
                host
                for host in (
                    application_host(project.application_url),
                    *(project.application_hosts or []),
                )
                if host
            ]
            return {
                "project": project.name,
                "connection": _connection(db.scalar(select(ArgoConnection).limit(1))),
                "can_seal": self.key is not None,
                "environment": _environment(row),
                "application": {
                    "url": project.application_url,
                    "hosts": kept,
                    "identity": project.application_identity_at is not None,
                },
                # The hosts Argo CD says the application answers on that a sandbox may
                # not reach yet: offered, never added by themselves.
                "unreached": [host for host in found.get("hosts") or [] if host not in kept],
            }

    async def name(self, project: str, application: str) -> dict[str, Any]:
        """Say which application of Argo CD deploys the project's staging, and read it.
        An empty name takes the environment away."""
        wanted = application.strip().lower()
        if wanted and not argo.NAME.fullmatch(wanted):
            raise ProjectInvalid(
                "An application of Argo CD is named in small letters, digits and -"
            )
        with self.sessions.begin() as db:
            record = active_project(db, project, lock=True)
            row = db.scalar(
                select(ProjectEnvironment).where(
                    ProjectEnvironment.project_id == record.id,
                    ProjectEnvironment.name == STAGING,
                )
            )
            if not wanted:
                if row is not None:
                    db.delete(row)
            elif row is None:
                db.add(
                    ProjectEnvironment(
                        project_id=record.id, name=STAGING, application=wanted, state="never"
                    )
                )
            elif row.application != wanted:
                row.application, row.state = wanted, "never"
                row.detail = row.read_at = row.installed = None
        if wanted:
            try:
                await self.read(project)
            except StagingUnknown:
                # Kept as named; the card says why it could not be read.
                pass
        return self.shown(project)

    def environment(self, project: str) -> dict[str, Any] | None:
        """The project's staging in short, for a task: the application of Argo CD and
        whether the platform may ask for it to be synchronized. None where the project
        names no staging."""
        with self.sessions() as db:
            record = active_project(db, project)
            row = db.scalar(
                select(ProjectEnvironment).where(
                    ProjectEnvironment.project_id == record.id,
                    ProjectEnvironment.name == STAGING,
                )
            )
            if row is None:
                return None
            return {
                "application": row.application,
                "syncs": bool(row.syncs),
                "release": _release(row.release),
            }

    def allow_sync(self, project: str, allowed: bool) -> dict[str, Any]:
        """Say whether the platform may ask Argo CD to synchronize the project's staging
        when a run waits for a merge to be deployed."""
        with self.sessions.begin() as db:
            record = active_project(db, project, lock=True)
            row = require_environment(db, record)
            row.syncs = bool(allowed)
        return self.shown(project)

    def set_release(
        self,
        project: str,
        *,
        workflow: str,
        inputs: dict[str, str] | None = None,
        writer: str = "other",
        repository: str = "",
        branch: str = "",
        file: str = "",
        form: str = "same",
        minutes: int = RELEASE_MINUTES,
    ) -> dict[str, Any]:
        """Say how a merge reaches the project's staging: the workflow of the project's
        repository that builds what was merged, and who writes the version it built to
        what deploys staging: the platform, into one file of a repository, or something
        else, which the platform then waits for. ``form``: how the version the platform
        writes names the commit, where the workflow publishes its images under another
        prefix than the version that stands there. An empty workflow takes it away: the
        platform only waits for staging, as before."""
        wanted = workflow.strip()
        kept: dict[str, Any] | None = None
        if wanted:
            if not WORKFLOW.fullmatch(wanted):
                raise ProjectInvalid(
                    "A workflow is named by its file in .github/workflows, as release.yml"
                )
            given = {str(k).strip(): str(v).strip() for k, v in (inputs or {}).items()}
            if len(given) > RELEASE_INPUTS or any(
                not _INPUT.fullmatch(key) or len(value) > 200 for key, value in given.items()
            ):
                raise ProjectInvalid(
                    f"A workflow is given at most {RELEASE_INPUTS} inputs, each a name and "
                    "a value of at most 200 characters"
                )
            if writer not in WRITERS:
                raise ProjectInvalid("The version is written by the platform or by something else")
            where = {"repository": "", "branch": "", "file": "", "form": "same"}
            if writer == "platform":
                where = {
                    "repository": repository.strip(),
                    "branch": branch.strip(),
                    "file": file.strip().lstrip("/"),
                    "form": form,
                }
                if form not in FORMS:
                    raise ProjectInvalid(
                        "The version names the commit as the one that stands there does, "
                        "or as sha-, git-, commit- and the commit, or as the commit alone"
                    )
                if not REPOSITORY_NAME.fullmatch(where["repository"]):
                    raise ProjectInvalid("The repository is named as owner/name")
                if not BRANCH.fullmatch(where["branch"]):
                    raise ProjectInvalid("Name the branch the file is written on")
                if not FILE_PATH.fullmatch(where["file"]) or ".." in where["file"].split("/"):
                    raise ProjectInvalid("Name the file by its path in the repository")
            if not RELEASE_MINUTES_FLOOR <= int(minutes) <= RELEASE_MINUTES_CEILING:
                raise ProjectInvalid(
                    f"The whole may take {RELEASE_MINUTES_FLOOR} to "
                    f"{RELEASE_MINUTES_CEILING} minutes"
                )
            kept = {
                "workflow": wanted,
                "inputs": given,
                "writer": writer,
                **where,
                "minutes": int(minutes),
                "changed_at": datetime.now(UTC).isoformat(),
            }
        with self.sessions.begin() as db:
            record = active_project(db, project, lock=True)
            row = require_environment(db, record)
            row.release = kept
        return self.shown(project)

    async def sync(self, project: str) -> str:
        """Ask Argo CD to synchronize the project's staging to what its repository says.
        Only where the project says the platform may. Returns the application's name."""
        found = self.environment(project)
        if found is None:
            raise StagingUnknown("The project names no staging.")
        if not found["syncs"]:
            raise StagingUnknown(
                "The project does not let the platform ask Argo CD to synchronize its staging."
            )
        try:
            await self._client().sync(found["application"])
        except ArgoError as error:
            self._checked(str(error))
            raise StagingUnknown(str(error)) from error
        return str(found["application"])

    async def read(self, project: str, *, target: bool = False) -> dict[str, Any]:
        """Read from Argo CD what is installed on the project's staging, and keep it.
        Raises ``StagingUnknown`` with the reason when it cannot be read; the reason is
        kept with the environment too.

        With ``target``, Argo CD first compares the cluster with what the repository
        says now, and what the application would install were it synchronized is read
        too (``target``: the tags its own images would carry, and the commit they
        name)."""
        with self.sessions() as db:
            record = active_project(db, project)
            row = db.scalar(
                select(ProjectEnvironment).where(
                    ProjectEnvironment.project_id == record.id,
                    ProjectEnvironment.name == STAGING,
                )
            )
            if row is None:
                raise StagingUnknown(
                    f"The project {record.display_name} has no staging: name the "
                    "application of Argo CD that deploys it, on the project's page."
                )
            application, repository = row.application, record.source_repository
        problem: str | None = None
        found: dict[str, Any] | None = None
        try:
            client = self._client()
            answered = await client.application(application, refresh=target)
            found = argo.installed(answered, repository)
            if len(found["tags"]) > 1:
                # Several versions: some may be a Job's that ended, which runs nothing.
                try:
                    tree = await client.tree(application)
                except ArgoError:
                    tree = {}
                found = argo.installed(answered, repository, tree)
            if target:
                tags = argo.own_tags(await client.target(application), repository)
                found["target"] = {"tags": tags, "commit": argo.commit_of(tags)}
        except ArgoError as error:
            problem = str(error)
            self._checked(problem)
        except StagingUnknown as error:
            problem = str(error)
        else:
            self._checked(None)
        with self.sessions.begin() as db:
            row = db.scalar(
                select(ProjectEnvironment).where(
                    ProjectEnvironment.project_id == record.id,
                    ProjectEnvironment.name == STAGING,
                )
            )
            if row is not None and row.application == application:
                if found is not None:
                    row.state, row.detail = "read", None
                    row.installed, row.read_at = found, datetime.now(UTC)
                else:
                    # What was read before stays: it is said to be from then.
                    row.state, row.detail = "failed", problem
        if found is None:
            raise StagingUnknown(problem or "Staging could not be read.")
        return found

    def confirm(self, project: str, item_id: Any) -> bool:
        """The bug showed on staging: it is confirmed by that, where nobody confirmed it
        before. Its severity stays the administrator's to give."""
        with self.sessions.begin() as db:
            record = active_project(db, project)
            item = db.get(BacklogItem, item_id) if item_id else None
            if item is None or item.project_id != record.id:
                return False
            if not issue_types.is_bug(db, record.id, item.id):
                return False
            bug = db.scalar(
                select(BugRecord).where(
                    BugRecord.project_id == record.id, BugRecord.item_id == item.id
                )
            )
            if bug is None:
                bug = BugRecord(project_id=record.id, item_id=item.id)
                db.add(bug)
            if bug.confirmed_at is not None:
                return False
            bug.confirmed_at = datetime.now(UTC)
            return True

    def seen(self, project: str, item_id: Any, found: dict[str, Any]) -> bool:
        """Fill a bug's "Seen in" from what is installed, where nobody said it yet."""
        with self.sessions.begin() as db:
            record = active_project(db, project)
            item = db.get(BacklogItem, item_id) if item_id else None
            if item is None or item.project_id != record.id:
                return False
            if not issue_types.is_bug(db, record.id, item.id):
                return False
            bug = db.scalar(
                select(BugRecord).where(
                    BugRecord.project_id == record.id, BugRecord.item_id == item.id
                )
            )
            if bug is None:
                bug = BugRecord(project_id=record.id, item_id=item.id)
                db.add(bug)
            if bug.seen_in:
                return False
            bug.seen_in = argo.said(found)[:200]
            return True


def has_staging(db: Session, project: ProjectRecord) -> bool:
    """Whether a bug of the project can be shown on staging: an application of Argo CD
    is named for it, and somebody said where the application answers."""
    return bool(project.application_url) and (
        db.scalar(
            select(ProjectEnvironment.id).where(
                ProjectEnvironment.project_id == project.id, ProjectEnvironment.name == STAGING
            )
        )
        is not None
    )


def require_environment(db: Session, project: ProjectRecord) -> ProjectEnvironment:
    """The project's staging, for what cannot go on without one."""
    row = db.scalar(
        select(ProjectEnvironment).where(
            ProjectEnvironment.project_id == project.id, ProjectEnvironment.name == STAGING
        )
    )
    if row is None:
        raise ProjectConflict(
            f"The project {project.display_name} has no staging: name the application of "
            "Argo CD that deploys it, on the project's page."
        )
    return row
