"""`services`: see or approve spending on paid calls (the spend guard lives in core/cost.py)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.core.cost import state_for
from dracones_mcp.core.provenance import session_key

TAGS = {"core"}


def register(mcp: FastMCP) -> None:
    @mcp.tool(tags=TAGS)
    def services(
        action: Literal["spend", "approve"] = "spend",
        tool: Annotated[str | None, "approve: the paid tool the user approved"] = None,
        scope: Annotated[Literal["once", "session"], "approve: this one call, or the rest of the session"] = "once",
        extra_budget_usd: Annotated[float, "approve: raise the session budget by this much"] = 0.0,
        user_confirmed: Annotated[bool, "approve: must be true, only after the user explicitly agreed"] = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Spending on paid tools.
        - spend: estimated spend this session, budget, approvals, recent paid calls.
        - approve: record the user's approval of a paid call (tool, scope, user_confirmed=true).
          Only needed in clients without elicitation, after a paid tool returned
          HUMAN_ACTION_REQUIRED. Never approve without the user's explicit consent."""
        st = state_for(session_key(ctx))
        if action == "approve":
            if not user_confirmed or not tool:
                raise ToolError("Ask the user first; then call with tool=<paid tool> and user_confirmed=true.")
            if scope == "session":
                st.approved_session.add(tool)
            else:
                st.approved_once[tool] += 1
            st.extra_budget += max(0.0, extra_budget_usd)
        return {
            "spent_usd_est": round(st.spent, 4),
            "running_usd_est": round(st.reserved, 4),
            "budget_usd": round(st.budget, 2),
            "approved_for_session": sorted(st.approved_session),
            "approved_once": sorted(st.approved_once.elements()),
            "recent_calls": st.log[-20:],
        }
