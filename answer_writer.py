"""
answer_writer.py - Write the best possible written answer before any video.

Test viewers preferred a chat assistant's plain written answer to our video,
so the video is now built from a written answer instead of the other way
round. Two LLM calls:

1. Draft: a direct answer, the mechanism as ordered steps, a concrete worked
   example with real numbers, an analogy, the key terms and the takeaways,
   pitched at the stated audience and sized to the requested video length.
2. Critique and revise: an editor lists concrete problems (vagueness, missing
   or out-of-order steps, wrong or unsupported facts, audience misfit, an
   example without numbers) and returns the corrected answer.

The revised answer is stored on the job and is the single source the
storyboard turns into scenes, so the video cannot say less than the answer.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Dict, List, Optional

ANSWER_SCHEMA_TEXT = """{
  "title": "short title naming the question's subject (max 70 chars)",
  "direct_answer": "2-3 sentences that answer the question outright, before any build-up",
  "steps": [{"heading": "max 6 words", "explanation": "2-4 sentences: one stage of the mechanism or reasoning"}],
  "example": "a concrete worked example or specific real case with actual numbers, walked through",
  "numbers": ["a real figure, rate, size, date or formula that makes the answer concrete"],
  "analogy": "one everyday analogy that maps onto the mechanism (say where it breaks down if it matters)",
  "misconception": "the most common wrong belief about this and why it is wrong (or empty string)",
  "key_terms": [{"term": "1-4 words", "definition": "one plain sentence"}],
  "takeaways": ["one complete sentence the viewer should remember"]
}"""

WRITER_SYSTEM_PROMPT = """You are an expert teacher writing the single best answer to a learner's question.
It must be at least as good as the best answer a top chat assistant would give: correct, specific,
complete, and pitched exactly at the stated audience.

Rules:
- Answer the actual question first, in direct_answer. No preamble, no "great question".
- Explain the mechanism or reasoning as ordered steps; each step is one idea and follows from the previous one.
- Be concrete: real quantities, rates, dates, sizes, formulas or named mechanisms. Never write vague filler
  such as "various factors", "plays a key role", "it is important to note".
- Only state numbers that are well established. A number made up for a worked example must be presented as
  an example ("say you invest $1,000 at 5%"), never as a measured fact.
- The example must be worked through step by step with its numbers, not just named.
- The analogy must map onto the steps, not decorate them.
- Fit the audience: define every technical term the audience may not know, in key_terms and in the text
  where it first appears; skip what they certainly know; never talk down.
- Respect the size limits given in the request (they come from the video length).
- If source_document is provided, base the answer on it and do not contradict it.
- Plain text only inside strings (no markdown, no bullet characters).
Return exactly one JSON object with this shape:
""" + ANSWER_SCHEMA_TEXT

CRITIC_SYSTEM_PROMPT = """You are a demanding editor and subject expert reviewing a written answer before it becomes
an explainer video. Find every concrete problem, then fix all of them.

Check:
1. Correctness: any wrong, outdated, exaggerated or unsupported claim or number. Fix or remove it.
2. Directness: does direct_answer actually answer the question in the first sentence?
3. Completeness: a missing step, a jump in reasoning, a step that depends on something not yet explained.
4. Vagueness: filler phrases, hand-waving words, steps that name a thing without saying how it works.
5. Concreteness: the example must be worked through with numbers; numbers must be real or clearly illustrative.
6. Audience fit: jargon left undefined, or content far too basic/advanced for the stated audience.
7. Size: keep within the limits in the request; cut repetition before cutting substance.

Before correcting, recompute every number in the answer that comes from a calculation (growth, totals,
percentages, unit conversions, worked-example arithmetic). List each one in "calculations" as an expression
using only numbers and + - * / ^ ( ), with its result; the corrected answer must use these results.
Each expression is evaluated by a computer and the answer is rejected if a result is wrong.

Return exactly one JSON object:
{"calculations": [{"expression": "5000 * (1 + 0.06) ^ 40", "result": 51428.59}],
 "issues": ["specific problem found"], "answer": <the full corrected answer>}.
The corrected answer must use the same shape as the draft:
""" + ANSWER_SCHEMA_TEXT


def answer_limits(target_seconds: float) -> Dict[str, Any]:
    """How much answer a video of this length can carry."""
    seconds = max(20.0, float(target_seconds))
    steps_max = max(2, min(7, int(round(seconds / 22.0)) + 1))
    return {
        "steps": [2, steps_max],
        "key_terms": [1, max(2, min(6, int(seconds // 30) + 2))],
        "takeaways": [2, 4 if seconds < 150 else 5],
        "numbers": [1, 5],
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
    elif not re.search(r"\d", example):
        problems.append("example must include actual numbers")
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


def evaluate_expression(expression: str) -> float:
    """Value of a plain arithmetic expression (numbers, + - * / ^ and brackets)."""
    import ast
    import operator

    operators = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
    }
    text = str(expression or "").strip()
    text = text.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", text)
    if not text or len(text) > 200 or re.search(r"[^0-9.+\-*/() eE]", text):
        raise ValueError(f"expression {expression!r} must use only numbers and + - * / ^ ( )")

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
        raise ValueError(f"expression {expression!r} must use only numbers and + - * / ^ ( )")

    try:
        value = walk(ast.parse(text, mode="eval"))
    except (SyntaxError, ZeroDivisionError, OverflowError) as exc:
        raise ValueError(f"expression {expression!r} cannot be evaluated ({type(exc).__name__})") from None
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


def write_answer(
    prompt: str,
    audience: str,
    target_seconds: float,
    *,
    source_text: str = "",
    job_id: Optional[str] = None,
    call_json: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Draft, critique and revise the written answer. Returns the answer
    (with ``markdown``, the editor's ``issues`` and the ``draft``)."""
    call = call_json or _default_call()
    limits = answer_limits(target_seconds)
    request = {
        "question": prompt,
        "audience": audience or "general learner",
        "video_seconds": int(math.ceil(float(target_seconds))),
        "limits": limits,
    }
    if source_text.strip():
        request["source_document"] = source_text.strip()

    def valid_answer(data: Dict[str, Any]) -> None:
        normalize_answer(data, limits)

    draft_raw = call(WRITER_SYSTEM_PROMPT, request, 6000, "answer_draft", job_id, valid_answer, 3)
    draft = normalize_answer(draft_raw, limits)

    def valid_review(data: Dict[str, Any]) -> None:
        check_calculations(data.get("calculations"))
        normalize_answer(data.get("answer"), limits)

    try:
        review = call(CRITIC_SYSTEM_PROMPT, {**request, "draft": draft}, 7000, "answer_review", job_id, valid_review, 2)
        answer = normalize_answer(review["answer"], limits)
        issues = review.get("issues")
        issues = issues if isinstance(issues, list) else [issues] if issues else []
        answer["issues_fixed"] = [_clean(i, 300) for i in issues if _clean(i, 300)][:12]
        answer["calculations"] = check_calculations(review.get("calculations"))
        answer["reviewed"] = True
    except Exception as exc:  # noqa: BLE001 - a valid draft is still a complete answer
        print(f"[answer] review failed, keeping the draft: {type(exc).__name__}: {str(exc)[:200]}")
        answer = dict(draft)
        answer["issues_fixed"] = []
        answer["calculations"] = []
        answer["reviewed"] = False
    answer["markdown"] = answer_markdown(answer)
    return answer
