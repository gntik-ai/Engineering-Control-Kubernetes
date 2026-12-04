"""What a run is given beyond the sandbox image, for that run alone.

A step can find that something it needs is not in its sandbox: the browser a project's
own Playwright drives, a database its tests talk to. The image is not changed for that.
What is missing is added while the run runs: fetched onto the run's own volume by a step
of its own, or started beside every later step as a service, and the step that lacked it
is taken again.

Everything here is fixed and asks no model. What can be added by itself is a short list
(:data:`CATALOGUE`), each entry with the commands that add it, what the later steps are
given, and the words by which a step shows that it lacks it. Anything else is commands
somebody wrote, which run the same way and only on the administrator's word.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Final

from engineering_control.sandbox.deliver import REPO, TOOLS, commands_of
from engineering_control.sandbox.pods import WORKSPACE

# Where what is added lives: on the run's volume, so that every later step finds it.
ROOT: Final = f"{WORKSPACE}/.provided"
BIN: Final = f"{ROOT}/bin"
# The search path of the sandbox image, which what is added is put in front of.
IMAGE_PATH: Final = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
# How much one run may be given, and how long adding one thing may take.
AT_MOST: Final = 6
SECONDS: Final = 900
TASK: Final = "workspace.provide"
KEY: Final = re.compile(r"[a-z][a-z0-9-]{1,39}")
KEYS_LINE: Final = r"[a-z][a-z0-9-]{1,39}(\s*,\s*[a-z][a-z0-9-]{1,39}){0,5}"
_NAME: Final = re.compile(r"[A-Z][A-Z0-9_]{0,60}")
ENVIRONMENT_LINE: Final = r"[A-Z][A-Z0-9_]{0,60}=\S{0,300}(\s+[A-Z][A-Z0-9_]{0,60}=\S{0,300}){0,11}"
# Names a run's own settings may not take: the way out, the home, the search path, what
# the platform's tools and the subscriptions' clients read.
_KEPT_NAMES: Final = frozenset({*TOOLS, "HOME", "PATH", "USER", "SHELL", "NODE_PATH", "IFS"})
_KEPT_STARTS: Final = (
    "SANDBOX_",
    "BENCH_",
    "LD_",
    "GIT_",
    "CODEX_",
    "CLAUDE_",
    "ANTHROPIC_",
    "OPENAI_",
    "NODE_OPTIONS",
    "BASH_",
)


# What a step's input holds that is the platform's own note of it, not what it was given.
NOTED: Final = ("round", "seen", "each", "loops", "went", "prompt", "model", "notes", "chose")


class Unknown(ValueError):
    """What is asked for cannot be added as it is written."""


@dataclass(frozen=True)
class Service:
    """Something started beside every later step of the run, and stopped with it. It
    is empty at every start: nothing of it outlives the step."""

    name: str
    image: str
    port: int
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    # The folders it has to write to: its own, and gone with the step.
    writable: tuple[str, ...] = ()
    cpu: str = "1"
    memory: str = "1Gi"

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "image": self.image,
            "port": self.port,
            "args": list(self.args),
            "env": dict(self.env),
            "writable": list(self.writable),
            "cpu": self.cpu,
            "memory": self.memory,
        }


@dataclass(frozen=True)
class Provision:
    key: str
    title: str
    # What the run has once it is added, as a sentence for the run's page.
    adds: str
    # What the run's agents are told from then on.
    told: str
    # The commands that add it, each run without a shell in the repository's folder with
    # the network open to the proxy's list. They write under ROOT and nowhere else.
    commands: tuple[tuple[str, ...], ...] = ()
    # What every later step is given.
    env: dict[str, str] = field(default_factory=dict)
    path: tuple[str, ...] = ()
    service: Service | None = None
    # How a tool's own output shows that it is missing.
    signs: tuple[str, ...] = ()
    # How an agent says so in its own words, when it could not do its task.
    said: tuple[str, ...] = ()


_BROWSERS: Final = f"{ROOT}/ms-playwright"
# The project's own Playwright, wherever its packages keep it, fetches the browser of its
# own version: a browser of another version is of no use to it.
_PLAYWRIGHT_CHROMIUM: Final = (
    "set -eu\n"
    "found=0\n"
    f"for bin in $(find {REPO} -maxdepth 7 \\( -type f -o -type l \\) "
    "-path '*/node_modules/.bin/playwright' -not -path '*/node_modules/*/node_modules/*' "
    "2>/dev/null | sort); do\n"
    "  found=1\n"
    '  echo "Playwright at $bin: $("$bin" --version)"\n'
    '  "$bin" install chromium\n'
    "done\n"
    'if [ "$found" != 1 ]; then\n'
    '  echo "No Playwright is installed in the repository, so there is no browser to add." >&2\n'
    "  exit 3\n"
    "fi\n"
)

CATALOGUE: Final[dict[str, Provision]] = {
    provision.key: provision
    for provision in (
        Provision(
            "playwright-chromium",
            "Playwright's Chromium",
            "The Chromium that the project's own Playwright drives, of the version each "
            "Playwright in the repository asks for.",
            "Added to this sandbox for this run: the Chromium of the project's own "
            f"Playwright, under {_BROWSERS} (PLAYWRIGHT_BROWSERS_PATH is set). The "
            "project's browser tests can be run here; do not report the browser as "
            "missing without having tried to launch it.",
            commands=(("bash", "-c", _PLAYWRIGHT_CHROMIUM),),
            env={"PLAYWRIGHT_BROWSERS_PATH": _BROWSERS},
            signs=(
                r"Executable doesn't exist at \S*(ms-playwright|chrom)",
                r"browserType\.launch: Executable doesn't exist",
                r"Please run the following command to download new browsers",
                r"npx playwright install",
            ),
            said=(
                r"\b(chromium|chrome|playwright'?s? browsers?|the browser|browsers?)\b"
                r"[^.;\n]{0,60}\b(unavailable|not available|not installed|"
                r"is missing|are missing|cannot be launched|could not be launched)",
                r"\b(no|without an?|lacks an?) (installed )?"
                r"(chromium|playwright browser|browser)\b",
                r"\bms-playwright\b",
            ),
        ),
        Provision(
            "postgres",
            "PostgreSQL",
            "A PostgreSQL 16 beside every later step, empty at each start, on 127.0.0.1:5432.",
            "Added to this sandbox for this run: a PostgreSQL 16 on 127.0.0.1:5432 (user "
            "postgres, password sandbox, database postgres; PGHOST, PGPORT, PGUSER, "
            "PGPASSWORD, PGDATABASE and DATABASE_URL are set). It starts empty in every "
            "step: create what a test needs in the step that needs it.",
            env={
                "PGHOST": "127.0.0.1",
                "PGPORT": "5432",
                "PGUSER": "postgres",
                "PGPASSWORD": "sandbox",
                "PGDATABASE": "postgres",
                "DATABASE_URL": "postgresql://postgres:sandbox@127.0.0.1:5432/postgres",
            },
            service=Service(
                "postgres",
                "postgres:16",
                5432,
                env={"POSTGRES_PASSWORD": "sandbox", "PGDATA": "/var/lib/postgresql/data/db"},
                writable=("/var/lib/postgresql/data", "/var/run/postgresql", "/tmp"),  # noqa: S108
            ),
            signs=(
                r"ECONNREFUSED (127\.0\.0\.1|::1|localhost):5432\b",
                r"connection to server at \"(localhost|127\.0\.0\.1)\"[^\n]{0,80}port 5432 failed",
                r"could not connect to server[^\n]{0,200}\b5432\b",
            ),
            said=(
                r"\b(postgres(ql)?|a database server)\b[^.;\n]{0,60}"
                r"\b(unavailable|not available|not running|not installed|is missing)",
            ),
        ),
        Provision(
            "redis",
            "Redis",
            "A Redis 7 beside every later step, empty at each start, on 127.0.0.1:6379.",
            "Added to this sandbox for this run: a Redis 7 on 127.0.0.1:6379 (REDIS_URL is "
            "set). It starts empty in every step.",
            env={"REDIS_URL": "redis://127.0.0.1:6379", "REDIS_HOST": "127.0.0.1"},
            service=Service(
                "redis",
                "redis:7",
                6379,
                args=("redis-server", "--save", "", "--appendonly", "no", "--dir", "/data"),
                writable=("/data",),
                memory="512Mi",
            ),
            signs=(r"ECONNREFUSED (127\.0\.0\.1|::1|localhost):6379\b",),
            said=(
                r"\bredis\b[^.;\n]{0,60}"
                r"\b(unavailable|not available|not running|not installed|is missing)",
            ),
        ),
    )
}

# The hosts the commands of the catalogue fetch from, beyond the package registries: the
# sandbox's proxy has to let them through.
HOSTS: Final = ("cdn.playwright.dev", "playwright.download.prss.microsoft.com")


def _matches(patterns: tuple[str, ...], text: str) -> str | None:
    for pattern in patterns:
        found = re.search(pattern, text, flags=re.IGNORECASE)
        if found is not None:
            return " ".join(found.group(0).split())[:200]
    return None


def lacks(*, said: str = "", shown: str = "") -> list[dict[str, str]]:
    """What the catalogue can add that a step shows it lacks: ``said`` is what an agent
    answered when it could not do its task, ``shown`` what commands that failed printed.
    Each with the words that show it."""
    found = []
    for provision in CATALOGUE.values():
        sign = (_matches(provision.signs, shown) if shown else None) or (
            _matches((*provision.signs, *provision.said), said) if said else None
        )
        if sign is not None:
            found.append({"key": provision.key, "title": provision.title, "sign": sign})
    return found


# How an agent says that it left tests out, where its answer does not list them as skipped.
_NOT_RUN: Final = re.compile(
    r"\b(skipp(ed|ing)|not run|did not run|didn't run|could not run|couldn't run|"
    r"unable to run|cannot run|can't run|were not executed|was not executed|not executed|"
    r"left to (the )?(ci|pipeline)|ci (runs|will run|covers))\b",
    re.IGNORECASE,
)
# The texts of an agent's answer that say what it did and what it left.
_SAYS: Final = ("summary", "blocked_reason", "risk", "report", "notes")


def passed_over(answer: Any) -> list[dict[str, str]]:
    """What the catalogue can add that an agent, having done its task, says it left
    tests out for: it lists tests as skipped, or says that it did not run them, and
    names the lack in its own words. Each with the words that show it."""
    if not isinstance(answer, dict):
        return []
    skipped = [
        str(test.get("command") or "")
        for test in answer.get("tests") or []
        if isinstance(test, dict) and str(test.get("status") or "").upper() == "SKIPPED"
    ]
    said = " ".join(str(answer.get(key) or "") for key in _SAYS)
    if not skipped and _NOT_RUN.search(said) is None:
        return []
    return lacks(said=f"{said} {' '.join(skipped)}")


def additions_of(kept: Any) -> list[str]:
    """The entries of the catalogue a project keeps for its runs, each once, in the
    order they were kept. What the catalogue no longer has is passed over."""
    keys: list[str] = []
    for entry in kept if isinstance(kept, list) else ():
        key = str(entry.get("key") if isinstance(entry, dict) else entry or "")
        if key in CATALOGUE and key not in keys:
            keys.append(key)
    return keys[:AT_MOST]


def keys_of(line: Any) -> list[str]:
    """The entries of the catalogue a setting names, each once, in the order named."""
    keys: list[str] = []
    for word in str(line or "").replace(",", " ").split():
        if word not in CATALOGUE:
            known = ", ".join(sorted(CATALOGUE))
            raise Unknown(f"{word} is not something the platform adds by itself: {known}")
        if word not in keys:
            keys.append(word)
    return keys


def environment_of(line: Any) -> dict[str, str]:
    """The settings a line of NAME=value words gives the later steps."""
    given: dict[str, str] = {}
    for word in str(line or "").split():
        name, sep, value = word.partition("=")
        if not sep or not _NAME.fullmatch(name):
            raise Unknown(f"{word[:60]} is not a setting written as NAME=value")
        if name in _KEPT_NAMES or name.startswith(_KEPT_STARTS) or name.lower().endswith("_proxy"):
            raise Unknown(f"{name} is the platform's own to set")
        given[name] = value[:300]
    return given


def wanted(params: dict[str, Any]) -> list[dict[str, Any]]:
    """What a task that adds to the sandbox is asked for, as entries to add: the ones of
    the catalogue it names, then what it writes itself."""
    entries: list[dict[str, Any]] = []
    for key in keys_of(params.get("add")):
        provision = CATALOGUE[key]
        entries.append(
            {
                "key": key,
                "title": provision.title,
                "adds": provision.adds,
                "told": provision.told,
                "commands": [list(argv) for argv in provision.commands],
                "env": dict(provision.env),
                "path": list(provision.path),
                "service": provision.service.as_dict() if provision.service else None,
                "own": False,
            }
        )
    lines = params.get("commands")
    own = commands_of(lines) if isinstance(lines, list) and lines else ()
    given = environment_of(params.get("environment"))
    if own or given:
        title = " ".join(str(params.get("title") or "").split())[:80] or "What this run was given"
        told = f"Added to this sandbox for this run: {title}."
        if given:
            told += f" Set for every step: {', '.join(sorted(given))}."
        if own:
            told += f" Programs put under {BIN} are found by name."
        entries.append(
            {
                "key": "own",
                "title": title,
                "adds": title,
                "told": told,
                "commands": [list(command.argv) for command in own],
                "env": given,
                "path": [BIN] if own else [],
                "service": None,
                "own": True,
            }
        )
    if not entries:
        raise Unknown("The task names nothing to add")
    if len(entries) > AT_MOST:
        raise Unknown(f"A step adds at most {AT_MOST} things")
    return entries


def job(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """What the sandbox of the step that adds them runs: every command in the
    repository's folder, the first that fails ends it."""
    commands: list[dict[str, Any]] = [
        {"name": "provide folder", "argv": ["mkdir", "-p", BIN], "cwd": WORKSPACE, "timeout": 30}
    ]
    for number, entry in enumerate(entries, start=1):
        settings = {**TOOLS, **(entry.get("env") or {}), "PROVIDED": ROOT, "PROVIDED_BIN": BIN}
        for index, argv in enumerate(entry.get("commands") or [], start=1):
            commands.append(
                {
                    "name": f"provide {number}.{index}",
                    "argv": list(argv),
                    "cwd": REPO,
                    "env": settings,
                    "timeout": SECONDS,
                    "echo": 60_000,
                }
            )
    return {"commands": commands}


def kept(entry: dict[str, Any], *, step: str | None) -> dict[str, Any]:
    """What the run keeps of something it was given: what later steps need of it."""
    return {
        "key": str(entry.get("key")),
        "title": str(entry.get("title")),
        "adds": str(entry.get("adds") or entry.get("title")),
        "told": str(entry.get("told") or ""),
        "env": dict(entry.get("env") or {}),
        "path": list(entry.get("path") or []),
        "service": entry.get("service") or None,
        "own": bool(entry.get("own")),
        "at": step,
    }


def _provided(data: Any) -> list[dict[str, Any]]:
    found = data.get("provided") if isinstance(data, dict) else data
    return [entry for entry in found or [] if isinstance(entry, dict)]


def has(data: Any, key: str) -> bool:
    return any(entry.get("key") == key for entry in _provided(data))


def environment(data: Any) -> dict[str, str]:
    """What every step of the run is given, from everything it was given so far."""
    given: dict[str, str] = {}
    first: list[str] = []
    for entry in _provided(data):
        given.update({str(k): str(v) for k, v in (entry.get("env") or {}).items()})
        first += [str(folder) for folder in entry.get("path") or [] if str(folder) not in first]
    if first:
        given["PATH"] = ":".join([*first, IMAGE_PATH])
    return given


def equip(job_: dict[str, Any], data: Any) -> dict[str, Any]:
    """The job of a step with what the run was given: a command's own settings stand."""
    given = environment(data)
    if not given:
        return job_
    return {
        **job_,
        "commands": [
            {**command, "env": {**given, **(command.get("env") or {})}}
            for command in job_.get("commands") or []
        ],
    }


def services(data: Any) -> list[dict[str, Any]]:
    """What is started beside a step of the run, each service once."""
    found: dict[str, dict[str, Any]] = {}
    for entry in _provided(data):
        service = entry.get("service")
        if isinstance(service, dict) and service.get("name") and service.get("image"):
            found.setdefault(str(service["name"]), service)
    return list(found.values())


def told(data: Any) -> list[str]:
    """What the run's agents are told about what it was given."""
    return [str(entry["told"]) for entry in _provided(data) if entry.get("told")]


def titles(entries: list[dict[str, Any]]) -> str:
    names = [str(entry.get("title")) for entry in entries]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"
