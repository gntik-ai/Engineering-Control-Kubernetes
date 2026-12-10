"""The models an agent can work with, and how hard each can reason.

One list for everything that starts an agent: the supervisor's turns and the steps of a
flow. It is what the clients pinned in the sandbox image take (images/sandbox/node-tools):
for Claude the names its client resolves to the latest model of a family, for ChatGPT the
catalogue built into the Codex client, with the levels each model has. Another name can
always be written; the client then says whether it knows it. When the pinned clients are
replaced, this list is brought in step with them.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final

MODEL_NAME: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,59}$")

_LEVELS: Final = ("low", "medium", "high", "xhigh", "max")
EFFORTS: Final[dict[str, tuple[str, ...]]] = {
    "claude": _LEVELS,
    "chatgpt": (*_LEVELS, "ultra"),
}
MODELS: Final[dict[str, tuple[dict[str, Any], ...]]] = {
    "claude": (
        {"name": "fable", "title": "Fable", "summary": "The latest Fable model."},
        {"name": "opus", "title": "Opus", "summary": "The latest Opus model."},
        {"name": "sonnet", "title": "Sonnet", "summary": "The latest Sonnet model."},
        {"name": "haiku", "title": "Haiku", "summary": "The latest Haiku model: the fastest."},
    ),
    "chatgpt": (
        {
            "name": "gpt-6-astra",
            "title": "GPT-6-Astra",
            "summary": "Frontier intelligence for the most demanding work.",
        },
        {
            "name": "gpt-6.1-sol",
            "title": "GPT-6.1-Sol",
            "summary": "Latest workhorse model for coding and everyday work.",
        },
        {"name": "gpt-6.1-terra", "title": "GPT-6.1 Terra", "summary": "A balanced model."},
        {
            "name": "gpt-6-sol",
            "title": "GPT-6-Sol",
            "summary": "Previous generation workhorse model.",
        },
        {
            "name": "gpt-6-luna",
            "title": "GPT-6-Luna",
            "summary": "Fast and affordable model for easier tasks.",
            "efforts": _LEVELS,
        },
        {
            "name": "gpt-5.6-sol",
            "title": "GPT-5.6-Sol",
            "summary": "Older generation workhorse model.",
        },
        {
            "name": "gpt-5.6-terra",
            "title": "GPT-5.6-Terra",
            "summary": "Older balanced model for straightforward work.",
        },
        {
            "name": "gpt-5.6-luna",
            "title": "GPT-5.6-Luna",
            "summary": "Older fast and efficient model.",
            "efforts": _LEVELS,
        },
        {
            "name": "gpt-5.5",
            "title": "GPT-5.5",
            "summary": "Legacy coding model.",
            "efforts": ("low", "medium", "high", "xhigh"),
        },
    ),
}


# What a pinned client works with when it is told nothing and does not say what it took.
# Claude's client names its model in its own record of a step, so it is read there; which
# one it takes depends on the subscription. Codex's says nothing of it: this is what the
# pinned version asks for by itself (the first model of its built-in catalogue, at that
# model's own level), read from what it sent when it was run with no model named. It is
# brought in step with the client when the pinned client is replaced, as the list above.
OWN_CHOICE: Final[dict[str, dict[str, str]]] = {
    "chatgpt": {"model": "gpt-6.1-sol", "effort": "low"},
}
# What the agent of a flow's step works with where neither the step nor its agent names
# a model: the platform says it, not each client. The administrator's word (10 December):
# makers and checkers work with the latest GPT Sol and the latest Sonnet. Claude's client
# takes a family's name for its latest model. Codex's takes exact names: the latest Sol is
# the first of that family in the list above, which is kept newest first with the client.
FLOW_FAMILIES: Final[dict[str, str]] = {"claude": "sonnet", "chatgpt": "sol"}


def flow_model(provider: str | None) -> str | None:
    """The model a flow's agent is started with on that provider when nothing names one."""
    family = FLOW_FAMILIES.get(str(provider or ""))
    if family is None:
        return None
    return next(
        (
            str(model["name"])
            for model in MODELS[str(provider)]
            if model["name"] == family or str(model["name"]).endswith(f"-{family}")
        ),
        None,
    )


# How the model a step worked with is known: the client said it in its own record of the
# step, the flow named it for the step, the platform named it where the flow named none,
# or it is the pinned client's own choice (steps from before the platform named one).
SAID: Final = "said"
NAMED: Final = "named"
DEFAULT: Final = "default"
OWN: Final = "own"
# Who named a step's model, kept with it where it was the platform.
BY_PLATFORM: Final = "platform"


def worked_with(provider: str | None, chosen: Any, said: str | None) -> dict[str, str] | None:
    """The model a step's agent worked with and, where it is known, how hard it reasoned,
    with how that is known. None where nothing says it."""
    named = chosen if isinstance(chosen, dict) else {}
    own = OWN_CHOICE.get(str(provider or ""), {})
    wanted = str(named.get("model") or "").strip()
    effort = str(named.get("effort") or "").strip()
    if said and MODEL_NAME.fullmatch(said):
        found = {"model": said, "known": SAID}
    elif wanted:
        found = {"model": wanted, "known": DEFAULT if named.get("by") == BY_PLATFORM else NAMED}
    elif own:
        found = {"model": own["model"], "known": OWN}
        effort = effort or own.get("effort", "")
    else:
        return None
    return {**found, **({"effort": effort} if effort else {})}


def choices() -> dict[str, Any]:
    """What the console offers for each provider: its models and its reasoning levels, what
    its client takes by itself where that is known, and what a flow's agent is given."""
    offered: dict[str, Any] = {}
    for provider in EFFORTS:
        own = {**OWN_CHOICE[provider], "known": OWN} if provider in OWN_CHOICE else None
        offered[provider] = {
            "models": [
                {**model, "efforts": list(model.get("efforts") or EFFORTS[provider])}
                for model in MODELS[provider]
            ],
            "efforts": list(EFFORTS[provider]),
            **({"own": own} if own else {}),
            # What a flow's agent is started with where its step names nothing.
            **({"flow": flow_model(provider)} if flow_model(provider) else {}),
        }
    return offered


def problem(provider: str, model: Any, effort: Any) -> str | None:
    """What is wrong with a model and a level chosen for a provider, or None."""
    if provider not in EFFORTS:
        return f"There is no provider {provider}"
    name = str(model or "").strip()
    level = str(effort or "").strip()
    if name and not MODEL_NAME.fullmatch(name):
        return f"{name} is not a model's name"
    if level and level not in EFFORTS[provider]:
        return f"{level} is not a reasoning level of {provider}"
    known = next((item for item in MODELS[provider] if item["name"] == name), None)
    if known is not None and level and level not in (known.get("efforts") or EFFORTS[provider]):
        return f"{known['title']} has no reasoning level {level}"
    return None


def flags(provider: str, model: str | None, effort: str | None) -> list[str]:
    """What the provider's client is given to work with that model at that level. Nothing
    chosen is nothing said: the client then chooses by itself."""
    said: list[str] = []
    if provider == "claude":
        if model:
            said += ["--model", model]
        if effort:
            said += ["--effort", effort]
    elif provider == "chatgpt":
        if model:
            said += ["-m", model]
        if effort:
            said += ["-c", f"model_reasoning_effort={json.dumps(effort)}"]
    return said
