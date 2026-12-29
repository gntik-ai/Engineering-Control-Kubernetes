"""What a run is given beyond the sandbox image, for that run alone.

A step can find that something it needs is not in its sandbox: the browser a project's
own Playwright drives, a database its tests talk to, the toolchain of a language the
image does not hold. The image is not changed for that.
What is missing is added while the run runs: fetched onto the run's own volume by a step
of its own, or started beside every later step as a service, and the step that lacked it
is taken again.

Everything here is fixed and asks no model. What can be added by itself is a short list
(:data:`CATALOGUE`), each entry with the commands that add it, what the later steps are
given, and the words by which a step shows that it lacks it. Anything else is commands
somebody wrote, which run the same way and only on the administrator's word.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Final

from engineering_control.sandbox.deliver import MAX_COMMANDS, REPO, TOOLS, commands_of
from engineering_control.sandbox.pods import HOME, OUT_OF_MEMORY, TMP, WORKSPACE

# Where what is added lives: on the run's volume, so that every later step finds it.
ROOT: Final = f"{WORKSPACE}/.provided"
BIN: Final = f"{ROOT}/bin"
# The command that says whether what a run was given is still on its volume.
LOOK: Final = "provided"
# The search path of the sandbox image, which what is added is put in front of.
IMAGE_PATH: Final = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
# How much one run may be given, and how long adding one thing may take.
AT_MOST: Final = 6
SECONDS: Final = 900
TASK: Final = "workspace.provide"
KEY: Final = re.compile(r"[a-z][a-z0-9-]{1,39}")
KEYS_LINE: Final = r"[a-z][a-z0-9-]{1,39}(\s*,\s*[a-z][a-z0-9-]{1,39}){0,5}"
# The name a project keeps commands of somebody's own writing under: what they say, hashed.
OWN: Final = re.compile(r"own-[0-9a-f]{8}")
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
    # The programs it brings that the image does not have: a project whose own commands
    # start one of them needs it, and that is read before anything fails.
    programs: tuple[str, ...] = ()
    # Added before the project is installed, not after: installing needs it already.
    first: bool = False
    # How much the /tmp of every later step may hold, where that is what it gives.
    tmp: str | None = None
    # Whether the project keeps it for its next runs.
    keep: bool = True
    # Only of use to an agent: a step that runs fixed commands would end the same way.
    agents_only: bool = False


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

_RUST: Final = f"{ROOT}/rust"
# The Rust toolchain by rustup, onto the run's volume: the version every
# rust-toolchain file of the repository asks for, with rustfmt and clippy, and the stable
# one where the repository's root names none. Nothing of it is fetched again in a later
# step: those may have no network.
_RUSTUP: Final = (
    "set -eu\n"
    f'export RUSTUP_HOME="{_RUST}/rustup" CARGO_HOME="{_RUST}/cargo"\n'
    'if [ ! -x "$CARGO_HOME/bin/rustup" ]; then\n'
    f'  mkdir -p "{_RUST}"\n'
    "  curl --proto '=https' --tlsv1.2 --silent --show-error --fail --location "
    f'--output "{_RUST}/rustup-init" '
    '"https://static.rust-lang.org/rustup/dist/$(uname -m)-unknown-linux-gnu/rustup-init"\n'
    f'  chmod +x "{_RUST}/rustup-init"\n'
    f'  "{_RUST}/rustup-init" -y --no-modify-path --profile minimal --default-toolchain none\n'
    f'  rm -f "{_RUST}/rustup-init"\n'
    "fi\n"
    'PATH="$CARGO_HOME/bin:$PATH"\n'
    "pinned=$(find . -maxdepth 4 \\( -name rust-toolchain.toml -o -name rust-toolchain \\) "
    "-not -path '*/target/*' -not -path '*/node_modules/*' -not -path './.git/*' "
    "| sort | head -n 12)\n"
    "if [ ! -f rust-toolchain.toml ] && [ ! -f rust-toolchain ]; then\n"
    "  rustup default stable\n"
    "  rustup component add rustfmt clippy\n"
    "fi\n"
    "for file in $pinned; do\n"
    '  ( cd "$(dirname "$file")" && rustup toolchain install '
    "&& rustup component add rustfmt clippy )\n"
    "done\n"
    "rustup show active-toolchain || true\n"
    "cargo --version\n"
)
# The Go a go.mod of the repository asks for, where it is newer than the image's: Go
# fetches its own toolchain as a module, from where modules come from, into the module
# cache on the run's volume, and uses it from there in the steps that have no network.
_GO_NEWER: Final = (
    "set -eu\n"
    "export GOTOOLCHAIN=auto\n"
    "found=0\n"
    "for file in $(find . -maxdepth 5 -name go.mod -not -path '*/node_modules/*' "
    "-not -path '*/vendor/*' -not -path './.git/*' | sort | head -n 40); do\n"
    "  found=1\n"
    '  ( cd "$(dirname "$file")" && echo "$file: $(go version)" )\n'
    "done\n"
    'if [ "$found" != 1 ]; then\n'
    '  echo "No go.mod is in the repository, so there is no Go to fetch for it." >&2\n'
    "  exit 3\n"
    "fi\n"
)

# The image holds two Pythons: the system's, which is what python3 names, and 3.12 by its
# own name. A project whose tests start python3 and need what only the newer one has is
# given 3.12 under that name, ahead of the system's, on the run's volume.
_PYTHON: Final = f"{ROOT}/python"
_PYTHON_312: Final = (
    "set -eu\n"
    f"mkdir -p {_PYTHON}/bin\n"
    f"ln -sf /usr/local/bin/python3.12 {_PYTHON}/bin/python3\n"
    f"ln -sf /usr/local/bin/python3.12 {_PYTHON}/bin/python\n"
    f"{_PYTHON}/bin/python3 --version\n"
)

# kubectl of the cluster's own version, onto the run's volume: the one file its project
# publishes, checked against the sum of that release before it is used. It signs in with
# what the sandbox was given (KUBECONFIG), where the project works in a namespace.
_KUBECTL: Final = f"{ROOT}/kubectl"
KUBECTL_VERSION: Final = "v1.36.1"
_KUBECTL_SUMS: Final = {
    "amd64": "629d3f410e09bf49b64ae7079f7f0bda1191efed311f7d37fdbab0ad5b0ec2b7",
    "arm64": "59f7ee8e477fae658447607dc3c8790ac17a1b016c01c622c12070e969e2d4e7",
}
_KUBECTL_FETCH: Final = (
    "set -eu\n"
    'case "$(uname -m)" in\n'
    f"  x86_64) arch=amd64; sum={_KUBECTL_SUMS['amd64']} ;;\n"
    f"  aarch64) arch=arm64; sum={_KUBECTL_SUMS['arm64']} ;;\n"
    '  *) echo "kubectl is not fetched for $(uname -m)." >&2; exit 3 ;;\n'
    "esac\n"
    f"mkdir -p {_KUBECTL}/bin\n"
    f'if ! echo "$sum  {_KUBECTL}/bin/kubectl" | sha256sum --check --status 2>/dev/null; then\n'
    "  curl --proto '=https' --tlsv1.2 --silent --show-error --fail --location "
    f'--output "{_KUBECTL}/bin/kubectl.part" '
    f'"https://dl.k8s.io/release/{KUBECTL_VERSION}/bin/linux/$arch/kubectl"\n'
    f'  echo "$sum  {_KUBECTL}/bin/kubectl.part" | sha256sum --check --status\n'
    f"  chmod 0755 {_KUBECTL}/bin/kubectl.part\n"
    f"  mv {_KUBECTL}/bin/kubectl.part {_KUBECTL}/bin/kubectl\n"
    "fi\n"
    f"{_KUBECTL}/bin/kubectl version --client\n"
    # Where the sandbox was given a sign-in, say at once whether the cluster answers and
    # what the account may do there: a later step that fails then has not to be guessed at.
    'if [ -n "${KUBECONFIG:-}" ] && [ -f "$KUBECONFIG" ]; then\n'
    f"  {_KUBECTL}/bin/kubectl version --request-timeout=20s "
    '|| echo "The cluster\'s API did not answer this sandbox." >&2\n'
    f'  echo "May create pods in its namespace: '
    f'$({_KUBECTL}/bin/kubectl auth can-i create pods --request-timeout=20s 2>&1 || true)"\n'
    f'  echo "May create namespaces: '
    f'$({_KUBECTL}/bin/kubectl auth can-i create namespaces --request-timeout=20s 2>&1 || true)"\n'
    "else\n"
    '  echo "This sandbox has no sign-in to a cluster (KUBECONFIG is not set)."\n'
    "fi\n"
)

# Helm, onto the run's volume: the archive of a Helm 4 release, checked against the sum
# that release publishes before anything of it is used, and its one program taken out. A
# chart is rendered and linted with it here as its project's checks render it.
_HELM: Final = f"{ROOT}/helm"
HELM_VERSION: Final = "v4.1.4"
_HELM_SUMS: Final = {
    "amd64": "70b2c30a19da4db264dfd68c8a3664e05093a361cefd89572ffb36f8abfa3d09",
    "arm64": "13d03672be289045d2ff00e4e345d61de1c6f21c1257a45955a30e8ae036d8f1",
}
_HELM_FETCH: Final = (
    "set -eu\n"
    'case "$(uname -m)" in\n'
    f"  x86_64) arch=amd64; sum={_HELM_SUMS['amd64']} ;;\n"
    f"  aarch64) arch=arm64; sum={_HELM_SUMS['arm64']} ;;\n"
    '  *) echo "Helm is not fetched for $(uname -m)." >&2; exit 3 ;;\n'
    "esac\n"
    f"mkdir -p {_HELM}/bin\n"
    f"if [ ! -x {_HELM}/bin/helm ]; then\n"
    f"  archive={_HELM}/helm.tar.gz.part\n"
    "  curl --proto '=https' --tlsv1.2 --silent --show-error --fail --location "
    '--output "$archive" '
    f'"https://get.helm.sh/helm-{HELM_VERSION}-linux-$arch.tar.gz"\n'
    '  echo "$sum  $archive" | sha256sum --check --status\n'
    f'  tar -xzf "$archive" -C {_HELM} "linux-$arch/helm"\n'
    f'  mv "{_HELM}/linux-$arch/helm" {_HELM}/bin/helm\n'
    f'  rm -rf "$archive" "{_HELM}/linux-$arch"\n'
    "fi\n"
    f"{_HELM}/bin/helm version\n"
)

# What a step's /tmp may hold once a run was given more room: a build that keeps its
# target folder there (Rust's is several gigabytes) passes what a step has otherwise.
ROOMY: Final = "12Gi"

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
        Provision(
            "rust",
            "The Rust toolchain",
            "cargo, rustc, rustfmt and clippy of the version the repository's rust-toolchain "
            "file asks for (the stable one where it names none), by rustup.",
            "Added to this sandbox for this run: the Rust toolchain (cargo, rustc, rustfmt, "
            f"clippy) under {_RUST} (CARGO_HOME and RUSTUP_HOME are set, cargo is found by "
            "name). Crates are fetched while the project is installed; do not report cargo "
            "as missing without having started it.",
            commands=(("bash", "-c", _RUSTUP),),
            env={"RUSTUP_HOME": f"{_RUST}/rustup", "CARGO_HOME": f"{_RUST}/cargo"},
            path=(f"{_RUST}/cargo/bin",),
            signs=(
                r"No such file or directory: '(cargo|rustc|rustup|rustfmt|cargo-clippy)'",
                r"\b(cargo|rustc|rustup|rustfmt): (command )?not found",
                r"/usr/bin/env: ['‘]?(cargo|rustc)['’]?: No such file or directory",
            ),
            said=(
                r"\b(cargo|rustc|rustup|the rust (toolchain|compiler)|rust toolchain)\b"
                r"[^.;\n]{0,60}\b(unavailable|not available|not installed|not found|"
                r"is missing|are missing)",
                r"\b(no|without an?|lacks an?) (installed )?(rust toolchain|cargo)\b",
            ),
            programs=("cargo", "rustc", "rustup", "rustfmt"),
            first=True,
        ),
        Provision(
            "go",
            "The Go the project asks for",
            "The Go toolchain a go.mod of the repository asks for, where it is newer than "
            "the image's, fetched by Go itself as a module.",
            "Added to this sandbox for this run: the Go version the repository's go.mod "
            "asks for (GOTOOLCHAIN is auto; the go command switches to it by itself). gofmt "
            "is still the image's.",
            commands=(("bash", "-c", _GO_NEWER),),
            env={"GOTOOLCHAIN": "auto"},
            signs=(
                r"go\.mod requires go >= \d+\.\d+[^\n]{0,40}\(running go \d+\.\d+",
                r"requires go >= \d+\.\d+[^\n]{0,80}GOTOOLCHAIN=local",
            ),
            first=True,
        ),
        Provision(
            "python312",
            "Python 3.12 as python3",
            "python3 and python are the image's Python 3.12 for every later step, ahead of "
            "the system's 3.11.",
            "Added to this sandbox for this run: python3 and python are Python 3.12 (the "
            "system's 3.11 is still /usr/bin/python3).",
            commands=(("bash", "-c", _PYTHON_312),),
            path=(f"{_PYTHON}/bin",),
            signs=(
                # tarfile's extraction filters came with 3.12 (and 3.11.4): the plainest
                # sign that a script was written for a newer python3 than the system's.
                r"TarFile\.extractall\(\) got an unexpected keyword argument 'filter'",
                r"requires a different Python: 3\.11\.\d+ not in '>=\s*3\.1[2-9]",
                r"\bPython (>=\s*)?3\.12(\+| or (newer|later|higher)) is required\b",
            ),
            said=(
                r"\bpython ?3\.12\b[^.;\n]{0,60}"
                r"\b(unavailable|not available|not installed|is missing|is required|is needed)",
            ),
        ),
        Provision(
            "kubectl",
            "kubectl",
            f"kubectl {KUBECTL_VERSION}, the cluster's own version, checked against the sum "
            "of its release.",
            f"Added to this sandbox for this run: kubectl {KUBECTL_VERSION}. It signs in "
            "with the file KUBECONFIG names, where the project was given a namespace of "
            "the cluster; without one it has no cluster to reach.",
            commands=(("bash", "-c", _KUBECTL_FETCH),),
            path=(f"{_KUBECTL}/bin",),
            signs=(
                r"No such file or directory: '(kubectl)'",
                r"\bkubectl: (command )?not found",
                r"/usr/bin/env: ['‘]?kubectl['’]?: No such file or directory",
                r"failed to (run|spawn|execute) `?kubectl`?[^\n]{0,80}No such file or directory",
            ),
            said=(
                r"\bkubectl\b[^.;\n]{0,60}\b(unavailable|not available|not installed|"
                r"not found|is missing)",
                r"\b(no|without) (installed )?kubectl\b",
            ),
            programs=("kubectl",),
        ),
        Provision(
            "helm",
            "Helm",
            f"Helm {HELM_VERSION}, checked against the sum of its release.",
            f"Added to this sandbox for this run: Helm {HELM_VERSION}. Charts can be "
            "rendered (helm template), linted and their dependencies built here; do not "
            "report Helm as missing without having run it.",
            commands=(("bash", "-c", _HELM_FETCH),),
            path=(f"{_HELM}/bin",),
            signs=(
                r"No such file or directory: '(helm)'",
                r"\bhelm: (command )?not found",
                r"/usr/bin/env: ['‘]?helm['’]?: No such file or directory",
                r"failed to (run|spawn|execute) `?helm`?[^\n]{0,80}No such file or directory",
            ),
            said=(
                r"\bhelm\b[^.;\n]{0,60}\b(unavailable|not available|not installed|"
                r"not found|is missing)",
                r"\b(no|without) (installed )?helm\b",
            ),
            programs=("helm",),
        ),
        Provision(
            "tmp-room",
            "More room for temporary files",
            f"Every later step's /tmp may hold {ROOMY} instead of {TMP}, where the cluster "
            "ends a step that writes more.",
            f"Added to this sandbox for this run: /tmp may hold {ROOMY}. An earlier step "
            f"was ended by the cluster when it had written more than {TMP} there, and its "
            "work was lost. Remove what a build left under /tmp (a target folder, a copy of "
            "the workspace) once it is no longer needed, and do not start such a build "
            "several times at once. A second full build does not fit either: try a thing out "
            "with a temporary file in the workspace itself and remove it, or have the copy "
            "build into the target folder that is already there (CARGO_TARGET_DIR).",
            tmp=ROOMY,
            # What the cluster says when it ends a pod for it. Nothing a command prints:
            # the step is gone by then, with what it had to say.
            signs=(r"Usage of EmptyDir volume \"tmp\" exceeds the limit",),
        ),
        Provision(
            "one-at-a-time",
            "The instruction to run one heavy command at a time",
            "The run's agents are told that a step was ended for its memory, and to run one "
            "heavy command at a time. The sandbox itself is not changed.",
            "An earlier step of this run was ended by the cluster because it used more memory "
            "than the sandbox has. What it changed in the checkout is still there: read git "
            "status and git diff first and go on from there. Run one heavy command at a time "
            "(a build, a complete test suite, a browser) and none in the background, and do "
            "not repeat the command that was running then: run the tests of what you change, "
            "one file at a time, and name what you left out as not run. A test runner starts "
            "as many workers as the machine has processors, not the two of this sandbox, so "
            "one command alone can use up the memory: hold it to one worker (vitest and jest "
            "--maxWorkers=1, node --test --test-concurrency=1, playwright --workers=1, pytest "
            "-n 0) and set NODE_OPTIONS=--max-old-space-size=2048 for Node.",
            signs=(re.escape(OUT_OF_MEMORY),),
            # Each run may be told once: kept, a first time would count as a second.
            keep=False,
            agents_only=True,
        ),
    )
}

# The hosts the commands of the catalogue fetch from, beyond the package registries: the
# sandbox's proxy has to let them through.
HOSTS: Final = (
    "cdn.playwright.dev",
    "playwright.download.prss.microsoft.com",
    "static.rust-lang.org",
    "dl.k8s.io",
    "cdn.dl.k8s.io",
    "get.helm.sh",
)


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


def needed(toolchain: Any) -> list[dict[str, str]]:
    """What the catalogue has that the project's own commands start and the image does not
    hold: read from the commands the project installs and tests with, before any of them
    runs. Each with the program that shows it."""
    started: list[str] = []
    said = toolchain if isinstance(toolchain, dict) else {}
    for kind in ("prepare", "tests"):
        for command in said.get(kind) or ():
            argv = command.get("argv") if isinstance(command, dict) else None
            if isinstance(argv, list) and argv:
                program = str(argv[0]).rsplit("/", 1)[-1]
                if program not in started:
                    started.append(program)
    found = []
    for provision in CATALOGUE.values():
        shown = next((name for name in started if name in provision.programs), None)
        if shown is not None:
            found.append({"key": provision.key, "title": provision.title, "sign": shown})
    return found


def stays(keys: list[str]) -> bool:
    """Whether the project keeps what is added for its next runs."""
    return all(CATALOGUE[key].keep for key in keys)


def first_of(keys: list[str]) -> list[str]:
    """The ones of these that are added before the project is installed."""
    return [key for key in keys if key in CATALOGUE and CATALOGUE[key].first]


def own_key(lines: list[str], settings: str) -> str:
    """The name a project keeps commands and settings of somebody's writing under."""
    said = json.dumps([list(lines), " ".join(settings.split())], sort_keys=True)
    return "own-" + hashlib.sha256(said.encode()).hexdigest()[:8]


def own_of(kept: Any) -> list[dict[str, Any]]:
    """The commands and settings of somebody's writing a project keeps for its runs, as
    they were written, each once. One that can no longer be read is passed over."""
    found: list[dict[str, Any]] = []
    for entry in kept if isinstance(kept, list) else ():
        if not isinstance(entry, dict) or not OWN.fullmatch(str(entry.get("key") or "")):
            continue
        lines = [str(line) for line in entry.get("commands") or []]
        settings = " ".join(str(entry.get("environment") or "").split())
        try:
            commands_of(lines)
            environment_of(settings)
        except ValueError:
            continue
        if (lines or settings) and all(entry["key"] != had["key"] for had in found):
            found.append(
                {
                    "key": str(entry["key"]),
                    "title": " ".join(str(entry.get("title") or "").split())[:80],
                    "commands": lines,
                    "environment": settings,
                    "first": bool(entry.get("first")),
                }
            )
    return found[:AT_MOST]


def own_given(data: Any) -> set[str]:
    """The commands a project keeps that the run was given already, by their names."""
    return {str(key) for entry in _provided(data) for key in entry.get("of") or []}


def own_settings(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """The settings of one step that runs those kept commands, in the order they were
    kept: as many of them as one step holds."""
    lines: list[str] = []
    settings: list[str] = []
    names: list[str] = []
    titles_: list[str] = []
    for entry in entries:
        words = str(entry.get("environment") or "").split()
        if len(lines) + len(entry["commands"]) > MAX_COMMANDS or len(settings) + len(words) > 12:
            continue
        lines += entry["commands"]
        settings += words
        names.append(entry["key"])
        if entry.get("title"):
            titles_.append(entry["title"])
    if not names:
        return {}
    return {
        **({"commands": lines} if lines else {}),
        **({"environment": " ".join(settings)} if settings else {}),
        "title": ("; ".join(titles_) or "What the project keeps for its runs")[:80],
        "kept": ", ".join(names),
    }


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
                **({"tmp": provision.tmp} if provision.tmp else {}),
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
                # The commands the project keeps that these are, when they are its own.
                "of": OWN.findall(str(params.get("kept") or "")),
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
    given: dict[str, str] = {}
    before: list[str] = []
    for number, entry in enumerate(entries, start=1):
        # What the same step added before it is there for it as well: on 29 December a
        # project kept Python 3.12 and a pytest for it, one step added both, and the
        # pytest went to the image's python3, which has no pip.
        given.update(entry.get("env") or {})
        settings = {**TOOLS, **given, "PROVIDED": ROOT, "PROVIDED_BIN": BIN}
        # What it adds is found by name in its own commands too, not only from the next
        # step on: on 21 December a step's own check ran the image's python3, not the one
        # it had just put in $PROVIDED_BIN, and failed.
        folders = [str(folder) for folder in entry.get("path") or []]
        before = [*folders, *(folder for folder in before if folder not in folders)]
        if before:
            settings["PATH"] = ":".join([*before, IMAGE_PATH])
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
        **({"of": list(entry["of"])} if entry.get("of") else {}),
        **({"tmp": str(entry["tmp"])} if entry.get("tmp") else {}),
        "at": step,
    }


def _provided(data: Any) -> list[dict[str, Any]]:
    found = data.get("provided") if isinstance(data, dict) else data
    return [entry for entry in found or [] if isinstance(entry, dict)]


def has(data: Any, key: str) -> bool:
    return any(entry.get("key") == key for entry in _provided(data))


def looked_for(job_: dict[str, Any], data: Any) -> dict[str, Any]:
    """The job of a step that begins a run's sandbox at its pull request, which also says
    whether what the run was given is still on its volume: the volume of a run that waits
    for GitHub may have been let go."""
    if not _provided(data):
        return job_
    look = f"if [ -d {ROOT} ]; then echo there; else echo gone; fi"
    command = {"name": LOOK, "argv": ["sh", "-c", look], "cwd": WORKSPACE, "timeout": 30}
    return {**job_, "commands": [*(job_.get("commands") or []), command]}


def anew(data: Any, commands: list[dict[str, Any]]) -> dict[str, Any]:
    """What a run is changed to whose sandbox began on a new volume: it has nothing of
    what it was given, and what that was is known, so that it is given it again. On 29
    December a repair of a pull request was to install a Rust project with the toolchain
    its first sandbox had been given: the run said it had it, and cargo was not there."""
    had = _provided(data)
    look = next((c for c in commands if c.get("name") == LOOK), None)
    if not had or look is None or str(look.get("stdout") or "").strip() != "gone":
        return {}
    return {"provided": [], "provided_before": had}


def before(data: Any) -> list[dict[str, Any]]:
    """What the run was given before its sandbox began anew."""
    return _provided(data.get("provided_before") if isinstance(data, dict) else None)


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


# What a login shell reads in the step's own home after the system's profile, which puts
# the image's search path back: bash reads the first, other shells the second.
LOGIN_FILES: Final = (".bash_profile", ".profile")


def _folders(path: str) -> list[str]:
    return [folder for folder in path.removesuffix(IMAGE_PATH).split(":") if folder]


def _with(given: dict[str, str], own: dict[str, str]) -> dict[str, str]:
    """A command's settings over what the run was given: its own stand, and a search path
    of its own goes first without hiding the folders given before."""
    merged = {**given, **own}
    if "PATH" in own and "PATH" in given and own["PATH"].endswith(IMAGE_PATH):
        first = _folders(own["PATH"])
        first += [folder for folder in _folders(given["PATH"]) if folder not in first]
        merged["PATH"] = ":".join([*first, IMAGE_PATH])
    return merged


def equip(job_: dict[str, Any], data: Any) -> dict[str, Any]:
    """The job of a step with what the run was given: a command's own settings stand.

    A client that starts its commands in a login shell (Codex does) would lose the folders
    put in front of the search path, since the system's profile sets the path anew: cargo
    was there and "not found". The step's home therefore says the same once more.
    """
    given = environment(data)
    if not given:
        return job_
    equipped = {
        **job_,
        "commands": [
            {**command, "env": _with(given, command.get("env") or {})}
            for command in job_.get("commands") or []
        ],
    }
    first = given.get("PATH", "").removesuffix(IMAGE_PATH).rstrip(":")
    if first:
        line = f'export PATH="{first}:$PATH"\n'
        equipped["files"] = [
            *(job_.get("files") or []),
            *({"path": f"{HOME}/{name}", "content": line} for name in LOGIN_FILES),
        ]
    return equipped


def services(data: Any) -> list[dict[str, Any]]:
    """What is started beside a step of the run, each service once."""
    found: dict[str, dict[str, Any]] = {}
    for entry in _provided(data):
        service = entry.get("service")
        if isinstance(service, dict) and service.get("name") and service.get("image"):
            found.setdefault(str(service["name"]), service)
    return list(found.values())


def _gibibytes(size: Any) -> int:
    found = re.fullmatch(r"(\d{1,3})Gi", str(size or ""))
    return int(found.group(1)) if found else 0


def room(data: Any) -> str | None:
    """How much the /tmp of a step of the run may hold, where the run was given more
    than a step has otherwise: the most of what it was given."""
    most = max((_gibibytes(entry.get("tmp")) for entry in _provided(data)), default=0)
    return f"{most}Gi" if most > _gibibytes(TMP) else None


def first_shown(detail: Any, data: Any) -> dict[str, Any] | None:
    """What a run that failed is given first as it is taken up again, where nobody named
    anything: what the way its step failed shows that its sandbox lacks, of what the
    platform adds by itself and the run was not given yet. As the settings of the task
    that adds it; the project keeps it."""
    found = [lack["key"] for lack in lacks(shown=str(detail or "")) if not has(data, lack["key"])]
    if not found or len(_provided(data)) + len(found) > AT_MOST:
        return None
    return {"add": ", ".join(found), "keep": stays(found)}


def told(data: Any) -> list[str]:
    """What the run's agents are told about what it was given."""
    return [str(entry["told"]) for entry in _provided(data) if entry.get("told")]


def failed_of(entries: list[dict[str, Any]], name: Any) -> str:
    """Which of what was asked for could not be added, by the name of the command that
    failed, and that nothing asked for with it was added either: the step adds all of
    it or none."""
    found = re.fullmatch(r"provide (\d+)\.\d+", str(name or ""))
    number = int(found.group(1)) if found else 0
    if not 1 <= number <= len(entries):
        return f"{titles(entries)} could not be added to the sandbox"
    said = f"{entries[number - 1].get('title')} could not be added to the sandbox"
    others = [entry for index, entry in enumerate(entries, start=1) if index != number]
    if others:
        said += f", and so nothing asked for with it was ({titles(others)})"
    return said


def titles(entries: list[dict[str, Any]]) -> str:
    names = [str(entry.get("title")) for entry in entries]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"
