"""`surveys` toolset: Expected Parrot EDSL for simulated survey respondents ("silicon
samples") and consistent LLM labeling of text at scale.

Uses:
- Predicting audience reactions: run message variants × personas × several
  models, and look at the spread between models (black-box prediction with LLM
  cross-checking).
- Survey writing: pre-test question wording for confusion, leading effects and
  ceiling effects before paying for real respondents.
- Sentiment / themes at scale: label hundreds of comments with one fixed
  instruction and fixed labels, so runs are consistent.

Simulated respondents are a screening tool, not evidence about real people.
Every result says so.

Optional dependency: `uv sync --extra edsl`. Auth: EXPECTED_PARROT_API_KEY (one key
for all models via Expected Parrot's proxy), or provider keys (OPENAI_API_KEY,
ANTHROPIC_API_KEY, …) in the environment.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import statistics
from collections import Counter, defaultdict
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from dracones_mcp.config import get_settings
from dracones_mcp.core.cost import register_cost
from dracones_mcp.core.output import stdout_to_stderr

TAGS = {"surveys"}
CAVEAT = ("Simulated LLM respondents: use to screen wordings and spot likely backlash, "
          "not as evidence about real people. Validate winners with a real panel.")
USD_PER_LLM_CALL = 0.001

QType = Literal["multiple_choice", "checkbox", "linear_scale", "likert_five", "yes_no", "numerical", "free_text"]
CATEGORICAL = {"multiple_choice", "likert_five", "yes_no"}
NUMERIC = {"linear_scale", "numerical"}


class SurveyQuestion(BaseModel):
    name: str = Field(description="Short snake_case id, e.g. 'concern'")
    text: str = Field(description="Question text. May reference variant fields as {{ scenario.message }}")
    type: QType = "multiple_choice"
    options: list[str] | None = Field(None, description="Options for multiple_choice/checkbox")
    scale_min: int = 1
    scale_max: int = 5
    scale_labels: dict[str, str] | None = Field(None, description="e.g. {'1': 'Not at all', '5': 'Extremely'}")


def edsl_available() -> bool:
    return importlib.util.find_spec("edsl") is not None


def _prepare_auth() -> dict[str, Any]:
    s = get_settings()
    if s.expected_parrot_api_key:
        os.environ.setdefault("EXPECTED_PARROT_API_KEY", s.expected_parrot_api_key)
        return {"use_api_proxy": True, "disable_remote_cache": False}
    return {"use_api_proxy": False, "disable_remote_cache": True}


def _build_question(q: SurveyQuestion) -> Any:
    from edsl import (QuestionCheckBox, QuestionFreeText, QuestionLikertFive, QuestionLinearScale,
                      QuestionMultipleChoice, QuestionNumerical, QuestionYesNo)

    common = {"question_name": q.name, "question_text": q.text}
    if q.type == "multiple_choice":
        if not q.options:
            raise ToolError(f"Question {q.name}: multiple_choice needs options.")
        return QuestionMultipleChoice(**common, question_options=q.options, include_comment=False)
    if q.type == "checkbox":
        if not q.options:
            raise ToolError(f"Question {q.name}: checkbox needs options.")
        return QuestionCheckBox(**common, question_options=q.options, include_comment=False)
    if q.type == "linear_scale":
        labels = {int(k): v for k, v in (q.scale_labels or {}).items()} or None
        return QuestionLinearScale(**common, question_options=list(range(q.scale_min, q.scale_max + 1)),
                                   option_labels=labels, include_comment=False)
    if q.type == "likert_five":
        return QuestionLikertFive(**common, include_comment=False)
    if q.type == "yes_no":
        return QuestionYesNo(**common, include_comment=False)
    if q.type == "numerical":
        return QuestionNumerical(**common, include_comment=False)
    return QuestionFreeText(**common)


def _label(d: dict[str, Any], max_len: int = 60) -> str:
    if not d:
        return "default"
    for k in ("label", "name", "persona", "id"):
        if d.get(k):
            return str(d[k])[:max_len]
    return json.dumps(d, ensure_ascii=False)[:max_len]


def _run_edsl(questions: list[SurveyQuestion], personas: list[dict[str, Any]], variants: list[dict[str, Any]],
              models: list[str], n: int) -> list[dict[str, Any]]:
    with stdout_to_stderr():
        from edsl import Agent, AgentList, Model, ModelList, Scenario, ScenarioList, Survey

        survey = Survey(questions=[_build_question(q) for q in questions])
        job = survey
        if variants:
            job = job.by(ScenarioList([Scenario(v) for v in variants]))
        agents = AgentList([Agent(traits=p) for p in personas]) if personas else None
        if agents:
            job = job.by(agents)
        job = job.by(ModelList([Model(m) for m in models]))
        results = job.run(n=n, progress_bar=False, **_prepare_auth())
        return results.to_dicts()


def _aggregate(rows: list[dict[str, Any]], questions: list[SurveyQuestion], personas: list[dict[str, Any]],
               variants: list[dict[str, Any]]) -> dict[str, Any]:
    trait_keys = {k for p in personas for k in p}
    var_keys = {k for v in variants for k in v}

    def group_of(r: dict[str, Any]) -> tuple[str, str, str]:
        persona = {k: r.get(k) for k in trait_keys if k in r}
        variant = {k: r.get(k) for k in var_keys if k in r}
        return str(r.get("model")), _label(persona), _label(variant)

    out: dict[str, Any] = {}
    for q in questions:
        groups: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
        failures = 0
        for r in rows:
            a = r.get(q.name)
            if a is None:
                failures += 1
                continue
            groups[group_of(r)].append(a)
        table = []
        for (model, persona, variant), answers in sorted(groups.items()):
            cell: dict[str, Any] = {"model": model, "persona": persona, "variant": variant, "n": len(answers)}
            if q.type in CATEGORICAL:
                cell["distribution"] = dict(Counter(map(str, answers)).most_common())
            elif q.type == "checkbox":
                cell["distribution"] = dict(Counter(x for a in answers for x in (a if isinstance(a, list) else [a])).most_common())
            elif q.type in NUMERIC:
                nums = [float(a) for a in answers if isinstance(a, (int, float)) or str(a).replace(".", "", 1).isdigit()]
                cell["mean"] = round(statistics.mean(nums), 2) if nums else None
                cell["sd"] = round(statistics.pstdev(nums), 2) if len(nums) > 1 else None
            else:
                cell["samples"] = [str(a)[:300] for a in answers[:5]]
            table.append(cell)

        summary: dict[str, Any] = {"type": q.type, "cells": table, "failed_answers": failures}
        # Cross-model check: does the conclusion depend on which model you ask?
        by_pv: dict[tuple[str, str], dict[str, Any]] = defaultdict(dict)
        for c in table:
            key = (c["persona"], c["variant"])
            if q.type in CATEGORICAL and c.get("distribution"):
                by_pv[key][c["model"]] = next(iter(c["distribution"]))
            elif q.type in NUMERIC and c.get("mean") is not None:
                by_pv[key][c["model"]] = c["mean"]
        if by_pv and len({c["model"] for c in table}) > 1:
            checks = []
            for (persona, variant), per_model in by_pv.items():
                if q.type in CATEGORICAL:
                    agree = len(set(per_model.values())) == 1
                    checks.append({"persona": persona, "variant": variant, "modal_by_model": per_model, "models_agree": agree})
                else:
                    vals = list(per_model.values())
                    checks.append({"persona": persona, "variant": variant, "mean_by_model": per_model,
                                   "model_spread": round(max(vals) - min(vals), 2)})
            summary["cross_model"] = checks
        # Variant ranking for numeric questions
        if q.type in NUMERIC and variants:
            per_var: dict[str, list[float]] = defaultdict(list)
            for c in table:
                if c.get("mean") is not None:
                    per_var[c["variant"]].append(c["mean"])
            summary["variant_ranking"] = sorted(
                ({"variant": v, "mean_of_cell_means": round(statistics.mean(m), 2)} for v, m in per_var.items()),
                key=lambda x: -x["mean_of_cell_means"])
        out[q.name] = summary
    return out


def _sim_cost(args: dict[str, Any]) -> float:
    nq = len(args.get("questions") or []) or 1
    npers = len(args.get("personas") or []) or 1
    nvar = len(args.get("variants") or []) or 1
    nmod = len(args.get("models") or []) or len(get_settings().edsl_default_models.split(","))
    return nq * npers * nvar * nmod * int(args.get("iterations", 1) or 1) * USD_PER_LLM_CALL


register_cost("survey_simulate", _sim_cost)
register_cost("survey_label", lambda a: len(a.get("texts") or []) * USD_PER_LLM_CALL)


def register(mcp: FastMCP) -> None:
    if not edsl_available():
        @mcp.tool(tags=TAGS, annotations={"readOnlyHint": True})
        def survey_simulate() -> str:
            """(Unavailable) Simulated survey respondents via Expected Parrot EDSL."""
            raise ToolError("EDSL isn't installed. Run `uv sync --extra edsl` in the dracones-mcp repo and restart.")
        return

    @mcp.tool(tags=TAGS, annotations={"readOnlyHint": True, "openWorldHint": True})
    async def survey_simulate(
        questions: list[SurveyQuestion],
        personas: Annotated[
            list[dict[str, Any]] | None,
            "Respondent personas as trait dicts, e.g. [{'name':'rural evangelical mom','age':38,'party':'R'}]",
        ] = None,
        variants: Annotated[
            list[dict[str, Any]] | None,
            "Message/wording variants, referenced in question text as {{ scenario.<key> }}, "
            "e.g. [{'label':'A','message':'...'},{'label':'B','message':'...'}]",
        ] = None,
        models: Annotated[list[str] | None, "LLMs to ask (default from DRACONES_EDSL_MODELS)"] = None,
        iterations: Annotated[int, "Repeats per cell (more = smoother distributions, more cost)"] = 1,
    ) -> dict[str, Any]:
        """Simulate how personas answer a survey, across message variants and several
        LLMs (Expected Parrot EDSL). Returns answer distributions or means per model ×
        persona × variant, a cross-model agreement check, and a variant ranking.
        Use it to rank messages, predict backlash, and pre-test question wording."""
        mods = models or [m.strip() for m in get_settings().edsl_default_models.split(",") if m.strip()]
        # EDSL reserves the trait key "name"; accept it and store it as "persona".
        pers = [{("persona" if k == "name" else k): v for k, v in p.items()} for p in (personas or [])]
        vars_ = variants or []
        names = [q.name for q in questions]
        clash = set(names) & ({k for p in pers for k in p} | {k for v in vars_ for k in v})
        if clash:
            raise ToolError(f"Question names collide with persona/variant keys: {clash}. Rename the questions.")
        try:
            rows = await asyncio.to_thread(_run_edsl, questions, pers, vars_, mods, max(1, iterations))
        except ToolError:
            raise
        except Exception as e:
            raise ToolError(f"EDSL run failed: {type(e).__name__}: {str(e)[:500]}. Check EXPECTED_PARROT_API_KEY "
                            "or provider keys, and model names.") from e
        return {"caveat": CAVEAT, "models": mods, "respondent_rows": len(rows),
                "questions": _aggregate(rows, questions, pers, vars_)}

    @mcp.tool(tags=TAGS, annotations={"readOnlyHint": True, "openWorldHint": True})
    async def survey_label(
        texts: Annotated[list[str], "Comments/posts/open-ended answers to label (up to ~2000)"],
        instruction: Annotated[str, "What to judge, e.g. 'Sentiment toward AI regulation' or 'Main objection raised'"],
        labels: Annotated[
            list[str] | None,
            "Fixed label set (recommended, consistent across runs). Omit for open-ended short themes",
        ] = None,
        multi_label: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Label many texts consistently with one LLM and a fixed instruction: sentiment,
        stance, themes, backlash flags, objections. Returns a label per text plus
        totals. Fixed labels give comparable numbers across runs and campaigns."""
        if not texts:
            raise ToolError("No texts.")
        mod = model or get_settings().edsl_default_models.split(",")[0].strip()

        def _run() -> list[dict[str, Any]]:
            with stdout_to_stderr():
                from edsl import (Model, QuestionCheckBox, QuestionFreeText, QuestionMultipleChoice,
                                  Scenario, ScenarioList)

                qt = f"{instruction}\n\nText:\n\"\"\"{{{{ scenario.text }}}}\"\"\""
                if labels:
                    Q = QuestionCheckBox if multi_label else QuestionMultipleChoice
                    q = Q(question_name="label", question_text=qt, question_options=labels, include_comment=False)
                else:
                    q = QuestionFreeText(question_name="label",
                                         question_text=qt + "\n\nAnswer with a 2-5 word theme label only.")
                sl = ScenarioList([Scenario({"text": t[:4000], "idx": i}) for i, t in enumerate(texts)])
                res = q.by(sl).by(Model(mod)).run(progress_bar=False, **_prepare_auth())
                return res.to_dicts()

        try:
            rows = await asyncio.to_thread(_run)
        except Exception as e:
            raise ToolError(f"EDSL labeling failed: {type(e).__name__}: {str(e)[:500]}") from e
        rows.sort(key=lambda r: r.get("idx", 0))
        items, counter = [], Counter()
        for r in rows:
            lab = r.get("label")
            vals = lab if isinstance(lab, list) else [lab]
            vals = [str(v).strip().lower() if not labels else str(v) for v in vals if v is not None]
            counter.update(vals)
            items.append({"i": r.get("idx"), "text": str(r.get("text", ""))[:120], "label": vals if multi_label else (vals[0] if vals else None)})
        total = len(items) or 1
        return {"model": mod, "n": len(items),
                "totals": {k: {"count": v, "pct": round(100 * v / total, 1)} for k, v in counter.most_common(40)},
                "items": items[:400],
                **({"note": f"Showing 400 of {len(items)} labeled items; totals cover all."} if len(items) > 400 else {})}
