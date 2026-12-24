"""Reading an application from Argo CD: what deploys an environment and what runs there.

The platform signs in to Argo CD with an account the administrator named, whose
password is sealed in the database, and asks for one application by its name. It reads:
what is installed, and what the application would install were it synchronized now.

One thing it can ask for beyond reading: that the application be synchronized to what
its repository says (``sync``). Nothing here decides when; a project says whether the
platform may, and only the task that follows a deployment asks. It prunes nothing,
forces nothing and rolls nothing back.

``installed`` turns what Argo CD answers into what the platform keeps: the revision the
application is synchronized to, the images that run, which of them are the project's own
and what version their tags say, and the addresses the application answers on.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

SECONDS: Final = 15.0
# A session of Argo CD lasts a day; the platform signs in again well before that.
SESSION_SECONDS: Final = 3600.0
NAME: Final = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,118}[a-z0-9])?$")
_COMMIT: Final = re.compile(r"^(?:sha-|git-|commit-)?([0-9a-f]{7,40})$")
_SESSIONS: dict[tuple[str, str], tuple[str, float]] = {}


class ArgoError(Exception):
    """Argo CD could not be read, said in words for the administrator."""


def clean_server(server: str) -> str:
    """The address of Argo CD as it is kept: https and a host, nothing after it."""
    parsed = urlsplit((server or "").strip())
    if parsed.scheme != "https" or not parsed.hostname:
        raise ArgoError("The address of Argo CD starts with https:// and names a host")
    if parsed.username or parsed.password:
        raise ArgoError("The address carries no sign-in: the user and password are given apart")
    port = f":{parsed.port}" if parsed.port not in (None, 443) else ""
    return f"https://{parsed.hostname.lower()}{port}"


class ArgoCD:
    def __init__(
        self,
        server: str,
        username: str,
        password: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.server = clean_server(server)
        self.username = username
        self._password = password
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.server, timeout=SECONDS, transport=self._transport, trust_env=True
        )

    async def sign_in(self) -> str:
        """A session's token. The password is sent to Argo CD and nowhere else."""
        try:
            async with self._client() as client:
                response = await client.post(
                    "/api/v1/session",
                    json={"username": self.username, "password": self._password},
                )
        except httpx.HTTPError as error:
            raise ArgoError(
                f"Argo CD at {self.server} did not answer ({type(error).__name__})."
            ) from error
        if response.status_code in (401, 403):
            raise ArgoError("Argo CD refused the sign-in: the user or the password is wrong.")
        if response.status_code != 200:
            raise ArgoError(f"Argo CD answered the sign-in with {response.status_code}.")
        try:
            token = str(response.json().get("token") or "")
        except ValueError:
            token = ""
        if not token:
            raise ArgoError("Argo CD answered the sign-in without a session.")
        _SESSIONS[self.server, self.username] = (token, time.monotonic())
        return token

    async def _token(self) -> str:
        kept = _SESSIONS.get((self.server, self.username))
        if kept is not None and time.monotonic() - kept[1] < SESSION_SECONDS:
            return kept[0]
        return await self.sign_in()

    async def _ask(
        self,
        method: str,
        name: str,
        tail: str = "",
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        """One question about one application, signed in; once more where the session
        had ended."""
        if not NAME.fullmatch(name):
            raise ArgoError("An application of Argo CD is named in small letters, digits and -")
        for attempt in (1, 2):
            token = await self._token()
            try:
                async with self._client() as client:
                    response = await client.request(
                        method,
                        f"/api/v1/applications/{name}{tail}",
                        headers={"Authorization": f"Bearer {token}"},
                        params=params,
                        json=body,
                    )
            except httpx.HTTPError as error:
                raise ArgoError(
                    f"Argo CD at {self.server} did not answer ({type(error).__name__})."
                ) from error
            if response.status_code == 401 and attempt == 1:
                # The session ended: sign in once more.
                _SESSIONS.pop((self.server, self.username), None)
                continue
            if response.status_code in (403, 404):
                # Argo CD answers both ways for an application the account cannot see,
                # and for what the account may not do with one it sees.
                raise ArgoError(
                    f"Argo CD has no application {name} that the account {self.username} can "
                    + ("read." if method == "GET" else "synchronize.")
                )
            if response.status_code != 200:
                raise ArgoError(f"Argo CD answered with {response.status_code} for {name}.")
            try:
                return response.json()
            except ValueError as error:
                raise ArgoError("Argo CD's answer could not be read.") from error
        raise ArgoError("Argo CD ended the session twice.")

    async def application(self, name: str, *, refresh: bool = False) -> dict[str, Any]:
        """One application as Argo CD describes it. With ``refresh``, Argo CD first
        compares the cluster with what the repository says now, which it otherwise does
        every few minutes; nothing is synchronized by that."""
        found = await self._ask("GET", name, params={"refresh": "normal"} if refresh else None)
        if not isinstance(found, dict) or "spec" not in found:
            raise ArgoError("Argo CD's answer names no application.")
        return found

    async def target(self, name: str) -> list[str]:
        """The images the application would run were it synchronized now: what its
        repository says, rendered by Argo CD."""
        found = await self._ask("GET", name, "/manifests")
        manifests = found.get("manifests") if isinstance(found, dict) else None
        return images_of(manifests if isinstance(manifests, list) else [])

    async def tree(self, name: str) -> dict[str, Any]:
        """Every part of the application that lives in the cluster, with its pods."""
        found = await self._ask("GET", name, "/resource-tree")
        return found if isinstance(found, dict) else {}

    async def sync(self, name: str) -> None:
        """Ask Argo CD to synchronize the application to what its repository says.
        Nothing is pruned or forced; how it synchronizes stays as the application says."""
        await self._ask("POST", name, "/sync", body={"prune": False, "dryRun": False})


def images_of(manifests: list[Any]) -> list[str]:
    """Every image the containers of rendered manifests name."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if key in ("containers", "initContainers") and isinstance(inner, list):
                    for container in inner:
                        if isinstance(container, dict) and isinstance(container.get("image"), str):
                            found.add(container["image"])
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    for manifest in manifests:
        if isinstance(manifest, str):
            try:
                manifest = json.loads(manifest)
            except ValueError:
                continue
        walk(manifest)
    return sorted(found)


def of_jobs(tree: dict[str, Any]) -> set[str]:
    """The images that only pods of Jobs carry. A Job does one thing and ends, and its
    pod stays with the version it ran: on 23 December the pod of a proof that had ended
    kept a staging "changing over" for good, and nothing merged after it was built."""
    jobs: set[str] = set()
    others: set[str] = set()
    for node in tree.get("nodes") or []:
        if not isinstance(node, dict) or node.get("kind") != "Pod":
            continue
        parents = node.get("parentRefs") or []
        owned = any(isinstance(ref, dict) and ref.get("kind") == "Job" for ref in parents)
        (jobs if owned else others).update(str(image) for image in node.get("images") or [])
    return jobs - others


def own_tags(images: list[str], repository: str | None) -> list[str]:
    """The tags the project's own images carry among these: the images of the owner of
    its repository."""
    owner = (repository or "").split("/", 1)[0].lower()
    own = [image for image in images if owner and f"/{owner}/" in f"/{image.lower()}"]
    # An image pinned by its digest names no version: on 21 December the digest of a
    # workflow image was read as one, and a merge built for staging was not written there.
    named = [image.split("@", 1)[0] for image in own]
    return sorted({image.rsplit(":", 1)[1] for image in named if ":" in image.rsplit("/", 1)[-1]})


def commit_of(tags: list[str]) -> str | None:
    """The commit one tag names, where the images carry one tag and it names one."""
    found = _COMMIT.fullmatch(tags[0]) if len(tags) == 1 else None
    return found.group(1) if found else None


def _repository(url: Any) -> str:
    """``owner/name`` for a repository on GitHub, or the address as it is."""
    text = str(url or "").strip()
    found = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", text)
    return found.group(1) if found else text


def _part(part: dict[str, Any]) -> str:
    """One part of an application and what Argo CD says of its health."""
    health = part.get("health") or {}
    said = health.get("message") or health.get("status") or ""
    return " ".join(f"{part.get('kind')}/{part.get('name')}: {said}".split())[:300]


def left_over(status: dict[str, Any]) -> list[str]:
    """The parts that only wait to be removed, where nothing else keeps an application
    from being synchronized: they are in the cluster and what deploys it names them no
    longer. Argo CD says "OutOfSync" for as long as they are there, although everything
    it would install is installed. None where any part differs from what is wanted."""
    if (status.get("sync") or {}).get("status") != "OutOfSync":
        return []
    out = [
        part
        for part in status.get("resources") or []
        if isinstance(part, dict) and part.get("status") == "OutOfSync"
    ]
    if any(part.get("requiresPruning") is not True for part in out):
        return []
    return [f"{part.get('kind')}/{part.get('name')}" for part in out]


def installed(
    application: dict[str, Any],
    repository: str | None = None,
    tree: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """What an application of Argo CD says is installed. ``repository`` is the project's
    own (``owner/name``): images of its owner are the project's, and their tag is the
    version that runs. With its ``tree``, what only a Job carries is left out: no Job is
    what an environment runs."""
    spec = application.get("spec") or {}
    status = application.get("status") or {}
    sources = spec.get("sources") or ([spec["source"]] if spec.get("source") else [])
    sync = status.get("sync") or {}
    revisions = sync.get("revisions") or ([sync["revision"]] if sync.get("revision") else [])
    operation = status.get("operationState") or {}
    summary = status.get("summary") or {}
    ended = of_jobs(tree or {})
    images = sorted({str(i) for i in summary.get("images") or [] if i and str(i) not in ended})
    owner = (repository or "").split("/", 1)[0].lower()
    own = [image for image in images if owner and f"/{owner}/" in f"/{image.lower()}"]
    tags = own_tags(images, repository)
    version = tags[0] if len(tags) == 1 else None
    # What is not healthy, by what Argo CD says of each part: for a deployment that
    # does not come up, which part and why.
    unhealthy = [
        _part(part)
        for part in status.get("resources") or []
        if isinstance(part, dict) and (part.get("health") or {}).get("status") == "Degraded"
    ][:5]
    urls = sorted({str(url) for url in summary.get("externalURLs") or [] if url})
    hosts = sorted({host for url in urls if (host := (urlsplit(url).hostname or "").lower())})
    automated = (spec.get("syncPolicy") or {}).get("automated")
    return {
        "application": str((application.get("metadata") or {}).get("name") or ""),
        "namespace": str((spec.get("destination") or {}).get("namespace") or ""),
        "sources": [
            {
                "repository": _repository(source.get("repoURL")),
                "path": str(source.get("path") or source.get("chart") or ""),
                "target": str(source.get("targetRevision") or ""),
            }
            for source in sources
            if isinstance(source, dict)
        ],
        # The commit of what deploys it that the cluster is synchronized to.
        "revision": str(revisions[0]) if revisions else None,
        "sync": str(sync.get("status") or "Unknown"),
        # The parts that only wait to be removed, where they alone keep it OutOfSync.
        "left_over": left_over(status),
        "health": str((status.get("health") or {}).get("status") or "Unknown"),
        "synced_at": operation.get("finishedAt"),
        # A synchronization under way, or how the last one ended: Running, Succeeded,
        # Failed or Error, with what Argo CD said of it.
        "operation": str(operation.get("phase") or ""),
        "operation_said": " ".join(str(operation.get("message") or "").split())[:300],
        "unhealthy": unhealthy,
        # Whether Argo CD synchronizes by itself, or waits to be told.
        "automated": isinstance(automated, dict) and automated.get("enabled") is not False,
        "images": images,
        "own": own,
        # The one tag the project's own images carry, and the commit it names when it
        # is one. Neither where they carry different tags.
        "version": version,
        "tags": tags,
        "commit": commit_of(tags),
        "urls": urls,
        "hosts": hosts,
    }


def said(found: dict[str, Any]) -> str:
    """What is installed, in a line: for a bug's "Seen in" and a run's record."""
    name = found.get("version") or ", ".join(found.get("tags") or []) or "no image of its own"
    revision = str(found.get("revision") or "")[:8]
    return f"{found.get('application')}: {name}" + (
        f" (deployed from {revision})" if revision else ""
    )
