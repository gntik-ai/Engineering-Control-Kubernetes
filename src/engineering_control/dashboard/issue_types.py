"""Tell the bugs from the other issues.

A bug stands apart from the plan: it belongs to no User Story and, through none, to no
Epic. It is flagged as a bug and handled on its own. An issue is a bug by the
administrator's word; else by its GitHub type; else by a bug label or a title that calls
it one (``[Bug] …``, ``bug: …``, ``bug(scope): …``), unless it carries an enhancement label.
"""

from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

from sqlalchemy import (
    JSON,
    Select,
    String,
    case,
    cast,
    column,
    func,
    literal_column,
    or_,
    select,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Exists

from engineering_control.db.models import (
    BacklogItem,
    ProjectIssueStory,
    ProjectRecord,
    WorkspaceSource,
)

# How a title calls its issue a bug, as it starts once blanks are taken off and in lower case.
TITLE_STARTS: tuple[str, ...] = ("[bug]", "bug:", "bug :", "bug(", "bugfix:", "bug report:")


def titled_bug(title: Any) -> ColumnElement[bool]:
    """Whether the title in that column calls its record a bug."""
    start = func.lower(func.ltrim(func.coalesce(title, "")))
    return or_(*(start.like(marker.replace("%", "") + "%") for marker in TITLE_STARTS))


# The two types of work an issue is, and what says so, the strongest first.
TYPES: Final = ("bug", "enhancement")
SAID_BY: Final = {
    "administrator": "you said so",
    "models": "two models agreed",
    "github type": "its type on GitHub",
    "label": "a label",
    "title": "its title",
    # No tag, but a place in the plan: a bug stands apart from the plan, so what stands
    # under a User Story is not one.
    "user story": "it stands under a User Story",
}
# What says so on the issue itself, and can be hidden to try a reader on it.
TAGS: Final = ("github type", "label", "title")
_PREFIXES: Final = ("", "type:", "type/", "kind:", "kind/")
# Issues whose kept evidence is asked in one question.
_READ_AT_ONCE: Final = 400


def _label_names(item: BacklogItem) -> set[str]:
    found = set()
    for entry in item.issue_labels if isinstance(item.issue_labels, list) else []:
        name = entry.get("name") if isinstance(entry, dict) else entry
        if isinstance(name, str):
            found.add(name.strip().replace(" ", "").lower())
    return found


def _labelled(names: set[str], what: str) -> bool:
    return any(prefix + what in names for prefix in _PREFIXES)


def storied(db: Session, project: UUID) -> set[UUID]:
    """The issues of the project that stand under a User Story."""
    return set(
        db.scalars(
            select(ProjectIssueStory.item_id)
            .where(ProjectIssueStory.project_id == project)
            .distinct()
        )
    )


def said(
    db: Session, project: UUID, items: Sequence[BacklogItem]
) -> dict[UUID, tuple[str | None, str | None]]:
    """For each issue, what type it is and what says so, or nothing where nothing says:
    the same rule as ``bugs_with_optional_stories``, read record by record and for both
    types. A type a model proposed and nobody confirmed says nothing.

    Where no tag says, the plan does: a bug belongs to no User Story, so an issue that
    stands under one is an enhancement. A tag goes before that: an issue tagged a bug
    that still carries a link is a bug, and the link is what is wrong."""
    planned = storied(db, project) if items else set()
    # An issue whose type was confirmed is asked nothing more: its own record says it.
    numbers = sorted(
        {
            str(item.issue_number)
            for item in items
            if item.issue_number is not None
            and not (item.type_confirmed and item.execution_type in TYPES)
        }
    )
    # What GitHub calls each issue of the project's own repository, by its number. Only
    # the two entries that say it are read, a few hundred issues at a time: what was kept
    # of an issue holds its whole text, and a project has thousands of them.
    github: dict[str, str] = {}
    repository = ""
    if numbers:
        repository = str(
            db.scalar(select(ProjectRecord.source_repository).where(ProjectRecord.id == project))
            or ""
        ).lower()
    for first in range(0, len(numbers), _READ_AT_ONCE):
        for key, named, kind in db.execute(
            select(
                WorkspaceSource.key,
                WorkspaceSource.evidence["issue_type"],
                WorkspaceSource.evidence["type"],
            ).where(
                WorkspaceSource.project_id == project,
                WorkspaceSource.key.in_(
                    ["issue:" + number for number in numbers[first : first + _READ_AT_ONCE]]
                ),
            )
        ):
            if not isinstance(named, str):
                named = kind.get("name") if isinstance(kind, dict) else None
            if isinstance(named, str):
                github[key] = named.lower()
    found: dict[UUID, tuple[str | None, str | None]] = {}
    for item in items:
        if item.type_confirmed and item.execution_type in TYPES:
            # Kept by two models, whether or not its label was approved since.
            by = "models" if (item.type_by or "").startswith("models") else item.type_by
            found[item.id] = (item.execution_type, by or "administrator")
            continue
        own = item.repository.lower() == repository if item.repository else item.source == "github"
        typed = github.get(f"issue:{item.issue_number}") if own else None
        if typed == "bug":
            found[item.id] = ("bug", "github type")
            continue
        if typed in ("enhancement", "feature"):
            found[item.id] = ("enhancement", "github type")
            continue
        names = _label_names(item)
        start = (item.title or "").lstrip().lower()
        if _labelled(names, "enhancement"):
            found[item.id] = ("enhancement", "label")
        elif _labelled(names, "bug"):
            found[item.id] = ("bug", "label")
        elif start.startswith(TITLE_STARTS):
            found[item.id] = ("bug", "title")
        elif item.id in planned:
            found[item.id] = ("enhancement", "user story")
        else:
            found[item.id] = (None, None)
    return found


def is_bug(db: Session, project: UUID, item: UUID) -> bool:
    """Whether that issue is a bug, counting what the session has not written yet."""
    db.flush()
    found = db.scalar(bugs_with_optional_stories(db, project).where(BacklogItem.id == item))
    return found is not None


def bugs_with_optional_stories(db: Session, project: UUID) -> Select[tuple[UUID]]:
    """The project's bugs: the administrator's decision first, then the GitHub type, then
    a bug label or a title that says so. (The name is from when a User Story was optional
    for a bug; now a bug has none.)"""
    item = BacklogItem
    value: ColumnElement[Any]
    if db.get_bind().dialect.name == "postgresql":
        labels = case(
            (func.json_typeof(item.issue_labels) == "array", item.issue_labels),
            else_=literal_column("'[]'::json"),
        )
        entries = func.json_array_elements(labels).table_valued(column("value", JSON))
        value = func.coalesce(
            entries.c.value["name"].as_string(), entries.c.value.op("#>>")(literal_column("'{}'"))
        )
    else:
        entries = func.json_each(item.issue_labels).table_valued("value", "type")
        value = case(
            (entries.c.type == "object", func.json_extract(entries.c.value, "$.name")),
            else_=entries.c.value,
        )
    label = func.lower(func.replace(func.trim(value), " ", ""))

    def has_label(name: str) -> Exists:
        names = (name, "type:" + name, "type/" + name, "kind:" + name, "kind/" + name)
        return select(1).select_from(entries).where(label.in_(names)).correlate(item).exists()

    evidence = WorkspaceSource.evidence
    github_type = func.lower(
        func.coalesce(evidence["issue_type"].as_string(), evidence["type"]["name"].as_string())
    )
    return (
        select(item.id)
        .join(ProjectRecord, ProjectRecord.id == item.project_id)
        .outerjoin(
            WorkspaceSource,
            (WorkspaceSource.project_id == project)
            & (WorkspaceSource.key == "issue:" + cast(item.issue_number, String))
            & (
                (func.lower(item.repository) == func.lower(ProjectRecord.source_repository))
                | (item.repository.is_(None) & (item.source == "github"))
            ),
        )
        .where(
            item.project_id == project,
            case(
                (item.type_confirmed, item.execution_type == "bug"),
                (github_type == "bug", True),
                (github_type.in_(("enhancement", "feature")), False),
                else_=(has_label("bug") | titled_bug(item.title)) & ~has_label("enhancement"),
            ),
        )
        .correlate(None)
    )
