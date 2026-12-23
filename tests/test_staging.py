"""A project's staging: the platform signs in to Argo CD with a sealed password, reads
what the named application says is installed, and a task of a flow keeps it for the run
and fills a bug's "Seen in" from it. Nothing in Argo CD is changed."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select

from engineering_control import argo
from engineering_control.db.models import (
    ArgoConnection,
    BacklogItem,
    BugRecord,
    ProjectEnvironment,
    ProjectRecord,
)
from engineering_control.engine import validate
from engineering_control.engine.bench_tasks import BENCH
from engineering_control.engine.catalogue import TASKS
from engineering_control.engine.document import FORMAT, parse
from tests.test_bug_section import post
from tests.test_dashboard_web import _authenticated_client

P = "falcone"
SERVER = "https://argocd.example.com"
PASSWORD = "the argo password"  # noqa: S105 - a made-up one
REVISION = "a7f1d7b17f68028d628def2401b912eaab944575"


def application(owner: str, tag: str = "sha-eabbbb0") -> dict[str, Any]:
    """An application as Argo CD describes it, with what the platform reads of it."""
    return {
        "metadata": {"name": "shop-staging"},
        "spec": {
            "project": "default",
            "destination": {"namespace": "shop-staging"},
            "source": {
                "repoURL": "https://github.com/example/shop-charts.git",
                "path": "charts/shop",
                "targetRevision": "main",
            },
            "syncPolicy": {"automated": {"enabled": False}},
        },
        "status": {
            "sync": {"status": "Synced", "revision": REVISION},
            "health": {"status": "Healthy"},
            "operationState": {"phase": "Succeeded", "finishedAt": "2026-11-20T23:04:22Z"},
            "summary": {
                "images": [
                    "docker.io/library/postgres:16.14-alpine",
                    f"ghcr.io/{owner}/shop-api:{tag}",
                    f"ghcr.io/{owner}/shop-console:{tag}",
                ],
                "externalURLs": [
                    "https://shop.example.com/",
                    "https://api.shop.example.com/v1",
                    "https://iam.shop.example.com/realms",
                ],
            },
        },
    }


class Argo:
    """A made-up Argo CD: it takes one sign-in and answers for one application."""

    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.tag = "sha-eabbbb0"
        self.gone = False
        self.expired = False
        self.calls: list[str] = []
        self.tokens = 0
        self.more: list[str] = []
        self.pods: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/api/v1/session":
            said = json.loads(request.content)
            if (said["username"], said["password"]) != ("admin", PASSWORD):
                return httpx.Response(401, json={"error": "Invalid username or password"})
            self.tokens += 1
            return httpx.Response(200, json={"token": f"session-{self.tokens}"})
        assert request.method == "GET", "the platform only reads"
        if request.headers["Authorization"] != f"Bearer session-{self.tokens}" or self.expired:
            self.expired = False
            return httpx.Response(401, json={"error": "token is expired"})
        if self.pods and request.url.path == "/api/v1/applications/shop-staging/resource-tree":
            return httpx.Response(200, json={"nodes": self.pods})
        if self.gone or request.url.path != "/api/v1/applications/shop-staging":
            return httpx.Response(403, json={"error": "permission denied"})
        answer = application(self.owner, self.tag)
        answer["status"]["summary"]["images"] += self.more
        return httpx.Response(200, json=answer)


def ready(tmp_path: Path) -> tuple[Any, Any, Argo]:
    client, repo = _authenticated_client(tmp_path)
    with repo.sessions() as db:
        repository = db.scalars(select(ProjectRecord).where(ProjectRecord.name == P)).one()
    fake = Argo(str(repository.source_repository).split("/")[0])
    repo.staging.key = b"k" * 32
    repo.staging.transport = httpx.MockTransport(fake)
    argo._SESSIONS.clear()
    return client, repo, fake


def shown(client: Any) -> dict[str, Any]:
    found = client.get(f"/api/dashboard/projects/{P}/staging")
    assert found.status_code == 200, found.text
    return found.json()  # type: ignore[no-any-return]


def connect(client: Any, password: str = PASSWORD) -> Any:
    token = client.get("/api/dashboard/session").json()["csrf_token"]
    return client.post(
        "/api/dashboard/argo",
        json={"csrf_token": token, "server": SERVER, "username": "admin", "password": password},
    )


def test_what_argo_cd_says_is_read_into_what_is_installed() -> None:
    found = argo.installed(application("Example"), "example/shop")
    assert (found["application"], found["namespace"]) == ("shop-staging", "shop-staging")
    assert found["sources"] == [
        {"repository": "example/shop-charts", "path": "charts/shop", "target": "main"}
    ]
    assert (found["revision"], found["sync"], found["health"]) == (REVISION, "Synced", "Healthy")
    # The images of the project's owner are its own; their one tag is the version, and
    # the commit it names.
    assert found["own"] == [
        "ghcr.io/Example/shop-api:sha-eabbbb0",
        "ghcr.io/Example/shop-console:sha-eabbbb0",
    ]
    assert (found["version"], found["commit"], found["automated"]) == (
        "sha-eabbbb0",
        "eabbbb0",
        False,
    )
    assert found["hosts"] == ["api.shop.example.com", "iam.shop.example.com", "shop.example.com"]
    assert argo.said(found) == "shop-staging: sha-eabbbb0 (deployed from a7f1d7b1)"
    # Own images that carry different tags say no one version.
    mixed = application("example")
    mixed["status"]["summary"]["images"][1] = "ghcr.io/example/shop-api:1.4.0"
    other = argo.installed(mixed, "example/shop")
    assert other["version"] is None and other["tags"] == ["1.4.0", "sha-eabbbb0"]
    assert argo.installed(application("example", "v2"), "example/shop")["commit"] is None
    assert argo.installed({"spec": {}}, None)["images"] == []


def test_the_version_an_ended_job_ran_is_not_what_staging_runs(tmp_path: Path) -> None:
    client, repo, fake = ready(tmp_path)
    assert connect(client).status_code == 200
    token = client.get("/api/dashboard/session").json()["csrf_token"]
    named = client.post(
        f"/api/dashboard/projects/{P}/staging",
        json={"csrf_token": token, "application": "shop-staging"},
    )
    assert named.status_code == 200, named.text
    api, old = (
        f"ghcr.io/{fake.owner}/shop-api:sha-eabbbb0",
        f"ghcr.io/{fake.owner}/proof:sha-0ddba11",
    )

    def pod(owner: str, *images: str) -> dict[str, Any]:
        return {"kind": "Pod", "parentRefs": [{"kind": owner, "name": "x"}], "images": [*images]}

    # A proof that ended left its pod, with the version it ran.
    fake.more = [old]
    fake.pods = [pod("ReplicaSet", api), pod("Job", old), {"kind": "Service"}]
    found = asyncio.run(repo.staging.read(P))
    assert (found["version"], found["commit"]) == ("sha-eabbbb0", "eabbbb0")
    assert old not in found["images"]
    # A service that carries it too is changing over, and so is what the tree cannot tell.
    fake.pods[0]["images"].append(old)
    assert asyncio.run(repo.staging.read(P))["tags"] == ["sha-0ddba11", "sha-eabbbb0"]
    fake.pods = []
    assert asyncio.run(repo.staging.read(P))["tags"] == ["sha-0ddba11", "sha-eabbbb0"]
    # With one version nothing more is asked.
    fake.more, fake.calls = [], []
    assert asyncio.run(repo.staging.read(P))["version"] == "sha-eabbbb0"
    assert not [call for call in fake.calls if call.endswith("/resource-tree")]


def test_the_sign_in_is_sealed_and_staging_is_read_not_typed(tmp_path: Path) -> None:
    client, repo, fake = ready(tmp_path)
    try:
        before = shown(client)
        assert before["connection"] is None and before["environment"] is None
        assert before["can_seal"] and before["unreached"] == []
        # A sign-in Argo CD refuses is not kept.
        refused = connect(client, "wrong")
        assert refused.status_code == 422 and "refused the sign-in" in refused.json()["detail"]
        assert shown(client)["connection"] is None
        made = connect(client)
        assert made.status_code == 200, made.text
        assert made.json() == {
            "server": SERVER,
            "username": "admin",
            "state": "ok",
            "detail": None,
            "checked_at": made.json()["checked_at"],
        }
        with repo.sessions() as db:
            kept = db.scalars(select(ArgoConnection)).one()
            assert PASSWORD not in kept.sealed_password and len(kept.sealed_password) > 40
        assert PASSWORD not in json.dumps(shown(client))

        # The application is named; everything else is read.
        assert post(client, P, "staging", application="Not A Name").status_code == 422
        named = post(client, P, "staging", application="shop-staging")
        assert named.status_code == 200, named.text
        environment = named.json()["environment"]
        assert (environment["application"], environment["state"]) == ("shop-staging", "read")
        installed = environment["installed"]
        assert (installed["version"], installed["revision"]) == ("sha-eabbbb0", REVISION)
        assert len(installed["own"]) == 2 and installed["sync"] == "Synced"
        # What Argo CD says of its addresses is offered; a sandbox reaches none of them
        # until the administrator says where the application runs.
        assert named.json()["unreached"] == installed["hosts"] and len(installed["hosts"]) == 3
        assert (
            post(
                client,
                P,
                "application",
                url="https://shop.example.com/",
                hosts=["api.shop.example.com"],
                username="",
                password="",
            ).status_code
            == 200
        )
        assert shown(client)["unreached"] == ["iam.shop.example.com"]

        # Read again on the administrator's word: a new version is seen, and a session
        # that ended is opened again without their doing.
        fake.tag, fake.expired = "sha-1234567", True
        again = post(client, P, "staging/read")
        assert again.status_code == 200, again.text
        assert again.json()["environment"]["installed"]["commit"] == "1234567"
        # The refused try got no session: one to connect, one when the first had ended.
        assert fake.tokens == 2
        assert all(call.startswith(("POST /api/v1/session", "GET ")) for call in fake.calls)

        # An application that cannot be read says why, and what was read before stays.
        fake.gone = True
        failed = post(client, P, "staging/read")
        assert (
            failed.status_code == 409 and "no application shop-staging" in failed.json()["detail"]
        )
        after = shown(client)
        assert (after["environment"]["state"], after["connection"]["state"]) == ("failed", "failed")
        assert after["environment"]["installed"]["commit"] == "1234567"

        # Forgotten, nothing can be read; taken away, the project has no staging.
        token = client.get("/api/dashboard/session").json()["csrf_token"]
        forgot = client.post("/api/dashboard/argo/forget", json={"csrf_token": token})
        assert forgot.status_code == 200 and shown(client)["connection"] is None
        assert "no sign-in to Argo CD" in post(client, P, "staging/read").json()["detail"]
        assert post(client, P, "staging", application="").json()["environment"] is None
        with repo.sessions() as db:
            assert db.scalars(select(ProjectEnvironment)).all() == []
    finally:
        client.close()


def test_a_task_keeps_what_is_installed_and_says_where_a_bug_was_seen(tmp_path: Path) -> None:
    client, repo, fake = ready(tmp_path)
    try:
        kind = TASKS["staging.version"]
        assert (kind.where, kind.outcomes, kind.produces) == (
            "bench",
            ("read", "unknown"),
            ("staging",),
        )
        assert not (kind.account or kind.writes or kind.publishes or kind.application)
        with repo.sessions.begin() as db:
            project = db.scalars(select(ProjectRecord).where(ProjectRecord.name == P)).one()
            bug = BacklogItem(
                project_id=project.id,
                title="Checkout fails",
                source="github",
                state="accepted",
                issue_number=901,
                issue_labels=["bug"],
            )
            other = BacklogItem(
                project_id=project.id,
                title="Dark mode",
                source="github",
                state="accepted",
                issue_number=902,
                issue_labels=["enhancement"],
            )
            db.add_all([bug, other])
            db.flush()
            bug_id, other_id = bug.id, other.id

        def ctx(item: UUID, dry: bool = False, reached: str = "https://shop.example.com/") -> Any:
            return SimpleNamespace(
                services=SimpleNamespace(
                    staging=repo.staging, runs=SimpleNamespace(item_of=lambda _run: item)
                ),
                data={"project": P, **({"application": {"url": reached}} if reached else {})},
                item=SimpleNamespace(run_id=item),
                dry=dry,
            )

        task = BENCH["staging.version"]
        plan = asyncio.run(task.plan(ctx(bug_id), None))
        assert plan.bench and plan.job["commands"][0]["argv"] == ["true"]
        # No staging is named: the flow goes on by the other outcome, with the reason.
        none = asyncio.run(task.conclude(ctx(bug_id), [], ""))
        assert none.outcome == "unknown" and "has no staging" in none.detail
        assert connect(client).status_code == 200
        assert post(client, P, "staging", application="shop-staging").status_code == 200

        # Read, but nobody said where the application answers: no step could look at
        # it, so the flow goes on as for a project with no staging, and says why.
        unreached = asyncio.run(task.conclude(ctx(bug_id, reached=""), [], ""))
        assert unreached.outcome == "unknown" and "where its application answers" in (
            unreached.detail
        )
        read = asyncio.run(task.conclude(ctx(bug_id), [], ""))
        assert (read.outcome, read.detail) == (
            "read",
            "shop-staging: sha-eabbbb0 (deployed from a7f1d7b1)",
        )
        assert read.data["staging"]["commit"] == "eabbbb0" and read.output["seen_in"] is True
        assert "images" not in read.data["staging"], "the run keeps what it needs"
        with repo.sessions() as db:
            record = db.scalars(select(BugRecord).where(BugRecord.item_id == bug_id)).one()
            assert record.seen_in == "shop-staging: sha-eabbbb0 (deployed from a7f1d7b1)"
        # What somebody said already is not written over, and an item that is no bug
        # is not said to have been seen anywhere.
        fake.tag = "sha-1234567"
        assert asyncio.run(task.conclude(ctx(bug_id), [], "")).output["seen_in"] is False
        assert asyncio.run(task.conclude(ctx(other_id), [], "")).output["seen_in"] is False
        with repo.sessions() as db:
            assert db.scalars(select(BugRecord.seen_in)).all() == [record.seen_in]
        # Argo CD does not answer for it any more: unknown, with what it said.
        fake.gone = True
        lost = asyncio.run(task.conclude(ctx(bug_id), [], ""))
        assert lost.outcome == "unknown" and "can read" in lost.detail

        # A flow can ask for it before anything else.
        flow = {
            "format": FORMAT,
            "key": "look-at-staging",
            "name": "Look at staging",
            "summary": "What is installed.",
            "start": "prepare",
            "tasks": [
                {"id": "prepare", "task": "workspace.clone", "next": {"ok": "installed"}},
                {"id": "installed", "task": "staging.version"},
            ],
        }
        assert validate.problems(parse(flow)) == []
    finally:
        client.close()


def test_letting_the_platform_synchronize_staging_asks_for_the_password(tmp_path: Path) -> None:
    from tests.test_dashboard_web import PASSWORD as ADMIN

    client, _repo, fake = ready(tmp_path)
    try:
        # A project with no staging has nothing to synchronize.
        none = post(client, P, "staging/syncs", allowed=True, current_password=ADMIN)
        assert none.status_code in (404, 409, 422), none.text
        assert connect(client).status_code == 200
        named = post(client, P, "staging", application="shop-staging")
        assert named.status_code == 200 and named.json()["environment"]["syncs"] is False
        # It lets the platform change what runs there: not without the password.
        assert post(client, P, "staging/syncs", allowed=True).status_code == 422
        wrong = post(client, P, "staging/syncs", allowed=True, current_password=ADMIN[::-1])
        assert wrong.status_code == 403
        assert shown(client)["environment"]["syncs"] is False
        said = post(client, P, "staging/syncs", allowed=True, current_password=ADMIN)
        assert said.status_code == 200 and said.json()["environment"]["syncs"] is True
        assert shown(client)["environment"]["syncs"] is True
        back = post(client, P, "staging/syncs", allowed=False, current_password=ADMIN)
        assert back.json()["environment"]["syncs"] is False
        # Setting it synchronizes nothing.
        assert not [call for call in fake.calls if call.endswith("/sync")]
    finally:
        client.close()
