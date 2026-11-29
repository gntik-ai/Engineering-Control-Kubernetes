"""The services of a project, and the statement that a connected project replaces one
(S0 of docs/design/replaced-services.md).

A service is a component a project builds and deploys, or something it runs on. It is
known by the words that name it. The list is the administrator's: the platform proposes
entries from what it has read of the project (its documentation and its records, and the
folders of its code where the code was summarised), and nothing is on the list until the
administrator confirms it.

On a connection the administrator can say that the connected project replaces a service:
all of it or the capabilities named, and where the replacement stands. What that touches
is then counted and listed, by what is stated: the Epics, User Stories, Issues and bugs
that name the service, the parts of the documentation that do, the files that do, and
the Issues already tied to the replacing project. No model is asked for any of it, and
nothing is changed by it.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard.connection_records import counterpart
from engineering_control.dashboard.issue_types import bugs_with_optional_stories
from engineering_control.dashboard.kept import once
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
    active_project,
)
from engineering_control.db.models import (
    BacklogItem,
    BugRecord,
    ChoiceReview,
    CodeSummary,
    ConnectionEvent,
    ConnectionFinding,
    DocPart,
    ProjectConnection,
    ProjectDeployment,
    ProjectEpic,
    ProjectRecord,
    ProjectService,
    ProjectUserStory,
    ServiceMark,
    ServiceReplacement,
)

KINDS: Final = ("component", "platform")
STAGES: Final = {
    "planned": "Planned",
    "migrating": "Migrating",
    "frozen": "Frozen",
    "cut_over": "Cut over",
    "retired": "Retired",
}
# What each stage means for work on the old service.
ALLOWS: Final = {
    "planned": "Everything is allowed. You see what the replacement would touch.",
    "migrating": "New work on it is held. Bugs, and what is needed until it is retired, go on.",
    "frozen": "Only bugs of the severities you name go on.",
    "cut_over": "Nothing goes on. What still waits is proposed for closing.",
    "retired": "The service is gone from the list.",
}
EXTENTS: Final = ("all", "part")
# What the administrator can say one record is to a service that is being replaced.
MARKS: Final = {
    "old": "Work on the old service",
    "keep": "Needed until it is retired",
    "reword": "A capability, worded by the service",
    "new": "Part of the migration",
    "passing": "Names it in passing",
    "not": "Not about it",
    "through": "Let through this once",
}
# Who said it: the administrator, or two models that agreed where it changes nothing.
SAID_BY: Final = {"you": "You said so", "models": "Two models agreed"}
MARKED: Final = ("issues", "stories", "epics", "parts")
SEVERITIES: Final = ("critical", "high", "medium", "low")
# The bugs that still go on while a replacement is frozen, unless it says otherwise.
FROZEN_BUGS: Final = ("critical", "high")
# How a record stands to a service that is being replaced.
STANDS: Final = {
    "held": "Held",
    "goes_on": "Goes on",
    "may": "Nobody said yet",
    "none": "Not about it",
}
# Services many projects run on, each with the words that name it. A project is proposed
# one of these when its documentation or its records name it often enough.
KNOWN: Final[dict[str, tuple[str, ...]]] = {
    "Knative": ("knative", "ksvc", "serving.knative.dev", "kn service"),
    "Fission": ("fission",),
    "OpenFaaS": ("openfaas",),
    "Keycloak": ("keycloak",),
    "PostgreSQL": ("postgresql", "postgres", "cloudnativepg", "cnpg"),
    "MySQL": ("mysql", "mariadb"),
    "MongoDB": ("mongodb", "mongo"),
    "Redis": ("redis", "valkey"),
    "Kafka": ("kafka", "strimzi"),
    "RabbitMQ": ("rabbitmq",),
    "NATS": ("nats", "jetstream"),
    "MinIO": ("minio",),
    "SeaweedFS": ("seaweedfs",),
    "Vault": ("hashicorp vault", "openbao", "vault"),
    "APISIX": ("apisix",),
    "Kong": ("kong gateway", "kong"),
    "Traefik": ("traefik",),
    "Istio": ("istio",),
    "Envoy": ("envoy",),
    "Temporal": ("temporal",),
    "Argo Workflows": ("argo workflows", "argo-workflows"),
    "Argo CD": ("argo cd", "argocd"),
    "Elasticsearch": ("elasticsearch",),
    "OpenSearch": ("opensearch",),
    "ClickHouse": ("clickhouse",),
    "Neo4j": ("neo4j",),
    "Qdrant": ("qdrant",),
    "Prometheus": ("prometheus", "kube-prometheus-stack"),
    "Grafana": ("grafana",),
    "Loki": ("loki",),
    "Jaeger": ("jaeger",),
    "OpenTelemetry": ("opentelemetry", "otel collector", "otel"),
    "Harbor": ("harbor",),
    "Wasmtime": ("wasmtime",),
    "Firecracker": ("firecracker",),
    "Debezium": ("debezium",),
    "Dapr": ("dapr",),
    "Tekton": ("tekton",),
    "FerretDB": ("ferretdb",),
    "DocumentDB": ("documentdb",),
    "External Secrets": ("external secrets", "external-secrets", "eso"),
    "ClamAV": ("clamav",),
    "Promtail": ("promtail",),
    "cert-manager": ("cert-manager", "cert manager"),
}
# The folders whose own folders are components a project builds.
COMPONENT_ROOTS: Final = ("apps", "services", "packages", "charts", "cmd")
# How many parts of the documentation, or records, have to name a known service before
# it is proposed.
PROPOSE_AT: Final = 3
FRESH: Final = 300.0
PAGE: Final = 20
EXCERPT: Final = 220
ALIAS: Final = re.compile(r"^[^\x00-\x1f]{2,60}$")
_PROPOSED: dict[str, tuple[float, Any, list[dict[str, Any]]]] = {}
_REPLACED: dict[str, tuple[float, Any, set[UUID]]] = {}
_TOUCHED: dict[str, tuple[float, Any, dict[str, list[dict[str, Any]]]]] = {}

# The groups whose records the administrator can say something of.
STOOD: Final = ("old_epics", "old_stories", "old_issues", "old_bugs", "old_parts")
# The groups of what a replacement touches, in the order they are shown, with what each
# is and what is expected to become of it once the records are sorted (S2).
GROUPS: Final = {
    "old_epics": (
        "Epics that name it",
        "Work on the old service, or a capability worded by it: closed as superseded, or "
        "rewritten.",
    ),
    "old_stories": ("User Stories that name it", "The same, one level down."),
    "old_issues": (
        "Open Issues that name it",
        "What would be worked on next. Held once the replacement is migrating.",
    ),
    "old_bugs": (
        "Open bugs that name it",
        "Kept until the cut-over and fixed by their severity: the old service still runs.",
    ),
    "old_closed": ("Closed Issues that name it", "Done or dropped already. Nothing to do."),
    "tied": (
        "Open Issues already tied to the replacing project",
        "Already the migration: tagged as belonging to the new service.",
    ),
    "new_records": (
        "Records of the replacing project that name it",
        "The migration as that project has planned it so far.",
    ),
    "old_parts": (
        "Parts of the documentation that name it",
        "Marked as being replaced, and rewritten or removed at the cut-over.",
    ),
    "new_parts": (
        "Parts of the replacing project's documentation that name it",
        "What the new project says of the old service.",
    ),
    "files": (
        "Files of the code that name it",
        "Removed at retirement, by Issues written for it.",
    ),
}


def naming(aliases: list[str] | tuple[str, ...]) -> re.Pattern[str] | None:
    """What finds a service in a text: any of its names as a word of its own, whatever
    the case. A name is not found inside a longer word."""
    words = sorted({" ".join(str(alias).split()) for alias in aliases if str(alias).strip()})
    if not words:
        return None
    said = "|".join(re.escape(word).replace(r"\ ", r"[\s_-]+") for word in words)
    return re.compile(rf"(?<![A-Za-z0-9])(?:{said})(?![A-Za-z0-9])", re.IGNORECASE)


def clean_aliases(given: list[str] | None, name: str) -> list[str]:
    """The names a service is looked for by, as they are kept: its own name first."""
    found: dict[str, str] = {}
    for alias in [name, *(given or [])]:
        said = " ".join(str(alias).split())
        if not said:
            continue
        if not ALIAS.fullmatch(said):
            raise ProjectInvalid("A name a service is looked for by has 2 to 60 characters.")
        found.setdefault(said.casefold(), said)
    return list(found.values())[:20]


def _excerpt(text: str, at: re.Match[str]) -> str:
    start = max(0, at.start() - EXCERPT // 2)
    said = " ".join(text[start : at.end() + EXCERPT // 2].split())
    return ("…" if start else "") + said


def _stamps(db: Session, projects: list[UUID]) -> tuple[Any, ...]:
    found: list[Any] = []
    for model in (ProjectEpic, ProjectUserStory, BacklogItem, DocPart, CodeSummary):
        count, last = db.execute(
            select(func.count(), func.max(model.updated_at)).where(model.project_id.in_(projects))
        ).one()
        found.append((int(count), str(last)))
    return tuple(found)


def _texts(db: Session, project: UUID) -> tuple[list[str], list[str]]:
    """Every part of a project's documentation, and every record of its plan, as text."""
    parts = [
        f"{heading}\n{text}"
        for heading, text in db.execute(
            select(DocPart.heading, DocPart.text).where(
                DocPart.project_id == project, DocPart.gone_at.is_(None)
            )
        )
    ]
    records = [
        f"{title}\n{body or ''}"
        for table in (ProjectEpic, ProjectUserStory)
        for title, body in db.execute(
            select(table.title, table.description).where(
                table.project_id == project, table.archived_at.is_(None)
            )
        )
    ]
    records += [
        f"{title}\n{body or ''}"
        for title, body in db.execute(
            select(BacklogItem.title, BacklogItem.description).where(
                BacklogItem.project_id == project
            )
        )
    ]
    return parts, records


def _folders(db: Session, project: UUID) -> dict[str, str]:
    """The components a project builds, by the folders of its code: a folder directly
    under apps, services, packages, charts or cmd. From the files that were summarised."""
    found: dict[str, str] = {}
    for (path,) in db.execute(select(CodeSummary.path).where(CodeSummary.project_id == project)):
        pieces = str(path).split("/")
        if len(pieces) >= 3 and pieces[0] in COMPONENT_ROOTS:
            found.setdefault(pieces[1], f"{pieces[0]}/{pieces[1]}")
    return found


def proposals(db: Session, project: ProjectRecord) -> list[dict[str, Any]]:
    """What the platform would put on the project's list: the known services its
    documentation or its records name often, and the components its code has folders
    for. Without those already on the list or dismissed. No model is asked."""

    def work() -> list[dict[str, Any]]:
        parts, records = _texts(db, project.id)
        low_parts = [text.casefold() for text in parts]
        low_records = [text.casefold() for text in records]
        found: list[dict[str, Any]] = []
        for name, aliases in KNOWN.items():
            pattern = naming(aliases)
            if pattern is None:
                continue
            hints = [alias.casefold().split()[0] for alias in aliases]
            in_parts = sum(
                1
                for text in low_parts
                if any(hint in text for hint in hints) and pattern.search(text)
            )
            in_records = sum(
                1
                for text in low_records
                if any(hint in text for hint in hints) and pattern.search(text)
            )
            if in_parts >= PROPOSE_AT or in_records >= PROPOSE_AT:
                found.append(
                    {
                        "name": name,
                        "kind": "platform",
                        "aliases": list(aliases),
                        "paths": [],
                        "parts": in_parts,
                        "records": in_records,
                        "why": f"Named in {in_parts:,} parts of the documentation and "
                        f"{in_records:,} records.",
                    }
                )
        for name, path in sorted(_folders(db, project.id).items()):
            found.append(
                {
                    "name": name,
                    "kind": "component",
                    "aliases": [name],
                    "paths": [path],
                    "parts": 0,
                    "records": 0,
                    "why": f"The code has the folder {path}.",
                }
            )
        found.sort(key=lambda entry: (-(entry["parts"] + entry["records"]), entry["name"]))
        return found

    at = f"{id(db.get_bind())}:{project.id}"
    every = once(_PROPOSED, at, _stamps(db, [project.id]), FRESH, work, behind=True)
    have = {
        name.casefold()
        for (name,) in db.execute(
            select(ProjectService.name).where(ProjectService.project_id == project.id)
        )
    }
    return [entry for entry in every if entry["name"].casefold() not in have]


def _shown(service: ProjectService, replacement: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "id": str(service.id),
        "name": service.name,
        "kind": service.kind,
        "aliases": list(service.aliases or []),
        "paths": list(service.paths or []),
        "retired": service.retired_at is not None,
        # What says it is installed, where it was read from the files that deploy the
        # project; none for one you added.
        "found": list((service.found or {}).get("evidence") or []),
        "gone": bool((service.found or {}).get("gone")),
        "replacement": replacement,
    }


def _replaced(
    db: Session, row: ServiceReplacement, service: ProjectService, names: dict[UUID, str]
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "connection": str(row.connection_id),
        "service": {"id": str(service.id), "name": service.name},
        "in_project": names.get(service.project_id, ""),
        "by_project": names.get(row.by_project_id, ""),
        "by_service": row.by_service,
        "extent": row.extent,
        "capabilities": row.capabilities,
        "stage": row.stage,
        "says": STAGES.get(row.stage, row.stage),
        "allows": ALLOWS.get(row.stage, ""),
        "cutover_on": row.cutover_on.isoformat() if row.cutover_on else None,
        "bug_severities": list(row.bug_severities or FROZEN_BUGS),
        "note": row.note,
        "since": row.created_at.isoformat(),
    }


def _names(db: Session, keys: set[UUID]) -> dict[UUID, str]:
    if not keys:
        return {}
    return dict(
        db.execute(select(ProjectRecord.id, ProjectRecord.name).where(ProjectRecord.id.in_(keys)))
        .tuples()
        .all()
    )


def active(db: Session, project: UUID | None = None) -> list[tuple[ServiceReplacement, Any]]:
    """The replacements that stand, each with its service: of one project's services and
    of the services it replaces, or of every project."""
    query = (
        select(ServiceReplacement, ProjectService)
        .join(ProjectService, ProjectService.id == ServiceReplacement.service_id)
        .where(ServiceReplacement.withdrawn_at.is_(None))
        .order_by(ServiceReplacement.created_at)
    )
    if project is not None:
        query = query.where(
            (ProjectService.project_id == project) | (ServiceReplacement.by_project_id == project)
        )
    return [(row, service) for row, service in db.execute(query)]


def touched(db: Session, row: ServiceReplacement, service: ProjectService) -> dict[str, Any]:
    """What a replacement touches, by what is stated: every record, part of the
    documentation and file that names the old service, in the project that has it and
    in the one that replaces it, and the open Issues already tied to the replacing
    project. Each with where the name stands. No model is asked."""
    pattern = naming(service.aliases or [service.name])
    old, new = service.project_id, row.by_project_id

    def work() -> dict[str, list[dict[str, Any]]]:
        groups: dict[str, list[dict[str, Any]]] = {key: [] for key in GROUPS}
        if pattern is None:
            return groups

        def named(title: str, body: str | None) -> tuple[str, str] | None:
            in_title = pattern.search(title or "")
            if in_title:
                return "title", _excerpt(title, in_title)
            in_text = pattern.search(body or "")
            return ("text", _excerpt(body or "", in_text)) if in_text else None

        for project, mine in ((old, True), (new, False)):
            for kind, table in (("epics", ProjectEpic), ("stories", ProjectUserStory)):
                for key, title, body, closed in db.execute(
                    select(table.id, table.title, table.description, table.closed_at).where(
                        table.project_id == project, table.archived_at.is_(None)
                    )
                ):
                    found = named(title, body)
                    if found is None or (not mine and closed is not None):
                        continue
                    groups[f"old_{kind}" if mine else "new_records"].append(
                        {
                            "id": str(key),
                            "kind": kind,
                            "title": title,
                            "number": None,
                            "url": None,
                            "closed": closed is not None,
                            "where": found[0],
                            "excerpt": found[1],
                        }
                    )
            bugs = set(db.scalars(bugs_with_optional_stories(db, project)))
            for key, title, body, number, url, state in db.execute(
                select(
                    BacklogItem.id,
                    BacklogItem.title,
                    BacklogItem.description,
                    BacklogItem.issue_number,
                    BacklogItem.issue_url,
                    BacklogItem.issue_state,
                ).where(
                    BacklogItem.project_id == project,
                    BacklogItem.workspace_review.in_(("pending", "publishing", "approved")),
                )
            ):
                found = named(title, body)
                if found is None:
                    continue
                closed = state == "closed"
                if not mine and closed:
                    continue
                group = (
                    "new_records"
                    if not mine
                    else "old_closed"
                    if closed
                    else "old_bugs"
                    if key in bugs
                    else "old_issues"
                )
                groups[group].append(
                    {
                        "id": str(key),
                        "kind": "bugs" if key in bugs else "issues",
                        "title": title,
                        "number": number,
                        "url": url,
                        "closed": closed,
                        "where": found[0],
                        "excerpt": found[1],
                    }
                )
            for key, path, heading, text in db.execute(
                select(DocPart.id, DocPart.path, DocPart.heading, DocPart.text).where(
                    DocPart.project_id == project, DocPart.gone_at.is_(None)
                )
            ):
                found = named(heading, text)
                if found is not None:
                    groups["old_parts" if mine else "new_parts"].append(
                        {
                            "id": str(key),
                            "kind": "parts",
                            "title": f"{path}: {heading}",
                            "number": None,
                            "url": None,
                            "closed": False,
                            "where": found[0],
                            "excerpt": found[1],
                        }
                    )
        under = [str(path).strip("/") + "/" for path in service.paths or [] if str(path).strip()]
        for path, summary in db.execute(
            select(CodeSummary.path, CodeSummary.summary).where(CodeSummary.project_id == old)
        ):
            in_folder = any(str(path).startswith(prefix) for prefix in under)
            found = named(str(path), summary)
            if in_folder or found is not None:
                groups["files"].append(
                    {
                        "id": str(path),
                        "kind": "files",
                        "title": str(path),
                        "number": None,
                        "url": None,
                        "closed": False,
                        "where": "folder" if in_folder else found[0] if found else "text",
                        "excerpt": (found[1] if found else "") or "",
                    }
                )
        # Open Issues of the project that has the service which an approved link ties
        # to a record of the replacing project: already the migration.
        tied: dict[UUID, str] = {}
        for source_project, source_id, target_id, kind in db.execute(
            select(
                ConnectionFinding.source_project,
                ConnectionFinding.source_id,
                ConnectionFinding.target_id,
                ConnectionFinding.source_kind,
            ).where(
                ConnectionFinding.connection_id == row.connection_id,
                ConnectionFinding.status == "approved",
                ConnectionFinding.action == "link",
                ConnectionFinding.source_id.is_not(None),
                ConnectionFinding.target_id.is_not(None),
            )
        ):
            mine_id = source_id if source_project == old else target_id
            if mine_id is not None:
                tied.setdefault(mine_id, str(kind))
        if tied:
            for key, title, number, url in db.execute(
                select(
                    BacklogItem.id,
                    BacklogItem.title,
                    BacklogItem.issue_number,
                    BacklogItem.issue_url,
                ).where(
                    BacklogItem.project_id == old,
                    BacklogItem.id.in_(list(tied)),
                    BacklogItem.issue_state.is_distinct_from("closed"),
                )
            ):
                groups["tied"].append(
                    {
                        "id": str(key),
                        "kind": "issues",
                        "title": title,
                        "number": number,
                        "url": url,
                        "closed": False,
                        "where": "link",
                        "excerpt": "",
                    }
                )
        for listed in groups.values():
            listed.sort(
                key=lambda entry: (entry["where"] != "title", str(entry["title"]).casefold())
            )
        return groups

    mark = (
        _stamps(db, [old, new]),
        tuple(service.aliases or []),
        tuple(service.paths or []),
        db.scalar(
            select(func.count())
            .select_from(ConnectionFinding)
            .where(
                ConnectionFinding.connection_id == row.connection_id,
                ConnectionFinding.status == "approved",
            )
        ),
    )
    groups = once(_TOUCHED, f"{id(db.get_bind())}:{row.id}", mark, FRESH, work, behind=True)
    return {
        "groups": [
            {
                "group": key,
                "label": label,
                "expected": expected,
                "count": len(groups[key]),
                "in_title": sum(1 for entry in groups[key] if entry["where"] == "title"),
            }
            for key, (label, expected) in GROUPS.items()
        ],
        "listed": groups,
    }


def tied_to(db: Session, row: ServiceReplacement, service: ProjectService) -> set[str]:
    """The open Issues an approved link of the connection ties to the replacing project."""
    return {entry["id"] for entry in touched(db, row, service)["listed"]["tied"]}


def said_of(db: Session, replacement: UUID) -> dict[tuple[str, str], str]:
    """Who said each mark of a replacement."""
    return {
        (kind, str(record)): said_by
        for kind, record, said_by in db.execute(
            select(ServiceMark.kind, ServiceMark.record_id, ServiceMark.said_by).where(
                ServiceMark.replacement_id == replacement
            )
        )
    }


def set_mark(
    db: Session, replacement: UUID, kind: str, record: UUID, mark: str, said_by: str = "you"
) -> None:
    """Keep what one record is to the service, or take the word back with no mark."""
    known = db.scalar(
        select(ServiceMark).where(
            ServiceMark.replacement_id == replacement,
            ServiceMark.kind == kind,
            ServiceMark.record_id == record,
        )
    )
    if not mark:
        if known is not None:
            db.delete(known)
    elif known is None:
        db.add(
            ServiceMark(
                replacement_id=replacement,
                kind=kind,
                record_id=record,
                mark=mark,
                said_by=said_by,
            )
        )
    else:
        known.mark, known.said_by, known.updated_at = mark, said_by, datetime.now(UTC)


def service_reading_shown(db: Session, project: ProjectRecord) -> dict[str, Any]:
    """Where the project's services are read from, and how the last reading went."""
    row = db.scalar(select(ProjectDeployment).where(ProjectDeployment.project_id == project.id))
    return {
        "repository": row.repository if row else None,
        "state": row.state if row else "never",
        "detail": row.detail if row else None,
        "read_at": row.read_at.isoformat() if row and row.read_at else None,
        "sources": list(row.sources or []) if row else [],
        "own": project.source_repository,
    }


class Held(ProjectConflict):
    """Work on a service that is being replaced, held by the replacement's stage."""


def marks_of(db: Session, replacement: UUID) -> dict[tuple[str, str], str]:
    return {
        (kind, str(record)): mark
        for kind, record, mark in db.execute(
            select(ServiceMark.kind, ServiceMark.record_id, ServiceMark.mark).where(
                ServiceMark.replacement_id == replacement
            )
        )
    }


def stands(
    row: ServiceReplacement,
    mark: str | None,
    *,
    in_title: bool,
    in_text: bool,
    bug: bool = False,
    severity: str | None = None,
    tied: bool = False,
) -> tuple[str, str]:
    """How one record stands to a service that is being replaced, and why. It is work
    on the old service when the administrator said so, or when its title names the
    service; one that names it only in its text is nobody's until somebody says. What
    follows from that is the stage's."""
    if mark == "not":
        return "none", "You said it is not about the service."
    if mark == "passing":
        return "none", "It names the service in passing."
    if mark == "through":
        return "goes_on", "You let this one through."
    if mark == "new":
        return "goes_on", "It is part of the migration."
    if mark is None and tied:
        return "goes_on", (
            "An approved link ties it to the replacing project: it is part of the migration."
        )
    if not (mark in ("old", "keep", "reword") or in_title):
        if in_text:
            return "may", "It names the service in its text, and nobody said what it is to it."
        return "none", ""
    if row.stage == "planned":
        return "goes_on", "The replacement is planned: nothing is held yet."
    if row.stage == "migrating":
        if bug:
            return "goes_on", "A bug of a service that still runs goes on."
        if mark == "keep":
            return "goes_on", "It is needed until the service is retired."
        if mark == "reword":
            return "held", (
                "It is worded by the service: it waits to be rewritten for the capability."
            )
        return "held", "New work on the service is held while it is being replaced."
    if row.stage == "frozen":
        allowed = tuple(row.bug_severities or FROZEN_BUGS)
        if bug and severity in allowed:
            return "goes_on", f"A bug of severity {severity} goes on while the service is frozen."
        return "held", "The service is frozen: only bugs of the severities you named go on."
    if row.stage == "retired":
        return "held", "The service is retired: nothing goes on."
    return "held", "The service is cut over: nothing goes on."


def guards(
    db: Session, project: UUID
) -> list[tuple[ServiceReplacement, ProjectService, re.Pattern[str], str]]:
    """The replacements of a project's own services, each with what finds the service in
    a text and the name of the project that replaces it."""
    found = []
    standing = [
        (row, service) for row, service in active(db, project) if service.project_id == project
    ]
    names = _names(db, {row.by_project_id for row, _service in standing})
    for row, service in standing:
        pattern = naming(service.aliases or [service.name])
        if pattern is not None:
            found.append((row, service, pattern, names.get(row.by_project_id, "")))
    return found


def hold(db: Session, item: BacklogItem) -> str | None:
    """Why work on a backlog item is not started, when it is work on a service that is
    being replaced and the stage holds it. None when nothing holds it."""
    watching = guards(db, item.project_id)
    if not watching:
        return None
    bug = bool(
        db.scalar(
            select(BacklogItem.id).where(
                BacklogItem.id == item.id,
                BacklogItem.id.in_(bugs_with_optional_stories(db, item.project_id)),
            )
        )
    )
    severity = (
        db.scalar(
            select(BugRecord.severity).where(
                BugRecord.project_id == item.project_id, BugRecord.item_id == item.id
            )
        )
        if bug
        else None
    )
    text = item.description or ""
    for row, service, pattern, by in watching:
        # A finding names the files it is about: in a folder the service lives in, it is
        # about the service.
        under = [str(path).strip("/") + "/" for path in service.paths or [] if str(path).strip()]
        in_title = bool(pattern.search(item.title or "")) or any(path in text for path in under)
        mark = marks_of(db, row.id).get(("issues", str(item.id)))
        state, why = stands(
            row,
            mark,
            in_title=in_title,
            in_text=bool(pattern.search(text)),
            bug=bug,
            severity=severity,
        )
        if state == "held" and mark is None and str(item.id) in tied_to(db, row, service):
            # Already the migration: an approved link ties it to the replacing project.
            continue
        if state == "held":
            return (
                f"{service.name} is being replaced by {by}, and the replacement is "
                f"{STAGES.get(row.stage, row.stage).lower()}. {why} If this has to be done "
                "all the same, let it through on the connection's page, under “Services "
                "this connection replaces”."
            )
    return None


def names_held(db: Session, project: UUID) -> list[tuple[ServiceReplacement, re.Pattern[str]]]:
    """What finds the services of a project that are being replaced far enough for
    nothing new to be written for them: every stage after planned."""
    return [
        (row, pattern)
        for row, _service, pattern, _by in guards(db, project)
        if row.stage != "planned"
    ]


def written_for(db: Session, project: UUID, kind: str, key: UUID, title: str) -> bool:
    """Whether a run may write new records for this one: not for a record that is work
    on a service being replaced, unless the administrator said it is not."""
    for row, pattern in names_held(db, project):
        mark = marks_of(db, row.id).get((kind, str(key)))
        if mark in ("not", "through", "keep", "new", "passing"):
            continue
        if mark in ("old", "reword") or pattern.search(title or ""):
            return False
    return True


def replaced_parts(db: Session, project: UUID) -> set[UUID]:
    """The parts of a project's documentation that are about a service being replaced:
    they are counted apart, and nothing is written for them."""
    watching = names_held(db, project)
    if not watching:
        return set()

    def work() -> set[UUID]:
        found: set[UUID] = set()
        for key, heading, text in db.execute(
            select(DocPart.id, DocPart.heading, DocPart.text).where(
                DocPart.project_id == project, DocPart.gone_at.is_(None)
            )
        ):
            if any(
                pattern.search(heading or "") or pattern.search(text or "")
                for _row, pattern in watching
            ):
                found.add(key)
        return found

    mark = (
        _stamps(db, [project]),
        tuple((str(row.id), row.stage, pattern.pattern) for row, pattern in watching),
    )
    every = once(_REPLACED, f"{id(db.get_bind())}:{project}", mark, FRESH, work, behind=True)
    said_not = {
        record
        for row, _pattern in watching
        for (kind, record), mark_ in marks_of(db, row.id).items()
        if kind == "parts" and mark_ == "not"
    }
    return {key for key in every if str(key) not in said_not}


def unsaid(db: Session, project: ProjectRecord) -> list[dict[str, Any]]:
    """For each replacement of a service of the project: how many open Issues name the
    service only in their text, so that nobody said yet what they are to it."""
    found = []
    for row, service, _pattern, by in guards(db, project.id):
        if row.stage == "planned":
            # Nothing is held yet, so nothing waits for a word.
            continue
        marks = marks_of(db, row.id)
        listed = touched(db, row, service)["listed"]
        waiting = sum(
            1
            for group in ("old_issues", "old_bugs")
            for entry in listed[group]
            if entry["where"] == "text" and ("issues", entry["id"]) not in marks
        )
        if waiting:
            found.append(
                {
                    "replacement": str(row.id),
                    "connection": str(row.connection_id),
                    "service": service.name,
                    "by": by,
                    "count": waiting,
                }
            )
    return found


class Services:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def mark(self, name: str, key: UUID, kind: str, record: UUID, mark: str) -> dict[str, Any]:
        """Say what one record is to the service that is being replaced, or take the
        word back with an empty mark."""
        if kind not in MARKED:
            raise ProjectInvalid("That kind of record is not marked.")
        if mark and mark not in MARKS:
            raise ProjectInvalid("That is nothing a record can be to a service.")
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row, _service = self._standing(db, project, key)
            set_mark(db, row.id, kind, record, mark)
            if not mark:
                # A place that is taken back leaves the record with what the models
                # answered about it, waiting for a word again.
                review = db.scalar(
                    select(ChoiceReview).where(
                        ChoiceReview.project_id == project.id,
                        ChoiceReview.kind == "service_sort",
                        ChoiceReview.child_id == record,
                        ChoiceReview.state == "answered",
                    )
                )
                if review is not None and review.decision != "pending":
                    review.decision, review.decided_at = "pending", None
            return {"id": str(record), "mark": mark or None}

    # ------------------------------------------------------------------ the list

    def listing(self, name: str) -> dict[str, Any]:
        """The project's services, what the platform would add, and the replacements
        that touch the project: of its services, and by it of another's."""
        with self.sessions() as db:
            project = active_project(db, name)
            standing = active(db, project.id)
            names = _names(
                db,
                {project.id}
                | {service.project_id for _row, service in standing}
                | {row.by_project_id for row, _service in standing},
            )
            by_service = {
                service.id: _replaced(db, row, service, names) for row, service in standing
            }
            rows = db.scalars(
                select(ProjectService)
                .where(
                    ProjectService.project_id == project.id,
                    ProjectService.confirmed_at.is_not(None),
                    ProjectService.dismissed_at.is_(None),
                )
                .order_by(func.lower(ProjectService.name))
            ).all()
            return {
                "services": [_shown(row, by_service.get(row.id)) for row in rows],
                "proposed": proposals(db, project),
                "deployment": service_reading_shown(db, project),
                "replacements": list(by_service.values()),
                "kinds": list(KINDS),
                "stages": [
                    {"stage": key, "says": says, "allows": ALLOWS[key]}
                    for key, says in STAGES.items()
                ],
            }

    def _own(self, db: Session, project: ProjectRecord, key: UUID) -> ProjectService:
        service = db.get(ProjectService, key)
        if service is None or service.project_id != project.id:
            raise ProjectNotFound(str(key))
        return service

    def add(
        self,
        name: str,
        service: str,
        kind: str,
        aliases: list[str] | None = None,
        paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Put a service on the project's list: one the platform proposed, or one of
        the administrator's own."""
        said = " ".join(service.split())
        if not 2 <= len(said) <= 80:
            raise ProjectInvalid("A service's name has 2 to 80 characters.")
        if kind not in KINDS:
            raise ProjectInvalid("A service is a component or a platform.")
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row = db.scalar(
                select(ProjectService).where(
                    ProjectService.project_id == project.id,
                    func.lower(ProjectService.name) == said.casefold(),
                )
            )
            if row is not None and row.confirmed_at is not None and row.dismissed_at is None:
                raise ProjectConflict(f"{row.name} is on the list already.")
            if row is None:
                row = ProjectService(project_id=project.id, name=said)
                db.add(row)
            row.kind = kind
            row.aliases = clean_aliases(aliases, said)
            row.paths = [str(path).strip().strip("/")[:200] for path in paths or [] if path][:20]
            row.confirmed_at, row.dismissed_at, row.retired_at = datetime.now(UTC), None, None
            db.flush()
            return _shown(row, None)

    def change(
        self, name: str, key: UUID, kind: str, aliases: list[str], paths: list[str]
    ) -> dict[str, Any]:
        """How a service is named, and where it lives. Its name stays."""
        if kind not in KINDS:
            raise ProjectInvalid("A service is a component or a platform.")
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row = self._own(db, project, key)
            row.kind = kind
            row.aliases = clean_aliases(aliases, row.name)
            row.paths = [str(path).strip().strip("/")[:200] for path in paths if path][:20]
            row.updated_at = datetime.now(UTC)
            if row.found:
                # Your word on what it is stays, whatever a later reading would say.
                row.found = {**row.found, "edited": True}
            return _shown(row, None)

    def remove(self, name: str, key: UUID) -> dict[str, Any]:
        """Take a service off the list. One that is being replaced stays until the
        replacement is withdrawn."""
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row = self._own(db, project, key)
            if any(service.id == row.id for _r, service in active(db, project.id)):
                raise ProjectConflict(
                    f"{row.name} is being replaced. Withdraw the replacement first."
                )
            # Kept as dismissed, so that it is not proposed again.
            row.dismissed_at = datetime.now(UTC)
            return {"id": str(key), "removed": True}

    def dismiss(self, name: str, service: str) -> dict[str, Any]:
        """Say no to a proposal: it is not proposed again."""
        said = " ".join(service.split())[:80]
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row = db.scalar(
                select(ProjectService).where(
                    ProjectService.project_id == project.id,
                    func.lower(ProjectService.name) == said.casefold(),
                )
            )
            if row is None:
                row = ProjectService(project_id=project.id, name=said, aliases=[said], paths=[])
                db.add(row)
            if row.confirmed_at is not None and row.dismissed_at is None:
                raise ProjectConflict(f"{row.name} is on the list. Remove it there.")
            row.dismissed_at = datetime.now(UTC)
            return {"name": said, "dismissed": True}

    # -------------------------------------------------------------- replacements

    def _connection(self, db: Session, project: ProjectRecord, key: UUID) -> ProjectConnection:
        row = db.scalar(
            select(ProjectConnection).where(
                ProjectConnection.id == key,
                (ProjectConnection.first_id == project.id)
                | (ProjectConnection.second_id == project.id),
                ProjectConnection.archived_at.is_(None),
            )
        )
        if row is None:
            raise ProjectNotFound(str(key))
        return row

    def of_connection(self, name: str, key: UUID) -> dict[str, Any]:
        """What can be said on a connection, and what was: the services of either
        project that the other could replace, and the replacements that stand."""
        with self.sessions() as db:
            project = active_project(db, name)
            connection = self._connection(db, project, key)
            pair = [connection.first_id, connection.second_id]
            names = _names(db, set(pair))
            standing = [
                (row, service) for row, service in active(db) if row.connection_id == connection.id
            ]
            taken = {service.id for _row, service in standing}
            offered = db.scalars(
                select(ProjectService)
                .where(
                    ProjectService.project_id.in_(pair),
                    ProjectService.confirmed_at.is_not(None),
                    ProjectService.dismissed_at.is_(None),
                    ProjectService.retired_at.is_(None),
                )
                .order_by(func.lower(ProjectService.name))
            ).all()
            return {
                "replacements": [
                    {**_replaced(db, row, service, names), **self._brief(db, row, service)}
                    for row, service in standing
                ],
                "services": [
                    {
                        "id": str(service.id),
                        "name": service.name,
                        "project": names.get(service.project_id, ""),
                        "by_project": names.get(counterpart(connection, service.project_id), ""),
                    }
                    for service in offered
                    if service.id not in taken
                ],
                "stages": [
                    {"stage": stage, "says": says, "allows": ALLOWS[stage]}
                    for stage, says in STAGES.items()
                ],
            }

    @staticmethod
    def _brief(db: Session, row: ServiceReplacement, service: ProjectService) -> dict[str, Any]:
        return {"touches": touched(db, row, service)["groups"]}

    def replace(
        self,
        name: str,
        key: UUID,
        service: UUID,
        *,
        by_service: str = "",
        extent: str = "all",
        capabilities: str = "",
        stage: str = "planned",
        cutover_on: date | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Say that the connected project replaces a service: the administrator's
        statement. Nothing is changed by it but what the pages say."""
        if extent not in EXTENTS:
            raise ProjectInvalid("It replaces all of the service, or a part of it.")
        if stage not in STAGES:
            raise ProjectInvalid("That is no stage of a replacement.")
        if stage == "retired":
            raise ProjectConflict(
                "A service is retired from “Cut-over and retirement”, once the search of "
                "the repository shows that nothing names it, or you accepted what still does."
            )
        if extent == "part" and not capabilities.strip():
            raise ProjectInvalid("Say which capabilities of the service are replaced.")
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            connection = self._connection(db, project, key)
            old = db.get(ProjectService, service)
            if (
                old is None
                or old.project_id not in (connection.first_id, connection.second_id)
                or old.confirmed_at is None
                or old.dismissed_at is not None
            ):
                raise ProjectInvalid("Choose a service of one of the two projects.")
            if any(found.id == old.id for _row, found in active(db)):
                raise ProjectConflict(f"{old.name} is being replaced already.")
            row = ServiceReplacement(
                connection_id=connection.id,
                service_id=old.id,
                by_project_id=counterpart(connection, old.project_id),
                by_service=" ".join(by_service.split())[:80] or None,
                extent=extent,
                capabilities=capabilities.strip()[:4000],
                stage=stage,
                cutover_on=cutover_on,
                note=note.strip()[:4000],
            )
            db.add(row)
            db.flush()
            names = _names(db, {old.project_id, row.by_project_id})
            db.add(
                ConnectionEvent(
                    connection_id=connection.id,
                    message=f"{names.get(row.by_project_id, '')} replaces {old.name} of "
                    f"{names.get(old.project_id, '')}: said by the administrator.",
                )
            )
            return _replaced(db, row, old, names)

    def _standing(
        self, db: Session, project: ProjectRecord, key: UUID
    ) -> tuple[ServiceReplacement, ProjectService]:
        for row, service in active(db, project.id):
            if row.id == key:
                return row, service
        raise ProjectNotFound(str(key))

    def restage(
        self,
        name: str,
        key: UUID,
        *,
        stage: str,
        by_service: str = "",
        extent: str = "all",
        capabilities: str = "",
        cutover_on: date | None = None,
        note: str = "",
        bug_severities: list[str] | None = None,
    ) -> dict[str, Any]:
        """Change where a replacement stands, how much it replaces, its date, and which
        bugs go on while it is frozen."""
        if stage not in STAGES:
            raise ProjectInvalid("That is no stage of a replacement.")
        if stage == "retired":
            raise ProjectConflict(
                "A service is retired from “Cut-over and retirement”, once the search of "
                "the repository shows that nothing names it, or you accepted what still does."
            )
        if extent not in EXTENTS:
            raise ProjectInvalid("It replaces all of the service, or a part of it.")
        if extent == "part" and not capabilities.strip():
            raise ProjectInvalid("Say which capabilities of the service are replaced.")
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row, service = self._standing(db, project, key)
            before = row.stage
            row.stage, row.extent = stage, extent
            row.by_service = " ".join(by_service.split())[:80] or None
            row.capabilities = capabilities.strip()[:4000]
            row.cutover_on, row.note = cutover_on, note.strip()[:4000]
            if bug_severities is not None:
                row.bug_severities = [key for key in SEVERITIES if key in bug_severities]
            row.updated_at = datetime.now(UTC)
            if before != stage:
                db.add(
                    ConnectionEvent(
                        connection_id=row.connection_id,
                        message=f"The replacement of {service.name} is {STAGES[stage].lower()} "
                        f"(it was {STAGES.get(before, before).lower()}).",
                    )
                )
            names = _names(db, {service.project_id, row.by_project_id})
            return _replaced(db, row, service, names)

    def withdraw(self, name: str, key: UUID) -> dict[str, Any]:
        """Take the statement back. It is kept as the record that it was said."""
        with self.sessions.begin() as db:
            project = active_project(db, name, lock=True)
            row, service = self._standing(db, project, key)
            row.withdrawn_at = datetime.now(UTC)
            db.add(
                ConnectionEvent(
                    connection_id=row.connection_id,
                    message=f"The replacement of {service.name} was withdrawn.",
                )
            )
            return {"id": str(key), "withdrawn": True}

    def shown(self, name: str, key: UUID) -> dict[str, Any]:
        """One replacement with what it touches, counted in groups."""
        with self.sessions() as db:
            project = active_project(db, name)
            row, service = self._standing(db, project, key)
            names = _names(db, {service.project_id, row.by_project_id})
            found = touched(db, row, service)
            words = Counter(
                entry["where"] for listed in found["listed"].values() for entry in listed
            )
            return {
                **_replaced(db, row, service, names),
                "aliases": list(service.aliases or []),
                "groups": found["groups"],
                "by_where": dict(words),
            }

    def listed(self, name: str, key: UUID, group: str, page: int) -> dict[str, Any]:
        """The records of one group of what a replacement touches."""
        if group not in GROUPS:
            raise ProjectInvalid("That is no group of what a replacement touches.")
        with self.sessions() as db:
            project = active_project(db, name)
            row, service = self._standing(db, project, key)
            names = _names(db, {service.project_id, row.by_project_id})
            entries = touched(db, row, service)["listed"][group]
            pages = max(1, -(-len(entries) // PAGE))
            page = min(max(1, page), pages)
            theirs = group in ("new_records", "new_parts")
            shown = [dict(entry) for entry in entries[(page - 1) * PAGE : page * PAGE]]
            if group in STOOD or group == "tied":
                marks = marks_of(db, row.id)
                said = said_of(db, row.id)
                tied = tied_to(db, row, service)
                severities = dict(
                    db.execute(
                        select(BugRecord.item_id, BugRecord.severity).where(
                            BugRecord.project_id == service.project_id
                        )
                    )
                    .tuples()
                    .all()
                )
                for entry in shown:
                    kind = "issues" if entry["kind"] == "bugs" else entry["kind"]
                    mark = marks.get((kind, entry["id"]))
                    state, why = stands(
                        row,
                        mark,
                        in_title=entry["where"] in ("title", "folder"),
                        in_text=entry["where"] == "text",
                        bug=entry["kind"] == "bugs",
                        severity=severities.get(UUID(entry["id"]))
                        if entry["kind"] == "bugs"
                        else None,
                        tied=entry["id"] in tied,
                    )
                    entry |= {
                        "marked_as": kind,
                        "mark": mark,
                        "said_by": said.get((kind, entry["id"])),
                        "stands": state,
                        "stands_says": STANDS[state],
                        "why": why,
                    }
            return {
                "group": group,
                "label": GROUPS[group][0],
                "project": names.get(row.by_project_id if theirs else service.project_id, ""),
                "marks": [{"mark": key, "says": says} for key, says in MARKS.items()],
                "items": shown,
                "total": len(entries),
                "page": page,
                "pages": pages,
            }
