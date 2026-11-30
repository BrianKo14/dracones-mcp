# Finding relevant studies (outside CS too)

Goal: relevant, high-quality and recent evidence, with an honest methods critique and no fabricated citations.

Steps
1. **Scope**: restate the question as an outcome, a population, and the kind of design that would answer it. For example: "persuasion effect decay, US adults, survey experiments with follow-up waves".
2. **Search broadly, in several fields**:
   - `papers_search(query, field="social_sciences"|"psychology"|…, sort="relevance")`, then again with `sort="citations"` for the classics and `sort="recent"` or `preprints_only=true` for new work.
   - Rephrase 2–3 times with the discipline's own words, e.g. "attitude change durability", "decay of treatment effects", "persistence of persuasion".
   - `source="both"` adds Semantic Scholar's ranking and TLDRs.
3. **Expand with citations**: `paper_citations(key_paper, direction="citing")` finds replications and critiques. `direction="references"` finds the foundations.
4. **Grey literature**: `forum_search(query, site="both")` (LessWrong and the separate EA Forum), `org_search(query)` (inside Rethink Priorities, AI Impacts, GovAI, FLI, CAIS, Epoch, the AI Index and the pollsters) and `find_sources(kind="research")` for the Yale climate-comms program, Truth Initiative and similar. If these come up thin, use your own web search too: the registry is a starting point, not the limit.
5. **Read before judging**: fetch the open-access PDF (`fetch_page(oa_pdf)`) for the methods section. With Scite enabled, use scite_* to see whether later papers support or dispute a claim.
6. **Deep synthesis (optional)**: `paper_download` on key papers, then `paperqa_ask` for an answer with page-level citations.

Methods critique checklist
- Design: randomized? What was the control condition? Was it preregistered (see the OSF/AEA registries)?
- Sample: probability or opt-in panel? Size? Attention checks? US-representative or students?
- Outcome: stated attitude, behavioral intention, or behavior? Measured immediately, or with a delayed follow-up?
- Effect size and uncertainty, not just p-values. Multiple comparisons. Heterogeneity by audience.
- Source reputation: venue, citation count relative to its age, conflicts of interest (advocacy-funded polls).

Output format: for each study give the citation (title, authors, year, venue, DOI/URL from tool results), its key finding with numbers, a methods verdict, and its relevance to Dracones. Add a short "what the evidence says overall" and "gaps".
