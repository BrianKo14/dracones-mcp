# Human handoff: when and how

Call `request_human(kind, instructions, url)` when:
- **login_needed**: content behind an account (private groups, Creative Center tabs, LinkedIn).
- **captcha_or_bot_wall**: a tool returned "Blocked by an anti-bot or login wall". Never try to get around it (no header spoofing, no proxies, no CAPTCHA solvers).
- **forbidden_site**: sites or actions the agent must not take on its own (posting, messaging creators, purchases, anything under someone's identity).
- **paywall**: paywalled papers or articles. Ask the human for a copy, or use institutional access.
- **judgement_call**: an ambiguous decision with real consequences (which influencers to contact, whether a message crosses an ethical line).
- **physical_action**: anything offline.

Write instructions the person can act on in under a minute: what to open, what to do, and what to paste back.

Paid calls: the spend guard asks automatically when a call is expensive or the session budget is reached. In clients without elicitation you'll get `HUMAN_ACTION_REQUIRED`. Ask the user in chat, and only if they explicitly agree, call `spend_control(action="approve", ...)`. Check the budget with `spend_control()`.

Browser (if DRACONES_PROXIES includes playwright): the browser uses a persistent profile. Ask the human (request_human, login_needed) to log in once in the opened window. After that, the agent can browse logged-in pages. Read only. Never post or message.
