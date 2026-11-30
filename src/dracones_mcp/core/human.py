"""Human-in-the-loop via MCP elicitation, with a fallback for clients without it.

Three paths, picked automatically:

1. Handshake-era client (protocol <= 2025-11-25) that declared `elicitation`:
   we call `ctx.elicit()` and the client shows a form right away.
2. Modern client (protocol 2026-07-28) that declared `elicitation`: the server
   can't push requests any more (SEP-2322). We return an `InputRequiredResult`.
   The client shows the form and retries the same tool call with the answer
   attached, which we read from `ctx.input_responses`.
3. Client without elicitation (many non-Claude clients): we return a
   `HUMAN_ACTION_REQUIRED` payload that tells the LLM to ask the user in chat
   and call the tool again with the user's answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import mcp_types
from fastmcp import Context
from fastmcp.server.elicitation import get_elicitation_schema
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel


@dataclass
class Answer:
    action: str  # "accept" | "decline" | "cancel"
    content: dict[str, Any] | None
    via: str  # "elicitation" | "chat"

    @property
    def accepted(self) -> bool:
        return self.action == "accept"


@dataclass
class Pending:
    """Return `.result` from the tool as-is. The human hasn't answered yet."""

    result: Any


def client_supports_elicitation(ctx: Context | None) -> bool:
    if ctx is None:
        return False
    try:
        caps = ctx.session.client_capabilities
    except Exception:
        return False
    return bool(caps is not None and getattr(caps, "elicitation", None) is not None)


def is_modern(ctx: Context | None) -> bool:
    try:
        rc = ctx.request_context if ctx else None
    except Exception:
        return False
    return bool(rc is not None and rc.protocol_version in MODERN_PROTOCOL_VERSIONS)


def _prior_response(ctx: Context | None, key: str) -> Answer | None:
    if ctx is None:
        return None
    try:
        responses = ctx.input_responses
    except Exception:
        return None
    if not responses or key not in responses:
        return None
    r = responses[key]
    action = getattr(r, "action", None)
    if action is None:
        return None
    return Answer(action=action, content=getattr(r, "content", None), via="elicitation")


async def ask_human(
    ctx: Context | None,
    *,
    key: str,
    message: str,
    response_model: type[BaseModel],
    fallback_resume: str,
) -> Answer | Pending:
    """Ask the human. Returns an Answer, or a Pending whose `.result` the tool
    must return (an InputRequiredResult or a HUMAN_ACTION_REQUIRED payload).

    `fallback_resume` tells the LLM how to continue in chat-only clients, e.g.
    "call request_human again with human_response='<what the user said>'".
    """
    prior = _prior_response(ctx, key)
    if prior is not None:
        return prior

    if client_supports_elicitation(ctx):
        if is_modern(ctx):
            schema = get_elicitation_schema(response_model)
            req = mcp_types.ElicitRequest(
                params=mcp_types.ElicitRequestFormParams(message=message, requested_schema=schema)
            )
            return Pending(mcp_types.InputRequiredResult(input_requests={key: req}))
        res = await ctx.elicit(message, response_type=response_model)  # type: ignore[union-attr]
        action = getattr(res, "action", "cancel")
        data = getattr(res, "data", None)
        if isinstance(data, BaseModel):
            content = data.model_dump()
        elif isinstance(data, dict):
            content = data
        elif data is None:
            content = None
        else:
            content = {"value": data}
        return Answer(action=action, content=content, via="elicitation")

    fields = {
        name: (f.description or "") for name, f in response_model.model_fields.items()
    }
    return Pending(
        {
            "status": "HUMAN_ACTION_REQUIRED",
            "message_for_user": message,
            "fields_to_collect": fields,
            "how_to_resume": fallback_resume,
            "note": "This client does not support MCP elicitation. Ask the user in chat; do not guess the answer.",
        }
    )
