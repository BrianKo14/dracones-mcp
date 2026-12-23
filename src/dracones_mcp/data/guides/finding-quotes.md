# Finding quotes

Goal: on-point, recent, verbatim quotes, each with a primary-source link and a timestamp. No hallucinated or paraphrased "quotes".

Where quotes live
- **Long interviews and podcasts** (YouTube)
- **Congressional testimony**: GovInfo hearing transcripts (`find_sources("hearing transcripts")`).
- **X posts by executives**: `x_search(only_handles=[...])`.
- **Essays and blog posts** by lab leaders: fetch_page.
- **Secondary collections** (PauseAI quotes page, Zvi's roundups) only lead you to the primary source. Never cite them as the source.

Steps
- `video_search("<speaker> interview <topic>", sort="date")` for recent material.
- `video_transcript(url, query='"elected" OR mandate')` returns matching passages with timestamped links. Widen `window_s` for context.
- For X: `x_search("posts by @handle about ...", only_handles=["handle"], from_date=...)`, then check the post itself with `social_fetch("/v1/twitter/tweet", {"url": ...})`.
- **Always** run `verify_quote(quote, url)`. Only `exact` or `near_verbatim` may be presented in quotation marks, and copy the returned `matched_text`, which is the source's own wording. `altered` means a number, a "not", a group or another key word is different: fix it. Read any `warning` about a negation just before the quote. Otherwise paraphrase and say so.
- Add `speaker=` and `date=` to check who the source credits and when. A name nearby isn't proof: read the snippet. `different_person_in_source` means the source has someone else with that surname.
- Note the context. Does the surrounding text change the meaning?

Output: the quote, speaker and role, date, source link with timestamp, verify_quote verdict, a one-line context note, and a recency flag.

Non-YouTube video (TikTok/IG/FB/X): `video_transcript(url)` uses ScrapeCreators (paid). Videos without captions and podcasts: `video_transcript` transcribes them locally if Whisper is installed (slow; check names and numbers before quoting).
