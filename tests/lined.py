"""A stand-in for the model client that keeps the line.

A test that puts its own answers where the model client is has no line: nothing waits
its turn, and nothing is held when a call is sent. This wraps such a stand-in so that
its questions go through the line as the client's do: a ticket joins, takes what it
holds of the project's review tokens when it is sent, and is closed when the answer
is back."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

from engineering_control.models import calls
from engineering_control.models.service import ModelError, Question, Reply


class Lined:
    def __init__(self, sessions: Any, inner: Any) -> None:
        self.sessions, self.inner = sessions, inner
        # No such account: a lane of its own that is never full.
        self.account = uuid4()

    async def ask(self, question: Question, *, retry: bool = True, **more: Any) -> Reply:
        provider, model = question.choices[0]
        ticket = await asyncio.to_thread(
            calls.joined, self.sessions, provider=provider, model=model, account=self.account
        )
        while True:
            turn = await asyncio.to_thread(calls.enter, self.sessions, ticket, self.account)
            if turn.sent:
                break
            if turn.why:
                raise ModelError(turn.why, turn.said or "It was not sent.", later=True)
            await asyncio.sleep(max(0.02, min(turn.again, 0.2)))
        try:
            reply: Reply = await self.inner.ask(question, retry=retry, **more)
        except ModelError as error:
            await asyncio.to_thread(
                calls.ended, self.sessions, ticket, outcome=error.label, tokens=None
            )
            raise
        except BaseException:
            calls.ended(self.sessions, ticket, outcome="interrupted", tokens=None)
            raise
        await asyncio.to_thread(calls.ended, self.sessions, ticket, tokens=None)
        return reply

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)
