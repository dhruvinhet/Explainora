"""
answer_writer.py - Write the best possible written answer before any video.

Test viewers preferred a chat assistant's plain written answer to our video,
so the video is now built from a written answer instead of the other way
round:

1. Draft: the writer model gives a direct answer, the mechanism as ordered
   steps, a worked example, an analogy, key terms and takeaways, pitched at
   the stated audience and sized to the requested video length. Every number
   it derives by arithmetic is listed as a calculation that code re-checks.
2. Review: a different, independent reviewer model reads the draft for
   reasoning errors - wrong mechanisms or causes, outdated practice presented
   as current, wrong comparisons and arithmetic, wrong facts, analogies that
   map wrongly, overclaims, and audience misfit - and returns structured
   issues with fixes. It also judges each key number.
3. Revise (only when there are issues): the writer fixes exactly those issues
   without adding new unsupported figures. After a major issue the reviewer
   reads the revision once more; anything it still finds gets one last fix.

The revised answer is stored on the job and is the single source the
storyboard turns into scenes, so the narration cannot say less than the answer.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

ANSWER_SCHEMA_TEXT = """{
  "title": "short title naming the question's subject (max 70 chars)",
  "direct_answer": "2-3 sentences that answer the question outright, before any build-up",
  "steps": [{"heading": "max 6 words", "explanation": "2-4 sentences: one stage of the mechanism or reasoning"}],
  "example": "a concrete worked example or specific real case, walked through; with numbers where the topic has quantities",
  "numbers": ["at most 3 well-established real-world figures, rates, sizes, dates or formulas, never values assumed for the example (may be empty)"],
  "analogy": "one everyday analogy that maps onto the mechanism (say where it breaks down if it matters)",
  "misconception": "the most common wrong belief about this and why it is wrong (or empty string)",
  "key_terms": [{"term": "1-4 words", "definition": "one plain sentence"}],
  "takeaways": ["one complete sentence the viewer should remember"],
  "calculations": [{"expression": "the arithmetic behind one number stated above", "result": 0}]
}"""

WRITER_SYSTEM_PROMPT = """You are an expert teacher writing the single best answer to a learner's question.
It must be at least as good as the best answer a top chat assistant would give: correct, specific,
complete, and pitched exactly at the stated audience.

Rules:
- Answer the actual question first, in direct_answer. No preamble, no "great question".
- Explain the mechanism or reasoning as ordered steps; each step is one idea and follows from the previous one.
- Be concrete: real quantities, rates, dates, sizes, formulas or named mechanisms. Never write vague filler
  such as "various factors", "plays a key role", "it is important to note".
- Only state facts you are certain of. A precise date, statistic, peak value or record you are not sure of
  must be stated less precisely ("in the early 2020s", "roughly 9%") or left out: a less specific true
  statement beats a precise wrong one. A number made up for a worked example must be presented as an
  example ("say you invest $1,000 at 5%"), never as a measured fact.
- The example must be worked through step by step with its numbers, not just named. Prefer clearly assumed,
  round numbers ("say a loan of $10,000 at 5%") to real-world statistics: an assumed example teaches the
  mechanism just as well and cannot be factually wrong. Use a real case only when it is a textbook-famous one
  you know exactly.
- The analogy must map onto the steps, not decorate them.
- Fit the audience: define every technical term the audience may not know, in key_terms and in the text
  where it first appears; skip what they certainly know; never talk down.
- Comparisons and arithmetic must be exact: "doubles" means x2 or more, "X times" must be the real ratio.
  List every number you derive by arithmetic (growth, totals, ratios, percentages, conversions) in
  "calculations" as an expression using only numbers, + - * / ^ ( ) and exp, ln, log10, log2, sqrt, with its
  result; a computer re-checks each one. Use [] when nothing is calculated.
- Describe how things are done today; when an older method is still worth mentioning, say it is older.
- Avoid absolutes ("always", "never", "only") unless they are strictly true.
- Respect the size limits given in the request (they come from the video length).
- If source_document is provided, base the answer on it and do not contradict it.
- Plain text only inside strings (no markdown, no bullet characters).
Return exactly one JSON object with this shape:
""" + ANSWER_SCHEMA_TEXT

REVIEW_TYPES = ("mechanism", "currency", "comparison", "fact", "analogy", "overclaim", "audience")

REVIEWER_SYSTEM_PROMPT = """You are a strict senior reviewer checking a short explainer for the stated audience.
Another model wrote it. Find real errors in its reasoning and facts; do not comment on style.

Check every sentence for:
1. mechanism: a cause, effect or process that is wrong, reversed or misattributed (for example a supply-side
   factor presented as a cause of demand).
2. currency: a method, standard, product or practice presented as how it is done today when it has been
   replaced (say what replaced it).
3. comparison: "more than", "doubles", "X times", "faster", percentages and any arithmetic; recompute them.
4. fact: a wrong number, unit, size, date, name or definition.
5. analogy: an analogy or mental model whose mapping gives a wrong picture (wrong roles, positions or direction).
6. overclaim: "always", "never", "only", "guarantees" and similar absolutes that are not true, or one
   simplified option presented as the only one.
7. audience: jargon or a jump the audience cannot follow, only when it blocks understanding.

Rules:
- Report an issue only when you are confident it is wrong or misleading for this audience. Simplifications
  that stay true are fine.
- quote: the exact problem text, copied verbatim (at most 25 words).
- fix: the corrected statement in plain words.
- severity: "major" if a reader would learn something false, "minor" if it is imprecise or unclear.
- key_numbers: judge every entry of the request's key_numbers list: "correct" only if it is a real-world fact
  you are highly confident is exactly right and current; "example" if it is only a value assumed for the
  example; otherwise "wrong" or "unsure".

Return JSON only:
{"issues": [{"type": "mechanism|currency|comparison|fact|analogy|overclaim|audience", "severity": "major|minor",
  "quote": "...", "problem": "...", "fix": "..."}],
 "key_numbers": [{"index": 0, "verdict": "correct|example|wrong|unsure"}]}
Use "issues": [] when there is nothing to fix."""

REVISER_SYSTEM_PROMPT = """You are the author of the answer below. An independent reviewer found the listed
issues. Fix every one of them, everywhere the same mistake appears (direct answer, steps, example, analogy,
misconception, key terms, takeaways). Change nothing else: keep the structure, the size and everything that was
right. Do not add new figures except results of your calculations or values given in the fixes. Recompute any
arithmetic you change and list every calculated number in "calculations" (expression with numbers, + - * / ^ ( )
and exp, ln, log10, log2, sqrt; a computer re-checks each one).
Return exactly one JSON object with the same shape as the answer:
""" + ANSWER_SCHEMA_TEXT


def answer_limits(target_seconds: float) -> Dict[str, Any]:
    """How much answer a video of this length can carry."""
    seconds = max(20.0, float(target_seconds))
    steps_max = max(2, min(7, int(round(seconds / 22.0)) + 1))
    return {
        "steps": [2, steps_max],
        "key_terms": [1, max(2, min(6, int(seconds // 30) + 2))],
        "takeaways": [2, 4 if seconds < 150 else 5],
        "numbers": [0, 3],
        "approx_total_words": int(round(seconds * 2.4 * 1.6)),
    }


def _clean(value: Any, max_len: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"^[-*•]\s*", "", text)
    if len(text) > max_len:
        cut = text[:max_len].rsplit(" ", 1)[0]
        text = cut.rstrip(",;:") + "…"
    return text


def normalize_answer(raw: Any, limits: Dict[str, Any]) -> Dict[str, Any]:
    """Validated, trimmed answer; raises ValueError naming what is wrong."""
    if not isinstance(raw, dict):
        raise ValueError("answer must be a JSON object")
    problems: List[str] = []
    title = _clean(raw.get("title"), 90)
    direct = _clean(raw.get("direct_answer"), 700)
    if not title:
        problems.append("title is missing")
    if len(direct.split()) < 8:
        problems.append("direct_answer must answer the question in 2-3 full sentences")
    steps = []
    for item in raw.get("steps") or []:
        if isinstance(item, dict):
            heading = _clean(item.get("heading"), 60)
            explanation = _clean(item.get("explanation"), 900)
            if heading and explanation:
                steps.append({"heading": heading, "explanation": explanation})
    low, high = limits["steps"]
    if not low <= len(steps) <= high:
        problems.append(f"steps must have {low}-{high} items with heading and explanation (got {len(steps)})")
    example = _clean(raw.get("example"), 1200)
    if len(example.split()) < 12:
        problems.append("example must be a concrete worked example of at least two sentences")
    analogy = _clean(raw.get("analogy"), 600)
    if not analogy:
        problems.append("analogy is missing")
    numbers = [_clean(n, 200) for n in raw.get("numbers") or [] if _clean(n, 200)]
    key_terms = []
    for item in raw.get("key_terms") or []:
        if isinstance(item, dict) and _clean(item.get("term"), 40) and _clean(item.get("definition"), 240):
            key_terms.append({"term": _clean(item.get("term"), 40), "definition": _clean(item.get("definition"), 240)})
    takeaways = [_clean(t, 220) for t in raw.get("takeaways") or [] if _clean(t, 220)]
    if not key_terms:
        problems.append("key_terms must define at least one term")
    if len(takeaways) < limits["takeaways"][0]:
        problems.append(f"takeaways needs at least {limits['takeaways'][0]} sentences")
    if problems:
        raise ValueError("; ".join(problems))
    return {
        "title": title,
        "direct_answer": direct,
        "steps": steps,
        "example": example,
        "numbers": numbers[: limits["numbers"][1]],
        "analogy": analogy,
        "misconception": _clean(raw.get("misconception"), 500),
        "key_terms": key_terms[: limits["key_terms"][1]],
        "takeaways": takeaways[: limits["takeaways"][1]],
    }


_FUNCTIONS = {"exp": math.exp, "ln": math.log, "log": math.log, "log10": math.log10, "log2": math.log2,
              "sqrt": math.sqrt}


def evaluate_expression(expression: str) -> float:
    """Value of an arithmetic expression: numbers, + - * / ^, brackets and
    exp, ln (= log), log10, log2 and sqrt."""
    import ast
    import operator

    operators = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
    }
    allowed = "numbers, + - * / ^ ( ) and " + ", ".join(sorted(_FUNCTIONS))
    text = str(expression or "").strip()
    text = text.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", text)
    # Names other than the allowed functions (scientific notation like 1e12 is a number).
    words = set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*", re.sub(r"\d+(?:\.\d*)?[eE][+-]?\d+", "0", text)))
    if not text or len(text) > 200 or re.search(r"[^0-9.+\-*/() eEA-Za-z_]", text) or words - set(_FUNCTIONS):
        raise ValueError(f"expression {expression!r} must use only {allowed}")

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in operators:
            return operators[type(node.op)](walk(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in operators:
            left, right = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or abs(left) > 1e12):
                raise ValueError(f"expression {expression!r} is too large to check")
            return operators[type(node.op)](left, right)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS
                and len(node.args) == 1 and not node.keywords):
            argument = walk(node.args[0])
            if node.func.id == "exp" and argument > 700:
                raise ValueError(f"expression {expression!r} is too large to check")
            return _FUNCTIONS[node.func.id](argument)
        raise ValueError(f"expression {expression!r} must use only {allowed}")

    try:
        value = walk(ast.parse(text, mode="eval"))
    except (SyntaxError, ZeroDivisionError, OverflowError) as exc:
        raise ValueError(f"expression {expression!r} cannot be evaluated ({type(exc).__name__})") from None
    except ValueError as exc:
        if "expression" in str(exc):
            raise
        raise ValueError(f"expression {expression!r} cannot be evaluated (math domain)") from None
    if not math.isfinite(value):
        raise ValueError(f"expression {expression!r} is not a finite number")
    return value


def check_calculations(calculations: Any) -> List[Dict[str, Any]]:
    """Recompute the editor's calculations; raise ValueError on a wrong result."""
    if calculations is None:
        return []
    if not isinstance(calculations, list):
        raise ValueError("calculations must be a list")
    checked = []
    for item in calculations[:20]:
        if not isinstance(item, dict):
            raise ValueError("each calculation needs expression and result")
        expression = str(item.get("expression") or "")
        value = evaluate_expression(expression)
        try:
            claimed = float(str(item.get("result")).replace(",", "").replace("$", "").strip())
        except (TypeError, ValueError):
            raise ValueError(f"calculation {expression!r} needs a numeric result") from None
        if abs(value - claimed) > max(0.01 * abs(value), 0.005):
            raise ValueError(
                f"calculation {expression!r} equals {value:,.2f}, not {claimed:,.2f}; "
                "correct it and every number in the answer that depends on it"
            )
        checked.append({"expression": expression, "result": value})
    return checked


# ----------------------------------------------------------------------------
# Numbers in the answer
# ----------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![A-Za-z0-9.])(?<![A-Za-z][-‐‑–])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?!\d)(\s?%)?(st|nd|rd|th)?")


def number_tokens(text: Any) -> List[str]:
    """The specific numbers a text states ("$200,000" -> "200000", "9.1%" -> "9.1").

    Small whole numbers (0-9) are counting words ("two steps"), not claims,
    unless they are percentages; ordinals and digits that are part of a name
    ("H2O", "COVID-19", "AES-256") are ignored."""
    found = []
    for match in _NUMBER.finditer(str(text or "")):
        whole, fraction, percent, ordinal = match.groups()
        if ordinal:
            continue
        fraction = (fraction or "").rstrip("0")
        value = whole.replace(",", "") + (f".{fraction}" if fraction else "")
        if not fraction and not percent and int(whole.replace(",", "")) < 10:
            continue
        found.append(value)
    return found


def _answer_texts(answer: Dict[str, Any]) -> List[str]:
    texts = [answer.get("title", ""), answer.get("direct_answer", ""), answer.get("example", ""),
             answer.get("analogy", ""), answer.get("misconception", "")]
    texts += [f"{s.get('heading', '')} {s.get('explanation', '')}" for s in answer.get("steps") or []]
    texts += [f"{t.get('term', '')} {t.get('definition', '')}" for t in answer.get("key_terms") or []]
    texts += list(answer.get("numbers") or []) + list(answer.get("takeaways") or [])
    return texts


def _computed_tokens(calculations: Optional[List[Dict[str, Any]]]) -> set:
    """Number tokens a checked calculation accounts for (its inputs and its
    result as the text may round it)."""
    tokens = set()
    for calc in calculations or []:
        value = float(calc["result"])
        for digits in range(0, 4):
            tokens.update(number_tokens(f"{round(value, digits):.{digits}f}"))
            tokens.update(number_tokens(f"{round(100 * value, digits):.{digits}f}%"))
        tokens.update(number_tokens(calc.get("expression")))
    return tokens


def answer_markdown(answer: Dict[str, Any]) -> str:
    """The answer as readable Markdown (shown with the video)."""
    lines = [f"## {answer['title']}", "", answer["direct_answer"], "", "### How it works", ""]
    for index, step in enumerate(answer["steps"], 1):
        lines.append(f"{index}. **{step['heading']}** - {step['explanation']}")
    lines += ["", "### Example", "", answer["example"]]
    if answer.get("numbers"):
        lines += ["", "### Key numbers", ""] + [f"- {n}" for n in answer["numbers"]]
    lines += ["", "### Analogy", "", answer["analogy"]]
    if answer.get("misconception"):
        lines += ["", "### Common misconception", "", answer["misconception"]]
    lines += ["", "### Key terms", ""] + [f"- **{t['term']}**: {t['definition']}" for t in answer["key_terms"]]
    lines += ["", "### Takeaways", ""] + [f"- {t}" for t in answer["takeaways"]]
    return "\n".join(lines).strip() + "\n"


def _default_call() -> Callable[..., Dict[str, Any]]:
    from director import _call_json

    return _call_json


def _default_review_call() -> Tuple[Callable[..., Dict[str, Any]], str]:
    """The reviewer model's call and its name; the writer's chain when no
    separate reviewer is configured or reachable."""
    from director import _call_json
    from llm_provider import reviewer_config

    config = reviewer_config()
    if config is None:
        return _call_json, "writer"

    def call(system, payload, max_tokens, stage, job_id, validator, attempts):
        try:
            return _call_json(system, payload, max_tokens, stage, job_id, validator, attempts, candidates=[config])
        except Exception as exc:  # noqa: BLE001 - a review by the writer beats no review
            print(f"[answer] reviewer {config.provider}/{config.model} failed, reviewing with the writer: "
                  f"{type(exc).__name__}: {str(exc)[:160]}")
            return _call_json(system, payload, max_tokens, stage, job_id, validator, attempts)

    return call, f"{config.provider}/{config.model}"


def check_review(data: Any, key_number_count: int) -> Dict[str, Any]:
    """The reviewer's issues and key-number verdicts, cleaned; raises
    ValueError when the response is not a review."""
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise ValueError('return {"issues": [...], "key_numbers": [...]}')
    issues = []
    for item in data["issues"][:12]:
        if not isinstance(item, dict):
            continue
        quote, fix = _clean(item.get("quote"), 300), _clean(item.get("fix"), 400)
        if not quote or not fix:
            continue
        kind = str(item.get("type") or "").strip().lower()
        severity = str(item.get("severity") or "").strip().lower()
        issues.append({
            "type": kind if kind in REVIEW_TYPES else "fact",
            "severity": severity if severity in ("major", "minor") else "major",
            "quote": quote, "problem": _clean(item.get("problem"), 400), "fix": fix,
        })
    if data["issues"] and not issues:
        raise ValueError("every issue needs the exact quote and a concrete fix")
    verdicts: Dict[int, str] = {}
    for item in data.get("key_numbers") or []:
        if isinstance(item, dict):
            try:
                index = int(item.get("index"))
            except (TypeError, ValueError):
                continue
            if 0 <= index < key_number_count:
                verdicts[index] = str(item.get("verdict") or "").strip().lower()
    return {"issues": issues, "verdicts": verdicts}


def write_answer(
    prompt: str,
    audience: str,
    target_seconds: float,
    *,
    source_text: str = "",
    job_id: Optional[str] = None,
    call_json: Optional[Callable[..., Dict[str, Any]]] = None,
    review_call: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Draft, review and (when needed) revise the written answer. Returns the
    answer with ``markdown``, the fixed issues and a ``fact_check`` record."""
    call = call_json or _default_call()
    if review_call is not None:
        reviewer = "custom"
    elif call_json is not None:
        review_call, reviewer = call_json, "writer"
    else:
        review_call, reviewer = _default_review_call()
    limits = answer_limits(target_seconds)
    request = {
        "question": prompt,
        "audience": audience or "general learner",
        "video_seconds": int(math.ceil(float(target_seconds))),
        "limits": limits,
    }
    if source_text.strip():
        request["source_document"] = source_text.strip()

    def parse(raw: Any) -> Dict[str, Any]:
        answer = normalize_answer(raw, limits)
        # Every calculation is re-checked; only those behind a number the
        # answer states are kept.
        stated = {n for text in _answer_texts(answer) for n in number_tokens(text)}
        answer["calculations"] = [c for c in check_calculations(raw.get("calculations"))
                                  if _computed_tokens([dict(c, expression="")]) & stated]
        return answer

    draft = parse(call(WRITER_SYSTEM_PROMPT, request, 6000, "answer_draft", job_id, parse, 3))

    verdicts: Dict[str, str] = {}  # key-number text -> the latest reviewer verdict

    def review(answer: Dict[str, Any], stage: str) -> List[Dict[str, Any]]:
        numbers = list(answer.get("numbers") or [])
        payload = {
            "question": prompt, "audience": request["audience"],
            "answer": answer_markdown(dict(answer, numbers=[])),
            "key_numbers": [{"index": i, "text": n} for i, n in enumerate(numbers)],
        }
        if source_text.strip():
            payload["source_document"] = source_text.strip()
        result = check_review(review_call(REVIEWER_SYSTEM_PROMPT, payload, 8000, stage, job_id,
                                          lambda data: check_review(data, len(numbers)), 2), len(numbers))
        for index, verdict in result["verdicts"].items():
            verdicts[numbers[index]] = verdict
        return result["issues"]

    def revise(answer: Dict[str, Any], issues: List[Dict[str, Any]]) -> Dict[str, Any]:
        # A fix may only bring in figures the draft, the reviewer's fixes or
        # a re-checked calculation account for.
        allowed = {n for text in _answer_texts(answer) for n in number_tokens(text)}
        allowed |= {n for issue in issues for n in number_tokens(issue["fix"] + " " + issue["problem"])}

        def valid(raw: Dict[str, Any]) -> Dict[str, Any]:
            revised = parse(raw)
            known = allowed | _computed_tokens(revised["calculations"])
            new = sorted({n for text in _answer_texts(revised) for n in number_tokens(text)} - known)
            if new:
                raise ValueError("the revision adds figures nobody checked: " + ", ".join(new)
                                 + "; fix only the listed issues")
            return revised

        payload = {**request, "answer": {k: v for k, v in answer.items() if k != "markdown"}, "issues": issues}
        return valid(call(REVISER_SYSTEM_PROMPT, payload, 6000, "answer_revise", job_id, valid, 2))

    answer, found, remaining, rounds, unresolved = draft, [], [], 0, None
    try:
        found = review(draft, "answer_review")
        rounds = 1
        if found:
            answer = revise(draft, found)
            if any(issue["severity"] == "major" for issue in found):
                # One re-review, only after a major issue: did the fix hold?
                again = review(answer, "answer_review_again")
                rounds = 2
                if again:
                    found = found + again
                    try:
                        answer = revise(answer, again)
                    except Exception as exc:  # noqa: BLE001 - keep the first revision
                        remaining = again
                        unresolved = f"second revision failed: {str(exc)[:300]}"
    except Exception as exc:  # noqa: BLE001 - keep the best answer we have
        if rounds == 0:
            print(f"[answer] review failed, keeping the draft: {type(exc).__name__}: {str(exc)[:200]}")
        else:
            print(f"[answer] revision failed: {type(exc).__name__}: {str(exc)[:200]}")
            remaining = found if answer is draft else []
        unresolved = f"{type(exc).__name__}: {str(exc)[:400]}"

    answer = dict(answer)
    # Key numbers only hold figures the reviewer judged correct as written.
    answer["numbers"] = [n for n in answer.get("numbers") or [] if verdicts.get(n) == "correct"]
    answer["issues_fixed"] = [f"{i['type']}: {i['problem'] or i['quote']} -> {i['fix']}"[:400]
                              for i in found if i not in remaining][:12]
    answer["fact_check"] = {
        "reviewer": reviewer,
        "review_rounds": rounds,
        "issues": found,
        "remaining": remaining,
        "complete": unresolved is None and rounds > 0,
        "unresolved": unresolved,
    }
    answer["reviewed"] = rounds > 0
    answer["markdown"] = answer_markdown(answer)
    return answer
