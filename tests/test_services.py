"""The services of a project and the statement that a connected project replaces one
(S0 of docs/design/replaced-services.md): the list is the administrator's, proposed from
what the platform read of the project; the statement is made on a connection; and what
it touches is counted and listed by what is stated. No model is asked, and nothing of a
record is changed."""

from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from engineering_control.dashboard import services
from engineering_control.db.models import (
    BacklogItem,
    CodeSummary,
    ConnectionEvent,
    ConnectionFinding,
    DocPart,
    ProjectEpic,
    ProjectUserStory,
)
from tests.test_dashboard_web import _authenticated_client
from tests.test_project_connections import ROOT, F, write

SERVICES = ROOT + "falcone/services"


def part(db: Any, project: UUID, path: str, heading: str, text: str) -> None:
    db.add(
        DocPart(
            project_id=project,
            path=path,
            heading=heading,
            under=[],
            first_line=1,
            last_line=2,
            words=len(text.split()),
            digest=f"{path}:{heading}"[:64],
            text=text,
            about="product",
            state="unchecked",
            covered_by=[],
        )
    )


def planned(repo: Any) -> dict[str, UUID]:
    """falcone runs functions on Knative; falcone-serverless is to replace it."""
    save = repo.planning.save
    made: dict[str, UUID] = {}
    made["epic"] = UUID(
        save("falcone", "epics", "Support Knative execution", "Functions run on Knative.", [])["id"]
    )
    made["other_epic"] = UUID(save("falcone", "epics", "Tenant billing", "Invoices.", [])["id"])
    made["story"] = UUID(
        save(
            "falcone",
            "stories",
            "Scale functions to zero",
            "Uses the ksvc autoscaler of Knative Serving.",
            [made["epic"]],
        )["id"]
    )
    for key, title, text in (
        ("named", "Upgrade Knative to 1.18", "Bump the charts."),
        ("in_text", "Cold starts are slow", "The serving.knative.dev revision takes 9 s."),
        ("bug", "bug: knative pods leak memory", "After a day the activator is at 2 GiB."),
        ("tied", "Run functions on the new runtime", "Move invocation over."),
        ("not_it", "Rename the knativex helper", "Unrelated: knativex is a script."),
        ("closed", "Install Knative", "Done long ago."),
    ):
        if key != "bug":
            made[key] = UUID(save("falcone", "issues", title, text, [made["story"]])["id"])
    made["their_epic"] = UUID(
        save("falcone-serverless", "epics", "Compatibility and Knative retirement", None, [])["id"]
    )
    made["their_story"] = UUID(
        save(
            "falcone-serverless", "stories", "Invoke a function", "As before.", [made["their_epic"]]
        )["id"]
    )
    pid = repo.projects.identity_of("falcone")
    peer = repo.projects.identity_of("falcone-serverless")
    with repo.sessions.begin() as db:
        for key in ("named", "in_text", "tied", "not_it", "closed"):
            item = db.get(BacklogItem, made[key])
            item.workspace_review, item.repository = "approved", "gntik-ai/falcone"
            item.issue_number = 100 + list(made).index(key)
            item.issue_state = "closed" if key == "closed" else "open"
        # A bug stands apart from the plan: it has no User Story.
        bug = BacklogItem(
            project_id=pid,
            source="github",
            state="proposed",
            workspace_review="approved",
            title="bug: knative pods leak memory",
            description="After a day the activator is at 2 GiB.",
            repository="gntik-ai/falcone",
            issue_number=190,
            issue_state="open",
            issue_labels=["bug"],
            execution_type="bug",
            type_confirmed=True,
        )
        db.add(bug)
        db.flush()
        made["bug"] = bug.id
        for number in range(4):
            part(db, pid, f"docs/functions-{number}.md", "Runtime", "Functions run on Knative.")
        part(db, pid, "docs/billing.md", "Invoices", "Nothing of the runtime here.")
        part(db, peer, "docs/migration.md", "Leaving Knative", "How ksvc objects are moved.")
        for path, summary in (
            ("apps/control-plane/src/knative.ts", "Creates services."),
            ("apps/control-plane/src/billing.ts", "Invoices."),
            ("charts/knative-serving/values.yaml", "Chart values."),
            ("apps/web-console/src/main.tsx", "The console; shows Knative revisions."),
        ):
            db.add(CodeSummary(project_id=pid, path=path, blob="b" * 40, summary=summary))
    return made


def test_a_projects_services_are_proposed_and_are_the_administrators(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        planned(repo)
        start = client.get(SERVICES).json()
        assert start["services"] == [] and start["replacements"] == []
        proposed = {entry["name"]: entry for entry in start["proposed"]}
        # Knative is named often enough in the documentation and the records; what the
        # code has folders for is proposed as a component. Nothing is on the list yet.
        assert proposed["Knative"]["kind"] == "platform" and proposed["Knative"]["parts"] == 4
        assert proposed["Knative"]["records"] >= 5 and "ksvc" in proposed["Knative"]["aliases"]
        assert proposed["control-plane"]["kind"] == "component"
        assert proposed["control-plane"]["paths"] == ["apps/control-plane"]
        assert "Keycloak" not in proposed and "knativex" not in proposed

        added = write(
            client,
            SERVICES,
            name="Knative",
            kind="platform",
            aliases=proposed["Knative"]["aliases"],
            paths=["charts/knative-serving"],
        )
        assert added.status_code == 200, added.text
        service = added.json()
        assert service["aliases"][0] == "Knative" and "ksvc" in service["aliases"]
        assert write(client, SERVICES, name="knative", kind="platform").status_code == 409
        assert write(client, SERVICES, name="K", kind="platform").status_code == 422
        # A proposal that is refused is not proposed again; one that is taken is gone.
        assert write(client, SERVICES + "/dismiss", name="web-console").status_code == 200
        again = client.get(SERVICES).json()
        assert [entry["name"] for entry in again["services"]] == ["Knative"]
        assert {entry["name"] for entry in again["proposed"]} == {
            "control-plane",
            "knative-serving",
        }
        # Of the administrator's own, with its own names; and changed; and taken off.
        own = write(
            client, SERVICES, name="Function runtime", kind="component", aliases=["fn-runtime"]
        )
        key = own.json()["id"]
        changed = write(
            client,
            f"{SERVICES}/{key}/update",
            name="Function runtime",
            kind="component",
            aliases=["fn-runtime", "runtime image"],
            paths=["/apps/fn-runtime/"],
        )
        assert changed.json()["aliases"] == ["Function runtime", "fn-runtime", "runtime image"]
        assert changed.json()["paths"] == ["apps/fn-runtime"]
        assert write(client, f"{SERVICES}/{key}/remove").status_code == 200
        assert [entry["name"] for entry in client.get(SERVICES).json()["services"]] == ["Knative"]
        # A name is found as a word of its own, in any case, and never inside another.
        pattern = services.naming(["Knative", "kn service", "serving.knative.dev"])
        assert pattern is not None
        for text in ("on KNATIVE.", "a kn-service", "kn  service", "x.serving.knative.dev/y"):
            assert pattern.search(text), text
        for text in ("knativex", "preknative", "kn services", "servingXknativeXdev"):
            assert not pattern.search(text), text
    finally:
        client.close()


def test_a_connected_project_is_said_to_replace_a_service_and_what_that_touches_is_listed(
    tmp_path: Path,
) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        made = planned(repo)
        pid = repo.projects.identity_of("falcone")
        knative = write(
            client,
            SERVICES,
            name="Knative",
            kind="platform",
            aliases=["knative", "ksvc", "serving.knative.dev"],
            paths=["charts/knative-serving"],
        ).json()["id"]
        key = write(client, F, other="falcone-serverless", relation="depends_on").json()["id"]
        # An approved link ties one open Issue to a Story of the connected project.
        with repo.sessions.begin() as db:
            db.add(
                ConnectionFinding(
                    connection_id=UUID(key),
                    identity="tied",
                    source_project=pid,
                    source_kind="issues",
                    source_id=made["tied"],
                    target_kind="stories",
                    target_id=made["their_story"],
                    action="link",
                    origin="manual",
                    status="approved",
                    evidence={},
                    fingerprint="f",
                )
            )
        base = f"{F}/{key}/replacements"
        offered = client.get(base).json()
        assert offered["replacements"] == []
        assert [(s["name"], s["project"], s["by_project"]) for s in offered["services"]] == [
            ("Knative", "falcone", "falcone-serverless")
        ]
        assert [stage["stage"] for stage in offered["stages"]][:2] == ["planned", "migrating"]

        # A part has to be named; a service has to be chosen.
        assert write(client, base, extent="all").status_code == 422
        assert write(client, base, service=knative, extent="part").status_code == 422
        said = write(client, base, service=knative, stage="planned", cutover_on="2027-03-01")
        assert said.status_code == 200, said.text
        replacement = said.json()
        assert (replacement["in_project"], replacement["by_project"]) == (
            "falcone",
            "falcone-serverless",
        )
        assert (replacement["stage"], replacement["cutover_on"]) == ("planned", "2027-03-01")
        assert "Everything is allowed" in replacement["allows"]
        assert write(client, base, service=knative).status_code == 409
        # It is on the service, on both projects' lists, and in the connection's record.
        mine = client.get(SERVICES).json()
        assert mine["services"][0]["replacement"]["by_project"] == "falcone-serverless"
        theirs = client.get(ROOT + "falcone-serverless/services").json()
        assert [r["service"]["name"] for r in theirs["replacements"]] == ["Knative"]
        with repo.sessions() as db:
            events = db.scalars(select(ConnectionEvent.message)).all()
        assert any("falcone-serverless replaces Knative of falcone" in event for event in events)

        shown = client.get(f"{ROOT}falcone/replacements/{replacement['id']}").json()
        counts = {group["group"]: group["count"] for group in shown["groups"]}
        assert counts == {
            "old_epics": 1,
            "old_stories": 1,
            # Named in the title, and by another of its names in the text.
            "old_issues": 2,
            "old_bugs": 1,
            "old_closed": 1,
            "tied": 1,
            "new_records": 1,
            "old_parts": 4,
            "new_parts": 1,
            # Two that name it, and one under the folder it lives in.
            "files": 3,
        }
        titles = {group["group"]: group["in_title"] for group in shown["groups"]}
        assert (titles["old_issues"], titles["old_epics"]) == (1, 1)

        def listed(group: str) -> list[dict[str, Any]]:
            found = client.get(f"{ROOT}falcone/replacements/{replacement['id']}/touched/{group}")
            assert found.status_code == 200, found.text
            return list(found.json()["items"])

        issues = listed("old_issues")
        assert [(entry["title"], entry["where"]) for entry in issues] == [
            ("Upgrade Knative to 1.18", "title"),
            ("Cold starts are slow", "text"),
        ]
        assert "serving.knative.dev" in issues[1]["excerpt"] and issues[0]["number"] is not None
        # A bug stands apart, a helper with a longer name is not the service, and what is
        # tied to the replacing project is listed though it never names the service.
        assert [entry["title"] for entry in listed("old_bugs")] == ["bug: knative pods leak memory"]
        assert [entry["title"] for entry in listed("tied")] == ["Run functions on the new runtime"]
        every = [entry["title"] for group in services.GROUPS for entry in listed(group)]
        assert "Rename the knativex helper" not in every and "Tenant billing" not in every
        assert [entry["title"] for entry in listed("new_records")] == [
            "Compatibility and Knative retirement"
        ]
        assert {entry["where"] for entry in listed("files")} == {"title", "text", "folder"}
        unknown = client.get(f"{ROOT}falcone/replacements/{replacement['id']}/touched/nothing")
        assert unknown.status_code == 422

        # Nothing of a record was changed by saying it.
        with repo.sessions() as db:
            assert db.get(ProjectEpic, made["epic"]).closed_at is None
            assert db.get(ProjectUserStory, made["story"]).closed_at is None
            assert db.get(BacklogItem, made["named"]).issue_state == "open"

        # The stage is changed, and the record says from what to what.
        moved = write(
            client,
            f"{ROOT}falcone/replacements/{replacement['id']}/update",
            stage="migrating",
            extent="part",
            capabilities="Function execution; not eventing.",
        )
        assert moved.status_code == 200 and moved.json()["says"] == "Migrating"
        assert "New work on it is held" in moved.json()["allows"]
        # While it is being replaced the service stays on the list.
        assert write(client, f"{SERVICES}/{knative}/remove").status_code == 409
        # Withdrawn, it can be said again, and the service can be taken off.
        gone = write(client, f"{ROOT}falcone/replacements/{replacement['id']}/withdraw")
        assert gone.status_code == 200
        assert client.get(base).json()["replacements"] == []
        assert client.get(f"{ROOT}falcone/replacements/{replacement['id']}").status_code == 404
        assert write(client, base, service=knative).status_code == 200
    finally:
        client.close()
