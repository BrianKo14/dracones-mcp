# Predicting audience reactions

Goal: accurate, calibrated predictions that catch backlash. Use black-box prediction with cross-checks across several LLMs.

Steps
1. Define the audience as 3–6 concrete personas with traits, e.g. `{"name": "rural evangelical mother", "age": 41, "state": "Tennessee", "party": "Republican", "religion": "evangelical", "media": "Facebook, local radio"}`. Include a skeptic persona.
2. Put the messages in `variants`: `[{"label": "A", "message": "..."}, ...]`. Reference them in questions as `{{ scenario.message }}`.
3. Ask about outcomes that matter, not just "do you like it":
   - Concern change (`linear_scale` 1–7), credibility of the messenger, willingness to share, support for a specific bill.
   - Backlash: "Does this message feel manipulative or alarmist?" (`yes_no`) and "What's your first reaction in a few words?" (`free_text`).
4. Run `survey_simulate(questions, personas, variants, models=[≥2 different providers], iterations=3)`.
5. Read `cross_model`. Where models disagree, the prediction is uncertain, so flag it. Where they agree, that's only weak evidence, because LLMs share biases.
6. Triangulate with reality:
   - Real comments on similar messages: `social_comments` + `survey_label(instruction="reaction to the message", labels=[...])`.
   - Published message tests: `papers_search`, EA Forum write-ups.
7. Report a ranking with confidence levels, the backlash risks (and for whom), and the cheapest real test that would settle it.

Calibration notes: LLM personas exaggerate stereotypes, under-represent apathy (real people mostly don't care), and over-state persuasion. Shrink predicted differences toward zero, and trust rankings more than levels.
