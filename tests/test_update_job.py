"""Bringing a pull request up to date with the branch it is for, in a sandbox: the job
run for real against repositories made here, as shallow as a run's checkout is."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from engineering_control.sandbox import deliver

IDENTITY = {
    "GIT_AUTHOR_NAME": "A person",
    "GIT_AUTHOR_EMAIL": "person@example.test",
    "GIT_COMMITTER_NAME": "A person",
    "GIT_COMMITTER_EMAIL": "person@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def git(where: Path, *arguments: str) -> str:
    done = subprocess.run(  # noqa: S603 - fixed commands on repositories made here
        ["git", "-c", "protocol.file.allow=always", *arguments],  # noqa: S607
        cwd=where,
        env={**os.environ, **IDENTITY},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def commit(where: Path, files: dict[str, str | None], message: str) -> str:
    for name, text in files.items():
        if text is None:
            (where / name).unlink()
        else:
            (where / name).parent.mkdir(parents=True, exist_ok=True)
            (where / name).write_text(text)
    git(where, "add", "-A")
    git(where, "commit", "--quiet", "-m", message)
    return git(where, "rev-parse", "HEAD")


class World:
    """A repository on "GitHub" with a branch a pull request is for, the pull request's
    own branch, and a run's checkout at the pull request: one commit deep."""

    def __init__(self, tmp: Path) -> None:
        self.origin = tmp / "origin"
        self.origin.mkdir(parents=True)
        git(self.origin, "init", "--quiet", "-b", "main")
        git(self.origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.workspace = tmp / "workspace"
        (self.workspace / ".run").mkdir(parents=True)
        self.repo = self.workspace / "repo"

    def checkout(self, at: str) -> None:
        """As a run clones at its pull request: the branch one commit deep, then the
        pull request's commit by its name, one commit deep as well."""
        git(
            self.workspace,
            "clone",
            "--quiet",
            "--depth",
            "1",
            "--branch",
            "main",
            "--single-branch",
            f"file://{self.origin}",
            "repo",
        )
        git(self.repo, "fetch", "--quiet", "--depth", "1", "origin", at)
        git(self.repo, "checkout", "--quiet", "-B", "engineering-control/issue-1", "FETCH_HEAD")

    def update(self, depths: str | None = None) -> tuple[int, dict[str, Any] | None, str]:
        job = deliver.update_job({"commands": []}, base_branch="main", authorization="Basic x")
        command = job["commands"][-1]
        env = {**os.environ, **command["env"], "RUN_DIR": str(self.workspace / ".run")}
        env |= {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        env |= {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.file.allow"}
        env |= {"GIT_CONFIG_VALUE_0": "always"}
        if depths is not None:
            env["DEPTHS"] = depths
        done = subprocess.run(  # noqa: S603 - the job's own script
            command["argv"], cwd=self.repo, env=env, capture_output=True, text=True, check=False
        )
        ran = {"name": "update", "exit_code": done.returncode, "stdout": done.stdout}
        return done.returncode, deliver.update_read([ran]), done.stdout + done.stderr


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def _parted(world: World, *, mine: dict[str, str | None], theirs: dict[str, str | None]) -> str:
    """The branch and the pull request part after three commits; the pull request makes
    one commit and the branch five more. Returns the pull request's commit."""
    for number in range(3):
        commit(world.origin, {"README.md": f"line {number}\n", "app.py": "value = 1\n"}, "base")
    git(world.origin, "checkout", "--quiet", "-b", "engineering-control/issue-1")
    head = commit(world.origin, mine, "The fix")
    git(world.origin, "checkout", "--quiet", "main")
    for number in range(4):
        commit(world.origin, {f"docs/{number}.md": "text\n"}, "moved on")
    commit(world.origin, theirs, "also changed")
    return head


def test_a_branch_that_moved_on_is_merged_in_where_nothing_conflicts(world: World) -> None:
    head = _parted(world, mine={"app.py": "value = 2\n"}, theirs={"other.py": "x = 1\n"})
    world.checkout(head)
    code, read, said = world.update()
    assert code == 0, said
    assert read is not None and read["state"] == "clean", said
    onto = git(world.origin, "rev-parse", "main")
    assert read["onto"] == onto and read["conflicts"] == []
    # The checkout stands at a merge of the two, and holds what both changed.
    assert git(world.repo, "rev-parse", "HEAD") == read["head"] != head
    assert git(world.repo, "rev-parse", "HEAD^1") == head
    assert git(world.repo, "rev-parse", "HEAD^2") == onto
    assert (world.repo / "app.py").read_text() == "value = 2\n"
    assert (world.repo / "other.py").exists() and (world.repo / "docs/3.md").exists()
    # What the pull request changes on top of the branch as it is now: its own file.
    assert git(world.repo, "diff", "--name-only", onto, "HEAD") == "app.py"
    assert git(world.repo, "log", "-1", "--format=%an") == "Engineering Control"


def test_files_both_changed_are_left_with_both_sides_and_named(world: World) -> None:
    head = _parted(
        world,
        mine={"app.py": "value = 2\n", "gone.py": "a = 1\n"},
        theirs={"app.py": "value = 3\n", "fine.py": "y = 1\n"},
    )
    world.checkout(head)
    code, read, said = world.update()
    assert code == 0, said
    assert read is not None and read["state"] == "conflicts", said
    assert (read["count"], read["conflicts"]) == (1, ["app.py"])
    assert read["onto"] == git(world.origin, "rev-parse", "main")
    # Nothing is committed: the checkout stands at the pull request, in the middle of
    # the merge, and the file carries both sides.
    assert read["head"] == head == git(world.repo, "rev-parse", "HEAD")
    text = (world.repo / "app.py").read_text()
    assert "<<<<<<< " in text and "value = 2" in text and "value = 3" in text
    assert (world.repo / "fine.py").exists()
    # Resolved and committed as the platform commits an agent's work, it is a merge.
    (world.repo / "app.py").write_text("value = 5\n")
    for command in deliver.commit_commands("Bring it up to date"):
        done = subprocess.run(  # noqa: S603 - the job's own script
            command["argv"],
            cwd=world.repo,
            env={**os.environ, **command["env"], "GIT_CONFIG_GLOBAL": "/dev/null"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
    assert git(world.repo, "rev-parse", "HEAD^2") == read["onto"]
    assert git(world.repo, "diff", "--name-only", read["onto"], "HEAD").split() == [
        "app.py",
        "gone.py",
    ]


def test_what_was_written_while_resolving_is_scanned_for_secrets(
    world: World, tmp_path: Path
) -> None:
    head = _parted(world, mine={"app.py": "value = 2\n"}, theirs={"app.py": "value = 3\n"})
    world.checkout(head)
    _code, read, said = world.update()
    assert read is not None and read["state"] == "conflicts", said
    (world.repo / "app.py").write_text("value = 5\ntoken = 'written-while-resolving'\n")
    git(world.repo, "add", "-A")
    git(world.repo, "commit", "--quiet", "-m", "resolved")
    onto = read["onto"]
    # The log the scan reads does not show a merge: nothing of the resolution is in it.
    assert "written-while-resolving" not in git(world.repo, "log", "-p", f"{onto}..HEAD")
    # Scanned as a whole it is. The scanner is stood in for by one that says what it
    # was asked to read.
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "gitleaks").write_text('#!/bin/sh\nfor word in "$@"; do echo "$word"; done\n')
    (tools / "gitleaks").chmod(0o755)
    command = deliver.secrets_job(onto)["commands"][0]
    done = subprocess.run(  # noqa: S603 - the job's own script
        command["argv"],
        cwd=world.repo,
        env={
            **os.environ,
            **command["env"],
            "PATH": f"{tools}:{os.environ['PATH']}",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    asked = done.stdout.split()
    span = asked[asked.index("--log-opts") + 1]
    assert span.startswith(f"{onto}..") and asked[asked.index("--exit-code") + 1] == "23"
    shown = git(world.repo, "log", "-p", span)
    assert "written-while-resolving" in shown and "value = 5" in shown
    # And nothing of the branch's own: its files are not the change's.
    assert "docs/3.md" not in shown


def test_history_is_fetched_further_back_until_the_two_meet(world: World) -> None:
    head = _parted(world, mine={"app.py": "value = 2\n"}, theirs={"other.py": "x = 1\n"})
    world.checkout(head)
    # Five commits lie between the branch's head and where they parted: two are not
    # enough, the next depth is.
    code, read, said = world.update(depths="2 20")
    assert code == 0 and read is not None and read["state"] == "clean", said
    world2 = World(world.origin.parent / "again")
    world2.origin = world.origin
    world2.checkout(head)
    # No depth reaches it: everything is fetched then.
    code, read, said = world2.update(depths="1")
    assert code == 0 and read is not None and read["state"] == "clean", said


def test_a_pull_request_that_holds_the_branch_already_is_said_to(world: World) -> None:
    commit(world.origin, {"app.py": "value = 1\n"}, "base")
    git(world.origin, "checkout", "--quiet", "-b", "engineering-control/issue-1")
    head = commit(world.origin, {"app.py": "value = 2\n"}, "The fix")
    git(world.origin, "checkout", "--quiet", "main")
    world.checkout(head)
    code, read, said = world.update()
    assert code == 0 and read is not None, said
    assert read["state"] == "current" and read["onto"] == git(world.origin, "rev-parse", "main")


def test_what_the_sandbox_did_not_say_is_not_read() -> None:
    assert deliver.update_read([]) is None
    assert deliver.update_read([{"name": "update", "exit_code": 2, "stdout": ""}]) is None
    said = {"name": "update", "exit_code": 0, "stdout": "state clean\nonto nothing\n"}
    assert deliver.update_read([said]) is None


def test_the_scan_reads_what_is_published_and_not_what_was_taken_out_on_the_way(
    tmp_path: Path,
) -> None:
    """The change is published as one commit of its files as they are left: a file
    written and taken out again in a later commit never leaves the sandbox, and the scan
    does not stop the change for it. What stays is read."""
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", **deliver.IDENTITY}

    def run(*arguments: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed git commands on a test checkout
            ["git", *arguments],  # noqa: S607
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    run("init", "--quiet")
    (repo / "README.md").write_text("base\n")
    run("add", "-A")
    run("commit", "--quiet", "-m", "base")
    base = run("rev-parse", "HEAD")
    (repo / "copied").mkdir()
    (repo / "copied" / "taken-out.txt").write_text("written-then-taken-out\n")
    (repo / "kept.txt").write_text("stays-in-the-change\n")
    run("add", "-A")
    run("commit", "--quiet", "-m", "with a copy")
    run("rm", "--quiet", "-r", "copied")
    run("commit", "--quiet", "-m", "without the copy")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "gitleaks").write_text('#!/bin/sh\nfor word in "$@"; do echo "$word"; done\n')
    (tools / "gitleaks").chmod(0o755)
    command = deliver.secrets_job(base)["commands"][0]
    done = subprocess.run(  # noqa: S603 - the job's own script
        command["argv"],
        cwd=repo,
        env={**env, **command["env"], "PATH": f"{tools}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    asked = done.stdout.split()
    shown = run("log", "-p", asked[asked.index("--log-opts") + 1])
    assert "stays-in-the-change" in shown
    assert "written-then-taken-out" not in shown
