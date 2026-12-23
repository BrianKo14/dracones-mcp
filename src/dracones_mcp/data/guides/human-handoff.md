# Human handoff: when and how

Call `request_human(kind, instructions, url)` when:
- **hard_to_access**: the agent cannot reach the content due to technical barriers and the source seems relevant enough that it might be worth the human's time to get it.
- **login_needed**: content behind an account (private groups, Creative Center tabs, LinkedIn).
- **captcha_or_bot_wall**: a tool returned "Blocked by an anti-bot or login wall" or "refuses automated requests", and you couldn't find the same content elsewhere with your own web search.
- **forbidden_site**: sites or actions the agent must not take on its own (posting, messaging creators, purchases, anything under someone's identity).
- **judgement_call**: an ambiguous decision.
- **physical_action**: anything offline.

Write instructions the person can act on in under a minute: what to open, what to do, and what to paste back.

Paid calls: the spend guard asks automatically when a call is expensive or the session budget is reached. In clients without elicitation you'll get `HUMAN_ACTION_REQUIRED`. Ask the user in chat, and only if they explicitly agree, call `services(action="approve", tool=..., user_confirmed=true)`. Check the budget with `services(action="spend")`.

Browser: the browser uses a persistent profile. Ask the human (request_human, login_needed) to log in once in the opened window. After that, the agent can browse logged-in pages. Read only. Never post or message.
