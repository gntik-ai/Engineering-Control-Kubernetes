"""What a project has installed, read from the files that deploy it.

The list of a project's services is not typed in: it is read from the repository. Three
kinds of file say what is installed, and no model is asked about any of them:

- **Helm**: every chart that is not vendored inside another. A chart of its own is
  something the project deploys; each entry of its ``dependencies`` is something it
  installs, under the name it is given there, with whether the chart's own values turn
  it on.
- **Compose**: every service of a compose file that has an image.
- **Kustomize**: every chart a ``kustomization.yaml`` pulls in.

Files of tests, examples and spikes are not read: what a test environment starts is not
what the project runs on.

Where the files are is not assumed. A project's own repository is read first, and beside
it a repository of the same owner named after it for its deployment (``-charts``,
``-helm``, ``-deploy`` and the like), or the one the administrator names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Final

import yaml

# Folders that hold no statement of what is installed.
SKIP: Final = frozenset(
    {
        "node_modules",
        "vendor",
        ".git",
        ".github",
        "test",
        "tests",
        "e2e",
        "spike",
        "spikes",
        "example",
        "examples",
        "fixtures",
        "testdata",
        "docs",
        "templates",
    }
)
COMPOSE: Final = re.compile(r"^(docker-)?compose([.-][\w.-]+)?\.ya?ml$")
# What a repository that deploys another is called after it.
SUFFIXES: Final = (
    "charts",
    "chart",
    "helm",
    "deploy",
    "deployment",
    "infra",
    "gitops",
    "k8s",
    "manifests",
)
MAX_FILES: Final = 300
# Counted up when what is read, or what a name is called, changes: a list read by
# earlier rules is read again without waiting for its day.
RULES: Final = 2
MAX_BYTES: Final = 2_000_000
# A chart with this many dependencies is an umbrella: it installs services, and is none.
UMBRELLA: Final = 3
CAMEL: Final = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


@dataclass(frozen=True)
class Found:
    """One statement that something is installed: by what name, and where it is said."""

    name: str
    source: str
    file: str
    how: str
    enabled: bool | None = None
    version: str | None = None


@dataclass
class Detected:
    """A service as it goes on a project's list, with everything that says so."""

    name: str
    kind: str
    aliases: list[str]
    evidence: list[dict[str, Any]] = field(default_factory=list)


def wanted(path: str) -> str | None:
    """Whether a file says what is installed, and by which of the three kinds."""
    parts = path.split("/")
    if any(part.lower() in SKIP for part in parts[:-1]):
        return None
    name = parts[-1]
    if name == "Chart.yaml":
        return "chart"
    if name in ("values.yaml", "values.yml"):
        return "values"
    if COMPOSE.match(name.lower()):
        return "compose"
    if name in ("kustomization.yaml", "kustomization.yml"):
        return "kustomize"
    return None


def _yaml(text: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        return None


def kebab(name: str) -> str:
    """A name as it is written in prose and in folders: ``controlPlane`` is
    ``control-plane``."""
    return re.sub(r"[\s_]+", "-", CAMEL.sub("-", name.strip())).lower().strip("-")


def _vendored(folder: str, charts: set[str]) -> bool:
    """Whether a chart lies inside another chart's ``charts`` folder."""
    return any(
        folder.startswith(other + "/charts/") for other in charts if other and other != folder
    ) or ("" in charts and folder.startswith("charts/") and folder != "")


def read(files: dict[str, str]) -> list[Found]:
    """Every statement of the files that something is installed."""
    found: list[Found] = []
    charts = {
        path.rsplit("/", 1)[0] if "/" in path else "" for path in files if wanted(path) == "chart"
    }
    for path in sorted(files):
        kind = wanted(path)
        data = _yaml(files[path]) if kind in ("chart", "compose", "kustomize") else None
        if not isinstance(data, dict):
            continue
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        if kind == "chart":
            if _vendored(folder, charts):
                continue
            chart = str(data.get("name") or folder.rsplit("/", 1)[-1] or "chart")
            given = data.get("dependencies")
            dependencies = (
                [entry for entry in given if isinstance(entry, dict)]
                if isinstance(given, list)
                else []
            )
            values = (
                _yaml(files.get(f"{folder}/values.yaml" if folder else "values.yaml", "")) or {}
            )
            for entry in dependencies:
                name = str(entry.get("alias") or entry.get("name") or "").strip()
                if not name:
                    continue
                section = values.get(name) if isinstance(values, dict) else None
                enabled = section.get("enabled") if isinstance(section, dict) else None
                found.append(
                    Found(
                        name=name,
                        source="helm",
                        file=path,
                        how=f"installed by the chart {chart}",
                        enabled=enabled if isinstance(enabled, bool) else None,
                        version=str(entry["version"]) if entry.get("version") else None,
                    )
                )
            if len(dependencies) < UMBRELLA:
                version = data.get("appVersion") or data.get("version")
                found.append(
                    Found(
                        name=chart,
                        source="helm",
                        file=path,
                        how="a chart of its own",
                        version=str(version) if version else None,
                    )
                )
        elif kind == "compose":
            services = data.get("services")
            for key, entry in services.items() if isinstance(services, dict) else []:
                image = entry.get("image") if isinstance(entry, dict) else None
                if not isinstance(image, str) or not image.strip():
                    continue
                base = image.split("@")[0].rsplit("/", 1)[-1]
                name, _colon, tag = base.partition(":")
                found.append(
                    Found(
                        name=name or str(key),
                        source="compose",
                        file=path,
                        how=f"the service {key} of a compose file",
                        version=tag or None,
                    )
                )
        else:
            pulled = data.get("helmCharts")
            for entry in pulled if isinstance(pulled, list) else []:
                if isinstance(entry, dict) and entry.get("name"):
                    found.append(
                        Found(
                            name=str(entry.get("releaseName") or entry["name"]),
                            source="kustomize",
                            file=path,
                            how="a chart pulled in by Kustomize",
                            version=str(entry["version"]) if entry.get("version") else None,
                        )
                    )
    return found


def called(plain: str, by_word: dict[str, str], own: set[str]) -> str | None:
    """The service many projects run on that a name stands for, when it does: the name
    itself is one of its words; or it is, once the project's own name is taken off
    (``falcone-knative``); or its first word is and one more follows
    (``postgresql-vector``). A longer name that only holds such a word is something of
    its own (``mongo-cdc-bridge`` is not MongoDB)."""
    if plain in by_word:
        return by_word[plain]
    tokens = [token for token in plain.split("-") if token not in own]
    rest = "-".join(tokens)
    if rest in by_word:
        return by_word[rest]
    if len(tokens) == 2 and tokens[0] in by_word:
        return by_word[tokens[0]]
    return None


def services(
    found: list[Found],
    known: dict[str, tuple[str, ...]],
    components: dict[str, str],
    repository: str,
    project: str = "",
) -> list[Detected]:
    """The statements as services: one for each name, called as it is known where it is
    one of the services many projects run on, and the project's own otherwise.
    ``components`` are the folders of the project's own code, by name."""
    by_word = {
        alias.casefold(): name for name, aliases in known.items() for alias in (name, *aliases)
    }
    own = {token for token in kebab(project).split("-") if token}
    listed: dict[str, Detected] = {}
    for entry in found:
        plain = kebab(entry.name)
        canonical = called(plain, by_word, own)
        # What carries the project's own name in front is called without it:
        # ``musematic-ui`` and ``ui`` are one.
        bare = "-".join(token for token in plain.split("-") if token not in own) or plain
        name = canonical or bare
        if not name:
            continue
        mine = listed.get(name.casefold())
        if mine is None:
            aliases = (
                [canonical, *known[canonical]]
                if canonical
                else [bare, *([bare.replace("-", " ")] if "-" in bare else [])]
            )
            # What nobody else knows by name is the project's own.
            kind = "platform" if canonical else "component"
            mine = listed[name.casefold()] = Detected(name=name, kind=kind, aliases=aliases)
        if plain.casefold() not in {alias.casefold() for alias in mine.aliases}:
            mine.aliases.append(plain)
        mine.evidence.append(
            {
                "repository": repository,
                "source": entry.source,
                "file": entry.file,
                "how": entry.how,
                "as": entry.name,
                "enabled": entry.enabled,
                "version": entry.version,
            }
        )
    return sorted(listed.values(), key=lambda entry: entry.name.casefold())


def beside(repository: str, reachable: list[str], taken: set[str]) -> list[str]:
    """The repositories that are named after this one for its deployment, among those the
    platform can read and that are no project of their own."""
    owner, _slash, name = repository.partition("/")
    wanted_names = {f"{owner}/{name}-{suffix}".casefold() for suffix in SUFFIXES}
    return sorted(
        other
        for other in reachable
        if other.casefold() in wanted_names and other.casefold() not in taken
    )
