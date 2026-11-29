"""A project's services are read from the files that deploy it, not typed in: its own
repository and one named after it for its deployment are read, what their charts say is
installed goes on the list with what says so, and the list is empty, with the adding by
hand, where no file says anything."""

from pathlib import Path
from typing import Any, cast

from engineering_control.dashboard import service_detect
from engineering_control.dashboard.services import KNOWN
from engineering_control.github_app import GitHubAppError, Repository
from tests.test_dashboard_web import _authenticated_client
from tests.test_project_connections import ROOT, write

UMBRELLA = """
apiVersion: v2
name: in-falcone
dependencies:
  - name: component-wrapper
    alias: apisix
    version: 0.2.2
  - name: component-wrapper
    alias: postgresql
    version: 0.2.2
  - name: component-wrapper
    alias: postgresqlVector
    version: 0.2.2
  - name: component-wrapper
    alias: controlPlane
    version: 0.2.2
  - name: openbao
    version: 0.1.2
  - name: temporal
    version: 1.0.0
"""
VALUES = "apisix:\n  replicas: 2\ntemporal:\n  enabled: false\nopenbao:\n  enabled: true\n"
KNATIVE = "apiVersion: v2\nname: falcone-knative\nappVersion: '1.22.1'\n"
BRIDGE = "apiVersion: v2\nname: mongo-cdc-bridge\nversion: 0.1.0\n"
CHARTS = {
    "charts/in-falcone/Chart.yaml": UMBRELLA,
    "charts/in-falcone/values.yaml": VALUES,
    # Vendored inside the umbrella: it is how a dependency is installed, not another.
    "charts/in-falcone/charts/openbao/Chart.yaml": "apiVersion: v2\nname: openbao\n",
    "charts/falcone-knative/Chart.yaml": KNATIVE,
    "services/mongo-cdc-bridge/helm/mongo-cdc-bridge/Chart.yaml": BRIDGE,
    # What a test environment starts is not what the project runs on.
    "tests/env/docker-compose.yml": "services:\n  redis:\n    image: redis:7\n",
    "deploy/docker-compose.yml": "services:\n  cache:\n    image: docker.io/library/redis:7\n",
    "deploy/kustomization.yaml": "helmCharts:\n  - name: kafka\n    version: 1.2.3\n",
    "README.md": "Keycloak is mentioned, and installed by nothing.",
}


def test_what_is_installed_is_read_from_the_files_that_deploy_a_project() -> None:
    assert service_detect.wanted("charts/in-falcone/Chart.yaml") == "chart"
    assert service_detect.wanted("tests/env/docker-compose.yml") is None
    assert service_detect.wanted("charts/x/templates/values.yaml") is None
    assert service_detect.wanted("README.md") is None
    files = {path: text for path, text in CHARTS.items() if service_detect.wanted(path)}
    found = service_detect.read(files)
    listed = {
        entry.name: entry
        for entry in service_detect.services(
            found,
            dict(KNOWN),
            {"control-plane": "apps/control-plane"},
            "o/falcone-charts",
            "falcone",
        )
    }
    assert sorted(listed) == [
        "APISIX",
        "Kafka",
        "Knative",
        "PostgreSQL",
        "Redis",
        "Temporal",
        "Vault",
        "control-plane",
        "mongo-cdc-bridge",
    ]
    # A name is the known service only where it stands for it.
    assert listed["Knative"].evidence[0]["how"] == "a chart of its own"
    assert listed["Knative"].evidence[0]["as"] == "falcone-knative"
    assert "falcone-knative" in listed["Knative"].aliases and "ksvc" in listed["Knative"].aliases
    assert listed["mongo-cdc-bridge"].kind == "component" and "MongoDB" not in listed
    # What carries the project's own name in front is called without it.
    twice = service_detect.services(
        [
            service_detect.Found("musematic-ui", "helm", "a/Chart.yaml", "a chart of its own"),
            service_detect.Found("ui", "helm", "b/Chart.yaml", "installed by the chart platform"),
            service_detect.Found("kube-prometheus-stack", "helm", "b/Chart.yaml", "installed"),
        ],
        dict(KNOWN),
        {},
        "o/musematic",
        "musematic",
    )
    assert [(entry.name, entry.kind, len(entry.evidence)) for entry in twice] == [
        ("Prometheus", "platform", 1),
        ("ui", "component", 2),
    ]
    # Two entries of the chart are one service; what the code has a folder of is built here.
    assert [e["as"] for e in listed["PostgreSQL"].evidence] == ["postgresql", "postgresqlVector"]
    assert (listed["control-plane"].kind, listed["APISIX"].kind) == ("component", "platform")
    assert listed["APISIX"].evidence[0]["how"] == "installed by the chart in-falcone"
    # Whether the chart's own values turn it on, where they say.
    assert listed["Temporal"].evidence[0]["enabled"] is False
    assert listed["Vault"].evidence[0]["enabled"] is True
    assert listed["APISIX"].evidence[0]["enabled"] is None
    assert listed["Redis"].evidence[0]["source"] == "compose"
    assert listed["Kafka"].evidence[0]["source"] == "kustomize"
    # The repository a project is deployed from is one named after it, and no project.
    assert service_detect.beside(
        "o/falcone",
        ["o/falcone", "o/falcone-charts", "o/falcone-serverless", "o/other-charts"],
        {"o/falcone-serverless"},
    ) == ["o/falcone-charts"]


class Hub:
    """GitHub as far as a reading goes: repositories, each with its files."""

    def __init__(self, repositories: dict[str, dict[str, str]]) -> None:
        self.files = repositories
        self.read: list[str] = []
        self.down = False

    async def repositories(self, *, refresh: bool = False) -> list[Repository]:
        return [Repository(name, True, False, "main") for name in self.files]

    async def repository_token(self, repository: str, permissions: dict[str, str]) -> str:
        assert permissions == {"contents": "read"}
        return "fixture"

    async def revoke(self, token: str) -> None:
        pass

    async def workspace_head(
        self, repository: str, branch: str, *, token: str
    ) -> tuple[str, str] | None:
        if self.down:
            raise GitHubAppError("GitHub did not answer")
        self.read.append(repository)
        return "c" * 40, repository

    async def workspace_tree(
        self, repository: str, tree: str, *, token: str, recursive: bool
    ) -> tuple[list[dict[str, Any]], bool]:
        return [
            {"path": path, "sha": f"{repository}:{path}", "type": "blob", "size": len(text)}
            for path, text in self.files[tree].items()
        ], False

    async def workspace_blob(self, repository: str, sha: str, *, token: str) -> str:
        return self.files[repository][sha.split(":", 1)[1]]


def test_a_projects_list_is_kept_by_what_its_deployment_says(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        hub = Hub(
            {
                "gntik-ai/falcone": {"README.md": "No chart here."},
                "gntik-ai/falcone-charts": dict(CHARTS),
                # A project of its own is not read as the deployment of another.
                "gntik-ai/falcone-serverless": {"Chart.yaml": "name: serverless\n"},
            }
        )
        cast(Any, client.app).state.github_app = hub
        base = ROOT + "falcone/services"

        def listing() -> dict[str, Any]:
            found = client.get(base)
            assert found.status_code == 200, found.text
            return dict(found.json())

        before = listing()
        assert before["services"] == [] and before["deployment"]["state"] == "never"
        assert "falcone" in repo.service_reading.due()

        read = write(client, base + "/read")
        assert read.status_code == 200, read.text
        assert hub.read == ["gntik-ai/falcone", "gntik-ai/falcone-charts"]
        assert (read.json()["found"], read.json()["added"]) == (9, 9)
        after = listing()
        names = [row["name"] for row in after["services"]]
        assert "Knative" in names and "mongo-cdc-bridge" in names and len(names) == 9
        assert [
            (source["repository"], source["files"], source["services"])
            for source in after["deployment"]["sources"]
        ] == [("gntik-ai/falcone", 0, 0), ("gntik-ai/falcone-charts", 7, 9)]
        knative = next(row for row in after["services"] if row["name"] == "Knative")
        assert knative["found"][0]["file"] == "charts/falcone-knative/Chart.yaml"
        assert knative["found"][0]["repository"] == "gntik-ai/falcone-charts"
        assert not knative["gone"] and "falcone" not in repo.service_reading.due()
        # What is on the list is not proposed from the documentation as well.
        assert "Knative" not in [entry["name"] for entry in after["proposed"]]

        # One you take off stays off. One a later reading no longer finds leaves the list,
        # unless a replacement was said of it: that one is kept, and marked.
        kafka = next(row for row in after["services"] if row["name"] == "Kafka")
        assert write(client, f"{base}/{kafka['id']}/remove").status_code == 200
        knative_id = knative["id"]
        key = write(
            client, ROOT + "falcone/connections", other="falcone-serverless", relation="depends_on"
        ).json()["id"]
        said = write(client, f"{ROOT}falcone/connections/{key}/replacements", service=knative_id)
        assert said.status_code == 200, said.text
        charts = hub.files["gntik-ai/falcone-charts"]
        del charts["deploy/docker-compose.yml"]
        del charts["charts/falcone-knative/Chart.yaml"]
        again = write(client, base + "/read")
        assert again.status_code == 200 and again.json()["added"] == 0
        assert again.json()["gone"] == 2
        later = {row["name"]: row for row in listing()["services"]}
        assert "Kafka" not in later and "Redis" not in later
        assert later["Knative"]["gone"] and not later["APISIX"]["gone"]
        # What you say a service is stays, whatever a later reading would say.
        bridge = later["mongo-cdc-bridge"]
        changed = write(
            client,
            f"{base}/{bridge['id']}/update",
            name=bridge["name"],
            kind="platform",
            aliases=bridge["aliases"],
            paths=[],
        )
        assert changed.status_code == 200, changed.text
        assert write(client, base + "/read").status_code == 200
        kinds = {row["name"]: row["kind"] for row in listing()["services"]}
        assert (kinds["mongo-cdc-bridge"], kinds["control-plane"]) == ("platform", "component")
        # One you added yourself stays, and says nothing found it.
        assert write(client, base, name="Mailer", kind="platform").status_code == 200
        assert write(client, base + "/read").status_code == 200
        assert next(r for r in listing()["services"] if r["name"] == "Mailer")["found"] == []

        # The repository of the deployment can be named; one the app cannot read says so.
        named = write(client, base + "/read", choose=True, repository="gntik-ai/elsewhere")
        assert named.status_code == 200
        failed = listing()["deployment"]
        assert failed["state"] == "failed" and "cannot read gntik-ai/elsewhere" in failed["detail"]
        assert failed["repository"] == "gntik-ai/elsewhere"
        assert write(client, base + "/read", choose=True, repository="no slash").status_code == 422
        assert write(client, base + "/read", choose=True, repository="").status_code == 200
        assert listing()["deployment"]["state"] == "read"

        # Where no file says anything, the list is empty and the adding is by hand.
        hub.files["gntik-ai/falcone-workflow"] = {"src/main.ts": "export {};"}
        nothing = write(client, ROOT + "falcone-workflow/services/read")
        assert nothing.status_code == 200, nothing.text
        shown = client.get(ROOT + "falcone-workflow/services").json()
        assert shown["services"] == [] and shown["deployment"]["state"] == "read"
        assert shown["deployment"]["sources"][0]["files"] == 0
    finally:
        client.close()
