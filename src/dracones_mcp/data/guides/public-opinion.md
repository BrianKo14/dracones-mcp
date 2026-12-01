# Public opinion on AI: finding and reading polls

Goal: what the public (or a named audience) actually thinks, with the exact question wording, the pollster, the sponsor, the dates and the sample, from the primary source.

Steps
1. **Map it**: `find_sources("public opinion polling", kind="polling")` lists the pollsters and trackers we know, with caveats.
2. **Search the pollsters**: `org_search(query, kind="polling")` covers AIPI, Pew, Gallup, YouGov, Ipsos, AP-NORC, Rethink Priorities and Epoch's polling. Then `org_search(query, sources=["fli", "controlai", "pauseai", "cais", "govai", "stanford-ai-index", "ai-impacts"])` finds polls that orgs commissioned and expert surveys.
   - Use the sites' own words. Pollsters write "artificial intelligence", "AI", "superhuman AI", "advanced AI" and "superintelligence" for overlapping things. Rephrase 2–3 times.
   - Ready-made lists: PauseAI's polls page (`org_search(sources=["pauseai"])`), Epoch's polling waves (`epoch-polling`) and the AI Index's public-opinion chapter.
3. **Community analysis**: `forum_search(query, site="both")`. EA Forum and LessWrong posts often re-analyze polls or report message tests (Rethink Priorities, AIPI, YouGov crosstabs).
4. **Read the primary document**: toplines and crosstabs are usually PDFs. Use `fetch_page(pdf_url, find="<keyword>|<synonym>")` to get the page numbers, then `fetch_page(pdf_url, offset=<char_offset - 500>)` to read the question and answer options.
5. **Search beyond the registry**. It only covers known AI-safety orgs and the big pollsters. Use your own web search for Morning Consult, Quinnipiac, Marist, Navigator, Data for Progress, Echelon Insights, Reuters/Ipsos, NBC, Axios/Harris and UK/EU pollsters. `org_search` returns ready `site:` queries in `search_elsewhere`. `news_search` finds press coverage of new polls. Say where you looked.

Checklist for every poll you report
- **Verbatim question wording** and answer options. Leading or loaded wording changes results a lot ("Should AI companies be held accountable…").
- **Sponsor vs. pollster.** AIPI, FLI, ControlAI and PauseAI are advocacy groups. Their polls can be fine, but say who paid and check the wording. Prefer probability panels (Pew ATP, Gallup, AP-NORC AmeriSpeak) for headline numbers.
- **Fieldwork dates, sample size, population** (adults, registered voters, likely voters), **mode** (online opt-in or probability panel) and margin of error.
- **Crosstabs** for the target audience (party, age, education, region), if published.
- **Numbers from PDFs:** text extraction can scramble tables. Check each number against the page.
- Trend claims ("support is rising") need the same question asked by the same pollster over time.

Output: a table with poll, pollster/sponsor, dates, population and N, verbatim question, key result and link. Then add what's consistent across polls, what conflicts and why (wording, sample), and the gaps.
