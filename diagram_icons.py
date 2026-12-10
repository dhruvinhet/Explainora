"""Small line icons for diagram cards, chosen from the card's own words.

Each icon is a stroke drawing in a 24x24 box. ``icon_for`` picks one only when
the label (or, failing that, the detail) names a concept the icon clearly
depicts; otherwise the card has no icon rather than a misleading one.
Nothing here is specific to a topic: the vocabulary is general.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

# name -> (svg fragments drawn with stroke, fragments drawn filled)
ICONS: Dict[str, str] = {
    "money": '<circle cx="12" cy="12" r="9"/><path d="M15 9.2c0-1.3-1.3-2.2-3-2.2s-3 .9-3 2.2c0 2.9 6 1.6 6 4.6 0 1.3-1.3 2.2-3 2.2s-3-.9-3-2.2M12 5.5v13"/>',
    "percent": '<path d="M19 5L5 19"/><circle cx="7" cy="7" r="2.5"/><circle cx="17" cy="17" r="2.5"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    "calendar": '<rect x="3.5" y="5" width="17" height="15" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
    "person": '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6.5 8-6.5s8 2.5 8 6.5"/>',
    "people": '<circle cx="9" cy="8.5" r="3.5"/><path d="M2.5 20c0-3.5 2.9-5.5 6.5-5.5s6.5 2 6.5 5.5"/><circle cx="17" cy="9" r="2.8"/><path d="M16.5 14.6c3 .2 5 2 5 5"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7.5a4 4 0 0 1 8 0V11M12 15v2.5"/>',
    "key": '<circle cx="8" cy="15" r="4.5"/><path d="M11.2 11.8L20 3M16.5 6.5l2.5 2.5M14 9l2 2"/>',
    "shield": '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/><path d="M8.5 12l2.5 2.5 4.5-5"/>',
    "up": '<path d="M3 17l6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
    "down": '<path d="M3 7l6 6 4-4 8 8"/><path d="M15 17h6v-6"/>',
    "chart": '<path d="M4 20V11M10 20V5M16 20v-6M2 20.5h20"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3.2 3.2 3.2 14.8 0 18M12 3c-3.2 3.2-3.2 14.8 0 18"/>',
    "server": '<rect x="4" y="3.5" width="16" height="7" rx="1.5"/><rect x="4" y="13.5" width="16" height="7" rx="1.5"/><path d="M8 7h.01M8 17h.01"/>',
    "computer": '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M8 20h8M12 16v4"/>',
    "network": '<circle cx="5" cy="12" r="2.5"/><circle cx="19" cy="5.5" r="2.5"/><circle cx="19" cy="18.5" r="2.5"/><path d="M7.3 11l9.4-4.4M7.3 13l9.4 4.4"/>',
    "document": '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M9 12h6M9 16h6"/>',
    "message": '<path d="M4 5h16v11H9l-5 4z"/>',
    "idea": '<path d="M9 18h6M10 21h4"/><path d="M12 3a6 6 0 0 0-4 10.4c.8.8 1 1.6 1 2.6h6c0-1 .2-1.8 1-2.6A6 6 0 0 0 12 3z"/>',
    "gear": '<circle cx="12" cy="12" r="3"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1"/><circle cx="12" cy="12" r="6.2"/>',
    "energy": '<path d="M13 2L4.5 14H11l-1 8 8.5-12H12z"/>',
    "heart": '<path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.4 4.3 4.3 0 0 1 19.5 10c0 5.4-7.5 10-7.5 10z"/>',
    "cell": '<circle cx="12" cy="12" r="8.5"/><circle cx="13.5" cy="10.5" r="3"/><path d="M7 15.5h.01M9.5 17.5h.01M16.5 16h.01"/>',
    "virus": '<circle cx="12" cy="12" r="5"/><path d="M12 2.5v4.5M12 17v4.5M2.5 12H7M17 12h4.5M5.3 5.3l3.2 3.2M15.5 15.5l3.2 3.2M5.3 18.7l3.2-3.2M15.5 8.5l3.2-3.2"/>',
    "leaf": '<path d="M5 19C5 10 11 5 20 5c0 9-5 15-14 15z"/><path d="M5 19l8-8"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5M5.3 5.3l1.8 1.8M16.9 16.9l1.8 1.8M5.3 18.7l1.8-1.8M16.9 7.1l1.8-1.8"/>',
    "moon": '<path d="M20 14.5A8.5 8.5 0 1 1 9.5 4a6.6 6.6 0 0 0 10.5 10.5z"/>',
    "earth": '<circle cx="12" cy="12" r="9"/><path d="M5 8c2 0 3 1.5 4.5 1.5S11 8 12.5 8.5 13 11 15 11.5s3-.5 5 0M8 20c0-2 1-3 2.5-3.5s1-2.5 3-2.5 2 1.5 3.5 2"/>',
    "drop": '<path d="M12 3c4 5 6.5 8 6.5 11.2a6.5 6.5 0 0 1-13 0C5.5 11 8 8 12 3z"/>',
    "home": '<path d="M3 11l9-7.5 9 7.5"/><path d="M5.5 9.5V20h13V9.5M10 20v-5h4v5"/>',
    "warning": '<path d="M12 3.5l9.5 16.5h-19z"/><path d="M12 10v4.5M12 17.5v.01"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="M8 12.3l2.8 2.8L16.5 9"/>',
    "chip": '<rect x="6" y="6" width="12" height="12" rx="1.5"/><rect x="9.5" y="9.5" width="5" height="5"/><path d="M9 2.5V6M15 2.5V6M9 18v3.5M15 18v3.5M2.5 9H6M2.5 15H6M18 9h3.5M18 15h3.5"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5l5 5"/>',
    "cycle": '<path d="M4 12a8 8 0 0 1 13.7-5.6L20 8.5M20 3.5v5h-5M20 12a8 8 0 0 1-13.7 5.6L4 15.5M4 20.5v-5h5"/>',
    "factory": '<path d="M3 21V11l6 4v-4l6 4V7l6 3v11z"/><path d="M7 18h2M12 18h2M17 18h1"/>',
    "cart": '<path d="M3 4h2.5l2.2 10.5h10.6L20.5 7H6.6"/><circle cx="9" cy="19" r="1.6"/><circle cx="17" cy="19" r="1.6"/>',
    "bank": '<path d="M3 9.5L12 4l9 5.5"/><path d="M5.5 10v8M10 10v8M14 10v8M18.5 10v8M3 20.5h18"/>',
    "book": '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5z"/><path d="M4 20.5A2.5 2.5 0 0 0 6.5 21H20v-3"/>',
    "star": '<path d="M12 3l2.7 5.6 6.1.8-4.5 4.2 1.1 6.1L12 16.8 6.6 19.7l1.1-6.1-4.5-4.2 6.1-.8z"/>',
    "target": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.2"/>',
    "scale": '<path d="M12 3v18M5 21h14M4 7h16M7 7l-3 7a3 3 0 0 0 6 0zM17 7l-3 7a3 3 0 0 0 6 0z"/>',
    "send": '<path d="M21 3L3 10.5l7 3 3 7z"/><path d="M10 13.5L21 3"/>',
    "eye": '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="3"/>',
    "atom": '<circle cx="12" cy="12" r="1.6"/><ellipse cx="12" cy="12" rx="9.5" ry="3.8"/><ellipse cx="12" cy="12" rx="9.5" ry="3.8" transform="rotate(60 12 12)"/><ellipse cx="12" cy="12" rx="9.5" ry="3.8" transform="rotate(-60 12 12)"/>',
}

# Words (compared by a crude stem) that name what each icon shows.
_VOCABULARY: List[Tuple[str, str]] = [
    ("money", "money cash dollar dollars price prices cost costs pay payment wage wages salary income interest loan "
              "loans debt mortgage savings saving invest investment fund funds profit tax taxes revenue budget fee"),
    ("percent", "percent percentage rate rates ratio probability probabilities odds share"),
    ("clock", "time timing delay delayed lag hour hours minute minutes second seconds speed fast slow wait"),
    ("calendar", "year years month months day days week weeks date annual monthly daily schedule"),
    ("person", "person user consumer customer patient learner student child teen worker buyer seller you"),
    ("people", "people population society households community team group public citizens crowd"),
    ("lock", "lock encrypt encrypted encryption private privacy password secure secret ciphertext"),
    ("key", "key keys certificate signature handshake session credential token"),
    ("shield", "protect protection defense defence immune immunity shield safe safety guard vaccine vaccines"),
    ("up", "rise rises rising increase increases grow grows growth higher boost expand surge inflation gain"),
    ("down", "fall falls falling decrease decline drop lower reduce reduces cut slows shrink loss"),
    ("chart", "data statistic statistics measure metric numbers trend graph"),
    ("globe", "internet web website global world online"),
    ("server", "server servers database storage cloud datacenter"),
    ("computer", "computer browser screen device laptop software app program code"),
    ("network", "network connection connect link links route routing packet packets node nodes"),
    ("document", "document file page form record report text paper"),
    ("message", "message request response reply signal word words sentence language"),
    ("idea", "idea concept insight understand meaning analogy explanation think"),
    ("gear", "process mechanism machine engine system method step procedure function work works"),
    ("energy", "energy power electric electricity charge battery voltage force"),
    ("heart", "heart health healthy blood body"),
    ("cell", "cell cells tissue organ nucleus membrane"),
    ("virus", "virus viruses bacteria pathogen pathogens germ germs microbe microbes infection antigen antigens disease"),
    ("leaf", "plant plants leaf leaves tree nature photosynthesis green"),
    ("sun", "sun sunlight light heat warm solar day"),
    ("moon", "moon lunar night orbit orbits"),
    ("earth", "earth planet ground land climate"),
    ("drop", "water rain liquid ocean sea river fluid drop"),
    ("home", "home house housing building rent"),
    ("warning", "risk danger warning myth misconception mistake error wrong problem threat attack"),
    ("check", "true correct fact verify verified result answer solution success"),
    ("chip", "model ai neural network transformer chip processor token tokens algorithm"),
    ("search", "search find detect detection look scan recognize recognition identify analyse analyze"),
    ("cycle", "cycle loop repeat repeats feedback recycle"),
    ("factory", "factory production produce producer producers supply manufacturing industry firm firms business"),
    ("cart", "demand buy buying purchase shopping spending spend consumption market goods"),
    ("bank", "bank banks central government policy law regulation institution"),
    ("book", "definition term learn learning study lesson memory remember"),
    ("star", "takeaway takeaways key summary important best"),
    ("target", "goal target aim focus objective"),
    ("scale", "balance compare comparison versus trade tradeoff equal equilibrium weigh"),
    ("send", "send sends sent transmit delivery deliver"),
    ("eye", "see vision view visible observe watch appear appearance"),
    ("atom", "atom atoms molecule molecules particle particles chemical chemistry electron electrons"),
]


def _stem(word: str) -> str:
    word = word.lower()
    for suffix in ("ies", "es", "s"):
        if len(word) > 4 and word.endswith(suffix):
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


_INDEX: Dict[str, str] = {}
for _name, _words in _VOCABULARY:
    for _word in _words.split():
        _INDEX.setdefault(_stem(_word), _name)


def icon_for(label: str, detail: str = "") -> Optional[str]:
    """The icon whose concept the label names, judged by its last matching
    word (the head noun of a short label: "memory B cells" is about cells);
    the detail is used when the label names nothing drawable."""
    for text in (label, detail):
        for word in reversed(re.findall(r"[A-Za-z]+", str(text or ""))):
            name = _INDEX.get(_stem(word))
            if name:
                return name
    return None


def icon_svg(name: str, cx: float, cy: float, size: float, color: str, stroke: float = 2.0) -> str:
    """The icon centred on (cx, cy), ``size`` pixels wide."""
    scale = size / 24.0
    return (f'<g transform="translate({cx - size / 2:.1f} {cy - size / 2:.1f}) scale({scale:.4f})" fill="none" '
            f'stroke="{color}" stroke-width="{stroke / scale:.2f}" stroke-linecap="round" stroke-linejoin="round">'
            f'{ICONS[name]}</g>')
