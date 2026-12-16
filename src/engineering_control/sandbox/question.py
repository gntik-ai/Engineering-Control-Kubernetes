"""One question of a review, put to a subscription's client.

A review asks a model through an API account. Where the project's settings name a
subscription instead, the question is a run with one step: its sandbox holds the client
of a signed-in subscription and nothing to work on, no repository and no tool of the
platform. The client is given the question and what it finally says is the answer, read
by whoever asked. It is slower than an API (a sandbox has to start) and costs nothing
beyond the subscription.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Final

from engineering_control.agent_models import flags
from engineering_control.sandbox import deliver, steps
from engineering_control.sandbox.flows import MAX_ACCOUNT_RETRIES, End, Follow, Plan, Result
from engineering_control.sandbox.pods import WORKSPACE
from engineering_control.sandbox.runs import Lease, StepWork
from engineering_control.sandbox.steps import Verdict, account_setup, client_environment

ASK_SECONDS: Final = 240
ANSWER_FILE: Final = "/tmp/answer.txt"  # noqa: S108 - the pod's own empty volume
RULE: Final = (
    " You have no tools and need none. Everything you need is in the message. Answer with "
    "the JSON object alone."
)


def job(provider: str, generation: int, system: str, prompt: str, model: str | None) -> Any:
    """The client of the leased account, asked once and given no tool."""
    environment = dict(client_environment(provider))
    if provider == "claude":
        argv = [
            "claude",
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--mcp-config",
            json.dumps({"mcpServers": {}}, separators=(",", ":")),
            "--tools",
            "",
            "--disable-slash-commands",
            "--system-prompt",
            system + RULE,
            *flags(provider, model, None),
        ]
        commands = [
            {
                "name": "agent",
                "argv": argv,
                "cwd": WORKSPACE,
                "env": environment,
                "stdin": prompt,
                "timeout": ASK_SECONDS,
                "echo": 400_000,
                "allow_failure": True,
            }
        ]
    elif provider == "chatgpt":
        argv = [
            "codex",
            "exec",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            # The pod is the boundary: nothing is in it but the client and its sign-in.
            "--dangerously-bypass-approvals-and-sandbox",
            "--cd",
            WORKSPACE,
            *flags(provider, model, None),
            "--output-last-message",
            ANSWER_FILE,
            "-",
        ]
        commands = [
            {
                "name": "agent",
                "argv": argv,
                "cwd": WORKSPACE,
                "env": environment,
                "stdin": f"{system}{RULE}\n\n{prompt}",
                "timeout": ASK_SECONDS,
                "echo": 400_000,
                "allow_failure": True,
            },
            {"name": "answer", "argv": ["cat", ANSWER_FILE], "timeout": 30, "allow_failure": True},
        ]
    else:
        raise ValueError(f"no client for provider {provider}")
    return {**account_setup(provider, generation), "commands": commands}


def said(provider: str, commands: list[dict[str, Any]]) -> tuple[str | None, dict[str, int]]:
    """What the client finally said, and the tokens it says it read and wrote."""
    by_name = {str(command.get("name")): command for command in commands}
    if provider == "claude":
        agent = by_name.get("agent") or {}
        for line in reversed(str(agent.get("stdout") or "").splitlines()):
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                if event.get("is_error"):
                    return None, {}
                given = event.get("usage")
                used: dict[str, Any] = given if isinstance(given, dict) else {}
                counted = {
                    key: int(used.get(name) or 0)
                    for key, name in (("input", "input_tokens"), ("output", "output_tokens"))
                    if isinstance(used.get(name), int)
                }
                return str(event.get("result") or "").strip() or None, counted
        return None, {}
    answer = by_name.get("answer") or {}
    if answer.get("exit_code") != 0:
        return None, {}
    return str(answer.get("stdout") or "").strip() or None, {}


class Asked:
    """The flow of a question: one step, tried again on another account when the
    subscription refuses."""

    async def plan(self, item: StepWork, lease: Lease | None) -> Plan:
        if lease is None:
            raise ValueError("a question to a subscription needs an account")
        data = item.run_data
        return Plan(
            job(
                lease.provider,
                lease.generation,
                str(data.get("system") or ""),
                str(data.get("prompt") or ""),
                str(data.get("model") or "") or None,
            ),
            cpu="1",
            memory="2Gi",
            deadline_seconds=ASK_SECONDS + 120,
        )

    async def conclude(
        self, item: StepWork, commands: list[dict[str, Any]] | None, log: str
    ) -> Result:
        if not commands:
            return Result(Verdict(False, "no_result", "The sandbox ended without a result."))
        provider = item.provider or ""
        agent = next((c for c in commands if c.get("name") in ("agent", "setup")), commands[0])
        answer, used = said(provider, commands)
        if answer is not None:
            return Result(
                Verdict(True, "answered", None, account_state="ready"),
                output={"answer": answer[:400_000], "usage": used},
            )
        problem = (
            Verdict(
                False,
                "sign_in_required",
                "The stored sign-in could not be used.",
                account_state="sign_in_required",
                account_reason="The stored sign-in could not be read. Sign the account in again.",
            )
            if agent.get("name") == "setup"
            else steps.account_problem(
                {"stdout": deliver.agent_errors(provider, commands)}, datetime.now(UTC)
            )
        )
        if problem is not None:
            retries = int(item.input.get("account_retries") or 0)
            if retries >= MAX_ACCOUNT_RETRIES:
                return Result(problem)
            return Result(
                Verdict(
                    True,
                    problem.outcome,
                    f"{problem.detail} The question is put to another account.",
                    account_state=problem.account_state,
                    account_reason=problem.account_reason,
                    limited_until=problem.limited_until,
                    model_only=problem.model_only,
                ),
                follow=(
                    Follow(
                        "answer",
                        str(item.run_data.get("provider") or provider),
                        {**item.input, "account_retries": retries + 1},
                    ),
                ),
            )
        if agent.get("timed_out"):
            return Result(Verdict(False, "timed_out", "The subscription did not answer in time."))
        tail = " ".join(deliver.agent_errors(provider, commands).split())[-300:]
        return Result(Verdict(False, "no_answer", f"The client ended without an answer. {tail}"))

    async def done(self, item: StepWork) -> End:
        return End("succeeded", "answered")

    async def ended(self, item: StepWork) -> None:
        return None
