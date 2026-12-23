# Finding relevant studies

Goal: relevant, high-quality and recent evidence, with an honest methods critique and no fabricated citations.

Steps
1. Plan first. Break the question into distinct sub-questions. Restate the question. Put them in `research_coverage(topics=[…])` and check it before answering.

2. **Search broadly, in several fields**:
   - Start with short, broad queries to see what exists. Evaluate what's available, then progressively narrow focus. Refine with specific terms, authors, journals, or years based on what you find. Run independent searches in parallel.
   - A single fact needs about 3–10 searches. A comparison needs about 10–15 searches per side. A broad review needs many separate, clearly divided searches. Don't over-invest in simple questions.
   
   - `papers_search(query, field="social_sciences"|"psychology"|…, sort="relevance")`, then again with `sort="citations"` for the classics and `sort="recent"` or `preprints_only=true` for new work.
   - Rephrase 2–3 times with the discipline's own words, e.g. "attitude change durability", "decay of treatment effects", "persistence of persuasion".
   - Results show only the start of each abstract. Call `paper(<doi>)` for the full one of every study you may use.
   - `source="both"` adds Semantic Scholar's ranking and TLDRs.

3. **Expand with citations**: `paper(key_paper, citations="citing")` finds replications and critiques. `citations="references"` finds the foundations.

4. **Grey literature**: `forum_search(query, site="both")` (LessWrong and necessary to access the EA Forum), `org_search(query)` (inside Rethink Priorities, AI Impacts, GovAI, FLI, CAIS, Epoch, the AI Index and the pollsters) and `find_sources(kind="research")` for the Yale climate-comms program, Truth Initiative and similar. Use your own web search too, always: the registry is a starting point, not the limit.

5. **Read before judging**: fetch the PDF (`fetch_page(oa_pdf)`) for the methods section. With Scite enabled, use scite_* to see whether later papers support or dispute a claim.

6. **Deep synthesis (optional)**: with PaperQA2 installed, `paper_download` on key papers, then `paperqa_ask` for an answer with page-level citations.

Methods critique checklist
- Design: randomized? What was the control condition? Was it preregistered (see the OSF/AEA registries)?
- Sample: probability or opt-in panel? Size? Attention checks? US-representative or students?
- Outcome: stated attitude, behavioral intention, or behavior? Measured immediately, or with a delayed follow-up?
- Effect size and uncertainty, not just p-values. Multiple comparisons. Heterogeneity by audience.
- Source reputation: venue, citation count relative to its age, conflicts of interest (advocacy-funded polls).

Output format: for each study give the citation (title, authors, year, venue, DOI/URL from tool results), its key finding with numbers, a methods verdict, and its relevance to Dracones. Add a short "what the evidence says overall" and "gaps".

Standards:
- For every source cited, state the access level: full text read / abstract only / search snippet / secondhand (seen only as cited inside another work). Link the actual page that was read. Always run `verify_citation(doi, title, first_author, year, claim=<what you cite it for>)` on every paper you cite. Drop or fix anything not `verified`. A `claim_check` of `supports` may be cited as is. `partially` means narrow the claim. `uncertain`, `not_addressed` or `contradicts` mean read the paper (`full_text=true`, or `fetch_page`) before citing it for that claim.
- Prefer primary, authoritative sources. Use the papers themselves, systematic reviews and official datasets. Avoid SEO content farms and secondhand summaries, even when they rank higher.