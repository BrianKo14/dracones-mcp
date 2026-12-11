# Brainstorming hypotheses and ideas

Goal: ideas with taste that are on point, novel, varied, plausible and actionable. Ground them in what audiences already care about and what has worked in comparable campaigns.

Inputs to gather first (briefly)
- What the audience already cares about and how they talk: `social_comments` on their popular posts, `social_fetch` trending and search results for their niche, and subreddits for that audience.
- What's already been tried in AI-safety comms: `forum_search("AI risk messaging", site="eaforum")`, ControlAI, PauseAI, MIRI and FLI campaigns (`find_sources(kind="org")`), and Meta ad-library ads about AI.
- Analog campaigns: climate (Yale Six Americas), anti-smoking (Truth), public health. Use `find_sources("analogous campaigns")`.
- Evidence on mechanisms: `papers_search` on fear appeals, messenger effects, identity-congruent framing.

Generating
- Produce **variety on purpose**: spread over various personas, encourage diversity but stay on point. Sample multiple ideas.
- For campaign ideas: vary the messenger (scientist, reputable person, evidence), the frame (loss of control, accountability, jobs, kids, national security, faith or stewardship), the format (story, statistic, analogy, meme, question), the emotion (concern, anger, hope, curiosity).
- For each idea think: target audience, core line, why it might work (with a mechanism or evidence link), the backlash risk, and a cheap test (a survey item or a TikTok A/B test).
- Rank by expected persuasion × reach × cost to test. Mark which ideas are speculative.

Diagnosing failures ("tested well in a survey but flopped on TikTok"): separate *persuasion* (survey) from *attention and distribution* (platform). Check the hook in the first 3 seconds, the format's fit with the platform, the comment sentiment (`social_comments` + `survey_label`), the audience reached versus the audience intended, and timing. Survey respondents are forced to pay attention. Feeds are not.
