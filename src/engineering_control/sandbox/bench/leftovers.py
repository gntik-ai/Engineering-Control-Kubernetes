"""What test runs left in a checkout, kept out of the way while the project's tests are
compared with before.

Run inside a sandbox, in the checkout: ``leftovers.py known|aside|back <folder>``.

A run's tests are run twice: before anything is changed, and after the change, "under the
same conditions". Between the two an agent runs tests of its own, and so does the
platform, and the runners leave reports, traces and caches that git ignores. A check of
the project that reads the whole tree (a lint of every Markdown file) then fails on a
runner's report, which GitHub never sees: a failure the change did not cause.

``known`` writes down what git ignores once the baseline has run. ``aside`` moves what
git ignores and was not there then out of the checkout, and ``back`` returns it, so that
a step after the tests finds what the step before them left (what an agent built for the
bug's test). What an installation makes is never moved: a change may need what was
installed for it.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # noqa: S404 - git, in the sandbox the checkout lives in
import sys

# Folders an installation fills. One that is new since the baseline was installed for the
# change, and its tests need it.
INSTALLED = frozenset(
    {
        "node_modules",
        ".pnpm-store",
        ".yarn",
        "bower_components",
        ".venv",
        "venv",
        "site-packages",
        "vendor",
        "target",
        ".gradle",
        ".m2",
        ".bundle",
        "Pods",
    }
)
KNOWN = "ignored-at-baseline"
MOVED = "aside.list"
ASIDE = "aside"


def ignored() -> list[str]:
    """What git ignores in the checkout, a wholly ignored folder as one name."""
    said = subprocess.run(  # noqa: S603
        ["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],  # noqa: S607
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8", "surrogateescape")
    return sorted({path.rstrip("/") for path in said.split("\0") if path.rstrip("/")})


def _listed(path: str) -> list[str] | None:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as handle:
            return [line for line in handle.read().split("\0") if line]
    except OSError:
        return None


def _write(path: str, names: list[str]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", errors="surrogateescape") as handle:
        handle.write("\0".join(names))


def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.lexists(path):
        os.remove(path)


def known(folder: str) -> str:
    names = ignored()
    _write(os.path.join(folder, KNOWN), names)
    return f"{len(names)} path(s) git ignores are there once the baseline has run."


def back(folder: str) -> str:
    """Return what was set aside. What the tests made in its place meanwhile goes."""
    moved = _listed(os.path.join(folder, MOVED)) or []
    returned = 0
    for name in moved:
        kept = os.path.join(folder, ASIDE, name)
        if not os.path.lexists(kept):
            continue
        _remove(name)
        os.makedirs(os.path.dirname(name) or ".", exist_ok=True)
        shutil.move(kept, name)
        returned += 1
    shutil.rmtree(os.path.join(folder, ASIDE), ignore_errors=True)
    _remove(os.path.join(folder, MOVED))
    return f"{returned} path(s) returned to the checkout."


def aside(folder: str) -> str:
    # What a step that was stopped left aside comes back first.
    back(folder)
    before = _listed(os.path.join(folder, KNOWN))
    if before is None:
        return "What git ignored at the baseline is not known: nothing is set aside."
    there = set(before)
    new = [
        name
        for name in ignored()
        if name not in there and not INSTALLED.intersection(name.split("/"))
    ]
    moved: list[str] = []
    for name in new:
        kept = os.path.join(folder, ASIDE, name)
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        try:
            shutil.move(name, kept)
        except OSError:
            continue
        moved.append(name)
        # Written at each move: a step stopped half-way leaves a list that is true.
        _write(os.path.join(folder, MOVED), moved)
    if not moved:
        return "Nothing git ignores is new since the baseline."
    return (
        f"Set aside for the tests, and returned after them: {len(moved)} path(s) git "
        "ignores that were not there at the baseline: " + ", ".join(moved[:20])
    )[:3000]


def main(arguments: list[str]) -> int:
    actions = {"known": known, "aside": aside, "back": back}
    if len(arguments) != 2 or arguments[0] not in actions:
        print("usage: leftovers.py known|aside|back <folder>", file=sys.stderr)
        return 2
    print(actions[arguments[0]](arguments[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
