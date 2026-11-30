# Sentiment analysis and reading reactions at scale

Goal: accurate labels, real themes, consistent across runs, with backlash spotted early.

Steps
1. Collect: `social_comments(url, max_comments=300)` for each post (TikTok, IG, YouTube, FB, Reddit). For X, use `x_search` on the thread, or `social_fetch` tweet details.
2. Read a sample of about 30 comments yourself first, to draft the label set.
3. Define **fixed labels** and keep them stable across campaigns so the numbers stay comparable. For example:
   - Stance toward the message: `["agrees", "disagrees", "mocking/sarcastic", "off-topic", "asks question"]`
   - Emotion: `["fear", "anger", "hope", "humor", "indifference", "confusion"]`
   - Backlash flags: `["calls it fearmongering", "calls it propaganda/astroturf", "partisan attack", "none"]`
4. `survey_label(texts, instruction="<what to judge, with one-line definitions>", labels=[...])`. Use `multi_label=true` for flags.
5. Find themes in what people say: `survey_label(texts, instruction="Main point the commenter makes about AI", labels=None)`, then merge similar theme labels yourself.
6. Weight by likes. A top comment with 5k likes matters more than 50 one-like comments.
7. Check consistency: re-run a 50-comment subset, or label with a second model, and report agreement. If it's below about 85%, fix the label definitions.

Report: label distribution (raw and like-weighted), top themes with example quotes and links, backlash signals, and caveats (bots, brigading, a comment section isn't the audience).
