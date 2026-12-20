# ruff: noqa: S603, S607 - fixed git and bash commands on a temporary repository
"""A reader of a change (a reviewer, an auditor, a verifier) may move the checkout while it
looks: what goes on after it is the commit it was asked to read, on the branch it was on."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from engineering_control.sandbox import deliver


def _git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *arguments], capture_output=True, text=True, check=True
    ).stdout.strip()


def _run(repo: Path, script: str, pin: Path) -> None:
    subprocess.run(
        ["bash", "-euc", script],
        cwd=repo,
        env={"PIN": str(pin), "PATH": "/usr/bin:/bin"},
        check=True,
    )


@pytest.fixture
def change(tmp_path: Path) -> tuple[Path, str, str, Path]:
    """A checkout on a branch with one commit of change on top of its base."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.org")
    _git(repo, "config", "user.name", "t")
    (repo / "matrix.json").write_text('{"windowStart": "2027-01-01"}\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "work")
    (repo / "matrix.json").write_text('{"windowStart": "2026-12-28"}\n')
    _git(repo, "commit", "-q", "-am", "change")
    head = _git(repo, "rev-parse", "HEAD")
    return repo, base, head, tmp_path / ".run" / "reader-pin"


def test_a_reader_is_noted_first_and_restored_last() -> None:
    names = [c["name"] for c in deliver.review_job("claude", 1, "read it")["commands"]]
    assert names[0] == "pin" and names[-1] == "restore" and "agent" in names


def test_a_checkout_of_the_base_by_the_reader_is_undone(
    change: tuple[Path, str, str, Path],
) -> None:
    repo, base, head, pin = change
    _run(repo, deliver.PIN_CHECKOUT, pin)
    # What the reviewer of falcone-serverless #519 ran to compare with main.
    _git(repo, "checkout", "-q", base, "--")
    assert _git(repo, "rev-parse", "HEAD") == base
    _run(repo, deliver.RESTORE_CHECKOUT, pin)
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "symbolic-ref", "-q", "HEAD") == "refs/heads/work"
    assert _git(repo, "diff", "--name-only", base, "HEAD") == "matrix.json"


def test_edits_commits_and_new_files_of_the_reader_are_thrown_away(
    change: tuple[Path, str, str, Path],
) -> None:
    repo, _base, head, pin = change
    _run(repo, deliver.PIN_CHECKOUT, pin)
    (repo / "matrix.json").write_text("{}\n")
    _git(repo, "commit", "-q", "-am", "the reader's own")
    (repo / "matrix.json").write_text("[]\n")
    (repo / "scratch.txt").write_text("left over\n")
    _run(repo, deliver.RESTORE_CHECKOUT, pin)
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "status", "--porcelain") == ""
    assert (repo / "matrix.json").read_text() == '{"windowStart": "2026-12-28"}\n'


def test_a_detached_checkout_stays_detached_at_its_commit(
    change: tuple[Path, str, str, Path],
) -> None:
    repo, base, head, pin = change
    _git(repo, "checkout", "-q", "--detach", head)
    _run(repo, deliver.PIN_CHECKOUT, pin)
    _git(repo, "checkout", "-q", "main")
    _run(repo, deliver.RESTORE_CHECKOUT, pin)
    assert _git(repo, "rev-parse", "HEAD") == head
    assert (
        subprocess.run(
            ["git", "-C", str(repo), "symbolic-ref", "-q", "HEAD"], check=False
        ).returncode
        != 0
    )
    assert _git(repo, "rev-parse", "main") == base


def test_without_a_note_the_restore_keeps_what_head_holds(
    change: tuple[Path, str, str, Path],
) -> None:
    repo, _base, head, pin = change
    (repo / "matrix.json").write_text("{}\n")
    _run(repo, deliver.RESTORE_CHECKOUT, pin)
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "status", "--porcelain") == ""


def test_noting_outside_a_repository_does_not_fail(tmp_path: Path) -> None:
    pin = tmp_path / ".run" / "reader-pin"
    subprocess.run(
        ["bash", "-euc", deliver.PIN_CHECKOUT],
        cwd=tmp_path,
        env={"PIN": str(pin), "PATH": "/usr/bin:/bin", "GIT_CEILING_DIRECTORIES": str(tmp_path)},
        check=True,
        capture_output=True,
    )
    assert not pin.exists()
