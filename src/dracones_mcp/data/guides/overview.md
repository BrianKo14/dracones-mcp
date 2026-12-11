# Overview: which tool for which job

Dracones tests many cheap messages on specific US audiences and scales the ones that measurably change minds. Most agent work falls into eight task types. Each has a playbook (`get_guide(name)`):

| Task | Playbook | Main tools |
|---|---|---|
| Find relevant studies, judge their methods | `finding-studies` | papers_search, paper_citations, fetch_page, forum_search, org_search, (scite_*, consensus_*, paper_search_*, s2_*, paperqa_ask) |
| Public opinion: find and read polls | `public-opinion` | org_search(kind="polling"), fetch_page(find=…), forum_search(site="both") |
| Find quotes (CEOs, officials, experts) | `finding-quotes` | video_search, video_transcript, x_search, fetch_page, verify_quote |
| Media coverage of events and trends | `media-coverage` | news_search, x_search, social_fetch (TikTok/IG/Reddit search), feeds_recent |
| Find influencers, agencies, networks | `influencers` | social_fetch (search users), creator_snapshot, (influencers_club_*) |
| Brainstorm hypotheses and ideas | `ideation` | find_sources, forum_search, feeds_recent, social_fetch (trending) |
| Predict audience reactions | `predicting-reactions` | survey_simulate, social_comments, papers_search |
| Sentiment / reactions at scale | `sentiment` | social_comments, survey_label |
| Write survey questions | `survey-writing` | survey_simulate (pre-test), find_sources(kind="polling") |
| Human handoff | `human-handoff` | request_human, spend_control |

General rules
- **Recency matters.** State the date range you searched. Use `days`, `from_date` and `after` filters.
- **No fabrication.** Every quote needs `verify_quote`. Every paper must come from a tool result and pass `verify_citation` (with `claim=` set to what you cite it for). Call `sources_retrieved` before the final answer to check citations.
- **Audience first.** Name the target audience. Evidence about "Americans" in general may not hold for, e.g., rural evangelicals.
- **Cost.** Free first (OpenAlex, YouTube, GDELT, forums, RSS), then paid (x_search, social_*, surveys). The spend guard may ask the user.
- **Walls.** Login, paywall or bot wall: use `request_human`. Never try to get around them.
- **Beyond the registry.** `find_sources` and `org_search` cover sources we know. When they come up thin, or the question is broader, use your own web search or `news_search` too, and say where you looked.
