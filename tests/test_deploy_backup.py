"""The nightly dump of the platform's database and the weekly proof that it can be restored:
what its manifests promise, and what the script keeps and deletes."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
BACKUP = ROOT / "deploy" / "backup"
DUMP = "engineering-control-backup"
RESTORE = "engineering-control-restore-test"


def _load(name: str) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all((BACKUP / name).read_text()) if d]


def _pods() -> dict[str, dict[str, Any]]:
    """The pod template of each CronJob, and the pod that is started by hand."""
    found = {}
    for name in ("daily-dump.yaml", "restore-test.yaml"):
        (job,) = _load(name)
        assert job["spec"]["concurrencyPolicy"] == "Forbid"
        found[job["metadata"]["name"]] = job["spec"]["jobTemplate"]["spec"]["template"]
    (reader,) = _load("reader.yaml")
    found["backup-reader"] = reader
    return found


def _database() -> dict[str, Any]:
    text = (ROOT / "deploy" / "base" / "postgres.yaml").read_text()
    (cluster,) = [d for d in yaml.safe_load_all(text) if d]
    return cluster


def test_every_file_is_listed_except_what_is_used_by_hand() -> None:
    kustomization = yaml.safe_load((BACKUP / "kustomization.yaml").read_text())
    (scripts,) = kustomization["configMapGenerator"]
    listed = {"kustomization.yaml", *kustomization["resources"], *scripts["files"]}
    assert {p.name for p in BACKUP.iterdir()} == listed | {"reader.yaml", "restore.sh"}
    # Synchronising the platform must not apply any of it.
    base = yaml.safe_load((ROOT / "deploy" / "base" / "kustomization.yaml").read_text())
    assert not [r for r in base["resources"] if "backup" in r]


def test_the_dumps_are_kept_away_from_the_database() -> None:
    nodes = {p["spec"]["nodeSelector"]["kubernetes.io/hostname"] for p in _pods().values()}
    assert len(nodes) == 1, "the dumps are on one node's disk: every pod has to run there"
    assert nodes.isdisjoint({"node-controller", "aibot"})
    for name, pod in _pods().items():
        assert "tolerations" not in pod["spec"], name


def test_the_tools_are_those_of_the_database() -> None:
    """pg_dump refuses a server newer than itself."""
    image = _database()["spec"]["imageName"]
    for name, pod in _pods().items():
        assert [c["image"] for c in pod["spec"]["containers"]] == [image], name


def test_the_pods_run_unprivileged_and_without_a_cluster_identity() -> None:
    for name, pod in _pods().items():
        spec = pod["spec"]
        assert spec["automountServiceAccountToken"] is False, name
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        assert spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}, name
        for container in spec["containers"]:
            security = container["securityContext"]
            assert security["allowPrivilegeEscalation"] is False, name
            assert security["readOnlyRootFilesystem"] is True, name
            assert security["capabilities"] == {"drop": ["ALL"]}, name
            assert container["resources"]["limits"]["memory"], name


def test_only_the_dump_writes_and_only_the_certificate_is_taken_from_the_authority() -> None:
    for name, pod in _pods().items():
        (container,) = pod["spec"]["containers"]
        mounts = {m["name"]: m for m in container["volumeMounts"]}
        assert mounts["backups"].get("readOnly", False) is (name != DUMP), name
        for volume in pod["spec"]["volumes"]:
            if "secret" in volume:
                assert volume["secret"]["items"] == [{"key": "ca.crt", "path": "ca.crt"}], name
        names = {e["name"]: e for e in container.get("env", [])}
        if name == RESTORE:
            assert "PGPASSWORD" not in names, "the restore test needs no way to the database"
        else:
            assert names["PGSSLMODE"]["value"] == "verify-full", name
            assert "value" not in names["PGPASSWORD"], name


def test_the_dump_reaches_the_database_only_and_the_restore_test_reaches_nothing() -> None:
    policies = {
        p["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/component"]: p["spec"]
        for p in _load("network-policy.yaml")
    }
    for spec in policies.values():
        assert set(spec["policyTypes"]) == {"Ingress", "Egress"}
        assert "ingress" not in spec
    assert "egress" not in policies["restore-test"]
    to_database, to_names = policies["daily-dump"]["egress"]
    cluster = _database()["metadata"]["name"]
    assert to_database["to"] == [{"podSelector": {"matchLabels": {"cnpg.io/cluster": cluster}}}]
    assert [p["port"] for p in to_database["ports"]] == [5432]
    assert {p["port"] for p in to_names["ports"]} == {53}
    for name, pod in _pods().items():
        labels = pod["metadata"]["labels"]
        assert labels["app.kubernetes.io/name"] == DUMP, name
        wanted = "restore-test" if name == RESTORE else "daily-dump"
        assert labels["app.kubernetes.io/component"] == wanted, name


def _run(tmp_path: Path, **settings: str) -> subprocess.CompletedProcess[str]:
    """backup.sh with stand-ins for PostgreSQL's tools: a dump of two tables, three rows."""
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    text = "COPY public.alembic_version (v) FROM stdin;\n0127\n\\\\.\n"
    text += 'COPY public."order" (a) FROM stdin;\n1\n2\n\\\\.\n'
    scripts = {
        "psql": 'case "$*" in *pg_tables*) echo "${TABLES:-2}";; esac',
        "pg_dump": 'for a; do case $a in --file=*) printf dump > "${a#--file=}";; esac; done; '
        'exit "${DUMP_EXIT:-0}"',
        "pg_restore": f"printf '{text}'",
    }
    for name, body in scripts.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    backups = tmp_path / "backups"
    backups.mkdir(exist_ok=True)
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "BACKUP_DIR": str(backups), **settings}
    return subprocess.run(  # noqa: S603
        ["bash", str(BACKUP / "backup.sh")],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _older(tmp_path: Path, *stamps: str) -> None:
    (tmp_path / "backups").mkdir(exist_ok=True)
    for stamp in stamps:
        for end in ("", ".rows", ".sha256"):
            (tmp_path / "backups" / f"engineering_control-{stamp}.dump{end}").write_text("old")


def _kept(tmp_path: Path) -> list[str]:
    return sorted(p.name[20:36] for p in (tmp_path / "backups").glob("*.dump"))


def test_a_dump_gets_its_name_with_its_rows_and_its_checksum(tmp_path: Path) -> None:
    done = _run(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    (dump,) = (tmp_path / "backups").glob("*.dump")
    assert Path(f"{dump}.rows").read_text() == "alembic_version|1\norder|2\n"
    digest = hashlib.sha256(dump.read_bytes()).hexdigest()
    assert Path(f"{dump}.sha256").read_text() == f"{digest}  {dump.name}\n"
    assert dump.stat().st_mode & 0o077 == 0, "nobody else may read it"
    assert len(list((tmp_path / "backups").iterdir())) == 3


@pytest.mark.parametrize(
    "settings",
    [{"DUMP_EXIT": "1"}, {"TABLES": "3"}],
    ids=["pg_dump fails", "a table is missing from the dump"],
)
def test_a_failed_dump_leaves_the_older_ones_alone(
    tmp_path: Path, settings: dict[str, str]
) -> None:
    old = ["20260101T023000Z", "20260102T023000Z", "20260103T023000Z"]
    _older(tmp_path, *old)
    assert _run(tmp_path, KEEP_NEWEST="1", KEEP_MONTHS="1", **settings).returncode != 0
    assert _kept(tmp_path) == old
    assert not list((tmp_path / "backups").glob(".*")), "nothing half-written stays"


def test_the_newest_stay_and_the_first_of_each_of_the_last_months(tmp_path: Path) -> None:
    _older(
        tmp_path,
        "20250930T023000Z",  # a month too old
        "20251015T023000Z",
        "20251016T023000Z",
        "20251101T023000Z",
        "20251102T023000Z",
        "20251103T023000Z",
    )
    done = _run(tmp_path, KEEP_NEWEST="2", KEEP_MONTHS="3")
    assert done.returncode == 0, done.stdout + done.stderr
    kept = _kept(tmp_path)
    # Two newest (one of them just made), the first of this month, of November and of October.
    assert kept[:-1] == ["20251015T023000Z", "20251101T023000Z", "20251103T023000Z"]
    left = {p.name for p in (tmp_path / "backups").iterdir()}
    assert len(left) == 3 * len(kept), "a deleted dump takes its rows and checksum with it"
