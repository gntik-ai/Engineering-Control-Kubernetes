"""The clone of a run is tried again when its connection breaks: the real command, with a
git and a sleep of its own on the path."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from engineering_control.sandbox import deliver

SHA = "a" * 40
GIT = """#!/bin/bash
case " $* " in
*" clone "*)
  echo x >> "$COUNT"
  [ -e repo ] && { echo "destination path 'repo' already exists" >&2; exit 128; }
  mkdir repo
  if [ "$(wc -l < "$COUNT")" -le "$BROKEN" ]; then echo "fatal: early EOF" >&2; exit 128; fi ;;
*" rev-parse "*) echo "$SHA" ;;
esac
"""


@pytest.mark.parametrize(
    ("broken", "code", "clones"),
    [(0, 0, 1), (2, 0, 3), (9, 1, deliver.CLONE_TRIES)],
)
def test_a_broken_clone_is_tried_again_from_an_empty_folder(
    tmp_path: Path, broken: int, code: int, clones: int
) -> None:
    job = deliver.prepare_job(
        repository="acme/shop",
        base_branch="main",
        branch="engineering-control/1",
        authorization="Basic x",
        toolchain=deliver.Toolchain(),
    )
    checkout = job["commands"][0]
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in (("git", GIT), ("sleep", "#!/bin/bash\n")):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(stat.S_IRWXU)
    work = tmp_path / "work"
    work.mkdir()
    count = tmp_path / "count"
    done = subprocess.run(  # noqa: S603 - the command the platform makes
        checkout["argv"],
        cwd=work,
        env={
            **checkout["env"],
            "RUN_DIR": str(tmp_path / "run"),
            "CACHE": str(tmp_path / "cache"),
            "PATH": f"{bin_}:{os.environ['PATH']}",
            "COUNT": str(count),
            "BROKEN": str(broken),
            "SHA": SHA,
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == code, done.stderr
    assert len(count.read_text().splitlines()) == clones
    if code == 0:
        assert done.stdout.strip().splitlines()[-1] == SHA
    else:
        assert "early EOF" in done.stderr
