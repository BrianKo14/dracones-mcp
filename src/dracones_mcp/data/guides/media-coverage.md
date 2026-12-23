# Media coverage of events and trends

Goal: what's getting attention, how much, among whom, and how recently. Separate the volume of engagement from whether it reached the target audience.

News
- `news_search(query, days=7)` lists stories with their URLs (GDELT, global, near-real-time). For one outlet add `domain:nytimes.com`.
- When GDELT is busy it falls back to Google News, which has no article links. Each headline then comes with a `web_search` query: run it with your own web search, open the article, and only then cite it.
- Run your own web search too. Neither index has everything.
- `news_search(query, mode="volume_timeline", days=30)` shows when a story peaked. `mode="tone_timeline"` shows its tone.
- `feeds_recent(days=7)` covers what AI-policy insiders are discussing. Techmeme shows what dominates tech news.

X / Twitter
- `x_search("Which AI news this week got the most engagement on X and who drove it?", from_date=…, to_date=…)`.
- Check the top posts' numbers with `social_fetch("/v1/twitter/tweet", {"url": …})`. Grok's summary is model-written.

TikTok / Instagram / Facebook / Reddit / YouTube
- `social_fetch(platform="tiktok", search="search")` (no endpoint, free) lists the endpoints. Then use, for example:
  - `social_fetch("/v1/tiktok/search/keyword", {"query": "AI", "date_posted": "this-week", "sort_by": "most-liked"})`
  - `social_fetch("/v1/tiktok/get-trending-feed", {"region": "US"})`
  - `social_fetch("/v2/instagram/reels/search", {"query": "artificial intelligence"})`
  - `social_fetch("/v1/reddit/search", {"query": "AI jobs", "timeframe": "week", "sort": "top"})`
  - `social_fetch("/v1/youtube/search", {"query": "AI", "uploadDate": "this_week", "sortBy": "views"})`
- Formats and hooks: watch the first 3 seconds. Use `video_transcript(url)` on top posts and read the opening lines. For TikTok Creative Center trends (hashtags, sounds, top ads), use the Apify proxy if enabled, otherwise `request_human` or the browser.
- Ad libraries: `social_fetch("/v1/facebook/adLibrary/search/ads", {"query": "artificial intelligence", "country": "US"})` shows who is paying to push which AI message.

Reporting
- For each trend or story: what it is, evidence links, engagement numbers with dates, who drove it, and audience fit (does it reach our target group?).
- Say what you couldn't see. Instagram and Facebook search coverage is partial, and private groups are invisible.
- Prefer numbers from the platform payload over model summaries.
