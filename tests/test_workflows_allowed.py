"""The administrator may let the runs of one issue change its CI workflows (17 December:
falcone-workflow #383 needed a PostgreSQL service in .github/workflows/ci.yml, which no
run could change). Nothing else under .github/ is opened, and no other issue."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

from engineering_control.dashboard.repository import DashboardRepository
from engineering_control.db.models import BacklogItem
from engineering_control.engine import prompts
from engineering_control.github_app import ChangedFile, _writing
from engineering_control.sandbox import deliver
from engineering_control.sandbox.runs import item_facts
from tests.test_dashboard_backlog import _by_number, _post, github  # noqa: F401
from tests.test_github_app import GitHub, _app, _console

CI = ".github/workflows/ci.yml"


def test_an_issue_the_administrator_allowed_may_change_its_workflows_and_nothing_else(
    tmp_path: Path,
    github: GitHub,  # noqa: F811
) -> None:
    client = _console(tmp_path, _app(tmp_path, github))
    try:
        _post(client, "projects/falcone/backlog/sync")
        items = _by_number(client, project="falcone")
        one, other = UUID(items[1]["id"]), UUID(items[2]["id"])
        allowed = _post(client, f"items/{one}/workflows", allowed=True)
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["facts"]["workflows_allowed"]["by"] == "administrator"
        sessions = DashboardRepository(f"sqlite+pysqlite:///{tmp_path / 'web.db'}").sessions
        with sessions() as db:
            assert item_facts(db.get(BacklogItem, one))["workflows"] is True
            assert "workflows" not in item_facts(db.get(BacklogItem, other))
        taken = _post(client, f"items/{one}/workflows", allowed=False)
        assert taken.status_code == 200 and "workflows_allowed" not in taken.json()["facts"]
        with sessions() as db:
            assert "workflows" not in item_facts(db.get(BacklogItem, one))
    finally:
        client.close()


def test_the_run_is_told_checked_and_given_a_token_that_may_write_workflows() -> None:
    paths = [CI, ".github/CODEOWNERS", "AGENTS.md", "src/app.ts"]
    assert deliver.protected_paths(paths) == [".github/CODEOWNERS", CI, "AGENTS.md"]
    assert deliver.protected_paths(paths, workflows=True) == [".github/CODEOWNERS", "AGENTS.md"]

    plain, allowed = deliver.Toolchain(), deliver.Toolchain(workflows=True)
    assert "Never change files under .github/," in deliver.rules(plain)
    told = deliver.rules(allowed)
    assert "let this issue change the CI workflows" in told
    assert "Never change other files under .github/" in told
    assert prompts._review_blocker({"toolchain": plain}) == prompts._REVIEW_BLOCKER
    assert "no blocker" in prompts._review_blocker({"toolchain": allowed})

    base = {"contents": "write"}
    code = [ChangedFile("src/app.ts", "100644", b"")]
    workflow = [ChangedFile(CI, "100644", b"")]
    assert _writing(base, code) == base
    assert _writing(base, workflow) == {**base, "workflows": "write"}
    assert _writing(base, code, True) == {**base, "workflows": "write"}


def test_the_task_reads_the_word_from_the_run(monkeypatch: Any) -> None:
    from engineering_control.engine.tasks import Context

    class Work:
        run_data: dict[str, Any] = {"item": {"workflows": True}, "toolchain": {}}

    ctx = Context.__new__(Context)
    object.__setattr__(ctx, "item", Work())
    assert ctx.workflows_allowed() and ctx.toolchain().workflows
    Work.run_data = {"item": {}, "toolchain": {}}
    assert not ctx.workflows_allowed() and not ctx.toolchain().workflows


def test_a_run_started_before_the_word_has_it_when_taken_up_again(
    tmp_path: Path,
    github: GitHub,  # noqa: F811
) -> None:
    # 17 December: #81 was let change its workflows after its repair failed at them. Taken
    # up again, the repair was still told it might not: the run had been started before.
    from engineering_control.db.models import SandboxRun

    client = _console(tmp_path, _app(tmp_path, github))
    try:
        _post(client, "projects/falcone/backlog/sync")
        one = UUID(_by_number(client, project="falcone")[1]["id"])
        sessions = DashboardRepository(f"sqlite+pysqlite:///{tmp_path / 'web.db'}").sessions
        with sessions.begin() as db:
            runs = {
                state: SandboxRun(
                    kind="deliver",
                    state=state,
                    title=f"a run that {state}",
                    item_id=one,
                    cancel_requested=False,
                    data={"item": {"labels": ["enhancement"]}},
                )
                for state in ("failed", "running", "succeeded")
            }
            db.add_all(runs.values())
            db.flush()
            ids = {state: run.id for state, run in runs.items()}

        def told() -> dict[str, Any]:
            with sessions() as db:
                return {state: db.get(SandboxRun, ids[state]).data["item"] for state in ids}

        assert _post(client, f"items/{one}/workflows", allowed=True).status_code == 200
        now = told()
        assert now["failed"] == {"labels": ["enhancement"], "workflows": True}
        assert now["running"]["workflows"] is True
        # A run that ended is a record of what it was given: it stays as it was.
        assert "workflows" not in now["succeeded"]
        assert _post(client, f"items/{one}/workflows", allowed=False).status_code == 200
        assert all("workflows" not in item for item in told().values())
    finally:
        client.close()


def test_the_word_stands_above_a_project_rule_that_forbids_github() -> None:
    """falcone-workflow's own rule 9 said "Never edit .github/"; coming after rule 2, the
    agent obeyed it and refused #81's repair four times though the word was given."""
    own = ("Never edit .github/ (CI and release workflows).",)
    told = deliver.rules(deliver.Toolchain(workflows=True, rules=own))
    lines = told.splitlines()
    assert lines[-2].endswith(own[0])
    assert "rule 2 stands above it" in lines[-1]
    assert "stands above" not in deliver.rules(deliver.Toolchain(rules=own))
    assert "stands above" not in deliver.rules(deliver.Toolchain(workflows=True))
