# Finding influencers, agencies and networks

Goal: relevant, active accounts with the right audience, accurate follower counts, a correct read of their stance on AI, and a way to contact them.

Discovery
1. Influencers.club proxy (if enabled): `influencers_club_*` discovery tools filter by niche, size, location and audience.
2. Platform search through ScrapeCreators:
   - `social_fetch("/v1/tiktok/search/users", {"query": "homeschool mom"})`
   - `social_fetch("/v1/instagram/search/profiles", {"query": "catholic teacher"})`
   - `social_fetch("/v1/tiktok/search/keyword", {"query": "ChatGPT classroom", "date_posted": "last-three-months"})` returns creators already talking about AI.
   - `social_fetch("/v1/youtube/search", {"query": "...", "type": "channel"})`
3. Expand from a good seed: look at who they follow, collaborate with, or tag. Use `/v1/tiktok/user/following` and `/v1/instagram/user/tagged-posts`.

Vetting (each candidate)
- `creator_snapshot(platform, handle)` gives real followers, median views, engagement rate, and last-post date. Drop inactive accounts (no post in more than 30 days; on X the tool only sees the most popular posts, so check recent activity with `x_search(only_handles=[…])` before calling an account inactive) and suspicious ones (engagement under 0.5% or wildly above, with many views but few comments).
- Size bands: nano under 10k, micro 10k–100k, mid 100k–500k, macro above 500k.
- Audience: `social_fetch("/v1/tiktok/user/audience", {"handle": …})` for demographics. Check that the audience is in the US.
- **Stance on AI**: search their posts for AI mentions (`video_transcript` on relevant videos, or `social_fetch` keyword search) and read the comments (`social_comments`). Classify as pro / skeptical / worried / unaware, and include evidence links.
- Risks: past controversies, partisan signals that would hurt bipartisan credibility.
- Contact: the bio link (`/v1/linktree`), `/v1/find-creator-emails`, or the management agency listed in the bio.

Agencies and networks: search "talent management <niche>" and check the bio links of vetted creators for a shared management company. Faith and teacher networks often run through associations. Use `find_sources` and fetch_page.

Output: a table of handle, platform, followers, median views, engagement %, last post, niche, AI stance (with link), audience notes, contact, and fit score with a one-line reason.
