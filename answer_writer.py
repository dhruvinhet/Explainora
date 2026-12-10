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
   example without numbers) and returns the corrected answer. Facts are
   checked one claim at a time: every specific number in the corrected answer
   must belong to a claim the editor marked verified or corrected (with high
   confidence), hedged, or illustrative; anything else is rejected and sent
   back. The key-numbers list keeps only verified or corrected facts.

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
  "example": "a concrete worked example or specific real case, walked through; with numbers where the topic has quantities",
  "numbers": ["at most 3 well-established figures, rates, sizes, dates or formulas (may be empty)"],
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
- Respect the size limits given in the request (they come from the video length).
- If source_document is provided, base the answer on it and do not contradict it.
- Plain text only inside strings (no markdown, no bullet characters).
Return exactly one JSON object with this shape:
""" + ANSWER_SCHEMA_TEXT

CRITIC_SYSTEM_PROMPT = """You are a demanding editor and subject expert reviewing a written answer before it becomes
an explainer video. Find every concrete problem, then fix all of them.

Check:
1. Facts, one claim at a time (see FACT CHECK below).
2. Directness: does direct_answer actually answer the question in the first sentence?
3. Completeness: a missing step, a jump in reasoning, a step that depends on something not yet explained.
4. Vagueness: filler phrases, hand-waving words, steps that name a thing without saying how it works.
5. Concreteness: the example must be walked through concretely, with numbers where the topic has quantities; numbers
   must be real or clearly illustrative. Never invent figures just to have numbers.
6. Audience fit: jargon left undefined, or content far too basic/advanced for the stated audience.
7. Size: keep within the limits in the request; cut repetition before cutting substance.

FACT CHECK. List in "claims" every specific factual claim of the draft, one entry each: every date or year,
number, statistic, measurement, rate, size, version, and every named person, organisation, law, product or
event. You cannot look anything up, so judge each claim on its own from what you reliably know, and give it
a status:
- "verified": you are highly confident it is exactly right as written (confidence must be "high").
- "corrected": it was wrong and the answer now states a value you are highly confident of ("high").
- "hedged": you are not highly confident of the exact value, so the answer now states it approximately or
  less specifically ("about", "roughly", "more than", "in the early 2020s", a range like "20-30 years") in a
  form you ARE confident is true. The sentence of the answer that shows the figure must carry that hedge.
- "removed": you cannot confirm it, so it is no longer in the answer.
- "illustrative": an assumed value, allowed only where the answer presents it as an assumption ("say",
  "suppose", "for example"). A real-world figure is never illustrative: verify, hedge or remove it.
Numbers that are results of your "calculations" need no claim of their own.
Precise dates of events, peak or record values, exact statistics, "first/largest" claims and figures that
change over time are where mistakes happen; check them hardest. When in doubt, hedge or remove. Write each
claim as it reads in the corrected answer (removed claims as they read in the draft), with its numbers
copied exactly. Every number in the corrected answer must belong to a claim that is verified, corrected,
hedged or illustrative. The "numbers" list may only hold verified or corrected facts (never illustrative
values); keep it to the few figures that matter most, or leave it empty.

Before correcting, recompute every number in the answer that comes from a calculation (growth, totals,
percentages, unit conversions, worked-example arithmetic). List each one in "calculations" as an expression
using only numbers, + - * / ^ ( ) and exp, ln, log10, log2, sqrt, with its result; the corrected answer must use
these results (rounded as the answer shows them).
Each expression is evaluated by a computer and the answer is rejected if a result is wrong.

Return exactly one JSON object:
{"claims": [{"claim": "TLS 1.3 was published in 2018", "status": "verified", "confidence": "high"}],
 "calculations": [{"expression": "5000 * (1 + 0.06) ^ 40", "result": 51428.59}],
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
# Fact check: every specific number must be accounted for, claim by claim
# ----------------------------------------------------------------------------

CLAIM_STATUSES = ("verified", "corrected", "hedged", "removed", "illustrative")
_CONFIDENT = ("verified", "corrected")
_ASSUMPTION = re.compile(r"\b(say|suppose|supposing|imagine|assume|assuming|let's|lets|hypothetical|"
                         r"for instance|for example|e\.g|if you|if your|if we|if a|if an|if the|picture)\b",
                         re.IGNORECASE)
_RANGE = re.compile(r"\d\s*(?:-|‐|‑|–|—|to)\s*\d")  # "20-30 years" is itself approximate
_HEDGE = re.compile(r"\b(about|around|roughly|approximately|nearly|almost|over|under|more than|less than|at least|"
                    r"up to|between|a few|some|several|typically|usually|often|commonly|generally|close to|or so|"
                    r"early|mid|late|order of|tens of|hundreds of|thousands of|millions of|"
                    r"billions of)\b|~|≈", re.IGNORECASE)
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


_SENTENCE = re.compile(r"(?<=[.!?;:])\s+(?=[A-Z0-9\"'(])")


def _sentences(text: str) -> List[str]:
    return [part for part in _SENTENCE.split(text) if part.strip()]


def check_claims(claims: Any, answer: Dict[str, Any],
                 calculations: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Validate the editor's claim-by-claim fact check against the corrected
    answer; raise ValueError naming what is unaccounted for.

    Every number the answer states must be a verified, corrected or hedged
    fact, the result of a calculation the code re-checked, or an assumed
    value inside a worked example that presents it as an assumption.
    Returns the cleaned claims and the answer's key-numbers list reduced to
    facts the editor verified (or corrected) with high confidence."""
    if not isinstance(claims, list):
        raise ValueError("claims must be a list with one entry per specific factual claim")
    cleaned, problems = [], []
    for item in claims[:80]:
        if not isinstance(item, dict) or not _clean(item.get("claim"), 300):
            raise ValueError("each claim needs claim, status and confidence")
        status = str(item.get("status") or "").strip().lower()
        confidence = str(item.get("confidence") or "").strip().lower()
        claim = _clean(item.get("claim"), 300)
        if status not in CLAIM_STATUSES:
            problems.append(f"claim {claim!r} has status {status!r}; use one of {', '.join(CLAIM_STATUSES)}")
        elif status in _CONFIDENT and confidence != "high":
            problems.append(f"claim {claim!r} is {status} but not with high confidence: hedge it or remove it")
        cleaned.append({"claim": claim, "status": status, "confidence": confidence})
    hedged = {n for c in cleaned if c["status"] == "hedged" for n in number_tokens(c["claim"])}
    assumed = {n for c in cleaned if c["status"] == "illustrative" for n in number_tokens(c["claim"])}
    confirmed = {n for c in cleaned if c["status"] in _CONFIDENT for n in number_tokens(c["claim"])}
    # Results of re-checked arithmetic are accounted for as the answer rounds them.
    computed = set()
    for calc in calculations or []:
        value = float(calc["result"])
        for digits in range(0, 4):
            computed.update(number_tokens(f"{round(value, digits):.{digits}f}"))
            computed.update(number_tokens(f"{round(100 * value, digits):.{digits}f}%"))
    # The inputs of a worked calculation are assumed values: fine where the
    # text presents them as an assumption, like any illustrative value.
    assumed |= {n for calc in calculations or [] for n in number_tokens(calc.get("expression"))}
    # An assumed value is acceptable only where the text presents it as an
    # assumption: a worked example that says so, or a sentence that does.
    example = str(answer.get("example") or "")
    example_assumes = bool(_ASSUMPTION.search(example))
    stated, unmarked, exact = [], [], []
    # The key-numbers list is not checked here: it is cut down to confirmed facts below.
    for text in _answer_texts(dict(answer, numbers=[])):
        in_assuming_example = text == example and example_assumes
        for sentence in _sentences(str(text)):
            assumes = in_assuming_example or bool(_ASSUMPTION.search(sentence))
            approximate = bool(_HEDGE.search(sentence) or _RANGE.search(sentence))
            for n in number_tokens(sentence):
                if n in confirmed or n in computed or n in stated or n in unmarked:
                    continue
                if n in hedged:
                    # An uncertain figure must read as approximate where it is shown.
                    if not (approximate or assumes) and len(exact) < 4:
                        exact.append(f"{n} in {_clean(sentence, 160)!r}")
                    continue
                if n in assumed and assumes:
                    continue
                (unmarked if n in assumed else stated).append(n)
    if stated:
        problems.append("these numbers in the answer are not accounted for by a verified, corrected or hedged "
                        "claim or a calculation: " + ", ".join(stated) + "; list each in claims with its status "
                        "(assumed example values as illustrative), or take it out")
    if exact:
        problems.append("these hedged figures are still stated exactly in the answer: " + "; ".join(exact) +
                        " - write them approximately there (about, roughly, more than, a range, early 2020s...) "
                        "or remove them")
    if unmarked:
        problems.append("assumed values (" + ", ".join(unmarked) + ") are presented as facts: put them in a "
                        "sentence that says they are assumptions (\"say\", \"suppose\", \"for example\") or check "
                        "them as facts")
    if problems:
        raise ValueError("; ".join(problems[:12]))
    key_numbers = [n for n in answer.get("numbers") or []
                   if number_tokens(n) and set(number_tokens(n)) <= confirmed]
    counts = {status: sum(1 for c in cleaned if c["status"] == status) for status in CLAIM_STATUSES}
    return {"claims": cleaned, "numbers": key_numbers, "counts": counts}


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

    last: Dict[str, Any] = {}

    def valid_review(data: Dict[str, Any]) -> None:
        calculations = check_calculations(data.get("calculations"))
        corrected = normalize_answer(data.get("answer"), limits)
        # Remember the newest corrected answer whose arithmetic is right.
        last.update(answer=corrected, calculations=calculations, data=data)
        check_claims(data.get("claims"), corrected, calculations)

    def finish(answer: Dict[str, Any], data: Dict[str, Any], calculations: List[Dict[str, Any]],
               facts: Optional[Dict[str, Any]], unresolved: Optional[str]) -> Dict[str, Any]:
        issues = data.get("issues")
        issues = issues if isinstance(issues, list) else [issues] if issues else []
        answer["issues_fixed"] = [_clean(i, 300) for i in issues if _clean(i, 300)][:12]
        answer["calculations"] = calculations
        # Key numbers only ever hold facts confirmed with high confidence.
        answer["numbers"] = facts["numbers"] if facts else []
        claims = data.get("claims") if isinstance(data.get("claims"), list) else []
        answer["fact_check"] = {
            "claims": facts["claims"] if facts else [
                {"claim": _clean(c.get("claim"), 300), "status": str(c.get("status") or ""),
                 "confidence": str(c.get("confidence") or "")} for c in claims[:80] if isinstance(c, dict)],
            "counts": facts["counts"] if facts else None,
            "complete": unresolved is None,
            "unresolved": unresolved,
        }
        answer["reviewed"] = True
        return answer

    try:
        review = call(CRITIC_SYSTEM_PROMPT, {**request, "draft": draft}, 9000, "answer_review", job_id, valid_review, 3)
        calculations = check_calculations(review.get("calculations"))
        answer = normalize_answer(review["answer"], limits)
        answer = finish(answer, review, calculations, check_claims(review.get("claims"), answer, calculations), None)
    except Exception as exc:  # noqa: BLE001 - fall back to the best answer we have
        if last.get("answer"):
            # The editor's corrected answer is kept even when its claim ledger
            # never fully balanced: its facts were reviewed and its arithmetic
            # re-checked, which the draft's were not. The gap is recorded.
            print(f"[answer] fact check incomplete, keeping the corrected answer: {str(exc)[:200]}")
            answer = finish(dict(last["answer"]), last["data"], last["calculations"], None, str(exc)[:500])
        else:
            print(f"[answer] review failed, keeping the draft: {type(exc).__name__}: {str(exc)[:200]}")
            answer = dict(draft)
            # Unchecked figures are not promoted as key numbers.
            answer["numbers"] = []
            answer["issues_fixed"] = []
            answer["calculations"] = []
            answer["fact_check"] = None
            answer["reviewed"] = False
    answer["markdown"] = answer_markdown(answer)
    return answer
