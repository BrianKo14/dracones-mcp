# Finding quotes

Goal: on-point, recent, verbatim quotes, each with a primary-source link and a timestamp. No hallucinated or paraphrased "quotes".

Where quotes live
- **Long interviews and podcasts** (YouTube): Dwarkesh, Lex Fridman, Hard Fork, Ezra Klein, 80,000 Hours, conference talks, CNBC/Bloomberg interviews.
- **Congressional testimony**: GovInfo hearing transcripts (`find_sources("hearing transcripts")`).
- **X posts by executives**: `x_search(only_handles=[...])`.
- **Essays and blog posts** by lab leaders: fetch_page.
- **Secondary collections** (PauseAI quotes page, Zvi's roundups) only lead you to the primary source. Never cite them as the source.

Steps
1. List the likely speakers and phrasings. For "nobody elected us", try variants like "unelected", "no one voted", "democratic mandate".
2. `video_search("<speaker> interview <topic>", sort="date")` for recent material.
3. `video_transcript(url, query='"elected" OR mandate')` returns matching passages with timestamped links. Widen `window_s` for context.
4. For X: `x_search("posts by @handle about ...", only_handles=["handle"], from_date=...)`, then check the post itself with `social_fetch("/v1/twitter/tweet", {"url": ...})`.
5. **Always** run `verify_quote(quote, url)`. Only `exact` or `near_verbatim` may be presented in quotation marks. Otherwise paraphrase and say so.
6. Note the context. Does the surrounding text change the meaning? Quotes taken out of context backfire.

Output: the quote, speaker and role, date, source link with timestamp, verify_quote verdict, a one-line context note, and a recency flag.

Non-YouTube video (TikTok/IG/FB/X): `video_transcript(url)` uses ScrapeCreators (paid). For audio without captions, use `audio_transcribe` if Whisper is installed.
