"""What a sandbox is, as the cluster is asked for it.

One step of a run is one pod of the sandbox image. It is unprivileged in every respect the
cluster can enforce, has no identity towards the cluster, runs on the node reserved for
sandboxes, and sees only what is mounted into it: the run's workspace, and for an agent
step the sign-in of the one account leased to it. What it may reach on the network is a
label the network policies of the namespace act on.

The one exception is a project the administrator gave a namespace of the cluster to work
in (:class:`ClusterAccess`): the sandboxes of its runs are an account that may act in that
namespace and in no other, and may reach the cluster's API and nothing else of the cluster.

Everything here is a plain function of its arguments, so that the shape of a sandbox is
decided, and tested, in one place.
"""

from __future__ import annotations

import base64
import gzip
import json
from dataclasses import dataclass
from typing import Any, Final, Literal
from uuid import UUID

# The account and paths of the sandbox image (images/sandbox/Dockerfile).
SANDBOX_UID: Final = 10002
HOME: Final = "/home/agent"
WORKSPACE: Final = "/workspace"
ACCOUNT: Final = "/run/account"
ACCOUNT_HOME: Final = "/account-home"
# Where a step that looks at a project's application finds the test identity to sign in
# with, as the files ``username`` and ``password``.
IDENTITY: Final = "/run/application"
RUNNER: Final = "sandbox-step"
# The most one variable of a process may hold is 128 KiB: a job longer than this is
# compressed and given in parts, which the runner joins (16 December: a review whose
# prompt held 49 User Stories ended before its client started).
JOB_PART: Final = 100_000
# The container of a pod that carries the step out; what stands beside it has other names.
STEP: Final = "step"
NODE_LABEL: Final = "engineering-control/sandbox"
PART_OF: Final = {"app.kubernetes.io/part-of": "engineering-control"}


def identity_secret(project_id: UUID) -> str:
    """The Secret that holds the test identity of a project's application."""
    return f"application-{project_id}"


Egress = Literal["internet", "none"]


@dataclass(frozen=True)
class Sandboxes:
    """Where sandboxes run and what they run."""

    namespace: str
    image: str
    pull_secret: str
    service_account: str = "sandbox"
    # The proxy a step that may reach out goes through, as http://address:port. A sandbox
    # has no name server, so this is an address, not a name.
    proxy: str | None = None
    # The namespaces of the cluster a project's sandboxes can be given to work in, and
    # where the cluster's API is.
    cluster_namespaces: tuple[str, ...] = ()
    cluster_server: str | None = None


# What the sandbox of a step that is paid by an API key carries: it may reach the
# platform's gateway, and nothing else of the control plane.
GATEWAY_LABEL: Final = {"engineering-control/gateway": "client"}

# What the sandbox of a project that works in a namespace of the cluster carries: the
# namespace's rules let it reach the cluster's API (deploy/sandboxes/cluster-access.yaml).
CLUSTER_LABEL: Final = {"engineering-control/cluster": "api"}
# Where such a sandbox finds its sign-in to the cluster, and where what the sign-in names
# is put: the account's token, renewed by the kubelet, and the certificate the API is
# checked against. Not where the cluster puts them by itself (/var/run/secrets): software
# that must never run with an identity looks there and refuses, rightly, to start; a
# project's own tests of that refusal would fail in every run (falcone-serverless's
# compiler did, 14 December).
KUBECONFIG: Final = f"{HOME}/kubeconfig"
CLUSTER_FILES: Final = "/etc/engineering-control/cluster"
CLUSTER_VOLUME: Final = "cluster-access"


def cluster_account(namespace: str) -> str:
    """The account of the sandboxes' namespace that may act in that namespace. It
    exists only where the installation says so, with what it may do there."""
    return f"namespace-{namespace}"


@dataclass(frozen=True)
class ClusterAccess:
    """The namespace of the cluster a project's sandboxes work in, and where the
    cluster's API is: an address, since a sandbox has no name server."""

    namespace: str
    server: str

    @property
    def account(self) -> str:
        return cluster_account(self.namespace)

    @property
    def host(self) -> str:
        return self.server.removeprefix("https://").rsplit(":", 1)[0]

    def kubeconfig(self) -> str:
        """The sign-in as a file kubectl and every client of the cluster read. It names
        files, not secrets: the token is the pod's own and is read anew at every call."""
        return json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [
                    {
                        "name": "cluster",
                        "cluster": {
                            "server": self.server,
                            "certificate-authority": f"{CLUSTER_FILES}/ca.crt",
                        },
                    }
                ],
                "users": [{"name": "sandbox", "user": {"tokenFile": f"{CLUSTER_FILES}/token"}}],
                "contexts": [
                    {
                        "name": self.namespace,
                        "context": {
                            "cluster": "cluster",
                            "user": "sandbox",
                            "namespace": self.namespace,
                        },
                    }
                ],
                "current-context": self.namespace,
            },
            indent=1,
        )

    def job(self, job: dict[str, Any]) -> dict[str, Any]:
        """The job with the sign-in written before its commands start. A command that
        names the hosts it reaches without the proxy (the gateway's) reaches the
        cluster's API the same way."""
        commands = []
        for command in job.get("commands") or []:
            env = dict(command.get("env") or {})
            for name in ("NO_PROXY", "no_proxy"):
                if env.get(name) and self.host not in str(env[name]).split(","):
                    env[name] = f"{env[name]},{self.host}"
            commands.append({**command, "env": env} if env else command)
        files = [entry for entry in job.get("files") or [] if entry.get("path") != KUBECONFIG]
        return {
            **job,
            "commands": commands,
            "files": [*files, {"path": KUBECONFIG, "content": self.kubeconfig()}],
        }

    def volume(self) -> dict[str, Any]:
        """The token of the namespace's account and the cluster's certificate, as the
        cluster would mount them by itself, but for the step alone and where it says."""
        return {
            "name": CLUSTER_VOLUME,
            "projected": {
                "defaultMode": 0o440,
                "sources": [
                    {"serviceAccountToken": {"path": "token", "expirationSeconds": 3600}},
                    {
                        "configMap": {
                            "name": "kube-root-ca.crt",
                            "items": [{"key": "ca.crt", "path": "ca.crt"}],
                        }
                    },
                ],
            },
        }

    def environment(self) -> list[dict[str, str]]:
        return [
            {"name": "KUBECONFIG", "value": KUBECONFIG},
            # The API is a neighbour, not the internet: not by way of the proxy.
            {"name": "NO_PROXY", "value": self.host},
            {"name": "no_proxy", "value": self.host},
        ]


@dataclass(frozen=True)
class AccountMount:
    """The account leased to a step: its sign-in, and for a client that renews its sign-in
    in place, the volume that keeps it."""

    account_id: UUID
    keeps_home: bool

    @property
    def secret(self) -> str:
        return f"account-{self.account_id}"

    @property
    def home_claim(self) -> str:
        return f"account-{self.account_id}-home"


def pod_name(run_id: UUID, position: int, attempt: int) -> str:
    return f"run-{run_id.hex[:16]}-{position}-{attempt}"


def workspace_claim(run_id: UUID) -> str:
    return f"run-{run_id.hex[:16]}"


# The door of a run's workbench: the one port a sandbox listens on, open to the launcher.
BENCH_PORT: Final = 8791
BENCH_LABEL: Final = "engineering-control/bench"


BENCH_PREFIX: Final = "bench-"


def bench_name(run_id: UUID) -> str:
    return f"{BENCH_PREFIX}{run_id.hex[:16]}"


def claim(name: str, *, namespace: str, gibibytes: int, labels: dict[str, str]) -> dict[str, Any]:
    """A volume of the node's own disk. No storage class is named: the cluster's default
    decides, and the volume is made where its first pod runs, which is the sandbox node."""
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": name, "namespace": namespace, "labels": {**PART_OF, **labels}},
        "spec": {
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": f"{gibibytes}Gi"}},
        },
    }


def _way_out(sandboxes: Sandboxes, egress: Egress) -> list[dict[str, str]]:
    """A step that may reach out is told where the proxy is; that is its only way out."""
    if egress != "internet" or sandboxes.proxy is None:
        return []
    return [
        {"name": name, "value": sandboxes.proxy}
        for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
    ]


# How much a step's own /tmp may hold: the cluster ends a step that writes more there.
TMP: Final = "4Gi"
# How the platform says that a step was ended for its memory. The cluster has no sentence
# for it, only the word "OOMKilled" on the container.
OUT_OF_MEMORY: Final = "The step used more memory than its sandbox may"


def step_pod(
    sandboxes: Sandboxes,
    *,
    run_id: UUID,
    step: str,
    position: int,
    attempt: int,
    job: dict[str, Any],
    egress: Egress,
    account: AccountMount | None = None,
    workspace: str | None = None,
    cpu: str = "2",
    memory: str = "4Gi",
    deadline_seconds: int = 1800,
    labels: dict[str, str] | None = None,
    browser_grant: str | None = None,
    identity_secret: str | None = None,
    services: list[dict[str, Any]] | None = None,
    tmp: str | None = None,
    cluster: ClusterAccess | None = None,
) -> dict[str, Any]:
    """The pod of one step. ``job`` is what the runner inside executes. It holds no
    credential of an account or of GitHub's that outlives the step: at most a token the
    platform issued for this step alone and takes back when the step ends. ``services``
    are what the run was given to stand beside its steps: each starts before the step,
    is reached on the pod's own address only, and ends with it. ``tmp`` is how much the
    step's own /tmp may hold, where the run was given more than a step has otherwise.
    ``cluster`` is the namespace of the cluster the step's project works in: the pod is
    then the account of that namespace, with its token mounted, and may reach the API."""
    if cluster is not None:
        job = cluster.job(job)
    labels = {
        **(labels or {}),
        **(CLUSTER_LABEL if cluster is not None else {}),
        **PART_OF,
        "app.kubernetes.io/name": "sandbox",
        "engineering-control/run": str(run_id),
        "engineering-control/step": step,
        "engineering-control/egress": egress,
    }
    mounts: list[dict[str, Any]] = [
        {"name": "home", "mountPath": HOME},
        {"name": "tmp", "mountPath": "/tmp"},  # noqa: S108 - the pod's own empty volume
        {"name": "workspace", "mountPath": WORKSPACE},
    ]
    volumes: list[dict[str, Any]] = [
        {"name": "home", "emptyDir": {"sizeLimit": "2Gi"}},
        {"name": "tmp", "emptyDir": {"sizeLimit": tmp or TMP}},
        {"name": "workspace", "persistentVolumeClaim": {"claimName": workspace}}
        if workspace
        else {"name": "workspace", "emptyDir": {"sizeLimit": "1Gi"}},
    ]
    if identity_secret is not None:
        # The identity a step signs in to the project's application with: a test
        # identity the administrator stored for that purpose. Absent, the step starts
        # all the same and looks at what can be seen without signing in.
        mounts.append({"name": "identity", "mountPath": IDENTITY, "readOnly": True})
        volumes.append(
            {
                "name": "identity",
                "secret": {"secretName": identity_secret, "defaultMode": 0o440, "optional": True},
            }
        )
    if account is not None:
        labels["engineering-control/account"] = str(account.account_id)
        mounts.append({"name": "account", "mountPath": ACCOUNT, "readOnly": True})
        volumes.append(
            {"name": "account", "secret": {"secretName": account.secret, "defaultMode": 0o440}}
        )
        if account.keeps_home:
            mounts.append({"name": "account-home", "mountPath": ACCOUNT_HOME})
            volumes.append(
                {
                    "name": "account-home",
                    "persistentVolumeClaim": {"claimName": account.home_claim},
                }
            )
    if cluster is not None:
        mounts.append({"name": CLUSTER_VOLUME, "mountPath": CLUSTER_FILES, "readOnly": True})
        volumes.append(cluster.volume())
    beside = [_beside(service, volumes) for service in services or []]
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": pod_name(run_id, position, attempt),
            "namespace": sandboxes.namespace,
            "labels": labels,
        },
        "spec": {
            "restartPolicy": "Never",
            "activeDeadlineSeconds": deadline_seconds,
            "terminationGracePeriodSeconds": 10,
            # No identity towards the cluster, and no list of the cluster's services:
            # but for a project that works in a namespace of the cluster, whose sandboxes
            # are that namespace's account and nothing more. Its token is never mounted
            # by the cluster itself: the step is given it where its sign-in names it.
            "serviceAccountName": cluster.account if cluster else sandboxes.service_account,
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            # Only on the node reserved for sandboxes, which nothing else may use.
            "nodeSelector": {NODE_LABEL: "true"},
            "tolerations": [
                {"key": NODE_LABEL, "operator": "Equal", "value": "true", "effect": "NoSchedule"}
            ],
            "imagePullSecrets": [{"name": sandboxes.pull_secret}],
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": SANDBOX_UID,
                "runAsGroup": SANDBOX_UID,
                "fsGroup": SANDBOX_UID,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            # A service beside the step: started first, kept up while the step runs,
            # stopped when the step has ended, and no part of how the step ended.
            **({"initContainers": beside} if beside else {}),
            "containers": [
                {
                    "name": STEP,
                    "image": sandboxes.image,
                    "args": [RUNNER],
                    "workingDir": WORKSPACE,
                    "env": [
                        *job_environment(job),
                        *_way_out(sandboxes, egress),
                        *(cluster.environment() if cluster is not None else []),
                        # What the browser presents to the proxy to reach the one host
                        # that is the project's application.
                        *(
                            [{"name": "SANDBOX_BROWSER_GRANT", "value": browser_grant}]
                            if browser_grant
                            else []
                        ),
                    ],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                    "resources": {
                        "requests": {"cpu": "250m", "memory": "512Mi"},
                        "limits": {"cpu": cpu, "memory": memory},
                    },
                    "volumeMounts": mounts,
                }
            ],
            "volumes": volumes,
        },
    }


def _beside(service: dict[str, Any], volumes: list[dict[str, Any]]) -> dict[str, Any]:
    """The container of a service that stands beside a step: as unprivileged as the step
    itself, with folders of its own to write to and no way out of the pod."""
    name = f"service-{service['name']}"[:40]
    mounts = []
    for index, folder in enumerate(service.get("writable") or [], start=1):
        volume = f"{name}-{index}"
        volumes.append({"name": volume, "emptyDir": {"sizeLimit": "2Gi"}})
        mounts.append({"name": volume, "mountPath": str(folder)})
    port = int(service["port"])
    return {
        "name": name,
        "image": str(service["image"]),
        "restartPolicy": "Always",
        **({"args": [str(arg) for arg in service["args"]]} if service.get("args") else {}),
        "env": [
            {"name": str(key), "value": str(value)}
            for key, value in sorted((service.get("env") or {}).items())
        ],
        "ports": [{"containerPort": port}],
        # The step starts when the service answers on its port.
        "startupProbe": {
            "tcpSocket": {"port": port},
            "periodSeconds": 1,
            "failureThreshold": 120,
        },
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "50m", "memory": "128Mi"},
            "limits": {
                "cpu": str(service.get("cpu") or "1"),
                "memory": str(service.get("memory") or "1Gi"),
            },
        },
        "volumeMounts": mounts,
    }


def bench_pod(
    sandboxes: Sandboxes,
    *,
    run_id: UUID,
    workspace: str,
    server: str,
    token: str,
    deadline_seconds: int,
) -> dict[str, Any]:
    """The pod of a run's workbench: a sandbox like any step's, with no way out and no
    account, that stays and carries out the jobs the launcher hands it (``server`` is
    the program that does). Its label is what lets the launcher, and nothing else, in."""
    job = {
        "files": [{"path": "/tmp/workbench.py", "content": server}],  # noqa: S108 - the pod's own
        "commands": [
            {
                "name": "workbench",
                "argv": ["python3", "/tmp/workbench.py"],  # noqa: S108
                "env": {"BENCH_TOKEN": token, "BENCH_SWEEP": "1", "BENCH_PORT": str(BENCH_PORT)},
                "timeout": deadline_seconds,
                "echo": 20_000,
            }
        ],
    }
    pod = step_pod(
        sandboxes,
        run_id=run_id,
        step="workbench",
        position=0,
        attempt=0,
        job=job,
        egress="none",
        workspace=workspace,
        cpu="2",
        memory="4Gi",
        deadline_seconds=deadline_seconds,
        labels={BENCH_LABEL: "true"},
    )
    pod["metadata"]["name"] = bench_name(run_id)
    return pod


def job_environment(job: dict[str, Any]) -> list[dict[str, str]]:
    """The variables that give the runner its job: the job itself while it fits in one,
    else the job compressed, in parts that each fit, and how many parts there are.

    The cluster reads `$(NAME)` in a variable as another variable and `$$` as one `$`.
    A job holds text of every kind (a prompt, a script), so each `$` is written twice and
    the step is given the text as it was written."""
    written = json.dumps(job, separators=(",", ":"), sort_keys=True)
    if len(written.encode()) <= JOB_PART:
        return [{"name": "SANDBOX_JOB", "value": written.replace("$", "$$")}]
    packed = base64.b64encode(gzip.compress(written.encode(), mtime=0)).decode()
    parts = [packed[at : at + JOB_PART] for at in range(0, len(packed), JOB_PART)]
    return [
        {"name": "SANDBOX_JOB_PARTS", "value": str(len(parts))},
        *({"name": f"SANDBOX_JOB_{n}", "value": part} for n, part in enumerate(parts)),
    ]
