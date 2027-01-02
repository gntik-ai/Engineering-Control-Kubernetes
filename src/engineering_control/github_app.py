"""The platform's GitHub App: which repositories it may work on, and how a change reaches one.

The app is identified by its id and one installation (both settings) and proves itself
with a private key (a mounted secret). From the key it signs a token valid for minutes and
exchanges it for an installation token.

For reading (the repositories of the installation, the open issues of one, one issue) the
token is limited to repository metadata and issues. For a run it issues a token for one
repository and one purpose: reading its contents to check it out, or, when the
administrator has approved a change, writing one new branch and opening a pull request.
Such a token is revoked when the purpose is served. Nothing is ever merged from here, and
no existing branch is moved.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from engineering_control.config import Settings
from engineering_control.secret_files import read_mounted_secret

API = "https://api.github.com"
API_VERSION = "2022-11-28"
REQUEST_SECONDS = 10.0
# How long to wait before asking GitHub again for what is safe to ask twice: storing a
# file, a tree or a commit that no branch points at yet.
REPEAT_AFTER_SECONDS: Final = (1.0, 3.0, 8.0)
PAGE_SIZE = 100
MAX_REPOSITORIES = 2000
MAX_ISSUES = 2000
REPOSITORY_NAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9._-]{1,100}$")
# GitHub accepts an app token for at most ten minutes; ask for less and allow clock drift.
APP_TOKEN_SECONDS = 540
CLOCK_DRIFT_SECONDS = 60
# An installation token lives an hour; stop using one five minutes before it ends.
TOKEN_MARGIN_SECONDS = 300
LIST_CACHE_SECONDS = 60.0
MAX_ISSUE_BODY = 60_000
COMMIT = re.compile(r"^[0-9a-f]{40}$")
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,180}$")
# A regular file, an executable, a symbolic link. Never a submodule or a directory.
FILE_MODES = frozenset({"100644", "100755", "120000"})
# A workflow of GitHub Actions by its file's name, and a file of a repository by its path.
WORKFLOW = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,98}\.ya?ml$")
FILE_PATH = re.compile(r"^[A-Za-z0-9._-][A-Za-z0-9._/-]{0,298}$")


# How much of the record of a closed issue is read to find what fixed it, and how many of
# the files that changed are kept.
FIX_PAGES: Final = 3
FIX_FILES: Final = 300


def _fix_files(listed: Any) -> tuple[list[dict[str, Any]], bool]:
    """The files of a commit or a pull request as they are kept: the path, what became
    of it, and how many lines were added and removed."""
    files: list[dict[str, Any]] = []
    for entry in listed if isinstance(listed, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str):
            continue
        files.append(
            {
                "path": entry["filename"][:500],
                "status": str(entry.get("status") or "modified")[:16],
                "additions": int(entry.get("additions") or 0),
                "deletions": int(entry.get("deletions") or 0),
            }
        )
    return files[:FIX_FILES], len(files) > FIX_FILES


def _workflow_run(entry: Any) -> WorkflowRun | None:
    """A workflow run as GitHub lists it; None for what is not one."""
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), int):
        return None
    sha = str(entry.get("head_sha") or "")
    if not COMMIT.fullmatch(sha):
        return None
    try:
        created = datetime.fromisoformat(
            str(entry.get("created_at") or "").replace("Z", "+00:00")
        ).timestamp()
    except ValueError:
        created = 0.0
    conclusion = entry.get("conclusion")
    return WorkflowRun(
        id=entry["id"],
        head_sha=sha,
        status=str(entry.get("status") or ""),
        conclusion=str(conclusion) if conclusion else None,
        event=str(entry.get("event") or ""),
        created_at=created,
        url=str(entry.get("html_url") or ""),
    )


class GitHubAppError(RuntimeError):
    """Something the administrator can read; never a token, a key or a response body."""


@dataclass(frozen=True)
class Repository:
    full_name: str
    private: bool
    archived: bool
    default_branch: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "full_name": self.full_name,
            "private": self.private,
            "archived": self.archived,
            "default_branch": self.default_branch,
        }


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    url: str
    labels: tuple[str, ...]
    updated_at: datetime | None
    # When it was opened on GitHub, where the listing said so.
    created_at: datetime | None = None


@dataclass(frozen=True)
class IssueText:
    """One issue as the agents are to read it."""

    number: int
    title: str
    body: str
    url: str
    state: str
    labels: tuple[str, ...]


@dataclass(frozen=True)
class ChangedFile:
    """One file of a change. ``content`` is None for a file the change deletes."""

    path: str
    mode: str
    content: bytes | None


def _writing(
    permissions: dict[str, str], files: list[ChangedFile], workflows: bool = False
) -> dict[str, str]:
    """The permissions of a token that writes these files: GitHub refuses a commit that
    changes a CI workflow unless the token may write workflows. Only the platform's checks
    let such a change get this far (``deliver.protected_paths``)."""
    if workflows or any(file.path.startswith(".github/workflows/") for file in files):
        return {**permissions, "workflows": "write"}
    return permissions


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    # The commit the pull request is for: what GitHub's checks run on, and what is merged.
    sha: str = ""


# How GitHub says a check ended, and which of those ends count against a change.
CHECK_FAILED: Final = (
    "failure",
    "timed_out",
    "action_required",
    "startup_failure",
    "stale",
)
# A check GitHub stopped before it ended: where jobs share a place to run, one that
# waits is cancelled when another arrives. Nothing failed and nothing passed.
CHECK_CANCELLED: Final = ("cancelled",)
# A job that uses up its own time limit is reported as cancelled too. Its annotation says
# so: that is a failure, and the same job started again would use its time up again.
CHECK_OUT_OF_TIME: Final = "exceeded the maximum execution time"
MERGE_METHODS: Final = ("squash", "merge", "rebase")


# Where GitHub Actions shows a job: the workflow run it belongs to, and the job.
ACTIONS_JOB: Final = re.compile(r"/actions/runs/(\d+)/job/(\d+)")
# How much of a job's log is read: the failure is near its end.
LOG_BYTES: Final = 2_000_000


@dataclass(frozen=True)
class FailedJob:
    """A check that ended badly: its name, GitHub's number for the check and, where
    GitHub Actions ran it, the job and the workflow run it belongs to (0: not known)."""

    name: str
    check: int = 0
    job: int = 0
    run: int = 0


def _job(name: str, run: dict[str, Any]) -> FailedJob:
    where = ACTIONS_JOB.search(str(run.get("details_url") or ""))
    number = run.get("id")
    return FailedJob(
        name,
        check=number if isinstance(number, int) else 0,
        job=int(where.group(2)) if where else 0,
        run=int(where.group(1)) if where else 0,
    )


@dataclass(frozen=True)
class Checks:
    """What GitHub's checks say of one commit: its workflows' jobs and the statuses
    other services report. ``state`` is "none" (nothing was run), "pending", "failed"
    (at least one ended badly, whatever the others do) or "passed". A check GitHub
    cancelled is not done: it is among ``pending``, and named in ``cancelled``; a job that
    was stopped at its own time limit has failed."""

    state: str
    total: int
    done: int
    failed: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()
    # The checks that ended badly, each with what GitHub knows it by.
    jobs: tuple[FailedJob, ...] = ()
    # The checks GitHub cancelled, and the workflow runs of GitHub Actions they are jobs
    # of: those can be started again.
    cancelled: tuple[str, ...] = ()
    cancelled_runs: tuple[int, ...] = ()


@dataclass(frozen=True)
class WorkflowRun:
    """A run of a workflow of GitHub Actions, as far as the platform follows one: the
    commit it builds, where it stands and how it ended."""

    id: int
    head_sha: str
    # queued, in_progress, completed and the states GitHub has before a run starts.
    status: str
    # success, failure, cancelled and so on, once it is completed.
    conclusion: str | None
    event: str
    created_at: float
    url: str


@dataclass(frozen=True)
class FileChange:
    """The commit that last changed one file of a branch: who made it, what it says in
    its first line, and when."""

    commit: str
    author: str
    said: str
    at: float


@dataclass(frozen=True)
class PullState:
    """How a pull request stands on GitHub right now. ``state`` is "open", "merged" or
    "closed" (closed without being merged)."""

    state: str
    # The commit its branch is at, and the commit the merge made where it is merged.
    head: str
    merge_commit: str = ""
    merged_by: str = ""
    draft: bool = False
    # GitHub says it cannot be merged as it stands: it conflicts with its base.
    conflicts: bool = False
    # Who asked for changes in a review on GitHub and has not approved or been dismissed.
    changes_requested: tuple[str, ...] = ()


@dataclass(frozen=True)
class BranchRule:
    """Whether GitHub itself refuses to merge into a branch what its checks have not
    passed. ``requires`` is None where that cannot be read."""

    requires: bool | None
    checks: tuple[str, ...] = ()


def load_private_key(path: Path) -> rsa.RSAPrivateKey:
    try:
        data = read_mounted_secret(
            path, label="GitHub App private key", minimum=256, maximum=16_384
        )
        key = serialization.load_pem_private_key(data, password=None)
    except (OSError, ValueError, TypeError) as error:
        raise GitHubAppError("The GitHub App private key could not be read") from error
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise GitHubAppError("The GitHub App private key is not an RSA key of 2048 bits or more")
    return key


def _segment(value: bytes) -> bytes:
    return base64.urlsafe_b64encode(value).rstrip(b"=")


def app_token(app_id: int, key: rsa.RSAPrivateKey, *, now: float | None = None) -> str:
    """The short-lived token (a JWT signed RS256) with which the app speaks for itself."""
    issued = int(time.time() if now is None else now)
    header = _segment(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _segment(
        json.dumps(
            {
                "iat": issued - CLOCK_DRIFT_SECONDS,
                "exp": issued + APP_TOKEN_SECONDS,
                "iss": str(app_id),
            },
            separators=(",", ":"),
        ).encode()
    )
    signed = header + b"." + payload
    signature = key.sign(signed, padding.PKCS1v15(), hashes.SHA256())
    return (signed + b"." + _segment(signature)).decode("ascii")


class GitHubApp:
    def __init__(
        self,
        *,
        app_id: int,
        installation_id: int,
        private_key_file: Path,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.app_id = app_id
        self.installation_id = installation_id
        self.private_key_file = private_key_file
        # Kept for the one reading that goes elsewhere than GitHub's API: a job's log.
        self.transport = transport
        self.client = httpx.AsyncClient(
            base_url=API,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=REQUEST_SECONDS,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "engineering-control",
            },
        )
        self._lock = asyncio.Lock()
        self._key: rsa.RSAPrivateKey | None = None
        self._token: str | None = None
        self._token_until = 0.0
        self._repositories: list[Repository] | None = None
        self._repositories_until = 0.0

    @classmethod
    def from_settings(cls, settings: Settings) -> GitHubApp | None:
        """None unless the app is named completely and its key file is configured."""
        if (
            settings.github_app_id is None
            or settings.github_app_installation_id is None
            or settings.github_app_private_key_file is None
        ):
            return None
        return cls(
            app_id=settings.github_app_id,
            installation_id=settings.github_app_installation_id,
            private_key_file=settings.github_app_private_key_file,
        )

    async def aclose(self) -> None:
        await self.client.aclose()

    async def repositories(self, *, refresh: bool = False) -> list[Repository]:
        """The repositories of the installation, by name. Cached for a minute."""
        async with self._lock:
            now = time.monotonic()
            if refresh or self._repositories is None or now >= self._repositories_until:
                self._repositories = await self._list()
                self._repositories_until = time.monotonic() + LIST_CACHE_SECONDS
            return list(self._repositories)

    async def repository(self, full_name: str) -> Repository | None:
        wanted = full_name.lower()
        for refresh in (False, True):
            for candidate in await self.repositories(refresh=refresh):
                if candidate.full_name.lower() == wanted:
                    return candidate
        return None

    async def open_issues(self, full_name: str) -> tuple[list[Issue], bool]:
        """The open issues of a repository, oldest first, and whether that is all of them.

        Pull requests are left out: GitHub lists them among the issues. A repository with
        issues switched off has none.
        """
        if not REPOSITORY_NAME.fullmatch(full_name) or ".." in full_name:
            raise GitHubAppError("That is not the name of a repository")
        token = await self._installation_token()
        issues: list[Issue] = []
        page = 1
        while True:
            body = await self._request(
                "GET",
                f"/repos/{full_name}/issues",
                token=token,
                params={
                    "state": "open",
                    "sort": "created",
                    "direction": "asc",
                    "per_page": PAGE_SIZE,
                    "page": page,
                },
                not_found=f"The GitHub App cannot see the repository {full_name}",
                gone=[],
            )
            if not isinstance(body, list):
                raise GitHubAppError("GitHub gave no list of issues")
            for item in body:
                if not isinstance(item, dict) or "pull_request" in item:
                    continue
                number, title = item.get("number"), item.get("title")
                if not isinstance(number, int) or not isinstance(title, str):
                    continue
                updated = item.get("updated_at")
                try:
                    updated_at = (
                        datetime.fromisoformat(updated.replace("Z", "+00:00"))
                        if isinstance(updated, str)
                        else None
                    )
                except ValueError:
                    updated_at = None
                labels = tuple(
                    label["name"]
                    for label in item.get("labels") or []
                    if isinstance(label, dict) and isinstance(label.get("name"), str)
                )
                opened = item.get("created_at")
                try:
                    created_at = (
                        datetime.fromisoformat(opened.replace("Z", "+00:00"))
                        if isinstance(opened, str)
                        else None
                    )
                except ValueError:
                    created_at = None
                issues.append(
                    Issue(
                        number=number,
                        title=title,
                        url=str(item.get("html_url") or ""),
                        labels=labels,
                        updated_at=updated_at,
                        created_at=created_at,
                    )
                )
            if len(body) < PAGE_SIZE:
                return issues, True
            if len(issues) >= MAX_ISSUES:
                return issues, False
            page += 1

    # --- one repository: its issue, a token for it, a change published to it -------------

    async def issue(self, full_name: str, number: int) -> IssueText:
        if not REPOSITORY_NAME.fullmatch(full_name) or number < 1:
            raise GitHubAppError("That is not an issue of a repository")
        body = await self._request(
            "GET",
            f"/repos/{full_name}/issues/{number}",
            token=await self._installation_token(),
            not_found="GitHub does not know this issue",
        )
        if not isinstance(body, dict) or "pull_request" in body:
            raise GitHubAppError("GitHub does not know this issue")
        return IssueText(
            number=number,
            title=str(body.get("title") or "")[:300],
            body=str(body.get("body") or "")[:MAX_ISSUE_BODY],
            url=str(body.get("html_url") or ""),
            state=str(body.get("state") or ""),
            labels=tuple(
                str(label.get("name"))
                for label in body.get("labels") or []
                if isinstance(label, dict) and label.get("name")
            ),
        )

    async def repository_token(self, full_name: str, permissions: dict[str, str]) -> str:
        """A token for one repository and the named permissions only, valid for an hour.
        It is not kept: the caller uses it and revokes it."""
        if not REPOSITORY_NAME.fullmatch(full_name):
            raise GitHubAppError("That is not a repository")
        if self._key is None:
            self._key = await asyncio.to_thread(load_private_key, self.private_key_file)
        try:
            body = await self._request(
                "POST",
                f"/app/installations/{self.installation_id}/access_tokens",
                token=app_token(self.app_id, self._key),
                json={"repositories": [full_name.split("/", 1)[1]], "permissions": permissions},
            )
        except GitHubAppError as error:
            if "422" in str(error):
                wanted = ", ".join(f"{name}: {level}" for name, level in permissions.items())
                raise GitHubAppError(
                    f"The GitHub App is not allowed what this needs on {full_name} ({wanted}). "
                    "Grant it in the app's settings and accept the change for the organisation."
                ) from error
            raise
        token = body.get("token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            raise GitHubAppError("GitHub gave no token for the repository")
        return token

    async def revoke(self, token: str) -> None:
        """End a token before its hour is over. A token that is already gone is fine."""
        with contextlib.suppress(GitHubAppError):
            await self._request("DELETE", "/installation/token", token=token, empty=True)

    async def branch_head(self, full_name: str, branch: str, *, token: str) -> str:
        body = await self._request(
            "GET",
            f"/repos/{full_name}/git/ref/heads/{branch}",
            token=token,
            not_found=f"{full_name} has no branch {branch}",
        )
        sha = (body.get("object") or {}).get("sha") if isinstance(body, dict) else None
        if not isinstance(sha, str) or not COMMIT.fullmatch(sha):
            raise GitHubAppError(f"{full_name} has no branch {branch}")
        return sha

    async def workspace_head(
        self, repository: str, branch: str, *, token: str
    ) -> tuple[str, str] | None:
        try:
            commit = await self.branch_head(repository, branch, token=token)
        except GitHubAppError as error:
            if "409" not in str(error):
                raise
            metadata = await self._request("GET", f"/repos/{repository}", token=token)
            if isinstance(metadata, dict) and metadata.get("size") == 0:
                return None
            raise
        data = await self._request("GET", f"/repos/{repository}/git/commits/{commit}", token=token)
        tree = (data.get("tree") or {}).get("sha") if isinstance(data, dict) else None
        if not isinstance(tree, str) or not COMMIT.fullmatch(tree):
            raise GitHubAppError("GitHub returned no root tree for the repository")
        return commit, tree

    async def commit_tree(
        self, repository: str, commit: str, *, token: str
    ) -> tuple[str, str | None]:
        """The root tree of that commit, and when it was committed."""
        if not COMMIT.fullmatch(commit):
            raise GitHubAppError("Invalid commit")
        data = await self._request(
            "GET",
            f"/repos/{repository}/git/commits/{commit}",
            token=token,
            not_found=f"{repository} has no commit {commit[:12]}",
        )
        tree = (data.get("tree") or {}).get("sha") if isinstance(data, dict) else None
        if not isinstance(tree, str) or not COMMIT.fullmatch(tree):
            raise GitHubAppError("GitHub returned no root tree for the commit")
        when = (data.get("committer") or {}).get("date")
        return tree, when if isinstance(when, str) else None

    async def workspace_tree(
        self, repository: str, tree: str, *, token: str, recursive: bool
    ) -> tuple[list[dict[str, Any]], bool]:
        if not COMMIT.fullmatch(tree):
            raise GitHubAppError("Invalid repository tree")
        data = await self._request(
            "GET",
            f"/repos/{repository}/git/trees/{tree}",
            token=token,
            params={"recursive": "1"} if recursive else {},
        )
        if not isinstance(data, dict) or not isinstance(data.get("tree"), list):
            raise GitHubAppError("GitHub returned an incomplete repository tree")
        return data["tree"], bool(data.get("truncated"))

    async def workspace_blob(self, repository: str, sha: str, *, token: str) -> str:
        if not COMMIT.fullmatch(sha):
            raise GitHubAppError("Invalid repository file")
        data = await self._request("GET", f"/repos/{repository}/git/blobs/{sha}", token=token)
        if not isinstance(data, dict) or data.get("encoding") != "base64":
            raise GitHubAppError("GitHub returned an unreadable file")
        try:
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        except (KeyError, TypeError, ValueError) as error:
            raise GitHubAppError("GitHub returned an unreadable file") from error

    async def workspace_history(
        self, repository: str, page: int, *, since: str | None = None
    ) -> tuple[list[dict[str, Any]], bool]:
        """Page through creation order, including closed issues and excluding pull requests."""
        if not REPOSITORY_NAME.fullmatch(repository) or page < 1:
            raise GitHubAppError("Invalid issue history request")
        raw = await self._request(
            "GET",
            f"/repos/{repository}/issues",
            token=await self._installation_token(),
            params={
                "state": "all",
                "sort": "created",
                "direction": "asc",
                **({"since": since} if since else {}),
                "per_page": PAGE_SIZE,
                "page": page,
            },
        )
        if not isinstance(raw, list):
            raise GitHubAppError("GitHub returned no issue history")
        rows = []
        for issue in raw:
            if not isinstance(issue, dict) or "pull_request" in issue:
                continue
            if (
                not isinstance(issue.get("number"), int)
                or issue.get("state") not in ("open", "closed")
                or not isinstance(issue.get("title"), str)
            ):
                raise GitHubAppError("GitHub returned an incomplete issue")
            rows.append(
                {
                    key: issue.get(key)
                    for key in (
                        "number",
                        "title",
                        "body",
                        "state",
                        "state_reason",
                        "created_at",
                        "updated_at",
                        "closed_at",
                        "html_url",
                    )
                }
                | {
                    "actor": (issue.get("user") or {}).get("login"),
                    "issue_type": (issue.get("type") or {}).get("name"),
                    "labels": [
                        label["name"]
                        for label in issue.get("labels", [])
                        if isinstance(label, dict) and isinstance(label.get("name"), str)
                    ],
                }
            )
        return rows, len(raw) < PAGE_SIZE

    async def workspace_issue(self, repository: str, number: int) -> dict[str, Any]:
        if not REPOSITORY_NAME.fullmatch(repository) or number < 1:
            raise GitHubAppError("Invalid issue reference")
        data = await self._request(
            "GET", f"/repos/{repository}/issues/{number}", token=await self._installation_token()
        )
        if (
            not isinstance(data, dict)
            or "pull_request" in data
            or data.get("number") != number
            or data.get("state") not in ("open", "closed")
        ):
            raise GitHubAppError("GitHub returned a different record for this issue")
        return data

    async def classify_workspace_issue(
        self, repository: str, number: int, category: str, *, token: str
    ) -> list[str]:
        """Change only the two mutually exclusive labels on a verified Issue."""
        if category not in ("bug", "enhancement"):
            raise GitHubAppError("Invalid Issue classification")
        await self.workspace_issue(repository, number)
        root = f"/repos/{repository}"
        path = f"{root}/issues/{number}/labels"
        opposite = "enhancement" if category == "bug" else "bug"

        def names(data: Any) -> list[str]:
            if not isinstance(data, list):
                raise GitHubAppError("GitHub did not return Issue labels")
            return [
                row["name"]
                for row in data
                if isinstance(row, dict) and isinstance(row.get("name"), str)
            ]

        try:
            labels = names(
                await self._request("POST", path, token=token, json={"labels": [category]})
            )
        except GitHubAppError as error:
            if str(error) != "GitHub answered 422":
                raise
            labels = []
        if category not in {name.casefold() for name in labels}:
            # Repositories are allowed to have removed their default labels.
            try:
                await self._request(
                    "POST",
                    root + "/labels",
                    token=token,
                    json={"name": category, "color": "d73a4a" if category == "bug" else "a2eeef"},
                )
            except GitHubAppError:
                await self._request("GET", f"{root}/labels/{category}", token=token)
            labels = names(
                await self._request("POST", path, token=token, json={"labels": [category]})
            )
        if opposite in {name.casefold() for name in labels}:
            labels = names(await self._request("DELETE", f"{path}/{opposite}", token=token))
        if category not in {name.casefold() for name in labels} or opposite in {
            name.casefold() for name in labels
        }:
            raise GitHubAppError("GitHub has not confirmed the Issue classification")
        return labels

    async def label_workspace_issue(
        self,
        repository: str,
        number: int,
        *,
        token: str,
        add: dict[str, str],
        remove: list[str],
    ) -> list[str]:
        """Put labels on an issue and take others off, and return the labels it then
        has. ``add`` gives each label with the colour it gets where the repository does
        not have it yet. A label that is not on the issue is not an error to take off."""
        await self.workspace_issue(repository, number)
        root = f"/repos/{repository}"
        path = f"{root}/issues/{number}/labels"

        def names(data: Any) -> list[str]:
            if not isinstance(data, list):
                raise GitHubAppError("GitHub did not return the labels of the issue")
            return [
                row["name"]
                for row in data
                if isinstance(row, dict) and isinstance(row.get("name"), str)
            ]

        labels = names(await self._request("GET", path, token=token))
        for name, colour in add.items():
            if name.casefold() in {label.casefold() for label in labels}:
                continue
            # A repository does not have a label until somebody makes it. Making one
            # that is there already is refused, which is as good.
            with contextlib.suppress(GitHubAppError):
                await self._request(
                    "POST", root + "/labels", token=token, json={"name": name, "color": colour}
                )
            labels = names(await self._request("POST", path, token=token, json={"labels": [name]}))
        for name in remove:
            if name.casefold() in {label.casefold() for label in labels}:
                labels = names(
                    await self._request("DELETE", f"{path}/{quote(name, safe='')}", token=token)
                )
        have = {label.casefold() for label in labels}
        if any(name.casefold() not in have for name in add) or any(
            name.casefold() in have for name in remove
        ):
            raise GitHubAppError("GitHub has not confirmed the labels of the issue")
        return labels

    async def comment_workspace_issue(
        self, repository: str, number: int, body: str, marker: str, *, token: str
    ) -> bool:
        """Leave a comment on the issue, once: a comment that carries the marker is not
        written again. Returns whether it was written now."""
        if not REPOSITORY_NAME.fullmatch(repository) or number < 1 or not body.strip():
            raise GitHubAppError("Invalid issue comment")
        path = f"/repos/{repository}/issues/{number}/comments"
        page = 1
        while page <= 10:
            listed = await self._request(
                "GET", path, token=token, params={"per_page": 100, "page": page}
            )
            if not isinstance(listed, list):
                raise GitHubAppError("GitHub did not list the issue's comments")
            if any(marker in str(entry.get("body") or "") for entry in listed):
                return False
            if len(listed) < 100:
                break
            page += 1
        made = await self._request(
            "POST", path, token=token, json={"body": body.rstrip() + "\n\n" + marker}
        )
        if not isinstance(made, dict) or not made.get("id"):
            raise GitHubAppError("GitHub did not confirm the comment")
        return True

    async def close_workspace_issue(
        self, repository: str, number: int, *, token: str, reason: str | None = None
    ) -> None:
        """Close the issue; ``reason`` tells GitHub why: ``not_planned`` or ``completed``."""
        if not REPOSITORY_NAME.fullmatch(repository) or number < 1:
            raise GitHubAppError("Invalid issue reference")
        if reason not in (None, "not_planned", "completed"):
            raise GitHubAppError("Invalid reason for closing an issue")
        change = {"state": "closed", **({"state_reason": reason} if reason else {})}
        data = await self._request(
            "PATCH", f"/repos/{repository}/issues/{number}", token=token, json=change
        )
        if (
            not isinstance(data, dict)
            or data.get("state") != "closed"
            or data.get("number") != number
        ):
            raise GitHubAppError("GitHub did not confirm the issue closure")

    async def create_workspace_issue(
        self,
        repository: str,
        title: str,
        body: str,
        *,
        token: str,
        labels: list[str] | None = None,
    ) -> int:
        """Create the issue. ``labels`` are set in the same request, so that an issue
        reported as a bug is one from its first moment."""
        if not REPOSITORY_NAME.fullmatch(repository):
            raise GitHubAppError("Invalid issue repository")
        new: dict[str, Any] = {"title": title, "body": body}
        if labels:
            new["labels"] = labels
        data = await self._request("POST", f"/repos/{repository}/issues", token=token, json=new)
        if not isinstance(data, dict) or not isinstance(data.get("number"), int):
            raise GitHubAppError("GitHub did not return the new issue number")
        return int(data["number"])

    async def update_workspace_issue(
        self, repository: str, number: int, *, token: str, title: str, body: str
    ) -> dict[str, Any]:
        """Change the title and the text of an issue, and return it as GitHub has it."""
        if not REPOSITORY_NAME.fullmatch(repository) or number < 1:
            raise GitHubAppError("Invalid issue reference")
        data = await self._request(
            "PATCH",
            f"/repos/{repository}/issues/{number}",
            token=token,
            json={"title": title, "body": body},
        )
        if not isinstance(data, dict) or data.get("number") != number:
            raise GitHubAppError("GitHub did not confirm the change to the issue")
        return data

    async def reopen_workspace_issue(
        self, repository: str, number: int, *, token: str
    ) -> dict[str, Any]:
        """Open a closed issue again, and return it as GitHub has it."""
        if not REPOSITORY_NAME.fullmatch(repository) or number < 1:
            raise GitHubAppError("Invalid issue reference")
        data = await self._request(
            "PATCH",
            f"/repos/{repository}/issues/{number}",
            token=token,
            json={"state": "open", "state_reason": "reopened"},
        )
        if (
            not isinstance(data, dict)
            or data.get("state") != "open"
            or data.get("number") != number
        ):
            raise GitHubAppError("GitHub did not confirm that the issue is open again")
        return data

    async def search_code(
        self, repository: str, words: str, *, token: str, pages: int = 3
    ) -> tuple[list[str], int]:
        """The files of the repository's default branch that hold these words, as
        GitHub's code search finds them, and how many it says there are in all. It reads
        at most ``pages`` pages of a hundred."""
        if not REPOSITORY_NAME.fullmatch(repository) or not words.strip() or '"' in words:
            raise GitHubAppError("Invalid search")
        found: list[str] = []
        total = 0
        for page in range(1, pages + 1):
            data = await self._request(
                "GET",
                "/search/code",
                token=token,
                explain=True,
                params={"q": f'"{words}" repo:{repository}', "per_page": 100, "page": page},
            )
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise GitHubAppError("GitHub returned an incomplete search")
            total = int(data.get("total_count") or 0)
            found += [str(item["path"]) for item in items if isinstance(item, dict)]
            if len(items) < 100:
                break
        return found, total

    async def workspace_published(self, repository: str, marker: str) -> int | None:
        """Find this app's marker in open and closed issues of this repository."""
        if self._key is None:
            self._key = await asyncio.to_thread(load_private_key, self.private_key_file)
        app = await self._request("GET", "/app", token=app_token(self.app_id, self._key))
        if not isinstance(app, dict) or app.get("id") != self.app_id or not app.get("slug"):
            raise GitHubAppError("GitHub did not confirm the publishing app identity")
        actor = str(app["slug"]) + "[bot]"
        page = 1
        found = None
        while True:
            issues, end = await self.workspace_history(repository, page)
            for issue in issues:
                if issue["actor"] == actor and marker in str(issue.get("body") or "").splitlines():
                    if found is not None:
                        raise GitHubAppError("More than one issue carries this approval reference")
                    found = int(issue["number"])
            if end:
                return found
            page += 1

    async def _commit(
        self,
        full_name: str,
        token: str,
        parent: str,
        message: str,
        files: list[ChangedFile],
        *,
        merged: str | None = None,
    ) -> dict[str, Any]:
        """Make one commit of the files on top of ``parent``, through GitHub's API from
        the files' contents. No branch is moved by it.

        With ``merged``, the commit merges that commit into ``parent``: it has both as
        its parents, and the files are what differs from ``merged``, so that everything
        else is as ``merged`` has it.

        GitHub now and then answers one of these requests with an error of its own. Each
        is asked again a few times: nothing here is seen by anyone before a branch is
        made or moved, and the same file stored twice is the same file."""
        repository = f"/repos/{full_name}"
        missing = f"{full_name} no longer has what the change was made on"
        base = await self._request(
            "GET",
            f"{repository}/git/commits/{merged or parent}",
            token=token,
            not_found=missing,
            repeat=True,
        )
        entries: list[dict[str, Any]] = []
        for file in files:
            if file.mode not in FILE_MODES:
                raise GitHubAppError(f"{file.path} is not a file a change can hold")
            sha: str | None = None
            if file.content is not None:
                blob = await self._request(
                    "POST",
                    f"{repository}/git/blobs",
                    token=token,
                    not_found=missing,
                    repeat=True,
                    json={
                        "content": base64.b64encode(file.content).decode("ascii"),
                        "encoding": "base64",
                    },
                )
                sha = blob["sha"]
            entries.append({"path": file.path, "mode": file.mode, "type": "blob", "sha": sha})
        tree = await self._request(
            "POST",
            f"{repository}/git/trees",
            token=token,
            not_found=missing,
            repeat=True,
            json={"base_tree": base["tree"]["sha"], "tree": entries},
        )
        made = await self._request(
            "POST",
            f"{repository}/git/commits",
            token=token,
            not_found=missing,
            repeat=True,
            json={
                "message": message,
                "tree": tree["sha"],
                "parents": [parent, merged] if merged else [parent],
            },
        )
        if not isinstance(made, dict) or not COMMIT.fullmatch(str(made.get("sha") or "")):
            raise GitHubAppError("GitHub did not say which commit it made")
        return made

    async def push(
        self,
        full_name: str,
        *,
        branch: str,
        parent: str,
        message: str,
        files: list[ChangedFile],
        merged: str | None = None,
    ) -> str:
        """Add one commit to a branch the platform made, on top of ``parent``, and move
        the branch to it. GitHub refuses when the branch is no longer at ``parent``:
        nothing anyone else pushed is overwritten. Returns the commit.

        With ``merged``, the commit brings the branch up to date with that commit: a
        merge of it into ``parent``, whose files are what the branch changes on top of
        it."""
        if not files or not COMMIT.fullmatch(parent) or not BRANCH.fullmatch(branch):
            raise GitHubAppError("There is no change to push")
        if merged is not None and (not COMMIT.fullmatch(merged) or merged == parent):
            raise GitHubAppError("That is not a commit the branch can be brought up to")
        # Brought up to date, the branch takes what its base has, CI workflows too.
        token = await self.repository_token(
            full_name, _writing({"contents": "write"}, files, merged is not None)
        )
        try:
            commit = await self._commit(full_name, token, parent, message, files, merged=merged)
            await self._request(
                "PATCH",
                f"/repos/{full_name}/git/refs/heads/{branch}",
                token=token,
                not_found=f"{full_name} no longer has the branch {branch}",
                explain=True,
                json={"sha": commit["sha"], "force": False},
            )
        except (KeyError, TypeError) as error:
            raise GitHubAppError("GitHub answered with something unexpected") from error
        finally:
            await self.revoke(token)
        return str(commit["sha"])

    async def publish(
        self,
        full_name: str,
        *,
        base_branch: str,
        base_sha: str,
        branch: str,
        message: str,
        title: str,
        body: str,
        files: list[ChangedFile],
    ) -> PullRequest:
        """Put a change on a new branch as one commit on top of ``base_sha`` and open a
        pull request for it. Nothing is merged, and no existing branch is moved.

        The commit is made through GitHub's API from the files' contents, so nothing a
        sandbox produced is ever executed or pushed from here.
        """
        if not files or not COMMIT.fullmatch(base_sha) or not BRANCH.fullmatch(branch):
            raise GitHubAppError("There is no change to publish")
        token = await self.repository_token(
            full_name,
            _writing({"contents": "write", "pull_requests": "write"}, files),
        )
        repository = f"/repos/{full_name}"
        missing = f"{full_name} no longer has what the change was made on"
        try:
            commit = await self._commit(full_name, token, base_sha, message, files)
            await self._request(
                "POST",
                f"{repository}/git/refs",
                token=token,
                not_found=missing,
                json={"ref": f"refs/heads/{branch}", "sha": commit["sha"]},
            )
            pull = await self._request(
                "POST",
                f"{repository}/pulls",
                token=token,
                not_found=missing,
                json={"title": title[:250], "head": branch, "base": base_branch, "body": body},
            )
        except (KeyError, TypeError) as error:
            raise GitHubAppError("GitHub answered with something unexpected") from error
        finally:
            await self.revoke(token)
        number, url = pull.get("number"), pull.get("html_url")
        if not isinstance(number, int) or not isinstance(url, str):
            raise GitHubAppError("GitHub did not say where the pull request is")
        return PullRequest(number=number, url=url, sha=str(commit.get("sha") or ""))

    async def checks(self, full_name: str, sha: str) -> Checks:
        """What GitHub's checks say of a commit, read with a token that may read checks
        and statuses of that repository and nothing else."""
        if not COMMIT.fullmatch(sha):
            raise GitHubAppError("That is not a commit")
        token = await self.repository_token(full_name, {"checks": "read", "statuses": "read"})
        missing = f"{full_name} does not have the commit {sha[:12]}"
        try:
            runs = await self._request(
                "GET",
                f"/repos/{full_name}/commits/{sha}/check-runs",
                token=token,
                not_found=missing,
                params={"per_page": 100},
            )
            status = await self._request(
                "GET", f"/repos/{full_name}/commits/{sha}/status", token=token, not_found=missing
            )
        finally:
            await self.revoke(token)
        failed: list[str] = []
        pending: list[str] = []
        jobs: list[FailedJob] = []
        stopped: list[FailedJob] = []
        total = 0
        listed = runs.get("check_runs") if isinstance(runs, dict) else None
        for run in listed if isinstance(listed, list) else []:
            if not isinstance(run, dict):
                continue
            total += 1
            name = " ".join(str(run.get("name") or "a check").split())[:80]
            if run.get("status") != "completed":
                pending.append(name)
            elif run.get("conclusion") in CHECK_CANCELLED:
                stopped.append(_job(name, run))
            elif run.get("conclusion") in CHECK_FAILED:
                failed.append(name)
                jobs.append(_job(name, run))
        cancelled: list[str] = []
        cancelled_runs: set[int] = set()
        for place, stop in enumerate(stopped):
            if place < 5 and stop.job and await self._ran_out_of_time(full_name, stop.check):
                failed.append(stop.name)
                jobs.append(stop)
                continue
            # Not done, and not a failure of the commit: it has to run again.
            pending.append(stop.name)
            cancelled.append(stop.name)
            if stop.run:
                cancelled_runs.add(stop.run)
        reported = status.get("statuses") if isinstance(status, dict) else None
        for entry in reported if isinstance(reported, list) else []:
            if not isinstance(entry, dict):
                continue
            total += 1
            name = " ".join(str(entry.get("context") or "a status").split())[:80]
            if entry.get("state") == "pending":
                pending.append(name)
            elif entry.get("state") in ("failure", "error"):
                failed.append(name)
        more = runs.get("total_count") if isinstance(runs, dict) else None
        if isinstance(more, int) and more > total:
            # More checks than one page holds: the ones not seen are not known to be done.
            pending.append(f"{more - total} more")
            total = more
        state = "none" if total == 0 else "failed" if failed else "pending" if pending else "passed"
        return Checks(
            state=state,
            total=total,
            done=total - len(pending),
            failed=tuple(failed[:20]),
            pending=tuple(pending[:20]),
            jobs=tuple(jobs[:20]),
            cancelled=tuple(cancelled[:20]),
            cancelled_runs=tuple(sorted(cancelled_runs)[:5]),
        )

    async def _ran_out_of_time(self, full_name: str, check: int) -> bool:
        """Whether a job GitHub reports as cancelled was stopped at its own time limit. Where
        that cannot be read it counts as cancelled, as before."""
        try:
            said = await self.check_annotations(full_name, check)
        except GitHubAppError:
            return False
        return any(CHECK_OUT_OF_TIME in entry["message"] for entry in said)

    async def pull_state(self, full_name: str, number: int, *, reviews: bool = True) -> PullState:
        """How a pull request stands right now: open, merged or closed, the commit it is
        at, and who asked for changes (left out where ``reviews`` is off: one question
        less for a reader that only asks whether it is still open). Read with a token
        that may read pull requests."""
        if number < 1:
            raise GitHubAppError("That is not a pull request")
        token = await self.repository_token(full_name, {"pull_requests": "read"})
        missing = f"{full_name} has no pull request #{number}"
        try:
            pull = await self._request(
                "GET", f"/repos/{full_name}/pulls/{number}", token=token, not_found=missing
            )
            said_of_it = (
                await self._request(
                    "GET",
                    f"/repos/{full_name}/pulls/{number}/reviews",
                    token=token,
                    not_found=missing,
                    params={"per_page": 100},
                )
                if reviews
                else []
            )
        finally:
            await self.revoke(token)
        if not isinstance(pull, dict):
            raise GitHubAppError("GitHub answered with something that is not a pull request")
        # Each reviewer's last word counts: a comment changes nothing, an approval or a
        # dismissal takes a request for changes back.
        last: dict[str, str] = {}
        for review in said_of_it if isinstance(said_of_it, list) else []:
            if not isinstance(review, dict):
                continue
            who = str((review.get("user") or {}).get("login") or "")[:60]
            said = str(review.get("state") or "")
            if who and said in ("CHANGES_REQUESTED", "APPROVED", "DISMISSED"):
                last[who] = said
        merged = pull.get("merged") is True
        return PullState(
            state="merged" if merged else "closed" if pull.get("state") == "closed" else "open",
            head=str((pull.get("head") or {}).get("sha") or ""),
            merge_commit=str(pull.get("merge_commit_sha") or "") if merged else "",
            merged_by=str((pull.get("merged_by") or {}).get("login") or "")[:60],
            draft=pull.get("draft") is True,
            conflicts=pull.get("mergeable") is False,
            changes_requested=tuple(
                sorted(who for who, said in last.items() if said == "CHANGES_REQUESTED")
            )[:10],
        )

    async def branch_rule(self, full_name: str, branch: str) -> BranchRule:
        """Whether GitHub refuses a merge into the branch while checks it names have not
        passed: by the branch's protection, or by a ruleset that holds for it. Read with
        a token that may read contents; nothing is changed."""
        token = await self.repository_token(full_name, {"contents": "read"})
        known = False
        named: list[str] = []
        try:
            try:
                found = await self._request(
                    "GET",
                    f"/repos/{full_name}/branches/{branch}",
                    token=token,
                    not_found=f"{full_name} has no branch {branch}",
                )
                rule = (found.get("protection") or {}) if isinstance(found, dict) else {}
                required = rule.get("required_status_checks") or {}
                if isinstance(found, dict) and "protected" in found:
                    known = True
                if required.get("enforcement_level") not in (None, "off"):
                    named += [str(name) for name in required.get("contexts") or []]
                    named += [
                        str(check.get("context"))
                        for check in required.get("checks") or []
                        if isinstance(check, dict) and check.get("context")
                    ]
            except GitHubAppError:
                pass
            try:
                rules = await self._request(
                    "GET",
                    f"/repos/{full_name}/rules/branches/{branch}",
                    token=token,
                    not_found=f"{full_name} has no branch {branch}",
                )
                if isinstance(rules, list):
                    known = True
                    for entry in rules:
                        if not isinstance(entry, dict):
                            continue
                        if entry.get("type") != "required_status_checks":
                            continue
                        wanted = (entry.get("parameters") or {}).get("required_status_checks")
                        named += [
                            str(check.get("context"))
                            for check in wanted or []
                            if isinstance(check, dict) and check.get("context")
                        ]
            except GitHubAppError:
                pass
        finally:
            await self.revoke(token)
        if not known:
            return BranchRule(None)
        checks = tuple(dict.fromkeys(" ".join(name.split())[:80] for name in named))[:30]
        return BranchRule(bool(checks), checks)

    async def head_of(self, full_name: str, branch: str) -> str:
        """The commit a branch is at, read with a token that may read contents."""
        token = await self.repository_token(full_name, {"contents": "read"})
        try:
            return await self.branch_head(full_name, branch, token=token)
        finally:
            await self.revoke(token)

    async def rerun_failed(self, full_name: str, runs: list[int]) -> int:
        """Ask GitHub Actions to run the failed jobs of these workflow runs again, with
        a token that may write Actions of that repository and nothing else. Returns how
        many workflow runs were asked."""
        wanted = sorted({run for run in runs if isinstance(run, int) and run > 0})[:5]
        if not wanted:
            return 0
        token = await self.repository_token(full_name, {"actions": "write"})
        try:
            for run in wanted:
                await self._request(
                    "POST",
                    f"/repos/{full_name}/actions/runs/{run}/rerun-failed-jobs",
                    token=token,
                    not_found=f"{full_name} has no workflow run {run}",
                    empty=True,
                    explain=True,
                )
        finally:
            await self.revoke(token)
        return len(wanted)

    async def start_workflow(
        self, full_name: str, workflow: str, *, ref: str, inputs: dict[str, str] | None = None
    ) -> None:
        """Ask GitHub Actions to run a workflow of the repository on a branch, with a
        token that may write Actions of that repository and nothing else. GitHub does
        not say which run it started: the runs of the workflow are read for it."""
        if not WORKFLOW.fullmatch(workflow) or not BRANCH.fullmatch(ref):
            raise GitHubAppError("That is not a workflow on a branch")
        token = await self.repository_token(full_name, {"actions": "write"})
        try:
            await self._request(
                "POST",
                f"/repos/{full_name}/actions/workflows/{workflow}/dispatches",
                token=token,
                not_found=f"{full_name} has no workflow {workflow} that can be started on {ref}",
                empty=True,
                explain=True,
                json={"ref": ref, "inputs": {str(k): str(v) for k, v in (inputs or {}).items()}},
            )
        finally:
            await self.revoke(token)

    async def workflow_runs(
        self, full_name: str, workflow: str, *, limit: int = 15
    ) -> list[WorkflowRun]:
        """The latest runs of a workflow of the repository, newest first."""
        if not WORKFLOW.fullmatch(workflow):
            raise GitHubAppError("That is not a workflow")
        token = await self.repository_token(full_name, {"actions": "read"})
        try:
            body = await self._request(
                "GET",
                f"/repos/{full_name}/actions/workflows/{workflow}/runs",
                token=token,
                not_found=f"{full_name} has no workflow {workflow}",
                params={"per_page": max(1, min(int(limit), 50))},
            )
        finally:
            await self.revoke(token)
        listed = body.get("workflow_runs") if isinstance(body, dict) else None
        if not isinstance(listed, list):
            raise GitHubAppError("GitHub gave no list of the workflow's runs")
        found = [run for entry in listed if (run := _workflow_run(entry)) is not None]
        return sorted(found, key=lambda run: run.created_at, reverse=True)

    async def workflow_run(self, full_name: str, run: int) -> WorkflowRun:
        """One run of a workflow, as it stands now."""
        if run < 1:
            raise GitHubAppError("That is not a workflow run")
        token = await self.repository_token(full_name, {"actions": "read"})
        try:
            body = await self._request(
                "GET",
                f"/repos/{full_name}/actions/runs/{run}",
                token=token,
                not_found=f"{full_name} has no workflow run {run}",
            )
        finally:
            await self.revoke(token)
        found = _workflow_run(body)
        if found is None:
            raise GitHubAppError("GitHub did not say how the workflow run stands")
        return found

    async def file_names(
        self, full_name: str, *, branch: str, path: str, text: str
    ) -> tuple[bool, FileChange | None]:
        """Whether one file of a branch holds a text, and the commit that last changed
        the file. Read with a token that may read contents of that repository and
        nothing else; nothing is written."""
        if (
            not BRANCH.fullmatch(branch)
            or not FILE_PATH.fullmatch(path)
            or ".." in path.split("/")
            or not text
        ):
            raise GitHubAppError("That is not a file of a branch")
        token = await self.repository_token(full_name, {"contents": "read"})
        try:
            body = await self._request(
                "GET",
                f"/repos/{full_name}/contents/{path}",
                token=token,
                not_found=f"{full_name} has no file {path} on {branch}",
                params={"ref": branch},
            )
            if not isinstance(body, dict) or body.get("type") != "file":
                raise GitHubAppError(f"{path} of {full_name} is not a file")
            try:
                holds = text in base64.b64decode(str(body.get("content") or "")).decode("utf-8")
            except ValueError as error:
                raise GitHubAppError(f"{path} of {full_name} is not a text") from error
            listed = await self._request(
                "GET",
                f"/repos/{full_name}/commits",
                token=token,
                not_found=f"{full_name} has no branch {branch}",
                params={"sha": branch, "path": path, "per_page": 1},
            )
        finally:
            await self.revoke(token)
        entry = listed[0] if isinstance(listed, list) and listed else None
        if not isinstance(entry, dict) or not COMMIT.fullmatch(str(entry.get("sha") or "")):
            return holds, None
        made: Any = entry.get("commit")
        commit: dict[str, Any] = made if isinstance(made, dict) else {}
        by: Any = commit.get("author")
        author: dict[str, Any] = by if isinstance(by, dict) else {}
        try:
            at = datetime.fromisoformat(
                str(author.get("date") or "").replace("Z", "+00:00")
            ).timestamp()
        except ValueError:
            at = 0.0
        first = (str(commit.get("message") or "").splitlines() or [""])[0]
        return holds, FileChange(
            commit=str(entry["sha"]),
            author=" ".join(str(author.get("name") or "").split())[:80],
            said=" ".join(first.split())[:160],
            at=at,
        )

    async def replace_in_file(
        self,
        full_name: str,
        *,
        branch: str,
        path: str,
        old: str,
        new: str,
        message: str,
    ) -> tuple[str | None, int]:
        """Replace every ``old`` by ``new`` in one file of a branch, as one commit, with
        a token that may write contents of that repository and nothing else. GitHub
        refuses when the file changed since it was read: nothing anyone else wrote is
        overwritten. Returns the commit and how often it was replaced; no commit where
        the file does not hold ``old``."""
        if (
            not BRANCH.fullmatch(branch)
            or not FILE_PATH.fullmatch(path)
            or ".." in path.split("/")
            or not old
            or not new
            or old == new
        ):
            raise GitHubAppError("That is not a change of a file")
        token = await self.repository_token(full_name, {"contents": "write"})
        try:
            body = await self._request(
                "GET",
                f"/repos/{full_name}/contents/{path}",
                token=token,
                not_found=f"{full_name} has no file {path} on {branch}",
                params={"ref": branch},
            )
            if not isinstance(body, dict) or body.get("type") != "file":
                raise GitHubAppError(f"{path} of {full_name} is not a file")
            try:
                text = base64.b64decode(str(body.get("content") or "")).decode("utf-8")
            except ValueError as error:
                raise GitHubAppError(f"{path} of {full_name} is not a text") from error
            count = text.count(old)
            if not count:
                return None, 0
            made = await self._request(
                "PUT",
                f"/repos/{full_name}/contents/{path}",
                token=token,
                not_found=f"{full_name} has no file {path} on {branch}",
                explain=True,
                json={
                    "message": message[:400],
                    "content": base64.b64encode(text.replace(old, new).encode("utf-8")).decode(
                        "ascii"
                    ),
                    "sha": body.get("sha"),
                    "branch": branch,
                },
            )
        finally:
            await self.revoke(token)
        commit = (made.get("commit") or {}).get("sha") if isinstance(made, dict) else None
        if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
            raise GitHubAppError("GitHub did not say which commit it made")
        return commit, count

    async def job_log(self, full_name: str, job: int) -> str:
        """The end of the log of a job of GitHub Actions, as text. GitHub answers with
        an address that is signed for this one reading; no credential goes to it."""
        if job < 1:
            raise GitHubAppError("That is not a job of GitHub Actions")
        token = await self.repository_token(full_name, {"actions": "read"})
        try:
            try:
                answered = await self.client.request(
                    "GET",
                    f"/repos/{full_name}/actions/jobs/{job}/logs",
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.HTTPError as error:
                raise GitHubAppError("GitHub did not answer") from error
        finally:
            await self.revoke(token)
        if answered.status_code in {401, 403}:
            raise GitHubAppError("GitHub refused the app's credentials")
        if answered.status_code in {404, 410}:
            raise GitHubAppError(f"GitHub no longer has the log of job {job}")
        if answered.status_code in {301, 302, 303, 307, 308}:
            where = str(answered.headers.get("location") or "")
            if not where.startswith("https://"):
                raise GitHubAppError("GitHub did not say where the log is")
            try:
                async with httpx.AsyncClient(
                    transport=self.transport,
                    trust_env=False,
                    follow_redirects=True,
                    timeout=REQUEST_SECONDS,
                ) as plain:
                    answered = await plain.get(where)
            except httpx.HTTPError as error:
                raise GitHubAppError("The log could not be fetched") from error
        if answered.status_code >= 400:
            raise GitHubAppError(f"The log of job {job} answered {answered.status_code}")
        return answered.content[-LOG_BYTES:].decode("utf-8", errors="replace")

    async def check_annotations(self, full_name: str, check: int) -> list[dict[str, Any]]:
        """What a check said about lines of files: the path, the line, how grave, and the
        message. Read with a token that may read checks."""
        if check < 1:
            return []
        token = await self.repository_token(full_name, {"checks": "read"})
        try:
            listed = await self._request(
                "GET",
                f"/repos/{full_name}/check-runs/{check}/annotations",
                token=token,
                not_found=f"{full_name} has no check {check}",
                params={"per_page": 50},
            )
        finally:
            await self.revoke(token)
        found: list[dict[str, Any]] = []
        for entry in listed if isinstance(listed, list) else []:
            if not isinstance(entry, dict):
                continue
            found.append(
                {
                    "path": str(entry.get("path") or "")[:300],
                    "line": entry.get("start_line")
                    if isinstance(entry.get("start_line"), int)
                    else 0,
                    "level": str(entry.get("annotation_level") or "")[:20],
                    "message": " ".join(str(entry.get("message") or "").split())[:600],
                }
            )
        return found

    async def merge(
        self, full_name: str, number: int, *, sha: str, method: str, workflows: bool = False
    ) -> str:
        """Merge a pull request as it stands at ``sha``, and at no other commit: GitHub
        refuses when the branch has moved since. Returns the commit the merge made. With
        ``workflows`` it may change CI workflows, as the administrator let its issue."""
        if method not in MERGE_METHODS or not COMMIT.fullmatch(sha) or number < 1:
            raise GitHubAppError("That is not a pull request that can be merged")
        token = await self.repository_token(
            full_name,
            _writing({"contents": "write", "pull_requests": "write"}, [], workflows),
        )
        try:
            merged = await self._request(
                "PUT",
                f"/repos/{full_name}/pulls/{number}/merge",
                token=token,
                not_found=f"{full_name} has no pull request #{number}",
                explain=True,
                json={"sha": sha, "merge_method": method},
            )
        finally:
            await self.revoke(token)
        made = merged.get("sha") if isinstance(merged, dict) else None
        if not isinstance(merged, dict) or merged.get("merged") is not True:
            raise GitHubAppError("GitHub did not say that the pull request is merged")
        return str(made or "")

    async def ahead(self, full_name: str, of: str, commit: str) -> int:
        """How many commits ``commit`` has that ``of`` does not: how far a branch has
        moved on since a pull request for it was last brought up to it."""
        if not COMMIT.fullmatch(of) or not COMMIT.fullmatch(commit):
            raise GitHubAppError("That is not a commit")
        if of == commit:
            return 0
        token = await self.repository_token(full_name, {"contents": "read"})
        try:
            compared = await self._request(
                "GET",
                f"/repos/{full_name}/compare/{of}...{commit}",
                token=token,
                not_found=f"{full_name} does not have both commits {of[:8]} and {commit[:8]}",
                params={"per_page": 1},
            )
        finally:
            await self.revoke(token)
        try:
            return max(0, int(compared.get("ahead_by") or 0)) if isinstance(compared, dict) else 0
        except (TypeError, ValueError):
            return 0

    async def moved(self, full_name: str, of: str, commit: str) -> list[str]:
        """The files ``commit`` changed since ``of`` and it parted: what a branch has that
        a pull request for it was not made with. GitHub names at most 300."""
        if not COMMIT.fullmatch(of) or not COMMIT.fullmatch(commit):
            raise GitHubAppError("That is not a commit")
        if of == commit:
            return []
        token = await self.repository_token(full_name, {"contents": "read"})
        try:
            compared = await self._request(
                "GET",
                f"/repos/{full_name}/compare/{of}...{commit}",
                token=token,
                not_found=f"{full_name} does not have both commits {of[:8]} and {commit[:8]}",
                params={"per_page": 1},
            )
        finally:
            await self.revoke(token)
        listed = compared.get("files") if isinstance(compared, dict) else None
        return [
            str(entry["filename"])
            for entry in listed or []
            if isinstance(entry, dict) and entry.get("filename")
        ]

    async def holds(self, full_name: str, commit: str, within: str) -> bool:
        """Whether ``within`` holds ``commit``: it is that commit, or comes after it on
        the same line of history. Both may be named by their first seven characters or
        more, as an image's tag names one."""
        short = re.compile(r"^[0-9a-f]{7,40}$")
        if not short.fullmatch(commit) or not short.fullmatch(within):
            raise GitHubAppError("That is not a commit")
        if within.startswith(commit) or commit.startswith(within):
            return True
        token = await self.repository_token(full_name, {"contents": "read"})
        try:
            compared = await self._request(
                "GET",
                f"/repos/{full_name}/compare/{commit}...{within}",
                token=token,
                not_found=f"{full_name} does not have both commits {commit[:8]} and {within[:8]}",
                params={"per_page": 1},
            )
        finally:
            await self.revoke(token)
        if not isinstance(compared, dict):
            raise GitHubAppError("GitHub did not compare the two commits")
        return compared.get("status") in ("ahead", "identical")

    async def tell_issue(
        self,
        full_name: str,
        number: int,
        body: str,
        marker: str,
        *,
        state: str | None = None,
        reason: str = "completed",
    ) -> dict[str, Any]:
        """Leave a comment on an issue, once (by its marker), and see to it that the
        issue then stands as ``state`` says: ``closed`` (for ``reason``: as completed, or
        as not planned), ``open`` (opened again), or as it is. Returns
        whether the comment was written now and how the issue stood before."""
        if state not in (None, "open", "closed"):
            raise GitHubAppError("An issue is open or closed")
        token = await self.repository_token(full_name, {"issues": "write"})
        try:
            found = await self._request(
                "GET",
                f"/repos/{full_name}/issues/{number}",
                token=token,
                not_found=f"{full_name} has no issue #{number}",
            )
            before = str(found.get("state") or "") if isinstance(found, dict) else ""
            written = await self.comment_workspace_issue(
                full_name, number, body, marker, token=token
            )
            if state == "closed" and before != "closed":
                await self.close_workspace_issue(full_name, number, token=token, reason=reason)
            elif state == "open" and before == "closed":
                await self.reopen_workspace_issue(full_name, number, token=token)
        finally:
            await self.revoke(token)
        return {"written": written, "before": before}

    async def issue_fix(self, full_name: str, number: int) -> dict[str, Any] | None:
        """How a closed issue was fixed, as GitHub's record of the issue says: the commit
        that closed it, or else the merged pull request of the same repository that
        names it, with the files that changed. None where the record names neither.

        Read with a token that may read issues, pull requests and contents of that
        repository and nothing else. Nothing is written."""
        token = await self.repository_token(
            full_name, {"issues": "read", "pull_requests": "read", "contents": "read"}
        )
        missing = f"{full_name} has no issue {number}"
        try:
            events: list[dict[str, Any]] = []
            for page in range(1, FIX_PAGES + 1):
                got = await self._request(
                    "GET",
                    f"/repos/{full_name}/issues/{number}/timeline",
                    token=token,
                    not_found=missing,
                    params={"per_page": 100, "page": page},
                )
                listed = [entry for entry in got if isinstance(entry, dict)] if got else []
                events += listed
                if not isinstance(got, list) or len(got) < 100:
                    break
            closed_at, closing = None, None
            merged: list[dict[str, Any]] = []
            unmerged: set[int] = set()
            for event in events:
                if event.get("event") == "closed":
                    # An issue may be closed more than once: the last time counts.
                    closed_at = str(event.get("created_at") or "") or None
                    sha = str(event.get("commit_id") or "")
                    closing = sha if COMMIT.fullmatch(sha) else None
                elif event.get("event") == "cross-referenced":
                    source = (event.get("source") or {}).get("issue") or {}
                    pull = source.get("pull_request") or {}
                    home = str((source.get("repository") or {}).get("full_name") or full_name)
                    mine = isinstance(source.get("number"), int) and (
                        home.lower() == full_name.lower()
                    )
                    if mine and pull and not pull.get("merged_at"):
                        if source.get("state") == "closed":
                            # A pull request that names the issue and was closed
                            # without a merge: a change that was not taken.
                            unmerged.add(int(source["number"]))
                    if mine and pull.get("merged_at"):
                        merged.append(
                            {
                                "number": source["number"],
                                "title": " ".join(str(source.get("title") or "").split())[:300],
                                "merged_at": str(pull["merged_at"]),
                            }
                        )
            if closing is not None:
                commit = await self._request(
                    "GET",
                    f"/repos/{full_name}/commits/{closing}",
                    token=token,
                    not_found=f"{full_name} does not have the commit {closing[:12]}",
                )
                message = str(((commit or {}).get("commit") or {}).get("message") or "")
                files, more = _fix_files((commit or {}).get("files"))
                return {
                    "source": "commit",
                    "pull": None,
                    "sha": closing,
                    "title": " ".join(message.split("\n", 1)[0].split())[:300],
                    "at": closed_at,
                    "files": files,
                    "more": more,
                    "others": sorted(pull["number"] for pull in merged),
                    "unmerged": sorted(unmerged),
                }
            if not merged:
                return None
            # Of the pull requests that name the issue, the one merged last before the
            # issue was closed; one merged after it did not close it.
            before = [pull for pull in merged if not closed_at or pull["merged_at"] <= closed_at]
            chosen = max(before or merged, key=lambda pull: (pull["merged_at"], pull["number"]))
            files, more = [], False
            for page in range(1, FIX_PAGES + 1):
                got = await self._request(
                    "GET",
                    f"/repos/{full_name}/pulls/{chosen['number']}/files",
                    token=token,
                    not_found=f"{full_name} has no pull request {chosen['number']}",
                    params={"per_page": 100, "page": page},
                )
                some, _cut = _fix_files(got)
                files += some
                if not isinstance(got, list) or len(got) < 100:
                    break
                more = page == FIX_PAGES
            # The commit the merge made on the base branch: what the code was before
            # the fix is its first parent.
            read = await self._request(
                "GET",
                f"/repos/{full_name}/pulls/{chosen['number']}",
                token=token,
                not_found=f"{full_name} has no pull request {chosen['number']}",
            )
            landed = str((read or {}).get("merge_commit_sha") or "")
            return {
                "source": "pull",
                "pull": chosen["number"],
                "sha": landed if COMMIT.fullmatch(landed) else None,
                "title": chosen["title"],
                "at": chosen["merged_at"],
                "files": files[:FIX_FILES],
                "more": more or len(files) > FIX_FILES,
                "others": sorted(p["number"] for p in merged if p["number"] != chosen["number"]),
                "unmerged": sorted(unmerged),
            }
        finally:
            await self.revoke(token)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        token: str,
        not_found: str = "GitHub does not know this installation of the app",
        gone: Any = None,
        empty: bool = False,
        explain: bool = False,
        repeat: bool = False,
        **options: Any,
    ) -> Any:
        """Ask GitHub one thing. With ``repeat``, for what is safe to ask twice, an error
        on GitHub's side is not the end: it is asked again after each pause of
        REPEAT_AFTER_SECONDS."""
        for pause in (*(REPEAT_AFTER_SECONDS if repeat else ()), None):
            try:
                response = await self.client.request(
                    method, url, headers={"Authorization": f"Bearer {token}"}, **options
                )
            except httpx.HTTPError as error:
                if pause is None:
                    raise GitHubAppError("GitHub did not answer") from error
            else:
                if pause is None or response.status_code < 500:
                    break
            await asyncio.sleep(pause)
        if response.status_code in {401, 403}:
            raise GitHubAppError("GitHub refused the app's credentials")
        if response.status_code == 404:
            raise GitHubAppError(not_found)
        if response.status_code == 410 and gone is not None:
            return gone
        if response.status_code >= 400:
            said = ""
            if explain:
                # Why GitHub refused, in its own words: what a person has to remove.
                with contextlib.suppress(ValueError):
                    body = response.json()
                    if isinstance(body, dict) and isinstance(body.get("message"), str):
                        said = ": " + " ".join(body["message"].split())[:300]
            raise GitHubAppError(f"GitHub answered {response.status_code}{said}")
        if empty:
            return None
        try:
            return response.json()
        except ValueError as error:
            raise GitHubAppError("GitHub answered with something that is not JSON") from error

    async def _installation_token(self) -> str:
        if self._token is not None and time.time() < self._token_until:
            return self._token
        if self._key is None:
            self._key = await asyncio.to_thread(load_private_key, self.private_key_file)
        body = await self._request(
            "POST",
            f"/app/installations/{self.installation_id}/access_tokens",
            token=app_token(self.app_id, self._key),
            # Read only: the list of repositories and their issues, nothing else.
            json={"permissions": {"metadata": "read", "issues": "read"}},
        )
        token = body.get("token") if isinstance(body, dict) else None
        expires = body.get("expires_at") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token or not isinstance(expires, str):
            raise GitHubAppError("GitHub gave no installation token")
        try:
            until = datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp()
        except ValueError as error:
            raise GitHubAppError("GitHub gave no installation token") from error
        self._token = token
        self._token_until = until - TOKEN_MARGIN_SECONDS
        return token

    async def _list(self) -> list[Repository]:
        token = await self._installation_token()
        found: dict[str, Repository] = {}
        page = 1
        while len(found) < MAX_REPOSITORIES:
            body = await self._request(
                "GET",
                "/installation/repositories",
                token=token,
                params={"per_page": PAGE_SIZE, "page": page},
            )
            items = body.get("repositories") if isinstance(body, dict) else None
            if not isinstance(items, list):
                raise GitHubAppError("GitHub gave no list of repositories")
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("full_name"), str):
                    continue
                found[item["full_name"].lower()] = Repository(
                    full_name=item["full_name"],
                    private=bool(item.get("private")),
                    archived=bool(item.get("archived")),
                    default_branch=str(item.get("default_branch") or "main"),
                )
            if len(items) < PAGE_SIZE:
                break
            page += 1
        return sorted(found.values(), key=lambda repository: repository.full_name.lower())
