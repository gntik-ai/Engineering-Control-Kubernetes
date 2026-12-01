"""Reading an application from Argo CD: what deploys an environment and what runs there.

The platform signs in to Argo CD with an account the administrator named, whose
password is sealed in the database, and asks for one application by its name. That is
all this client does: it reads. It starts no synchronization and changes nothing.

``installed`` turns what Argo CD answers into what the platform keeps: the revision the
application is synchronized to, the images that run, which of them are the project's own
and what version their tags say, and the addresses the application answers on.
"""

from __future__ import annotations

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

    async def application(self, name: str) -> dict[str, Any]:
        """One application as Argo CD describes it."""
        if not NAME.fullmatch(name):
            raise ArgoError("An application of Argo CD is named in small letters, digits and -")
        for attempt in (1, 2):
            token = await self._token()
            try:
                async with self._client() as client:
                    response = await client.get(
                        f"/api/v1/applications/{name}",
                        headers={"Authorization": f"Bearer {token}"},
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
                # Argo CD answers both ways for an application the account cannot see.
                raise ArgoError(
                    f"Argo CD has no application {name} that the account {self.username} can read."
                )
            if response.status_code != 200:
                raise ArgoError(f"Argo CD answered with {response.status_code} for {name}.")
            try:
                found = response.json()
            except ValueError as error:
                raise ArgoError("Argo CD's answer could not be read.") from error
            if not isinstance(found, dict) or "spec" not in found:
                raise ArgoError("Argo CD's answer names no application.")
            return found
        raise ArgoError("Argo CD ended the session twice.")


def _repository(url: Any) -> str:
    """``owner/name`` for a repository on GitHub, or the address as it is."""
    text = str(url or "").strip()
    found = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", text)
    return found.group(1) if found else text


def installed(application: dict[str, Any], repository: str | None = None) -> dict[str, Any]:
    """What an application of Argo CD says is installed. ``repository`` is the project's
    own (``owner/name``): images of its owner are the project's, and their tag is the
    version that runs."""
    spec = application.get("spec") or {}
    status = application.get("status") or {}
    sources = spec.get("sources") or ([spec["source"]] if spec.get("source") else [])
    sync = status.get("sync") or {}
    revisions = sync.get("revisions") or ([sync["revision"]] if sync.get("revision") else [])
    operation = status.get("operationState") or {}
    summary = status.get("summary") or {}
    images = sorted({str(image) for image in summary.get("images") or [] if image})
    owner = (repository or "").split("/", 1)[0].lower()
    own = [image for image in images if owner and f"/{owner}/" in f"/{image.lower()}"]
    tags = sorted({image.rsplit(":", 1)[1] for image in own if ":" in image.rsplit("/", 1)[-1]})
    version = tags[0] if len(tags) == 1 else None
    commit = _COMMIT.fullmatch(version) if version else None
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
        "health": str((status.get("health") or {}).get("status") or "Unknown"),
        "synced_at": operation.get("finishedAt"),
        # Whether Argo CD synchronizes by itself, or waits to be told.
        "automated": isinstance(automated, dict) and automated.get("enabled") is not False,
        "images": images,
        "own": own,
        # The one tag the project's own images carry, and the commit it names when it
        # is one. Neither where they carry different tags.
        "version": version,
        "tags": tags,
        "commit": commit.group(1) if commit else None,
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
