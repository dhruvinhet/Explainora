"""Vector typography and the shared design system for compiled scenes.

Measured Inter text metrics (``text_width``/``fit_lines``), scientific
notation (``rich_text``: H_2O -> H₂O, x^2 -> x²) and the colour/spacing
theme used by every deterministic scene compiler.
"""

from __future__ import annotations

import math
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple


CANVAS_WIDTH = max(320, int(os.environ.get("VIDEO_WIDTH", "1280")))
CANVAS_HEIGHT = max(180, int(os.environ.get("VIDEO_HEIGHT", "720")))




# ---------------------------------------------------------------------------
# design system
# ---------------------------------------------------------------------------

INK = "#0F172A"
MUTED = "#475569"
LINE = "#64748B"
HAIRLINE = "#CBD5E1"
CARD = "#FFFFFF"
CARD_STROKE = "#E2E8F0"
SHADOW = "#0F172A"
FONT = "Inter, Segoe UI, Arial, sans-serif"
# (accent, tint) pairs; items cycle through them in order.
ACCENTS = [
    ("#2563EB", "#DBEAFE"), ("#0D9488", "#CCFBF1"), ("#D97706", "#FEF3C7"),
    ("#7C3AED", "#EDE9FE"), ("#DB2777", "#FCE7F3"), ("#16A34A", "#DCFCE7"),
]
MARGIN = 64
CONTENT_TOP = 136

_STOP = {
    "the", "and", "for", "with", "from", "into", "that", "this", "are", "its",
    "their", "your", "you", "our", "has", "have", "was", "were", "will", "can",
    "how", "why", "what", "when", "then", "than", "each", "per", "via",
}


def _slug(value: Any, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    return (slug or fallback)[:64]


def _short(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").strip().split())
    if len(text) <= limit:
        return text
    clipped = text[:limit + 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    while re.search(r"\b(?:and|or|to|of|in|for|with|by|from|as|the|a|an)$", clipped, re.I):
        clipped = clipped.rsplit(" ", 1)[0].rstrip(" ,;:-")
    return clipped or text[:limit].rstrip(" ,;:-")


_SUB = str.maketrans("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")
_SUP = str.maketrans("0123456789+-=()abcdefghijklmnoprstuvwxyz",
                     "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ")


def _script(body: str, table: Dict[int, int]) -> Optional[str]:
    converted = body.translate(table)
    if any(a == b and (a.isalnum() or a in "+-=()") for a, b in zip(body, converted)):
        return None  # a character has no Unicode sub/superscript form
    return converted


_ELEMENTS = set(
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn "
    "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce "
    "Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn "
    "Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr".split()
)
_DIATOMIC = {"H2", "N2", "O2", "O3", "Cl2", "F2"}


def _chemical_formula(match: re.Match) -> str:
    """CO2 -> CO₂, C6H12O6 -> C₆H₁₂O₆ for tokens that are element formulas.

    A token qualifies only when it is entirely element symbols with counts
    and has at least two distinct elements (or is a common gas such as O2),
    so names like "F1", "V8", "B2B" or "MP3" are never touched.
    """
    token = match.group(0)
    parts = re.findall(r"([A-Z][a-z]?)(\d*)", token)
    if "".join(symbol + count for symbol, count in parts) != token:
        return token
    if not any(count for _, count in parts) or any(symbol not in _ELEMENTS for symbol, _ in parts):
        return token
    if len({symbol for symbol, _ in parts}) < 2 and token not in _DIATOMIC:
        return token
    return "".join(symbol + _script(count, _SUB) if count else symbol for symbol, count in parts)


def rich_text(value: Any) -> str:
    """Render notation: H_2O -> H₂O, x^2 -> x², e^{n+1} -> eⁿ⁺¹, CO2 -> CO₂.

    Explicit ``_`` / ``^`` markup is converted, plus bare tokens that are
    chemical formulas (see _chemical_formula). Output uses real Unicode
    sub/superscripts so it renders in every font and rasterizer.
    """
    text = str(value or "")
    text = re.sub(r"(?<![A-Za-z0-9_^])(?:[A-Z][a-z]?\d*){1,8}(?![A-Za-z0-9_^{])", _chemical_formula, text)

    def sub(match: re.Match) -> str:
        body = match.group(1) if match.group(1) is not None else match.group(2)
        return _script(body, _SUB) or match.group(0)

    def sup(match: re.Match) -> str:
        body = match.group(1) if match.group(1) is not None else match.group(2)
        return _script(body, _SUP) or match.group(0)

    text = re.sub(r"_\{([^}]{1,8})\}|_([0-9]{1,3}|[a-z](?![a-z]))", sub, text)
    text = re.sub(r"\^\{([^}]{1,8})\}|\^([0-9]{1,3}|[a-z](?![a-z])|[+-])", sup, text)
    for source, target in (("->", "→"), ("<-", "←"), ("<=", "≤"), (">=", "≥"), ("!=", "≠")):
        text = text.replace(source, target)
    return re.sub(r"(?<=\d)\s*\*\s*(?=\d)", " × ", text)


_INTER_ADVANCE = {  # em advances measured from Inter (opsz 14), regular / bold
    ' ': (0.281, 0.237),
    '!': (0.288, 0.338),
    '"': (0.466, 0.552),
    '#': (0.633, 0.649),
    '$': (0.642, 0.655),
    '%': (0.982, 1.016),
    '&': (0.644, 0.672),
    "'": (0.3, 0.339),
    '(': (0.365, 0.377),
    ')': (0.365, 0.377),
    '*': (0.501, 0.559),
    '+': (0.662, 0.679),
    ',': (0.288, 0.334),
    '-': (0.46, 0.468),
    '.': (0.288, 0.334),
    '/': (0.36, 0.388),
    '0': (0.631, 0.674),
    '1': (0.407, 0.431),
    '2': (0.61, 0.63),
    '3': (0.618, 0.646),
    '4': (0.646, 0.676),
    '5': (0.593, 0.622),
    '6': (0.62, 0.649),
    '7': (0.566, 0.582),
    '8': (0.619, 0.651),
    '9': (0.62, 0.649),
    ':': (0.288, 0.334),
    ';': (0.302, 0.343),
    '<': (0.662, 0.679),
    '=': (0.662, 0.679),
    '>': (0.662, 0.679),
    '?': (0.511, 0.56),
    '@': (0.966, 1.016),
    'A': (0.69, 0.747),
    'B': (0.654, 0.662),
    'C': (0.73, 0.74),
    'D': (0.722, 0.722),
    'E': (0.601, 0.607),
    'F': (0.59, 0.587),
    'G': (0.746, 0.75),
    'H': (0.743, 0.747),
    'I': (0.269, 0.281),
    'J': (0.571, 0.584),
    'K': (0.672, 0.719),
    'L': (0.565, 0.565),
    'M': (0.903, 0.932),
    'N': (0.753, 0.762),
    'O': (0.765, 0.771),
    'P': (0.639, 0.648),
    'Q': (0.765, 0.777),
    'R': (0.644, 0.657),
    'S': (0.642, 0.655),
    'T': (0.646, 0.667),
    'U': (0.744, 0.732),
    'V': (0.69, 0.747),
    'W': (0.985, 1.038),
    'X': (0.682, 0.738),
    'Y': (0.679, 0.731),
    'Z': (0.629, 0.664),
    '[': (0.365, 0.377),
    '\\': (0.36, 0.388),
    ']': (0.365, 0.377),
    '^': (0.471, 0.487),
    '_': (0.456, 0.476),
    '`': (0.323, 0.365),
    'a': (0.562, 0.581),
    'b': (0.612, 0.63),
    'c': (0.571, 0.588),
    'd': (0.612, 0.63),
    'e': (0.583, 0.596),
    'f': (0.37, 0.398),
    'g': (0.613, 0.632),
    'h': (0.591, 0.623),
    'i': (0.242, 0.271),
    'j': (0.242, 0.271),
    'k': (0.549, 0.58),
    'l': (0.242, 0.271),
    'm': (0.876, 0.913),
    'n': (0.591, 0.623),
    'o': (0.6, 0.613),
    'p': (0.612, 0.63),
    'q': (0.612, 0.63),
    'r': (0.376, 0.407),
    's': (0.528, 0.56),
    't': (0.327, 0.366),
    'u': (0.591, 0.623),
    'v': (0.562, 0.6),
    'w': (0.818, 0.85),
    'x': (0.546, 0.58),
    'y': (0.562, 0.602),
    'z': (0.552, 0.573),
    '{': (0.426, 0.469),
    '|': (0.333, 0.372),
    '}': (0.426, 0.469),
    '~': (0.662, 0.679),
    '₀': (0.459, 0.496),
    '₁': (0.304, 0.333),
    '₂': (0.442, 0.46),
    '₃': (0.446, 0.472),
    '₄': (0.46, 0.487),
    '₅': (0.44, 0.474),
    '₆': (0.444, 0.475),
    '₇': (0.406, 0.424),
    '₈': (0.45, 0.481),
    '₉': (0.444, 0.475),
    '⁰': (0.459, 0.496),
    '¹': (0.304, 0.333),
    '²': (0.442, 0.46),
    '³': (0.446, 0.472),
    '⁴': (0.46, 0.487),
    '⁵': (0.44, 0.474),
    '⁶': (0.444, 0.475),
    '⁷': (0.406, 0.424),
    '⁸': (0.45, 0.481),
    '⁹': (0.444, 0.475),
    'ⁿ': (0.435, 0.462),
    'ᵗ': (0.245, 0.275),
    '⁺': (0.429, 0.47),
    '⁻': (0.429, 0.471),
    '→': (0.954, 0.954),
    '←': (0.954, 0.954),
    '≤': (0.662, 0.679),
    '≥': (0.662, 0.679),
    '≠': (0.662, 0.679),
    '×': (0.662, 0.679),
    '•': (0.562, 0.474),
    '–': (0.5, 0.5),
    '—': (1.0, 1.0),
    '’': (0.261, 0.311),
    '“': (0.44, 0.54),
    '”': (0.44, 0.532),
    '…': (0.864, 1.002),
    '°': (0.456, 0.459),
}


def text_width(text: str, size: float, bold: bool = False) -> float:
    """Rendered width in Inter from measured per-character advances."""
    column = 1 if bold else 0
    return size * sum(_INTER_ADVANCE.get(ch, (0.6, 0.63))[column] for ch in str(text))


def fit_lines(text: str, size: float, max_width: float, max_lines: int,
              min_size: float = 16.0, bold: bool = False) -> Tuple[List[str], float]:
    """Wrap ``text`` into at most ``max_lines`` lines, shrinking if needed."""
    words = str(text).split()
    if not words:
        return [], size
    current = size
    while True:
        lines: List[str] = []
        line = ""
        for word in words:
            candidate = (line + " " + word).strip()
            if text_width(candidate, current, bold) <= max_width or not line:
                line = candidate
            else:
                lines.append(line)
                line = word
        if line:
            lines.append(line)
        too_wide = any(text_width(item, current, bold) > max_width for item in lines)
        if (len(lines) <= max_lines and not too_wide) or current <= min_size:
            if len(lines) > max_lines:
                kept = lines[:max_lines]
                kept[-1] = _short(" ".join(lines[max_lines - 1:]), max(4, int(max_width / (current * 0.56))))
                lines = kept
            return lines, current
        current = max(min_size, current - 1.5)


def _anchor_words(*texts: Any) -> List[str]:
    words: List[str] = []
    for text in texts:
        for token in re.findall(r"[A-Za-z][A-Za-z0-9'\-]{2,}", str(text or "")):
            low = token.lower()
            if low not in _STOP and low not in words:
                words.append(low)
    return words[:3]


# ---------------------------------------------------------------------------
# storyboard validation
# ---------------------------------------------------------------------------

def _beat(value: Any) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{1,2}", text):
        return f"beat_{int(text)}"
    return text[:64]


def _number(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = re.search(r"-?\d+(?:[.,]\d+)*", str(value or ""))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _refs(values: Any) -> List[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(
        str(value).strip().upper() for value in values[:20]
        if re.fullmatch(r"[EF]\d{1,2}", str(value).strip(), flags=re.I)
    ))


