"""A question answered by a subscription instead of an API account.

The model client asks API accounts over HTTP. A subscription has no such door: its
client runs in a sandbox, signed in. So a question whose model is a subscription's is
handed to the sandbox runs as a run of one step, and awaited here. The answer is held to
the same shape as any other; what it cost is nothing beyond the subscription.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Final, Protocol
from uuid import UUID

from engineering_control.models import shape

# The clients a subscription is used through, as their accounts are called.
SUBSCRIPTIONS: Final = ("claude", "chatgpt")
CALLED: Final = {"claude": "Claude subscription", "chatgpt": "ChatGPT subscription"}
# A review holds a question for eight minutes at most before it takes it for lost.
WAIT_SECONDS: Final = 420
POLL_SECONDS: Final = 2.0
ENDED: Final = ("succeeded", "failed", "cancelled")
# What ended a question because of the account, and not because of the question.
ACCOUNT: Final = frozenset({"sign_in_required", "signed_out", "limited", "no_account"})


class QuestionRuns(Protocol):
    def subscription_ready(self, provider: str) -> bool: ...

    def start_question(
        self,
        *,
        provider: str,
        model: str,
        system: str,
        prompt: str,
        title: str,
        who: dict[str, str] | None = None,
    ) -> UUID: ...

    def question_state(self, run_id: UUID) -> dict[str, Any]: ...

    def forget_question(self, run_id: UUID) -> None: ...

    def request_cancel(self, run_id: UUID) -> dict[str, Any]: ...


def is_subscription(provider: str) -> bool:
    return provider in SUBSCRIPTIONS


class Refused(Exception):
    """No answer from a subscription: ``label`` as the model client names its failures."""

    def __init__(self, label: str, detail: str) -> None:
        super().__init__(detail)
        self.label, self.detail = label, detail


async def ask(
    runs: QuestionRuns,
    provider: str,
    model: str,
    system: str,
    prompt: str,
    schema: dict[str, Any],
    *,
    wait: float = WAIT_SECONDS,
    poll: float = POLL_SECONDS,
) -> dict[str, Any]:
    """Put the question to a subscription of that client and wait for what it says.
    Returns the answer as data, its text, the account and the tokens it counted."""
    if not await asyncio.to_thread(runs.subscription_ready, provider):
        raise Refused("no_account", f"No {CALLED.get(provider, provider)} is signed in.")
    started = time.monotonic()
    # Who asks goes with the question: its ticket is written where it takes an account.
    from engineering_control.models import calls

    asked = calls.who()
    run = await asyncio.to_thread(
        runs.start_question,
        provider=provider,
        model=model,
        system=system,
        prompt=prompt,
        title=f"A question to {CALLED.get(provider, provider)}",
        **({"who": asked.as_data()} if asked is not None else {}),
    )
    try:
        while True:
            found = await asyncio.to_thread(runs.question_state, run)
            if found["state"] in ENDED:
                break
            if time.monotonic() - started > wait:
                await asyncio.to_thread(runs.request_cancel, run)
                raise Refused(
                    "busy",
                    f"The {CALLED.get(provider, provider)} did not answer within "
                    f"{int(wait // 60)} minutes: no sandbox or no account was free.",
                )
            await asyncio.sleep(poll)
    finally:
        await asyncio.to_thread(runs.forget_question, run)
    output = found.get("output") or {}
    text = str(output.get("answer") or "")
    if found["state"] != "succeeded" or not text:
        outcome = str(found.get("step_outcome") or found.get("outcome") or "")
        label = "no_account" if outcome in ACCOUNT else "refused"
        raise Refused(label, str(found.get("detail") or "The subscription gave no answer."))
    data = shape.read_object(text)
    why = "it was no JSON object" if data is None else shape.problem(schema, data)
    if data is None or why:
        raise Refused("invalid", f"The answer did not have the asked shape: {why}.")
    counted = output.get("usage")
    used: dict[str, Any] = counted if isinstance(counted, dict) else {}
    return {
        "data": data,
        "text": text,
        "account_id": found.get("account_id"),
        "account": found.get("account") or "",
        "usage": {
            "input": int(used.get("input") or 0),
            "output": int(used.get("output") or 0),
            "tokens": int(used.get("input") or 0) + int(used.get("output") or 0),
            "cost": 0.0,
        },
        "seconds": time.monotonic() - started,
    }
