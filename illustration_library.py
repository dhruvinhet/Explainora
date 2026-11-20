"""Bundled colour illustrations and world map, resolved offline.

The storyboard names objects in plain words ("sun", "water", "server",
"immune cell"). This module turns each word into one of ~1,600 bundled
colour illustrations (Microsoft Fluent Emoji Flat, MIT, plus a few
hand-drawn science/tech shapes in the same style) with zero network and
zero model calls. Resolution is deterministic: a small explainer lexicon,
then exact names, then keyword/tag scoring; when nothing matches, the
closest *category* illustration is used, so a scene never shows a letter
placeholder.
"""
from __future__ import annotations

import gzip
import json
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent / "assets" / "illustrations"
VIEWBOX = 32.0
_LOCK = threading.Lock()

# Plain explainer words -> illustration. General vocabulary of explanations
# (science, tech, money, society, places, time), never topic layouts.
LEXICON: Dict[str, str] = {
    # energy, physics, chemistry
    "light": "sun", "sunlight": "sun", "solar": "sun", "photon": "sparkles", "photons": "sparkles",
    "energy": "high-voltage", "electricity": "high-voltage", "power": "high-voltage",
    "current": "high-voltage", "voltage": "high-voltage", "charge": "battery", "lightning": "cloud-with-lightning",
    "heat": "fire", "hot": "fire", "warm": "fire", "flame": "fire", "combustion": "fire", "burn": "fire",
    "cold": "snowflake", "freeze": "snowflake", "ice": "ice", "temperature": "thermometer",
    "force": "flexed-biceps", "pressure": "down-arrow", "gravity": "ringed-planet", "motion": "dashing-away",
    "speed": "dashing-away", "friction": "fire", "magnet": "magnet", "magnetic field": "magnet-field",
    "sound": "speaker-high-volume", "noise": "speaker-high-volume", "vibration": "wave", "frequency": "wave",
    "electron": "atom", "proton": "atom", "nucleus": "atom", "radiation": "radioactive", "nuclear": "radioactive",
    "reaction": "collision", "explosion": "collision", "impact": "collision", "collision": "collision",
    "acid": "test-tube", "experiment": "test-tube", "chemical": "test-tube", "solution": "test-tube",
    "oxygen": "molecule", "carbon dioxide": "molecule", "co2": "molecule", "o2": "molecule", "hydrogen": "molecule",
    "nitrogen": "molecule", "gas": "molecule", "glucose": "molecule", "sugar": "molecule", "carbon": "molecule",
    "water": "droplet", "h2o": "droplet", "liquid": "droplet", "rain": "cloud-with-rain", "river": "water-wave",
    "ocean": "water-wave", "sea": "water-wave", "wave": "water-wave", "flood": "water-wave",
    "lake": "water-wave", "wall": "brick", "barrier": "brick", "steam": "cloud", "vapor": "cloud",
    "evaporation": "cloud", "cloud": "cloud", "air": "wind-face", "wind": "wind-face", "storm": "cloud-with-lightning",
    "weather": "sun-behind-cloud", "climate": "globe-showing-europe-africa", "earth": "globe-showing-europe-africa",
    "planet": "ringed-planet", "world": "globe-showing-europe-africa", "globe": "globe-with-meridians",
    "space": "milky-way", "star": "glowing-star", "galaxy": "milky-way", "moon": "crescent-moon", "orbit": "ringed-planet",
    "satellite": "satellite", "rocket": "rocket", "telescope": "telescope", "mountain": "mountain", "rock": "rock",
    "soil": "brown-circle", "ground": "rock", "volcano": "volcano", "fossil fuel": "oil-drum", "oil": "oil-drum",
    "fuel": "fuel-pump", "coal": "rock", "engine": "gear",
    "motor": "gear", "machine": "gear", "mechanism": "gear", "battery": "battery", "plug": "electric-plug",
    "wire": "electric-plug", "grid": "high-voltage", "power plant": "factory", "pipe": "oil-drum",
    # life
    "plant": "potted-plant", "plants": "potted-plant", "tree": "deciduous-tree", "forest": "evergreen-tree",
    "leaf": "plant-leaf", "chlorophyll": "plant-leaf", "chloroplast": "plant-leaf", "root": "seedling",
    "roots": "seedling", "seed": "seedling", "flower": "blossom", "crop": "sheaf-of-rice", "crops": "sheaf-of-rice",
    "food": "red-apple", "nutrient": "red-apple", "nutrients": "red-apple", "meal": "fork-and-knife-with-plate",
    "body": "person-standing", "human": "person-standing", "heart": "anatomical-heart", "blood": "drop-of-blood",
    "lungs": "lungs", "lung": "lungs", "brain": "brain", "mind": "brain", "memory": "brain", "nerve": "neuron",
    "muscle": "flexed-biceps", "bone": "bone", "skeleton": "bone", "eye": "eye", "vision": "eye", "ear": "ear",
    "tooth": "tooth", "gene": "dna", "genes": "dna", "dna": "dna", "rna": "dna",
    "protein": "molecule", "enzyme": "molecule", "hormone": "molecule", "pathogen": "microbe",
    "bacteria": "bacterium", "germ": "microbe", "infection": "microbe", "disease": "microbe", "medicine": "pill", "drug": "pill", "treatment": "pill", "doctor": "health-worker",
    "hospital": "hospital", "health": "stethoscope",
    "animal": "paw-prints", "insect": "honeybee", "bee": "honeybee", "bird": "bird", "fish": "fish",
    "predator": "lion", "prey": "rabbit", "species": "paw-prints", "evolution": "dna", "ecosystem": "deciduous-tree",
    "egg": "egg", "baby": "baby", "child": "child",
    # people and society
    "person": "person", "people": "busts-in-silhouette", "user": "person", "customer": "person",
    "client": "laptop", "consumer": "person", "buyer": "shopping-cart", "seller": "convenience-store",
    "worker": "factory-worker", "employee": "office-worker", "workers": "factory-worker", "team": "busts-in-silhouette",
    "society": "busts-in-silhouette", "population": "busts-in-silhouette", "community": "houses", "family": "houses",
    "citizen": "person", "voter": "ballot-box-with-ballot", "vote": "ballot-box-with-ballot", "election": "ballot-box-with-ballot",
    "government": "classical-building", "state": "classical-building", "law": "balance-scale", "laws": "balance-scale",
    "court": "balance-scale", "justice": "balance-scale", "judge": "judge", "legal": "balance-scale", "rule": "scroll",
    "policy": "page-facing-up", "contract": "page-with-curl", "agreement": "handshake", "deal": "handshake",
    "trade": "handshake", "partner": "handshake", "cooperation": "handshake", "alliance": "handshake",
    "king": "crown", "queen": "crown", "emperor": "crown", "ruler": "crown", "empire": "crown", "kingdom": "castle",
    "army": "crossed-swords", "soldier": "military-helmet", "soldiers": "military-helmet", "war": "crossed-swords",
    "battle": "crossed-swords", "conquest": "crossed-swords", "invasion": "crossed-swords", "weapon": "dagger",
    "horse": "horse", "cavalry": "horse", "rider": "horse-racing", "city": "cityscape", "town": "houses",
    "village": "hut", "capital": "classical-building", "temple": "classical-building", "castle": "castle",
    "history": "scroll", "ancient": "amphora", "culture": "performing-arts", "religion": "place-of-worship",
    "school": "school", "education": "graduation-cap", "student": "student", "teacher": "teacher", "learning": "books",
    "knowledge": "books", "book": "open-book", "idea": "light-bulb", "insight": "light-bulb", "thinking": "thought-balloon",
    "decision": "balance-scale", "choice": "balance-scale", "option": "balance-scale", "tradeoff": "balance-scale",
    "goal": "bullseye", "target": "bullseye", "success": "trophy", "reward": "trophy", "winner": "trophy",
    "problem": "warning", "risk": "warning", "danger": "warning", "error": "cross-mark", "failure": "cross-mark",
    "fail": "cross-mark", "wrong": "cross-mark", "correct": "check-mark-button", "approved": "check-mark-button",
    "yes": "check-mark-button", "no": "cross-mark", "question": "red-question-mark", "warning": "warning",
    "stop": "stop-sign", "blocked": "no-entry", "block": "no-entry", "forbidden": "prohibited",
    "communication": "speech-balloon", "message": "envelope", "messages": "envelope", "conversation": "speech-balloon",
    "news": "newspaper", "media": "television", "advertising": "megaphone", "announcement": "megaphone",
    "transport": "delivery-truck", "shipping": "ship", "delivery": "delivery-truck", "truck": "delivery-truck",
    "car": "automobile", "vehicle": "automobile", "traffic": "automobile", "road": "motorway", "route": "world-map",
    "map": "world-map", "location": "round-pushpin", "place": "round-pushpin", "country": "world-map", "border": "world-map",
    "travel": "airplane", "journey": "airplane", "trip": "airplane", "ship": "ship", "boat": "sailboat", "port": "anchor",
    "train": "locomotive", "railway": "railway-track", "bridge": "bridge-at-night", "farm": "tractor", "farmer": "farmer",
    "agriculture": "sheaf-of-rice", "factory": "factory", "industry": "factory", "production": "factory",
    "manufacturing": "factory", "construction": "building-construction", "building": "office-building",
    "house": "house", "home": "house", "office": "office-building", "store": "convenience-store", "shop": "convenience-store",
    "market": "shopping-cart", "shopping": "shopping-bags",
    # money and economics
    "money": "dollar-banknote", "cash": "dollar-banknote", "currency": "dollar-banknote", "dollar": "dollar-banknote",
    "price": "label", "prices": "label", "cost": "label", "fee": "label", "value": "gem-stone", "wealth": "money-bag",
    "profit": "money-bag", "income": "money-bag", "salary": "money-bag", "wage": "money-bag", "wages": "money-bag",
    "savings": "money-bag", "budget": "money-bag", "tax": "receipt", "taxes": "receipt", "bill": "receipt", "invoice": "receipt",
    "payment": "credit-card", "pay": "credit-card", "card": "credit-card", "loan": "bank", "debt": "bank", "bank": "bank",
    "interest": "chart-increasing", "investment": "chart-increasing", "stock": "chart-increasing", "growth": "chart-increasing",
    "increase": "chart-increasing", "rise": "chart-increasing", "decline": "chart-decreasing",
    "decrease": "chart-decreasing", "fall": "chart-decreasing", "loss": "chart-decreasing", "recession": "chart-decreasing",
    "economy": "bank", "demand": "shopping-cart", "supply": "package", "goods": "package", "product": "package",
    "products": "package", "inventory": "package", "order": "clipboard", "orders": "clipboard", "coin": "coin", "spending": "shopping-cart", "opportunity cost": "balance-scale",
    # computing and networks
    "computer": "laptop", "laptop": "laptop", "web": "globe-with-meridians",
    "internet": "globe-with-meridians", "page": "page-facing-up",
    "server": "server", "servers": "server", "backend": "server", "host": "server", "search": "magnifying-glass-tilted-left", "query": "magnifying-glass-tilted-left",
    "database": "database", "storage": "database", "data": "data-packet", "packet": "data-packet", "packets": "data-packet",
    "request": "data-packet", "response": "data-packet", "file": "page-facing-up", "files": "file-folder",
    "folder": "file-folder", "record": "page-facing-up", "archive": "card-file-box", "code": "code-window", "program": "code-window", "software": "code-window",
    "algorithm": "code-window", "function": "code-window", "app": "mobile-phone", "phone": "mobile-phone",
    "network": "router", "router": "router", "wifi": "router", "signal": "antenna-bars", "connection": "link",
    "link": "link", "cable": "electric-plug", "cpu": "chip", "processor": "chip", "chip": "chip", "gpu": "chip",
    "ai": "robot", "robot": "robot", "model": "robot", "automation": "robot", "security": "shield", "firewall": "shield",
    "encryption": "locked", "password": "key", "key": "key", "lock": "locked", "privacy": "locked", "hacker": "detective",
    "attack": "collision", "email": "e-mail", "cloud computing": "cloud", "screen": "desktop-computer", "keyboard": "keyboard",
    "printer": "printer", "camera": "camera", "video": "movie-camera", "game": "video-game",
    # time and documents
    "time": "hourglass-not-done", "deadline": "alarm-clock", "clock": "alarm-clock", "schedule": "spiral-calendar",
    "calendar": "spiral-calendar", "date": "spiral-calendar", "day": "sun", "night": "crescent-moon", "year": "spiral-calendar",
    "years": "spiral-calendar", "month": "spiral-calendar", "months": "spiral-calendar", "days": "spiral-calendar",
    "timer": "timer-clock", "delay": "hourglass-not-done", "wait": "hourglass-not-done", "document": "page-facing-up", "report": "memo", "notes": "memo", "form": "clipboard",
    "list": "clipboard", "checklist": "clipboard", "rules": "scroll", "ticket": "admission-tickets", "trash": "wastebasket",
    "recycling": "recycling-symbol", "waste": "wastebasket", "pollution": "factory",
    "tool": "hammer-and-wrench", "tools": "toolbox", "repair": "wrench", "fix": "wrench", "build": "hammer",
    "measure": "straight-ruler", "measurement": "straight-ruler", "scale": "balance-scale", "weight": "balance-scale",
    "math": "abacus", "number": "input-numbers", "numbers": "input-numbers", "count": "abacus", "statistics": "bar-chart",
    "chart": "bar-chart", "graph": "chart-increasing", "result": "bar-chart", "results": "bar-chart",
    "science": "microscope", "research": "microscope", "scientist": "scientist", "lab": "alembic",
}

# General science vocabulary added after the first live dev run (neurons).
LEXICON.update({
    "ion": "atom", "proton": "atom", "neutron": "atom", "nucleus": "atom", "particle": "atom",
    "membrane": "cell", "tissue": "cell", "cytoplasm": "cell", "vesicle": "bubbles", "bubble": "bubbles",
    "axon": "neuron", "dendrite": "neuron", "synapse": "neuron", "nerve cell": "neuron",
    "impulse": "high-voltage", "spike": "high-voltage", "electric signal": "high-voltage",
    "electrical signal": "high-voltage", "channel": "door", "pore": "door", "gate": "door",
    "organ": "anatomical-heart",
    "pool": "water-wave",   # polysemy: the billiards "pool" asset is never meant
})


CATEGORY_DEFAULTS: Dict[str, str] = {
    "person": "person", "people": "busts-in-silhouette", "animal": "paw-prints", "plant": "potted-plant",
    "body": "anatomical-heart", "cell": "cell", "microbe": "microbe", "chemical": "molecule",
    "molecule": "molecule", "energy": "high-voltage", "light": "sun", "heat": "fire", "water": "droplet",
    "weather": "sun-behind-cloud", "earth": "globe-showing-europe-africa", "space": "ringed-planet",
    "place": "round-pushpin", "building": "office-building", "city": "cityscape", "vehicle": "automobile",
    "machine": "gear", "device": "mobile-phone", "computer": "laptop", "network": "router",
    "data": "data-packet", "software": "code-window", "money": "dollar-banknote", "business": "briefcase",
    "document": "page-facing-up", "law": "balance-scale", "time": "hourglass-not-done", "idea": "light-bulb",
    "problem": "warning", "growth": "chart-increasing", "decline": "chart-decreasing", "food": "red-apple",
    "tool": "hammer-and-wrench", "science": "microscope", "health": "stethoscope", "war": "crossed-swords",
    "government": "classical-building", "history": "scroll", "communication": "speech-balloon",
    "security": "shield", "sound": "speaker-high-volume", "nature": "deciduous-tree", "transport": "delivery-truck",
    "trade": "handshake", "goal": "bullseye", "number": "input-numbers", "concept": "light-bulb",
}

_STOP = {"a", "an", "the", "of", "and", "or", "to", "in", "on", "for", "with", "its", "their",
         "is", "are", "be", "new", "old", "big", "small", "large", "tiny", "high", "low", "more", "less",
         "first", "second", "third", "final", "main", "simple", "basic", "real", "other", "each"}
# Groups whose names collide with object words (a face for "cold", a
# keycap for "two"); they are kept for exact names only.
_WEAK_GROUPS = {"Smileys & Emotion", "Symbols", "Flags"}


def _lemma(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ses", "xes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9]+", str(text or "").lower()) if w not in _STOP]


@lru_cache(maxsize=1)
def _library() -> Dict[str, Dict]:
    with _LOCK:
        with gzip.open(ROOT / "library.json.gz", "rt", encoding="utf-8") as handle:
            data = json.load(handle)
    index: Dict[str, Dict[str, float]] = {}
    for name, words in data["keywords"].items():
        if data["groups"].get(name) in _WEAK_GROUPS:
            continue   # faces, keycaps and flags: reachable by exact name only
        name_words = set(name.split("-"))
        for word in words:
            weight = 3.0 if word in name_words else 1.2
            for key in {word, _lemma(word)}:
                slot = index.setdefault(key, {})
                slot[name] = max(slot.get(name, 0.0), weight)
    data["index"] = index
    return data


def has_asset(name: str) -> bool:
    return name in _library()["assets"]


def _strong(phrase: str, assets: Dict[str, Any]) -> str:
    """Exact phrase, asset name or lemma match; '' when none."""
    words = _words(phrase)
    if phrase in LEXICON:
        return LEXICON[phrase]
    slug = "-".join(phrase.split())
    if slug in assets:
        return slug
    lemma_phrase = " ".join(_lemma(w) for w in words)
    if lemma_phrase in LEXICON:
        return LEXICON[lemma_phrase]
    if "-".join(lemma_phrase.split()) in assets:
        return "-".join(lemma_phrase.split())
    return ""


# Shape and container words say nothing about what to draw ("code block",
# "tree diagram", "paper strip"); the noun before them is the real head.
_VAGUE = {"line", "lines", "arrow", "arrows", "box", "block", "strip", "shape", "diagram", "symbol",
          "icon", "thing", "object", "item", "piece", "blob", "dot", "circle", "square", "tag", "label",
          "snippet", "segment", "part", "area", "zone", "region", "layer", "unit", "screenshot",
          "picture", "image", "graphic", "visual", "card", "panel", "node"}


def _content(words: List[str]) -> List[str]:
    kept = [w for w in words if w not in _VAGUE and _lemma(w) not in _VAGUE]
    return kept or words


def _head(words: List[str]) -> str:
    """The head noun (last content word) carries the meaning of a compound phrase."""
    words = _content(words)
    if words:
        for key in (words[-1], _lemma(words[-1])):
            if key in LEXICON:
                return LEXICON[key]
    return ""


@lru_cache(maxsize=4096)
def resolve(query: str, category: str = "", label: str = "") -> Tuple[str, str]:
    """(asset name, how it was found). Always returns an illustration.

    ``query`` is the object the planner asked to draw and ``label`` the name
    shown on screen; an exact hit on either beats a partial hit on the other.
    """
    lib = _library()
    assets = lib["assets"]
    phrases = [" ".join(re.findall(r"[a-z0-9]+", str(text or "").lower())) for text in (query, label)]
    phrases = [p for k, p in enumerate(phrases) if p and p not in phrases[:k]]
    for phrase in phrases:
        hit = _strong(phrase, assets)
        if hit:
            return hit, "lexicon" if hit != "-".join(phrase.split()) else "name"
    for phrase in phrases:
        hit = _head(_words(phrase))
        if hit:
            return hit, "lexicon"
    scores: Dict[str, float] = {}
    counted: Dict[Tuple[str, str], float] = {}
    for rank, phrase in enumerate(phrases):
        words = _content(_words(phrase))
        for position, word in enumerate(words):
            head = 1.6 if position == len(words) - 1 else 1.0
            for key in {word, _lemma(word)}:
                for name, weight in lib["index"].get(key, {}).items():
                    # a word shared by the object and the label counts once
                    gain = weight * head * (1.0 if rank == 0 else 0.8)
                    previous = counted.get((_lemma(word), name), 0.0)
                    if gain > previous:
                        scores[name] = scores.get(name, 0.0) + gain - previous
                        counted[(_lemma(word), name)] = gain
    best = max(scores.items(), key=lambda kv: (kv[1], -len(kv[0].split("-")), kv[0])) if scores else None
    if best and best[1] >= 3.0:
        return best[0], "keyword"
    for phrase in phrases:
        for word in reversed(_content(_words(phrase))):
            if _lemma(word) in LEXICON:
                return LEXICON[_lemma(word)], "lexicon"
    cat = " ".join(_words(category))
    if cat in CATEGORY_DEFAULTS:
        return CATEGORY_DEFAULTS[cat], "category"
    if cat in LEXICON:
        return LEXICON[cat], "category"
    if best and best[1] >= 1.2:
        return best[0], "keyword_weak"
    return CATEGORY_DEFAULTS["concept"], "default"


def asset_body(name: str, namespace: str) -> str:
    """The illustration's SVG body with ids made unique inside one frame."""
    body = _library()["assets"].get(name) or _library()["assets"][CATEGORY_DEFAULTS["concept"]]
    ids = re.findall(r'id="([^"]+)"', body)
    for ident in ids:
        body = body.replace(f'id="{ident}"', f'id="{namespace}_{ident}"')
        body = body.replace(f"url(#{ident})", f"url(#{namespace}_{ident})")
        body = body.replace(f'href="#{ident}"', f'href="#{namespace}_{ident}"')
    return body


def asset_markup(name: str, cx: float, cy: float, size: float, namespace: str) -> str:
    scale = size / VIEWBOX
    return (f'<g transform="translate({cx - size / 2:.2f} {cy - size / 2:.2f}) scale({scale:.4f})">'
            f"{asset_body(name, namespace)}</g>")


# ---------------------------------------------------------------------------
# world map
# ---------------------------------------------------------------------------

# Historical and regional names -> modern map countries (geography, not topics).
PLACE_ALIASES: Dict[str, List[str]] = {
    "rome": ["Italy"], "roman": ["Italy"], "roman empire": ["Italy"], "italy": ["Italy"],
    "gaul": ["France"], "france": ["France"], "britain": ["United Kingdom"], "britannia": ["United Kingdom"],
    "england": ["United Kingdom"], "uk": ["United Kingdom"], "hispania": ["Spain", "Portugal"],
    "iberia": ["Spain", "Portugal"], "germania": ["Germany"], "persia": ["Iran"], "persian empire": ["Iran"],
    "mesopotamia": ["Iraq"], "babylon": ["Iraq"], "sumer": ["Iraq"], "byzantium": ["Turkey"],
    "constantinople": ["Turkey"], "istanbul": ["Turkey"], "ottoman empire": ["Turkey"], "anatolia": ["Turkey"],
    "carthage": ["Tunisia"], "greece": ["Greece"], "athens": ["Greece"], "sparta": ["Greece"],
    "macedonia": ["Greece", "Macedonia"], "mongolia": ["Mongolia"], "china": ["China"], "beijing": ["China"],
    "india": ["India"], "mughal empire": ["India"], "russia": ["Russia"], "kievan rus": ["Ukraine"],
    "japan": ["Japan"], "korea": ["South Korea", "North Korea"], "arabia": ["Saudi Arabia"],
    "levant": ["Syria", "Lebanon", "Israel", "Jordan"], "holy land": ["Israel"], "egypt": ["Egypt"],
    "america": ["United States"], "usa": ["United States"], "united states": ["United States"],
    "middle east": ["Iraq", "Iran", "Syria", "Saudi Arabia", "Jordan", "Israel", "Lebanon"],
    "scandinavia": ["Norway", "Sweden", "Denmark"], "vikings": ["Norway", "Sweden", "Denmark"],
    "aztec": ["Mexico"], "maya": ["Mexico", "Guatemala"], "inca": ["Peru"], "mali empire": ["Mali"],
}
# Continent boxes on the bundled map's 1010x666 grid (approximate).
REGION_BOXES: Dict[str, Tuple[float, float, float, float]] = {
    "europe": (440, 150, 620, 335), "africa": (420, 330, 660, 600), "asia": (580, 90, 1000, 480),
    "north america": (0, 60, 380, 420), "south america": (230, 400, 400, 666),
    "oceania": (780, 460, 1010, 666), "australia": (780, 460, 1010, 666),
    "east asia": (760, 220, 920, 420), "south asia": (660, 330, 780, 450),
}


@lru_cache(maxsize=1)
def world() -> Dict:
    with gzip.open(ROOT / "world.json.gz", "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    data["by_name"] = {c["name"].lower(): cid for cid, c in data["countries"].items()}
    return data


def resolve_places(names: Iterable[str]) -> List[str]:
    """Country ids for place names (countries, historical names, regions)."""
    data = world()
    found: List[str] = []
    for raw in names:
        phrase = " ".join(re.findall(r"[a-z]+", str(raw or "").lower()))
        if not phrase:
            continue
        candidates = PLACE_ALIASES.get(phrase)
        if candidates is None:
            for alias, values in PLACE_ALIASES.items():
                if re.search(rf"\b{re.escape(alias)}\b", phrase):
                    candidates = values
                    break
        if candidates is None and phrase in data["by_name"]:
            candidates = [data["countries"][data["by_name"][phrase]]["name"]]
        if candidates is None:
            for region, (x0, y0, x1, y1) in REGION_BOXES.items():
                if re.search(rf"\b{region}\b", phrase):
                    candidates = [c["name"] for c in data["countries"].values()
                                  if x0 <= (c["main"][0] + c["main"][2]) / 2 <= x1
                                  and y0 <= (c["main"][1] + c["main"][3]) / 2 <= y1]
                    break
        if candidates is None:
            for name_low, cid in data["by_name"].items():
                if re.search(rf"\b{re.escape(name_low)}\b", phrase):
                    candidates = [data["countries"][cid]["name"]]
                    break
        for name in candidates or []:
            cid = data["by_name"].get(name.lower())
            if cid and cid not in found:
                found.append(cid)
    return found


__all__ = ["resolve", "asset_markup", "asset_body", "has_asset", "world", "resolve_places",
           "LEXICON", "CATEGORY_DEFAULTS"]
