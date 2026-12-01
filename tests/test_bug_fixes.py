"""How a closed bug was fixed is read from GitHub's record of its issue: the commit that
closed it, or the merged pull request that names it, and the files that changed."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import numpy
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from engineering_control.dashboard import bug_fixes
from engineering_control.db.models import BacklogItem, BugFix, RecordVector
from engineering_control.github_app import GitHubApp
from tests.test_dashboard_web import _authenticated_client
from tests.test_project_coverage import seed

SHA = "a" * 40
MERGED = "c" * 40


class Hub:
    """Stands where GitHub is: the records of three closed issues."""

    def __init__(self, repository: str) -> None:
        self.repository = repository
        self.calls: list[str] = []
        self.permissions: list[dict[str, str]] = []
        self.refuse: set[int] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, repo = request.url.path, f"/repos/{self.repository}"
        self.calls.append(f"{request.method} {path}")
        if path.endswith("/access_tokens"):
            import json

            self.permissions.append(json.loads(request.content)["permissions"])
            return httpx.Response(201, json={"token": "t", "expires_at": "2099-01-01T00:00:00Z"})
        if path == "/installation/token":
            return httpx.Response(204)
        other = {"issue": {"number": 7, "title": "Elsewhere", "pull_request": {"merged_at": "x"}}}
        if path == f"{repo}/issues/41/timeline":
            # Closed by a commit: the commit says what changed.
            return httpx.Response(
                200,
                json=[
                    {"event": "labeled"},
                    {"event": "closed", "created_at": "2026-10-01T10:00:00Z", "commit_id": SHA},
                ],
            )
        if path == f"{repo}/commits/{SHA}":
            return httpx.Response(
                200,
                json={
                    "commit": {"message": "Refuse an expired cookie\n\nFixes #41"},
                    "files": [
                        {"filename": "src/auth/session.ts", "status": "modified", "additions": 9},
                        {"filename": "docs/auth.md", "status": "modified", "deletions": 2},
                        {"filename": "src/auth/old.ts", "status": "removed"},
                    ],
                },
            )
        if path == f"{repo}/issues/42/timeline":
            # Closed by hand; two merged pull requests of the repository name it, one
            # after it was closed, and one of another repository.
            merged = lambda number, at: {  # noqa: E731
                "event": "cross-referenced",
                "source": {
                    "issue": {
                        "number": number,
                        "title": f"Pull request {number}",
                        "pull_request": {"merged_at": at},
                        "repository": {"full_name": self.repository},
                    }
                },
            }
            return httpx.Response(
                200,
                json=[
                    # A pull request that named it and was closed without a merge.
                    {
                        "event": "cross-referenced",
                        "source": {
                            "issue": {
                                "number": 88,
                                "title": "A first try",
                                "state": "closed",
                                "pull_request": {"merged_at": None},
                                "repository": {"full_name": self.repository},
                            }
                        },
                    },
                    merged(90, "2026-10-02T09:00:00Z"),
                    {"event": "cross-referenced", "source": {**other, "type": "issue"}}
                    | {"source": {"issue": {**other["issue"], "repository": {"full_name": "o/x"}}}},
                    {"event": "closed", "created_at": "2026-10-02T10:00:00Z", "commit_id": None},
                    merged(95, "2026-10-09T09:00:00Z"),
                ],
            )
        if path == f"{repo}/pulls/90":
            return httpx.Response(200, json={"number": 90, "merge_commit_sha": MERGED})
        if path == f"{repo}/pulls/90/files":
            return httpx.Response(
                200, json=[{"filename": "src/executor/retry.ts", "status": "modified"}]
            )
        if path == f"{repo}/issues/43/timeline":
            # Closed by hand, and nothing names it.
            return httpx.Response(200, json=[{"event": "closed", "created_at": "2026-10-03"}])
        if path == f"{repo}/issues/45/timeline":
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(404, json={"message": "Not Found"})


def github(tmp_path: Path, hub: Hub) -> GitHubApp:
    key = tmp_path / "app.pem"
    key.write_bytes(
        rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    key.chmod(0o600)
    return GitHubApp(
        app_id=1, installation_id=2, private_key_file=key, transport=httpx.MockTransport(hub)
    )


def closed_bugs(repo: Any, *numbers: int) -> dict[int, Any]:
    """Make these issues closed bugs, and say where each stands as a text."""
    keys = {}
    with repo.sessions.begin() as db:
        for place, number in enumerate(numbers):
            item = db.scalars(select(BacklogItem).where(BacklogItem.issue_number == number)).one()
            item.title, item.issue_state = f"bug: failure number {number}", "closed"
            keys[number] = item.id
            vector = numpy.zeros(8, dtype=numpy.float32)
            # All close to one another; the earlier in the list, the closer to the rest.
            vector[0], vector[1] = 0.9, 0.4 - 0.1 * place
            db.add(
                RecordVector(
                    project_id=item.project_id,
                    kind="bug",
                    record_id=item.id,
                    model="test-embedding",
                    digest="d",
                    vector=vector.tobytes(),
                )
            )
    return keys


def test_what_fixed_a_closed_bug_is_read_from_the_record_of_its_issue(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        data = seed(repo)
        keys = closed_bugs(repo, 41, 42, 43, 45)
        with repo.sessions() as db:
            repository = db.get_one(BacklogItem, keys[41]).repository
        hub = Hub(repository)
        app = github(tmp_path, hub)
        fixes = repo.bug_fixes
        assert len(fixes.due(10)) == 4

        async def read() -> int:
            try:
                return await fixes.read(app, 10)
            finally:
                await app.aclose()

        assert asyncio.run(read()) == 4
        # Read with a token that may read and nothing else.
        assert all(set(p.values()) == {"read"} for p in hub.permissions)
        assert not any(
            call.startswith(("POST /repos", "PATCH", "PUT", "DELETE /repos")) for call in hub.calls
        )
        with repo.sessions() as db:
            found = bug_fixes.of(db, list(keys.values()))
            assert bug_fixes.numbers(db, data["project"]) == {
                "closed": 4,
                "found": 2,
                "none": 1,
                "failed": 1,
                "left": 0,
                # Both have a commit that can be checked out, and one a pull request
                # that named it and was not taken.
                "with_commit": 2,
                "not_taken": 1,
            }
            kept = db.get_one(BugFix, keys[42])
            # The commit the merge made, the other merged pull requests, and the one
            # closed without a merge.
            assert (kept.sha, kept.more) == (
                MERGED,
                {"others": [95], "unmerged": [88], "read": 2},
            )
            assert db.get_one(BugFix, keys[41]).more == {"others": [], "unmerged": [], "read": 2}
        by_commit, by_pull = found[keys[41]], found[keys[42]]
        assert (by_commit["state"], by_commit["source"], by_commit["sha"]) == (
            "found",
            "commit",
            SHA,
        )
        assert by_commit["title"] == "Refuse an expired cookie"
        assert [f["path"] for f in by_commit["files"]] == [
            "src/auth/session.ts",
            "docs/auth.md",
            "src/auth/old.ts",
        ]
        # Of the pull requests that name it, the one merged before it was closed, of the
        # same repository.
        assert (by_pull["source"], by_pull["pull"], by_pull["title"]) == (
            "pull",
            90,
            "Pull request 90",
        )
        assert [f["path"] for f in by_pull["files"]] == ["src/executor/retry.ts"]
        assert found[keys[43]]["state"] == "none" and "names no commit" in found[keys[43]]["detail"]
        assert found[keys[45]]["state"] == "failed" and "500" in found[keys[45]]["detail"]
        # What was read is not read again; what could not be read is, after a while.
        assert fixes.due(10) == []
        with repo.sessions.begin() as db:
            db.get_one(BugFix, keys[45]).read_at -= bug_fixes.AGAIN_AFTER * 2
        assert [number for _i, _p, _r, number in fixes.due(10)] == [45]
        # A fix that was read before the commit of its merge was kept is read once more,
        # after what was never read.
        with repo.sessions.begin() as db:
            db.get_one(BugFix, keys[42]).more = None
            db.get_one(BugFix, keys[42]).sha = None
            db.delete(db.get_one(BugFix, keys[43]))
        assert [number for _i, _p, _r, number in fixes.due(10)] == [43, 45, 42]
        with repo.sessions.begin() as db:
            db.get_one(BugFix, keys[42]).more = {"others": [95], "unmerged": [88], "read": 2}
            db.get_one(BugFix, keys[42]).sha = MERGED
            db.add(
                BugFix(
                    item_id=keys[43],
                    project_id=data["project"],
                    state="none",
                    read_at=db.get_one(BugFix, keys[41]).read_at,
                )
            )

        # The fixes of the bugs most like one: the closest first, their code files only,
        # and never the bug itself.
        with repo.sessions() as db:
            like = bug_fixes.similar(db, data["project"], keys[43])
        assert [entry["number"] for entry in like] == [41, 42]
        assert like[0]["files"] == ["src/auth/session.ts"], "no document, nothing removed"
        assert like[1]["pull"] == 90 and like[0]["like"] >= bug_fixes.LIKE
        with repo.sessions() as db:
            assert [e["number"] for e in bug_fixes.similar(db, data["project"], keys[41])] == [42]
    finally:
        client.close()
