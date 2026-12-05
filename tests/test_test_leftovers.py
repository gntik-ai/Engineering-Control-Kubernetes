"""What test runs leave in a checkout is kept out of the way of the project's tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from engineering_control.sandbox import deliver
from engineering_control.sandbox.bench import leftovers
from engineering_control.sandbox.deliver import Command, Toolchain

REPORT = "apps/console/test-results/parity/traces/operations/error-context.md"


def _git(*arguments: str) -> None:
    subprocess.run(["git", *arguments], check=True, capture_output=True)  # noqa: S603, S607


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout as an installation and a baseline leave it."""
    repo = tmp_path / "repo"
    (repo / "apps/console/src").mkdir(parents=True)
    (repo / ".gitignore").write_text("node_modules/\ntest-results/\ndist/\n*.log\n")
    (repo / "apps/console/src/page.mjs").write_text("export const page = 1;\n")
    monkeypatch.chdir(repo)
    _git("init", "--quiet")
    _git("add", ".")
    _git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "x")
    (repo / "node_modules/left-pad").mkdir(parents=True)
    (repo / "node_modules/left-pad/index.js").write_text("module.exports = 1;\n")
    (repo / "baseline.log").write_text("what the baseline wrote\n")
    return repo


def test_what_test_runs_left_is_set_aside_for_the_tests_and_returned(
    checkout: Path, tmp_path: Path
) -> None:
    folder = str(tmp_path / ".run")
    assert leftovers.main(["known", folder]) == 0
    # Between the baseline and the tests after the change: a runner's report of a failed
    # test, a build an agent left for the bug's test, a package installed for the change,
    # and the change itself.
    (checkout / REPORT).parent.mkdir(parents=True)
    (checkout / REPORT).write_text("# Page snapshot\n```yaml\n- main\n```")
    (checkout / "apps/console/dist").mkdir()
    (checkout / "apps/console/dist/app.js").write_text("built\n")
    (checkout / "apps/console/node_modules/ws").mkdir(parents=True)
    (checkout / "apps/console/node_modules/ws/index.js").write_text("installed\n")
    (checkout / "apps/console/src/page.mjs").write_text("export const page = 2;\n")
    (checkout / "apps/console/src/page.test.mjs").write_text("// the bug's test\n")

    said = leftovers.aside(folder)
    assert "2 path(s) git ignores that were not there at the baseline" in said
    assert "apps/console/test-results" in said and "apps/console/dist" in said
    # A lint of every Markdown file finds no report now.
    assert not list(checkout.rglob("error-context.md"))
    assert not (checkout / "apps/console/dist").exists()
    # What was there at the baseline, what was installed since and the change stay.
    assert (checkout / "node_modules/left-pad/index.js").exists()
    assert (checkout / "baseline.log").exists()
    assert (checkout / "apps/console/node_modules/ws/index.js").exists()
    assert (checkout / "apps/console/src/page.test.mjs").exists()
    assert (checkout / "apps/console/src/page.mjs").read_text().endswith("2;\n")

    # The tests leave a report of their own in the same place; what was set aside returns.
    (checkout / "apps/console/test-results").mkdir()
    (checkout / "apps/console/test-results/last-run.json").write_text("{}")
    assert leftovers.back(folder) == "2 path(s) returned to the checkout."
    assert (checkout / REPORT).read_text().startswith("# Page snapshot")
    assert (checkout / "apps/console/dist/app.js").read_text() == "built\n"
    assert not (checkout / "apps/console/test-results/last-run.json").exists()
    assert not (tmp_path / ".run/aside").exists()
    assert leftovers.back(folder) == "0 path(s) returned to the checkout."


def test_a_step_that_was_stopped_and_a_run_without_a_baseline(
    checkout: Path, tmp_path: Path
) -> None:
    folder = str(tmp_path / ".run")
    (checkout / REPORT).parent.mkdir(parents=True)
    (checkout / REPORT).write_text("report\n")
    # A run whose baseline was taken before this was known: nothing is touched.
    assert "nothing is set aside" in leftovers.aside(folder)
    assert (checkout / REPORT).exists()

    leftovers.known(folder)
    (checkout / "apps/console/dist").mkdir()
    (checkout / "apps/console/dist/app.js").write_text("built\n")
    assert "1 path(s)" in leftovers.aside(folder)
    # The step is stopped before it returns anything; the next one returns it first, and
    # sets it aside again.
    assert "1 path(s)" in leftovers.aside(folder)
    leftovers.back(folder)
    assert (checkout / "apps/console/dist/app.js").exists()
    assert leftovers.aside(str(tmp_path / "other")).startswith("What git ignored")
    assert leftovers.main(["remove", folder]) == 2


def test_the_jobs_that_run_the_projects_tests_carry_the_program() -> None:
    commands = (Command(argv=("pnpm", "lint"), cwd=".", timeout=60, description=""),)
    before = deliver.tests_job(commands)
    assert [c["name"] for c in before["commands"]] == ["note", "baseline 1", "restore", "known"]
    after = deliver.tests_job(commands, after=True)
    assert [c["name"] for c in after["commands"]] == [
        "aside",
        "note",
        "test 1",
        "restore",
        "back",
    ]
    for job, word in ((before, "known"), (after, "aside"), (after, "back")):
        command = next(c for c in job["commands"] if c["name"] == word)
        assert command["argv"] == [
            "python3",
            "/workspace/.run/leftovers.py",
            word,
            "/workspace/.run",
        ]
        assert command["cwd"] == deliver.REPO and command["allow_failure"] is True
        assert job["files"] == [
            {"path": "/workspace/.run/leftovers.py", "content": deliver.leftovers_source()}
        ]
    # A project that names no tests runs nothing, and needs no program.
    assert deliver.tests_job((), after=True) == {"commands": [dict(deliver._NOTHING)]}
    toolchain = Toolchain(prepare=(), tests=commands)
    checked = deliver.verify_job("abc", toolchain)
    assert [c["name"] for c in checked["commands"]] == [
        "aside",
        "note",
        "test 1",
        "restore",
        "back",
        "secrets",
    ]
    assert checked["files"][0]["path"] == "/workspace/.run/leftovers.py"
