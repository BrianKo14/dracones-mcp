# Writing survey questions

Goal: clear, unbiased items that follow survey-design best practice and actually separate the things we need to separate.

Principles
- **One idea per question.** No double-barreled items ("risky and should be regulated").
- **Neutral wording.** No loaded terms, no premise in the question ("Given that AI could kill us all…"), and present both sides when giving a framing ("Some people say… others say…").
- **Balanced scales** with a midpoint and a "don't know" option where it's plausible. Label every point, or at least the endpoints.
- **Order effects.** Ask general before specific, and put open-ended items before closed items on the same topic. Randomize option order (except ordinal scales) and randomize treatment order.
- **Measure behavior, not just agreement.** Separate "agrees AI is risky" from "would act or vote on it". Use issue-priority rankings (top-5 issue), willingness-to-act items (sign, share, contact a representative), and vote trade-offs.
- **Control conditions.** For message tests, randomly assign a control: a placebo text of the same length on an unrelated topic, or no message. Pre/post designs inflate effects, so prefer a between-subjects design.
- **Attention checks** and an honesty prompt. Watch for straight-lining.
- **Borrow validated items.** Check Pew, Gallup, YouGov and AIPI wordings (`find_sources(kind="polling")`) so results can be compared to benchmarks. Roper iPoll has historical items (`request_human` for access).
- **Open-ended "own words" items** go first, are neutral, and don't suggest topics: "When you think about artificial intelligence, what, if anything, worries you?"

Pre-testing
1. Draft the items.
2. `survey_simulate` with diverse personas (low-education, older, skeptical, non-native English) and 2+ models. Look for: answers bunched at one end (ceiling effects), "don't know" spikes (confusing wording), free-text misreadings, and wording variants that move answers suspiciously much (leading wording).
3. Revise. For a wording comparison, put the alternatives in `variants` and check whether the difference is plausible and large enough to detect with your sample size.

Output: the final items with types and options, randomization notes, the control condition, the analysis plan (the comparison that answers the question), and a sample-size note.
