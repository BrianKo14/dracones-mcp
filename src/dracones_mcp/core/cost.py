"""Spending guard for paid tools (ours and proxied).

Every paid tool registers a cost estimator. Before a call runs, the middleware
asks the human (via core.human) when:
  * the estimated cost of this call is above DRACONES_COST_CONFIRM_USD and the
    tool hasn't been approved for the session, or
  * the call would push the session's estimated spend past
    DRACONES_SESSION_BUDGET_USD.

A call's estimate is reserved before it runs and turned into spend (or released) when it
ends, so calls running in parallel see each other's cost. Only one prompt is open at a
time: the calls waiting behind it check again afterwards, because the answer may cover them.

Estimates are rough and list-price based. They exist to stop runaway loops,
not to do accounting.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

import mcp_types
from mcp_types import TextContent
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.tools.base import InputRequiredToolResult, ToolResult
from pydantic import BaseModel, Field

from dracones_mcp.config import get_settings
from dracones_mcp.core.human import Pending, ask_human
from dracones_mcp.core.provenance import session_key

Estimator = Callable[[dict[str, Any]], float]

_ESTIMATORS: dict[str, Estimator] = {}

# Proxied tools: (name prefix, flat estimate per call). Scite/Consensus are
# subscription-based, so their marginal cost is ~0 and they aren't listed.
PROXY_COSTS: list[tuple[str, float]] = [
    ("apify_", 0.25),  # actor runs are pay-per-result; typical small run
    ("influencers_club_", 0.05),
]


def register_cost(tool_name: str, estimator: Estimator | float) -> None:
    if isinstance(estimator, (int, float)):
        flat = float(estimator)
        _ESTIMATORS[tool_name] = lambda _args: flat
    else:
        _ESTIMATORS[tool_name] = estimator


def estimate(tool_name: str, args: dict[str, Any]) -> float:
    est = _ESTIMATORS.get(tool_name)
    if est is not None:
        try:
            return max(0.0, float(est(args or {})))
        except Exception:
            return 0.0
    for prefix, cost in PROXY_COSTS:
        if tool_name.startswith(prefix):
            return cost
    return 0.0


@dataclass
class SpendState:
    spent: float = 0.0
    reserved: float = 0.0  # estimates of the paid calls running right now
    extra_budget: float = 0.0
    approved_session: set[str] = field(default_factory=set)
    approved_once: Counter[str] = field(default_factory=Counter)  # two approvals allow two calls
    log: list[dict[str, Any]] = field(default_factory=list)
    prompting: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def budget(self) -> float:
        return get_settings().session_budget_usd + self.extra_budget

    @property
    def committed(self) -> float:
        return self.spent + self.reserved

    def objections(self, tool: str, est: float) -> tuple[bool, bool]:
        """(over the per-call threshold, over the session budget)"""
        return (est > get_settings().cost_confirm_usd and tool not in self.approved_session,
                self.committed + est > self.budget)

    def try_reserve(self, tool: str, est: float) -> bool:
        """Reserve the call's cost if it may run now. No await in here: checking and
        reserving must be one step, or parallel calls all pass the same check."""
        if any(self.objections(tool, est)):
            if self.approved_once[tool] <= 0:
                return False
            self.approved_once[tool] -= 1  # only spent on a call that needed it
        self.reserved += est
        return True


_STATE: dict[str, SpendState] = defaultdict(SpendState)


def state_for(sess: str) -> SpendState:
    return _STATE[sess]


class SpendDecision(BaseModel):
    decision: Literal["approve_once", "approve_for_session", "decline"] = Field(
        description="approve_once: run this call. approve_for_session: don't ask again for this tool "
        "(the session budget still applies). decline: don't run it."
    )


class CostGuardMiddleware(Middleware):
    async def on_call_tool(self, context: MiddlewareContext, call_next):
        params = context.message
        name = getattr(params, "name", "")
        args = getattr(params, "arguments", None) or {}
        est = estimate(name, args)
        if est <= 0:
            return await call_next(context)

        ctx = context.fastmcp_context
        st = state_for(session_key(ctx))
        if not st.try_reserve(name, est):
            async with st.prompting:
                if not st.try_reserve(name, est):  # the previous answer may have covered this call
                    blocked = await self._ask(ctx, st, name, args, est)
                    if blocked is not None:
                        return blocked
                    st.reserved += est
        try:
            result = await call_next(context)
            if not getattr(result, "is_error", False) and not isinstance(result, InputRequiredToolResult):
                st.spent += est
                st.log.append({"tool": name, "usd_est": round(est, 4)})
            return result
        finally:
            st.reserved = max(0.0, st.reserved - est)

    async def _ask(self, ctx: Any, st: SpendState, name: str, args: dict[str, Any], est: float) -> ToolResult | None:
        """Ask the human. None = approved; otherwise the result to return instead of running."""
        settings = get_settings()
        over_threshold, over_budget = st.objections(name, est)
        reason = []
        if over_threshold:
            reason.append(f"estimated {_usd(est)} > {_usd(settings.cost_confirm_usd)} per-call threshold")
        if over_budget:
            running = f", {_usd(st.reserved)} of it in calls still running" if st.reserved else ""
            reason.append(f"session spend would reach {_usd(st.committed + est)} of {_usd(st.budget)} budget{running}")
        ans = await ask_human(
            ctx,
            key="dracones_spend_approval",
            message=(f"Paid call: `{name}` with {_short_args(args)}.\n"
                     f"Estimated cost {_usd(est)} ({'; '.join(reason)}). Approve?"
                     + (f" Approving for the session also adds {_usd(max(settings.session_budget_usd, est))} to the "
                        "budget; approving once doesn't." if over_budget else "")),
            response_model=SpendDecision,
            fallback_resume=(
                f"Ask the user whether to spend ~{_usd(est)} on `{name}`. If they approve, call "
                f"`services` with action='approve', tool='{name}', scope='once' or 'session', "
                f"user_confirmed=true (and extra_budget_usd if the session budget is exhausted), "
                f"then call `{name}` again with the same arguments."
            ),
        )
        if isinstance(ans, Pending):
            if isinstance(ans.result, mcp_types.InputRequiredResult):
                return InputRequiredToolResult(ans.result)
            return _guard_result(ans.result)
        decision = (ans.content or {}).get("decision") if ans.accepted else "decline"
        if decision not in ("approve_once", "approve_for_session"):
            return _guard_result({
                "status": "DECLINED",
                "message": f"The user declined the paid call to `{name}`. Do not retry; "
                "use a free alternative or ask the user how to proceed.",
            })
        # "Once" covers this call and nothing else: the calls waiting behind it ask again.
        if decision == "approve_for_session":
            st.approved_session.add(name)
            if over_budget:
                st.extra_budget += max(settings.session_budget_usd, est)
        return None


def _guard_result(payload: dict[str, Any]) -> ToolResult:
    """The tool did not run. Report it as an error result: error results skip
    output-schema validation (the tool's schema describes its real output), and
    every LLM client shows error text to the model."""
    return ToolResult(content=[TextContent(type="text", text=json.dumps(payload))], is_error=True)


def reset_state() -> None:
    """For tests."""
    _STATE.clear()


def _usd(x: float) -> str:
    return f"${x:.2f}" if x >= 0.1 else f"${x:.4f}"


def _short_args(args: dict[str, Any]) -> str:
    s = ", ".join(f"{k}={v!r}" for k, v in list(args.items())[:6])
    return s if len(s) < 300 else s[:300] + "…"
