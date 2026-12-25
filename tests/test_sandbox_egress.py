"""The sandboxes' way out: tunnels to named hosts on port 443, and nothing else."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from engineering_control.config import Settings
from engineering_control.sandbox import pods
from engineering_control.sandbox.egress import (
    EgressProxy,
    allowed,
    grant,
    granted,
    parse_connect,
    presented,
    public_addresses,
    read_grant_key,
)
from engineering_control.sandbox.launcher import Launcher

HOSTS = ("api.anthropic.com", "*.githubusercontent.com")


def test_a_host_is_allowed_by_its_exact_name_or_under_a_named_domain() -> None:
    assert allowed("api.anthropic.com", HOSTS)
    assert allowed("objects.githubusercontent.com", HOSTS)
    assert allowed("a.b.githubusercontent.com", HOSTS)
    # Not the domain itself, not a name that merely ends the same way, not a subdomain of
    # a host that was named exactly.
    assert not allowed("githubusercontent.com", HOSTS)
    assert not allowed("evilgithubusercontent.com", HOSTS)
    assert not allowed("x.api.anthropic.com", HOSTS)
    assert not allowed("anthropic.com", HOSTS)
    assert not allowed("example.com", HOSTS)


def test_only_a_tunnel_request_for_a_host_name_is_understood() -> None:
    assert parse_connect(b"CONNECT API.Anthropic.com:443 HTTP/1.1\r\nHost: x\r\n\r\n") == (
        "api.anthropic.com",
        443,
    )
    assert parse_connect(b"CONNECT github.com.:22 HTTP/1.1\r\n\r\n") == ("github.com", 22)
    for head in (
        b"GET http://api.anthropic.com/ HTTP/1.1\r\n\r\n",
        b"CONNECT 10.43.0.1:443 HTTP/1.1\r\n\r\n",
        b"CONNECT [::1]:443 HTTP/1.1\r\n\r\n",
        b"CONNECT localhost:443 HTTP/1.1\r\n\r\n",
        b"CONNECT api.anthropic.com HTTP/1.1\r\n\r\n",
        b"CONNECT api.anthropic.com:443\r\n\r\n",
        b"CONNECT api.anthropic.com:443 HTTP/1.1 extra\r\n\r\n",
        b"CONNECT \xff.com:443 HTTP/1.1\r\n\r\n",
    ):
        assert parse_connect(head) is None, head


def test_a_name_that_points_into_a_private_network_is_not_followed() -> None:
    def entry(address: str) -> tuple[object, ...]:
        return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))

    found = [
        entry(address)
        for address in (
            "10.43.0.1",
            "160.79.104.10",
            "127.0.0.1",
            "100.64.0.7",
            "169.254.169.254",
            "192.168.1.1",
            "160.79.104.10",
            "fd00::1",
            "2607:6bc0::10",
        )
    ]
    assert public_addresses(found) == ["160.79.104.10", "2607:6bc0::10"]


class _Proxy(EgressProxy):
    """Resolves every name to the given addresses instead of asking a name server."""

    def __init__(self, addresses: list[str], *, upstream_port: int = 443) -> None:
        super().__init__(HOSTS, upstream_port=upstream_port)
        self.addresses = addresses
        self.asked: list[str] = []

    async def _resolve(self, host: str) -> list[str]:
        self.asked.append(host)
        return public_addresses(
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 443)) for a in self.addresses]
        )


async def _ask(proxy: EgressProxy, request: bytes) -> bytes:
    server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(request)
        await writer.drain()
        answer = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        await writer.wait_closed()
    return answer


@pytest.mark.parametrize(
    ("request_", "status", "resolved"),
    [
        (b"GET http://api.anthropic.com/ HTTP/1.1\r\nHost: api.anthropic.com\r\n\r\n", 405, False),
        (b"CONNECT api.anthropic.com:80 HTTP/1.1\r\n\r\n", 403, False),
        (b"CONNECT api.anthropic.com:22 HTTP/1.1\r\n\r\n", 403, False),
        (b"CONNECT example.com:443 HTTP/1.1\r\n\r\n", 403, False),
        (
            b"CONNECT engineering-control-postgres-rw.engineering-control.svc:443 HTTP/1.1\r\n\r\n",
            403,
            False,
        ),
        (b"CONNECT 10.43.0.1:443 HTTP/1.1\r\n\r\n", 405, False),
        # On the list, but the name points into the cluster: looked up, then refused.
        (b"CONNECT api.anthropic.com:443 HTTP/1.1\r\n\r\n", 502, True),
    ],
)
def test_the_proxy_refuses_everything_but_a_tunnel_to_a_named_public_host(
    request_: bytes, status: int, resolved: bool
) -> None:
    proxy = _Proxy(["10.42.3.7", "127.0.0.1"])
    answer = asyncio.run(_ask(proxy, request_))
    assert answer.startswith(f"HTTP/1.1 {status} ".encode()), answer
    assert answer.endswith(b"\r\n\r\n")
    assert bool(proxy.asked) is resolved


def test_a_grant_opens_one_host_for_a_time_and_only_with_the_right_key() -> None:
    key, other = b"k" * 48, b"o" * 48
    token = grant(key, "staging.example.com", seconds=600, now=1_000.0)
    assert granted(key, token, "staging.example.com", now=1_500.0)
    assert not granted(key, token, "other.example.com", now=1_500.0), "that host only"
    assert not granted(key, token, "staging.example.com", now=1_601.0), "that long only"
    assert not granted(other, token, "staging.example.com", now=1_500.0), "that key only"
    expires, host, signature = (
        token.split(".", 1)[0],
        "staging.example.com",
        token.rsplit(".", 1)[1],
    )
    assert not granted(key, f"{int(expires) + 9999}.{host}.{signature}", host, now=1_500.0)
    # A grant may name several hosts, and every host under a domain, as the list does.
    several = grant(key, ["staging.example.com", "*.api.example.com"], seconds=600, now=1_000.0)
    for host in ("staging.example.com", "v1.api.example.com"):
        assert granted(key, several, host, now=1_500.0), host
    for host in ("api.example.com", "example.com", "staging.example.com.evil.net"):
        assert not granted(key, several, host, now=1_500.0), host
    for junk in ("", "x", "1.2", "soon.staging.example.com.abc", "..", "9999999999.a.b"):
        assert not granted(key, junk, "staging.example.com", now=1_500.0)

    basic = base64.b64encode(f"grant:{token}".encode()).decode()
    head = f"CONNECT staging.example.com:443 HTTP/1.1\r\nProxy-Authorization: Basic {basic}\r\n\r\n"
    assert presented(head.encode()) == token
    assert presented(b"CONNECT a.example.com:443 HTTP/1.1\r\n\r\n") is None
    assert (
        presented(b"CONNECT a.example.com:443 HTTP/1.1\r\nProxy-Authorization: Bearer x\r\n\r\n")
        is None
    )
    assert (
        presented(b"CONNECT a.example.com:443 HTTP/1.1\r\nProxy-Authorization: Basic !!\r\n\r\n")
        is None
    )

    # A host on the list needs no grant; one that is not is asked for one, and a grant
    # for another host or from another key is refused.
    proxy = EgressProxy(("github.com",), grant_key=key)
    assert proxy._may("github.com", b"CONNECT github.com:443 HTTP/1.1\r\n\r\n") is None
    live = grant(key, "staging.example.com", seconds=600)
    carrying = lambda value: (  # noqa: E731
        "CONNECT x:443 HTTP/1.1\r\nProxy-Authorization: Basic "
        + base64.b64encode(f"grant:{value}".encode()).decode()
        + "\r\n\r\n"
    ).encode()
    assert proxy._may("staging.example.com", carrying(live)) is None
    assert proxy._may("staging.example.com", b"CONNECT x:443 HTTP/1.1\r\n\r\n") == (
        "not on the list, and no grant"
    )
    assert proxy._may("evil.example.com", carrying(live)) == "not on the list, grant not good"
    assert (
        proxy._may(
            "staging.example.com", carrying(grant(other, "staging.example.com", seconds=600))
        )
        == "not on the list, grant not good"
    )
    # An installation without the key honours no grant at all.
    assert EgressProxy(("github.com",))._may("staging.example.com", carrying(live)) == (
        "not on the list"
    )


def test_the_key_of_grants_is_read_from_its_file_or_there_is_none(tmp_path: Path) -> None:
    assert read_grant_key(None) is None and read_grant_key(tmp_path / "absent") is None
    short = tmp_path / "short"
    short.write_bytes(b"too short\n")
    assert read_grant_key(short) is None
    good = tmp_path / "good"
    good.write_bytes(b"k" * 64 + b"\n")
    assert read_grant_key(good) == b"k" * 64


def test_a_tunnel_passes_bytes_both_ways_and_ends_with_either_side() -> None:
    async def scenario() -> tuple[bytes, bytes]:
        async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            data = await reader.readexactly(5)
            writer.write(b"echo:" + data)
            await writer.drain()
            writer.close()

        target = await asyncio.start_server(upstream, "127.0.0.1", 0)
        port = target.sockets[0].getsockname()[1]

        class Local(_Proxy):
            async def _resolve(self, host: str) -> list[str]:
                self.asked.append(host)
                return ["127.0.0.1"]

        proxy = Local([], upstream_port=port)
        server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
        async with target, server:
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", server.sockets[0].getsockname()[1]
            )
            writer.write(
                b"CONNECT api.anthropic.com:443 HTTP/1.1\r\nHost: api.anthropic.com:443\r\n\r\n"
            )
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            writer.write(b"hello")
            await writer.drain()
            body = await asyncio.wait_for(reader.read(), 5)
            writer.close()
            await writer.wait_closed()
        assert proxy.asked == ["api.anthropic.com"]
        return head, body

    head, body = asyncio.run(scenario())
    assert head == b"HTTP/1.1 200 Connection established\r\n\r\n"
    assert body == b"echo:hello"


def test_the_list_of_hosts_holds_names_and_narrow_domains_only() -> None:
    settings = Settings(
        sandbox_egress_hosts=(" API.Anthropic.com ", "*.example.org", "api.anthropic.com")
    )
    assert settings.sandbox_egress_hosts == ("api.anthropic.com", "*.example.org")
    for wrong in ("*.com", "*", "10.0.0.1", "http://github.com", "github.com:443", "a_b.com"):
        with pytest.raises(ValueError):
            Settings(sandbox_egress_hosts=(wrong,))
    # Every client of a subscription is on the default list; no API-key endpoint is added
    # by a wildcard.
    hosts = Settings().sandbox_egress_hosts
    assert {"api.anthropic.com", "chatgpt.com", "auth.openai.com", "github.com"} <= set(hosts)
    # The registries a Java or .NET project's dependencies come from.
    assert {"repo1.maven.org", "api.nuget.org", "builds.dotnet.microsoft.com"} <= set(hosts)
    assert not any(host.startswith("*.") for host in hosts)
    with pytest.raises(ValueError):
        Settings(sandbox_egress_host="0.0.0.0")  # noqa: S104 - refused outside a cluster
    Settings(network_boundary="cluster", sandbox_egress_host="0.0.0.0")  # noqa: S104
    for wrong in ("https://proxy:8888", "http://proxy", "http://proxy:8888/", "proxy:8888"):
        with pytest.raises(ValueError):
            Settings(sandbox_egress_proxy=wrong)


def _sandboxes(proxy: str | None) -> pods.Sandboxes:
    return pods.Sandboxes(
        namespace="engineering-control-sandboxes",
        image="ghcr.io/gntik-ai/engineering-control-kubernetes-sandbox:abc",
        pull_secret="engineering-control-registry",  # noqa: S106 - a name, not a secret
        proxy=proxy,
    )


def _pod(proxy: str | None, egress: pods.Egress) -> dict[str, Any]:
    return pods.step_pod(
        _sandboxes(proxy),
        run_id=UUID("01234567-89ab-cdef-0123-456789abcdef"),
        step="prepare",
        position=1,
        attempt=1,
        job={"commands": []},
        egress=egress,
    )


def _environment(pod: dict[str, Any]) -> dict[str, str]:
    container = pod["spec"]["containers"][0]
    return {entry["name"]: entry["value"] for entry in container["env"]}


def test_a_step_that_may_reach_out_is_pointed_at_the_proxy_and_no_other_step_is() -> None:
    out = _environment(_pod("http://10.43.12.34:8888", "internet"))
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        assert out[name] == "http://10.43.12.34:8888"
    assert set(_environment(_pod("http://10.43.12.34:8888", "none"))) == {"SANDBOX_JOB"}
    assert set(_environment(_pod(None, "internet"))) == {"SANDBOX_JOB"}


def test_the_launcher_gives_sandboxes_the_proxy_by_address() -> None:
    async def scenario() -> tuple[str | None, str | None, str | None]:
        def launcher(proxy: str | None) -> Launcher:
            return Launcher(None, None, _sandboxes(proxy), None)  # type: ignore[arg-type]

        named = (await launcher("http://localhost:8888")._sandboxes()).proxy
        addressed = (await launcher("http://10.43.12.34:8888")._sandboxes()).proxy
        absent = (await launcher(None)._sandboxes()).proxy
        return named, addressed, absent

    assert asyncio.run(scenario()) == (
        "http://127.0.0.1:8888",
        "http://10.43.12.34:8888",
        None,
    )


# --- the step's own wait for its way out -------------------------------------------------

STEP = Path(__file__).resolve().parents[1] / "images" / "sandbox" / "sandbox-step"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _step(environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    job = {"commands": [{"name": "work", "argv": ["echo", "the command ran"], "timeout": 20}]}
    return subprocess.run(  # noqa: S603 - the repository's own step runner
        [sys.executable, str(STEP)],
        env={"PATH": "/usr/bin:/bin", "SANDBOX_JOB": json.dumps(job), **environment},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_a_step_waits_until_its_way_out_opens_before_its_first_command() -> None:
    """The cluster's network rules learn of a new sandbox a moment after it has started.
    A command that connects at once (a clone) would be refused in that moment."""
    port = _free_port()

    def open_later() -> None:
        time.sleep(1.5)
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", port))
            listener.listen(4)
            listener.settimeout(20)
            with contextlib.suppress(OSError):
                listener.accept()[0].close()

    opener = threading.Thread(target=open_later)
    opener.start()
    ran = _step({"HTTPS_PROXY": f"http://127.0.0.1:{port}"})
    opener.join()
    assert ran.returncode == 0, ran.stderr
    waited, command = ran.stdout.index("for the way out"), ran.stdout.index("the command ran")
    assert waited < command, "the command ran only once the way out was open"
    assert "sandbox-step: waited 1." in ran.stdout or "sandbox-step: waited 2." in ran.stdout


def test_a_step_does_not_wait_for_ever_and_one_without_a_way_out_does_not_wait() -> None:
    closed = _free_port()
    started = time.monotonic()
    ran = _step({"https_proxy": f"http://127.0.0.1:{closed}", "SANDBOX_WAY_OUT_SECONDS": "1"})
    assert ran.returncode == 0 and 1.0 <= time.monotonic() - started < 15
    assert f"the way out at 127.0.0.1:{closed} did not open in 1 s" in ran.stdout
    assert "the command ran" in ran.stdout, "the commands run anyway and say what fails"
    # No proxy named, or a value that names none: nothing to wait for, nothing said.
    for environment in ({}, {"HTTPS_PROXY": "nonsense"}):
        started = time.monotonic()
        ran = _step(environment)
        assert ran.returncode == 0 and "way out" not in ran.stdout
        assert time.monotonic() - started < 5


# --- a client that has gone silent -------------------------------------------------------

_CLIENT = """
import json, sys, time
def say(kind, item):
    event = {"type": kind, "item": {"id": item, "type": "command_execution"}}
    print(json.dumps(event), flush=True)
say("item.started", "item_1")
time.sleep(float(sys.argv[1]))
say("item.completed", "item_1")
time.sleep(float(sys.argv[2]))
print(json.dumps({"type": "turn.completed"}), flush=True)
"""


def _client(working: float, afterwards: float, quiet: dict[str, Any] | None) -> dict[str, Any]:
    command: dict[str, Any] = {
        "name": "agent",
        "argv": [sys.executable, "-c", _CLIENT, str(working), str(afterwards)],
        "timeout": 30,
        "allow_failure": True,
    }
    if quiet:
        command["quiet"] = quiet
    ran = subprocess.run(  # noqa: S603 - the repository's own step runner
        [sys.executable, str(STEP)],
        env={"PATH": "/usr/bin:/bin", "SANDBOX_JOB": json.dumps({"commands": [command]})},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    line = next(row for row in ran.stdout.splitlines() if row.startswith("::sandbox-result::"))
    (result,) = json.loads(base64.b64decode(line.removeprefix("::sandbox-result::")))["commands"]
    return {**result, "said": ran.stderr}


def test_a_client_silent_with_nothing_under_way_is_ended_before_its_time_is_up() -> None:
    """11 December: three steps of the ChatGPT client sat silent after their last command,
    for 16 to 27 minutes, until their 50 minutes were over."""
    ended = _client(0.2, 25, {"seconds": 2})
    assert ended["silent"]["seconds"] == 2 and not ended["timed_out"]
    assert ended["seconds"] < 15 and ended["exit_code"] != 0
    assert "turn.completed" not in ended["stdout"] and "item.completed" in ended["stdout"]
    # What ran at that moment is kept, for whoever looks for the cause.
    assert "state" in ended["silent"]["ran"] and "printed nothing for 2 seconds" in ended["said"]
    # Each process is measured for a few seconds: a sleeping client carried nothing.
    ran = ended["silent"]["ran"]
    assert ran.count("bytes in 5s") >= 2 and "read 0 and wrote 0 bytes in 5s" in ran


def test_silence_while_the_client_runs_something_of_its_own_is_work() -> None:
    worked = _client(4, 0.2, {"seconds": 2})
    assert "silent" not in worked and worked["exit_code"] == 0
    assert "turn.completed" in worked["stdout"]
    # Without the rule nothing changes: a command has its time and no more is asked.
    plain = _client(0.2, 3, None)
    assert "silent" not in plain and plain["exit_code"] == 0


def test_a_client_ended_for_silence_is_said_so_and_its_work_is_kept() -> None:
    from engineering_control.sandbox import deliver
    from engineering_control.sandbox.flows import why_no_answer

    job = deliver.implement_job("chatgpt", 1, "Do the work.", "A change")
    (agent,) = [c for c in job["commands"] if c["name"] == "agent"]
    assert agent["quiet"] == {"seconds": deliver.AGENT_QUIET_SECONDS} and agent["timeout"] == 3000
    # Claude's client reports differently and has not been seen to sit silent: no rule.
    claude = deliver.implement_job("claude", 1, "Do the work.", "A change")
    assert all("quiet" not in c for c in claude["commands"])
    ended = {"name": "agent", "exit_code": -15, "timed_out": False, "silent": {"seconds": 480}}
    assert why_no_answer("chatgpt", [ended]) == (
        "its client said nothing more for 8 minutes after its last command and was ended"
    )
    assert why_no_answer("chatgpt", [{**ended, "timed_out": True}]) == "it ran out of time"


_ANSWERING = """
import json, sys, time
structured = {"decision": "APPROVE"} if sys.argv[1] == "yes" else None
print(json.dumps({"type": "result", "structured_output": structured}), flush=True)
time.sleep(float(sys.argv[2]))
"""


def _answering(answered: bool, afterwards: float, rule: dict[str, Any] | None) -> dict[str, Any]:
    command: dict[str, Any] = {
        "name": "agent",
        "argv": [sys.executable, "-c", _ANSWERING, "yes" if answered else "no", str(afterwards)],
        "timeout": 30,
        "allow_failure": True,
    }
    if rule:
        command["answered"] = rule
    ran = subprocess.run(  # noqa: S603 - the repository's own step runner
        [sys.executable, str(STEP)],
        env={"PATH": "/usr/bin:/bin", "SANDBOX_JOB": json.dumps({"commands": [command]})},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    line = next(row for row in ran.stdout.splitlines() if row.startswith("::sandbox-result::"))
    (result,) = json.loads(base64.b64decode(line.removeprefix("::sandbox-result::")))["commands"]
    return {**result, "said": ran.stderr}


def test_a_client_that_lingers_after_its_answer_is_ended_and_its_answer_stands() -> None:
    """21 December: a reviewer gave its verdict, then its client sat for half an hour on a
    test suite it had left running in the background."""
    from engineering_control.sandbox import deliver

    ended = _answering(True, 25, {"seconds": 1})
    assert ended["answered"] == {"seconds": 1} and not ended["timed_out"]
    assert ended["seconds"] < 10 and "silent" not in ended
    assert "gave its answer and was still running 1 seconds later" in ended["said"]
    assert deliver.agent_answer("claude", [ended]) == {"decision": "APPROVE"}
    # A client that ends by itself is let be; one that printed no answer is not ended.
    done = _answering(True, 0.2, {"seconds": 2})
    assert "answered" not in done and done["exit_code"] == 0
    waiting = _answering(False, 3, {"seconds": 1})
    assert "answered" not in waiting and waiting["exit_code"] == 0 and waiting["seconds"] >= 3
    # Claude's agent carries the rule; Codex's prints no such line and does not.
    claude = deliver.implement_job("claude", 1, "Do the work.", "A change")
    (agent,) = [c for c in claude["commands"] if c["name"] == "agent"]
    assert agent["answered"] == {"seconds": deliver.AGENT_ANSWERED_SECONDS}
    chatgpt = deliver.implement_job("chatgpt", 1, "Do the work.", "A change")
    assert all("answered" not in c for c in chatgpt["commands"])
