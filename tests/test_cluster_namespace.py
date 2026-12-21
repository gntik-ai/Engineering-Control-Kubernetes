"""A project can be given a namespace of the cluster to work in. The sandboxes of its
runs are then an account that may act in that namespace and in no other, hold a sign-in a
client of the cluster reads, and may reach the cluster's API. No run is given that by
itself: the administrator names the namespace, of those the installation offers."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient

from engineering_control.config import Settings
from engineering_control.dashboard.app import create_app
from engineering_control.dashboard.project_records import ProjectConflict, ProjectInvalid
from engineering_control.dashboard.repository import DashboardRepository
from engineering_control.dashboard.sandbox_additions import SandboxAdditions
from engineering_control.db.models import ProjectRecord
from engineering_control.engine import provide
from engineering_control.sandbox import pods
from engineering_control.sandbox.runs import cluster_rule, commands_of_project
from engineering_control.supervisor import standing
from tests.test_run_amendments import _pod
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    _prepared,
    world,
)

STAGING = "in-falcone-staging"
SANDBOXES = pods.Sandboxes(
    namespace="engineering-control-sandboxes",
    image="ghcr.io/gntik-ai/engineering-control-kubernetes-sandbox:abc123",
    pull_secret="engineering-control-registry",  # noqa: S106 - a Secret's name
    proxy="http://10.42.3.9:8888",
)
ACCESS = pods.ClusterAccess(STAGING, "https://10.43.0.1:443")
DEPLOY = Path(__file__).resolve().parent.parent / "deploy"


def _step(**given: Any) -> dict[str, Any]:
    return pods.step_pod(
        SANDBOXES,
        run_id=uuid4(),
        step="tests",
        position=3,
        attempt=1,
        job={"commands": [{"name": "tests", "argv": ["cargo", "test"]}]},
        egress="internet",
        workspace="run-volume",
        **given,
    )


def _env(pod: dict[str, Any]) -> dict[str, str]:
    return {entry["name"]: entry["value"] for entry in pod["spec"]["containers"][0]["env"]}


def test_a_sandbox_has_no_identity_towards_the_cluster_unless_its_project_was_given_one() -> None:
    plain = _step()
    assert plain["spec"]["serviceAccountName"] == "sandbox"
    assert plain["spec"]["automountServiceAccountToken"] is False
    assert "engineering-control/cluster" not in plain["metadata"]["labels"]
    assert "KUBECONFIG" not in _env(plain) and "NO_PROXY" not in _env(plain)
    assert "files" not in json.loads(_env(plain)["SANDBOX_JOB"])

    given = _step(cluster=ACCESS)
    # The account of that namespace. Its token is not mounted by the cluster itself.
    assert given["spec"]["serviceAccountName"] == "namespace-in-falcone-staging"
    assert given["spec"]["automountServiceAccountToken"] is False
    # What the namespace's rule for the network selects it by, beside the way out.
    assert given["metadata"]["labels"]["engineering-control/cluster"] == "api"
    assert given["metadata"]["labels"]["engineering-control/egress"] == "internet"
    env = _env(given)
    assert env["KUBECONFIG"] == "/home/agent/kubeconfig"
    # The API is not reached by way of the proxy.
    assert env["NO_PROXY"] == env["no_proxy"] == "10.43.0.1"
    assert env["HTTPS_PROXY"] == "http://10.42.3.9:8888"
    # As unprivileged as every sandbox.
    assert given["spec"]["securityContext"] == plain["spec"]["securityContext"]
    assert given["spec"]["containers"][0]["securityContext"]["capabilities"] == {"drop": ["ALL"]}


def test_the_sign_in_names_files_and_one_namespace_and_holds_no_secret() -> None:
    job = json.loads(_env(_step(cluster=ACCESS))["SANDBOX_JOB"])
    (written,) = job["files"]
    assert written["path"] == "/home/agent/kubeconfig"
    config = yaml.safe_load(written["content"])
    (cluster,) = config["clusters"]
    assert cluster["cluster"] == {
        "server": "https://10.43.0.1:443",
        "certificate-authority": "/etc/engineering-control/cluster/ca.crt",
    }
    (user,) = config["users"]
    assert user["user"] == {"tokenFile": "/etc/engineering-control/cluster/token"}
    (context,) = config["contexts"]
    assert context["context"]["namespace"] == STAGING
    assert config["current-context"] == context["name"] == STAGING
    # The job's own commands are as they were.
    assert job["commands"] == [{"name": "tests", "argv": ["cargo", "test"]}]


def test_the_token_is_given_to_the_step_alone_and_nowhere_under_var_run_secrets() -> None:
    """Read on live on 14 December: falcone-serverless's compiler refuses to start where
    an identity of the cluster is mounted (/var/run/secrets, /run/secrets), and its own
    test of that refusal failed in every run of the project's signed-in sandboxes."""
    pod = _step(
        cluster=ACCESS, services=[{"name": "postgres", "image": "postgres:16", "port": 5432}]
    )
    spec = pod["spec"]
    assert spec["automountServiceAccountToken"] is False
    (volume,) = [v for v in spec["volumes"] if v["name"] == pods.CLUSTER_VOLUME]
    sources = volume["projected"]["sources"]
    assert sources[0] == {"serviceAccountToken": {"path": "token", "expirationSeconds": 3600}}
    assert sources[1]["configMap"]["name"] == "kube-root-ca.crt"
    step, *_ = spec["containers"]
    (mount,) = [m for m in step["volumeMounts"] if m["name"] == pods.CLUSTER_VOLUME]
    assert mount == {"name": pods.CLUSTER_VOLUME, "mountPath": pods.CLUSTER_FILES, "readOnly": True}
    every = [*spec["containers"], *spec.get("initContainers", [])]
    paths = [m["mountPath"] for c in every for m in c.get("volumeMounts", [])]
    assert not [p for p in paths if p.startswith(("/var/run/secrets", "/run/secrets"))]
    # The service beside the step is not given the token.
    for service in spec.get("initContainers", []):
        assert pods.CLUSTER_VOLUME not in [m["name"] for m in service.get("volumeMounts", [])]
    # The sign-in names what is mounted.
    config = yaml.safe_load(json.loads(_env(pod)["SANDBOX_JOB"])["files"][0]["content"])
    named = config["users"][0]["user"]["tokenFile"]
    assert named == f"{mount['mountPath']}/token"
    # A sandbox given no namespace has no such volume.
    assert pods.CLUSTER_VOLUME not in [v["name"] for v in _step()["spec"]["volumes"]]


def test_a_command_that_reaches_the_gateway_directly_reaches_the_api_the_same_way() -> None:
    job = {
        "files": [{"path": "/tmp/x", "content": "x"}],  # noqa: S108 - a name in a job
        "commands": [
            {"name": "agent", "argv": ["claude"], "env": {"NO_PROXY": "10.42.3.7", "A": "b"}},
            {"name": "plain", "argv": ["true"]},
        ],
    }
    done = ACCESS.job(job)
    assert done["commands"][0]["env"] == {"NO_PROXY": "10.42.3.7,10.43.0.1", "A": "b"}
    assert done["commands"][1] == {"name": "plain", "argv": ["true"]}
    assert [entry["path"] for entry in done["files"]] == ["/tmp/x", "/home/agent/kubeconfig"]  # noqa: S108
    # Said once: a job that is equipped again is given neither the address nor the file twice.
    assert ACCESS.job(done) == done


def test_what_the_account_may_do_is_said_in_one_file_of_the_installation() -> None:
    account, binding, rule = yaml.safe_load_all(
        (DEPLOY / "sandboxes" / "cluster-access.yaml").read_text()
    )
    assert account["kind"] == "ServiceAccount"
    assert account["metadata"]["name"] == pods.cluster_account(STAGING)
    assert account["metadata"]["namespace"] == SANDBOXES.namespace
    # No pod has the token unless it asks for it.
    assert account["automountServiceAccountToken"] is False
    # One namespace, and a binding there: nothing of the cluster's own.
    assert binding["kind"] == "RoleBinding" and binding["metadata"]["namespace"] == STAGING
    assert binding["subjects"] == [
        {
            "kind": "ServiceAccount",
            "name": pods.cluster_account(STAGING),
            "namespace": SANDBOXES.namespace,
        }
    ]
    assert rule["spec"]["podSelector"] == {"matchLabels": pods.CLUSTER_LABEL}
    assert rule["spec"]["policyTypes"] == ["Egress"]
    for way in rule["spec"]["egress"]:
        (to,) = way["to"]
        assert to["ipBlock"]["cidr"].endswith("/32")
    # The namespace is offered by the installation's settings, and the project of Argo
    # CD may deploy the binding there.
    settings = yaml.safe_load((DEPLOY / "base" / "configuration.yaml").read_text())["data"]
    assert json.loads(settings["ENGINEERING_SANDBOX_CLUSTER_NAMESPACES"]) == [STAGING]
    project = yaml.safe_load((DEPLOY / "argocd" / "project.yaml").read_text())
    assert STAGING in [place["namespace"] for place in project["spec"]["destinations"]]
    assert "cluster-access.yaml" in (DEPLOY / "sandboxes" / "kustomization.yaml").read_text()
    assert Settings().sandbox_cluster_namespaces == ()


def test_kubectl_is_something_the_platform_adds_checked_against_its_release() -> None:
    kubectl = provide.CATALOGUE["kubectl"]
    assert kubectl.path == ("/workspace/.provided/kubectl/bin",)
    (script,) = kubectl.commands
    assert (
        f"https://dl.k8s.io/release/{provide.KUBECTL_VERSION}/bin/linux/$arch/kubectl"
        in (script[2])
    )
    # With a sign-in the step says whether the cluster answers and what the account may
    # do; without one it says so and is done all the same.
    assert "kubectl auth can-i create pods" in script[2] and "|| true" in script[2]
    assert "has no sign-in to a cluster" in script[2]
    # Nothing is used that does not have the sum written here.
    assert script[2].count("sha256sum --check --status") == 2
    assert all(len(sum_) == 64 for sum_ in provide._KUBECTL_SUMS.values())
    assert {"dl.k8s.io", "cdn.dl.k8s.io"} <= set(provide.HOSTS)
    assert set(provide.HOSTS) <= set(Settings.model_fields["sandbox_egress_hosts"].default)

    def keys(**given: str) -> list[str]:
        return [lack["key"] for lack in provide.lacks(**given)]

    assert keys(shown="bash: line 3: kubectl: command not found") == ["kubectl"]
    assert keys(shown="could not start: [Errno 2] No such file or directory: 'kubectl'") == [
        "kubectl"
    ]
    assert keys(said="kubectl is not installed in this sandbox") == ["kubectl"]
    assert keys(said="kubectl get pods answered Forbidden") == []


def test_helm_is_something_the_platform_adds_checked_against_its_release() -> None:
    helm = provide.CATALOGUE["helm"]
    assert helm.path == ("/workspace/.provided/helm/bin",) and helm.programs == ("helm",)
    (script,) = helm.commands
    assert f"https://get.helm.sh/helm-{provide.HELM_VERSION}-linux-$arch.tar.gz" in script[2]
    # The archive is checked before anything of it is unpacked.
    checked = script[2].index("sha256sum --check --status")
    assert checked < script[2].index("tar -xzf")
    assert all(len(sum_) == 64 for sum_ in provide._HELM_SUMS.values())
    assert "get.helm.sh" in provide.HOSTS
    assert set(provide.HOSTS) <= set(Settings.model_fields["sandbox_egress_hosts"].default)

    def keys(**given: str) -> list[str]:
        return [lack["key"] for lack in provide.lacks(**given)]

    assert keys(shown="bash: line 1: helm: command not found") == ["helm"]
    # How a repair round of a chart project said it, word for word.
    assert "helm" in keys(
        said="17 alpha tests passed, but render verification remains blocked: Helm and "
        "PyYAML are unavailable, and the proxy rejected the Helm download."
    )
    assert keys(said="helm template rendered the chart with two warnings") == []


def test_the_administrator_names_the_namespace_of_those_the_installation_offers(
    world: Any,  # noqa: F811
) -> None:
    additions = SandboxAdditions(world.sessions)
    read = additions.of("falcone-workflow", (STAGING,))
    assert read["namespace"] == {"name": None, "offered": [STAGING], "in_force": False}
    with pytest.raises(ProjectInvalid, match="not a namespace this installation offers"):
        additions.set_namespace("falcone-workflow", "kube-system", (STAGING,))
    with pytest.raises(ProjectInvalid, match="it offers none"):
        additions.set_namespace("falcone-workflow", STAGING, ())
    done = additions.set_namespace("falcone-workflow", STAGING, (STAGING,))
    assert done["namespace"] == {"name": STAGING, "offered": [STAGING], "in_force": True}
    # Its runs are given kubectl with it, as something the project keeps.
    (kept,) = done["kept"]
    assert (kept["key"], kept["by"]) == ("kubectl", "administrator")
    assert STAGING in kept["why"]
    with pytest.raises(ProjectConflict, match="work there already"):
        additions.set_namespace("falcone-workflow", STAGING, (STAGING,))
    # A namespace the installation offers no longer is given to no sandbox.
    assert additions.of("falcone-workflow", ())["namespace"]["in_force"] is False
    # The run's agents are told where they stand, once, with the project's rules.
    with world.sessions() as db:
        project = db.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        told = commands_of_project(project, {"rules": ["Keep the changelog."]})
        again = commands_of_project(project, told)
    assert told["rules"] == ["Keep the changelog.", cluster_rule(STAGING)]
    assert again["rules"] == told["rules"]
    assert "kubectl" in told["additions"]
    assert STAGING in cluster_rule(STAGING) and "never change or delete" in cluster_rule(STAGING)
    taken = additions.set_namespace("falcone-workflow", None, (STAGING,))
    assert taken["namespace"]["name"] is None
    with pytest.raises(ProjectConflict, match="work in no namespace"):
        additions.set_namespace("falcone-workflow", None, (STAGING,))


@pytest.mark.asyncio
async def test_the_sandboxes_of_its_runs_work_there_from_the_next_step_on(
    world: Any,  # noqa: F811
) -> None:
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    offered = dataclasses.replace(
        world.launcher.sandboxes,
        cluster_namespaces=(STAGING,),
        cluster_server="https://10.43.0.1:443",
    )
    world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.launcher.tick()
    assert _pod(world) == "prepare"
    # The project was given nothing: a sandbox like any other.
    assert world.fake.only_pod()["spec"]["automountServiceAccountToken"] is False
    world.fake.finish(_prepared())
    await world.launcher.tick()
    # Given a namespace the installation does not offer, nothing changes either.
    SandboxAdditions(world.sessions).set_namespace("falcone-workflow", STAGING, (STAGING,))
    await world.launcher.tick()
    pod = world.fake.only_pod()
    assert pod["spec"]["serviceAccountName"] == "sandbox"
    world.fake.finish(_prepared())
    await world.launcher.tick()
    # Offered by the installation, the next step's sandbox is the namespace's account.
    world.launcher.sandboxes = offered
    await world.launcher.tick()
    pod = world.fake.only_pod()
    assert pod["spec"]["serviceAccountName"] == "namespace-in-falcone-staging"
    assert pod["spec"]["automountServiceAccountToken"] is False
    assert pods.CLUSTER_VOLUME in [v["name"] for v in pod["spec"]["volumes"]]
    assert pod["metadata"]["labels"]["engineering-control/cluster"] == "api"
    assert _env(pod)["KUBECONFIG"] == "/home/agent/kubeconfig"
    job = world.job()
    config = yaml.safe_load(job["files"][-1]["content"])
    assert config["clusters"][0]["cluster"]["server"] == "https://10.43.0.1:443"
    assert config["contexts"][0]["context"]["namespace"] == STAGING
    await world.github.aclose()


def test_the_console_asks_for_the_password_before_it_gives_a_namespace(
    world: Any,  # noqa: F811
) -> None:
    password = "correct horse battery staple 7"  # noqa: S105 - a test's own
    repository = DashboardRepository(str(world.sessions.kw["bind"].url))
    repository.initialize_password_sync(password)
    client = TestClient(
        create_app(
            settings=Settings(
                database_url=str(repository.engine.url), sandbox_cluster_namespaces=(STAGING,)
            ),
            repository=repository,
            session_key=b"g" * 48,
        ),
        base_url="https://ade.musematic.ai",
        headers={"Origin": "https://ade.musematic.ai"},
    )
    kept = "/api/dashboard/projects/falcone-workflow/sandbox-additions"
    give = "/api/dashboard/projects/falcone-workflow/cluster-namespace"
    with client:
        token = client.get("/login/challenge").json()["csrf_token"]
        client.post("/login", data={"csrf_token": token, "password": password})

        def post(path: str, **fields: Any) -> Any:
            csrf = client.get("/api/dashboard/session").json()["csrf_token"]
            return client.post(path, json={"csrf_token": csrf, **fields})

        assert client.get(kept).json()["namespace"] == {
            "name": None,
            "offered": [STAGING],
            "in_force": False,
        }
        assert post(give, namespace=STAGING).status_code == 422
        assert post(give, namespace=STAGING, current_password="not it").status_code == 403  # noqa: S106
        assert client.get(kept).json()["namespace"]["name"] is None
        assert post(give, namespace="kube-system", current_password=password).status_code == 422
        done = post(give, namespace=STAGING, current_password=password)
        assert done.status_code == 200 and done.json()["namespace"]["in_force"] is True
        assert post(give, namespace=STAGING, current_password=password).status_code == 409
        assert client.get(kept).json()["namespace"]["name"] == STAGING
        assert post(give, current_password=password).json()["namespace"]["name"] is None
    repository.engine.dispose()


def test_the_supervisor_is_told_of_the_namespace_and_reads_the_ready_issues_anew(
    world: Any,  # noqa: F811
) -> None:
    with world.sessions() as db:
        project = db.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        before = standing.survey(db, project)
        assert before["cluster_namespace"] is None
        project.cluster_namespace = STAGING
        after = standing.survey(db, project)
    assert after["cluster_namespace"] == STAGING
    # Another state of things: the project is looked at again without the day's wait.
    assert standing.signature(before) != standing.signature(after)
    assert '"cluster_namespace"' in standing.INSTRUCTIONS
    assert "in-falcone-staging" in standing.INSTRUCTIONS
    assert "reopen_item" in standing.INSTRUCTIONS
    assert standing.ORDER == "2026-12-14.namespace"
