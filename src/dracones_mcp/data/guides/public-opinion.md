# Public opinion on AI: finding and reading polls

Goal: what the public (or a named audience) actually thinks, with the exact question wording, the pollster, the sponsor, the dates and the sample, from the primary source.

Steps
0. **Checklist**: `research_coverage(topics=[…])`. For a broad "what do Americans think about AI" question start from these, and drop what doesn't apply:
   - overall attitude (concern vs excitement) and its trend
   - perceived risks: extinction or loss of control, jobs, misinformation, privacy, children
   - support for regulation: safety testing, slowing down or pausing, liability, state vs federal
   - trust in AI companies, government and scientists
   - salience: how much it matters next to other issues, and how much people have heard
   - differences by party, age, gender, race, education and religion
   - use of AI
   - effect of question wording, and message tests
   - expert vs public opinion
1. **Map it**: `find_sources("public opinion polling", kind="polling")` lists the pollsters and trackers we know, with caveats.
2. **Search the pollsters**: `org_search(query, kind="polling")` covers Pew, Gallup, YouGov, AP-NORC, Ipsos, Quinnipiac, Marist, Morning Consult, Echelon, Navigator, Emerson, Siena, Marquette, Harris, KFF, PRRI, Cygnal, Public First, More in Common, Data for Progress, AIPI, Searchlight, Rethink Priorities, Epoch and others. It matches mostly on page titles (results marked `loose_match` are that pollster's AI polls in general: a topline often covers a topic its title doesn't name) and stops waiting for a slow site after 10-15 s: sites under `unfinished` need a second call. Then `org_search(query, sources=["fli", "controlai", "pauseai", "cais", "govai", "stanford-ai-index", "ai-impacts"])` finds polls that orgs commissioned and expert surveys.
   - Use the sites' own words. Pollsters write "artificial intelligence", "AI", "superhuman AI", "advanced AI" and "superintelligence" for overlapping things. Rephrase 2–3 times.
   - Ready-made lists: PauseAI's polls page (`org_search(sources=["pauseai"])`), Epoch's polling waves (`epoch-polling`) and the AI Index's public-opinion chapter.
3. **Community analysis**: `forum_search(query, site="both")`. EA Forum and LessWrong posts often re-analyze polls or report message tests (Rethink Priorities, AIPI, YouGov crosstabs).
4. **Search the web yourself, always.** `org_search` is not a web search. Run your own on every topic, plus "<topic> poll <year>", "<topic> toplines" and "<topic> crosstabs", for the polls it can't see: NBC, CNN, Fox, CBS, Reuters/Ipsos, NYT/Siena, AP, Axios, university and state polls, UK/EU pollsters, Monmouth's archive. `run_these_too` has ready queries. `news_search` finds press coverage of new polls.
5. **Go to the primary document.** An article or a pollster's own write-up isn't enough. `fetch_page` lists the toplines and crosstabs it links to under `primary_documents`: open them.
   - `fetch_page(pdf, find="<keyword>|<synonym>")` gives the page numbers.
   - `fetch_page(pdf, tables=true, pages="4-6")` gives the tables as rows and columns, with blank cells kept in place. Use it for every subgroup number. Reading crosstabs from the plain text mixes up columns.
   - If the number is in a chart (`charts_not_shown`, "see chart 37"), open the chart's url with `fetch_page`: images come back as a picture you can read, Datawrapper links as data. For a PDF page that is a chart: `fetch_page(pdf, look=true, pages="12")`. Interactive embeds need a browser or `request_human`. Use only numbers printed on the chart, and say they were read from a chart.
6. **Check it**: `verify_quote(url=pdf, quote="<question wording>", claim="<the number as you'll write it>", date="<field dates>")`. It also says when your number is a rounding (`rounded_from`), a difference you calculated (`calculated_from`) or has the opposite sign in the source: tell the reader.
7. **Close**: `research_coverage(web_searches=[…])`, then fill what's empty or say so.

Checklist for every poll you report
- **Verbatim question wording** and answer options. Leading or loaded wording changes results a lot ("Should AI companies be held accountable…").
- **Sponsor vs. pollster.** AIPI, FLI, ControlAI and PauseAI are advocacy groups. Their polls can be fine, but say who paid and check the wording. Prefer probability panels (Pew ATP, Gallup, AP-NORC AmeriSpeak) for headline numbers.
- **Fieldwork dates, sample size, population** (adults, registered voters, likely voters), **mode** (online opt-in or probability panel) and margin of error.
- **Crosstabs** for the target audience (party, age, education, region), if published.
- **Numbers from PDFs:** use `tables=true`, and check the row and column header of each number you quote.
- **Age.** Lead with the last 12 months. Older polls (marked `stale`) are for trends, with their date. A sitemap's "last modified" date isn't the poll's date.
- Trend claims ("support is rising") need the same question asked by the same pollster over time.

Output: a table with poll, pollster/sponsor, dates, population and N, verbatim question, key result and link. Then add what's consistent across polls, what conflicts and why (wording, sample), and the gaps: which topics came up empty, what you searched, and what you didn't try.
