"""Generate a categorized packing list from a Trip plan.

Strategy
--------
1. Mine *real* hints out of item notes using a small set of opinionated
   keyword patterns ("BUY ...", "Wear ...", "real ...", "RED ...", "NO ...",
   "bring ...").
2. Layer in sensible defaults inferred from item types and tags
   (flight → passport, must-book → confirmations, snorkel → reef shoes, ...).
3. Bucket every entry into a named category so the CLI can print a clean,
   checklist-style guide.

The function intentionally returns a plain ``dict`` rather than a typed
aggregate so that consumers (CLI, JSON export, future PDF page) can
serialize it freely. Each entry is itself a frozen dataclass-like ``dict``
shape: ``{"item": str, "notes": str, "source": str}``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from travel_planner.models import Item, ItemType, Trip

# -- Categories ---------------------------------------------------------

CAT_MUST_BRING: Final = "Must-Bring"
CAT_BUY_LOCAL: Final = "Buy in Hawaii"
CAT_DOCS: Final = "Documents & Confirmations"
CAT_BEACH: Final = "Beach & Water"
CAT_CLOTHING: Final = "Clothing & Gear"
CAT_RESTRICTIONS: Final = "Restrictions to Note"

CATEGORY_ORDER: Final = (
    CAT_MUST_BRING,
    CAT_BUY_LOCAL,
    CAT_DOCS,
    CAT_BEACH,
    CAT_CLOTHING,
    CAT_RESTRICTIONS,
)

# -- Keyword patterns ---------------------------------------------------
# Each pattern captures the *trigger* keyword. We then expand outward to
# the surrounding sentence so the user gets context, not just "BUY".

# `\w+` greedy single token, plus optional second token to catch things
# like "down jacket" / "rash guards" / "reef shoes". Case is preserved
# so we can detect ALL-CAPS emphasis (the planner uses caps for hard
# warnings like NO BACKPACKS).

_PATTERN_BUY = re.compile(r"\bBUY\b\s+([A-Za-z][\w\-]*(?:\s+[A-Za-z][\w\-]*){0,3})", re.UNICODE)
_PATTERN_BRING = re.compile(
    r"\b[Bb]ring\b\s+([A-Za-z][\w\-]*(?:\s+[A-Za-z][\w\-]*){0,3})",
    re.UNICODE,
)
_PATTERN_WEAR = re.compile(
    r"\b[Ww]ear\b\s+([A-Za-z][\w\-]*(?:\s+[A-Za-z][\w\-]*){0,3})",
    re.UNICODE,
)
_PATTERN_REAL = re.compile(r"\breal\b\s+([A-Za-z][\w\-]*(?:\s+[A-Za-z][\w\-]*){0,2})")
_PATTERN_RED_LIGHT = re.compile(r"\bRED\b\s+([A-Za-z][\w\-]*(?:\s+[A-Za-z][\w\-]*){0,2})")
_PATTERN_NO = re.compile(r"\bNO\s+([A-Z][A-Z\-]+(?:\s+[A-Z][A-Z\-]+){0,3})")
_PATTERN_NO_LOWER = re.compile(r"\bno\s+(sunscreen|backpacks|drones|food|drinks)\b")

# Sentence splitter — keeps periods, splits on `.`, `;`, `!`, `?` plus
# newlines. Good enough for these short note strings.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")


@dataclass(frozen=True)
class _Hint:
    """An extracted gear hint, ready to be rendered into a category line."""

    item: str
    notes: str
    source: str

    def to_dict(self) -> dict[str, str]:
        return {"item": self.item, "notes": self.notes, "source": self.source}


# -- Public API ---------------------------------------------------------


def generate_packing_list(trip: Trip) -> dict[str, list[dict[str, str]]]:
    """Return a categorized packing list keyed by category name.

    The shape is::

        {
          "Must-Bring":      [ {"item": "Real down jacket", "notes": "...", "source": "..."} ],
          "Buy in Hawaii":   [ ... ],
          "Documents & Confirmations": [ ... ],
          "Beach & Water":   [ ... ],
          "Clothing & Gear": [ ... ],
          "Restrictions to Note": [ ... ],
        }

    Categories are stable and ordered (see ``CATEGORY_ORDER``). Empty
    categories are omitted from the returned dict so callers can iterate
    without checking for absence.
    """
    buckets: dict[str, list[_Hint]] = {c: [] for c in CATEGORY_ORDER}
    seen: set[tuple[str, str]] = set()  # (category, normalized item) — dedup

    def add(category: str, hint: _Hint) -> None:
        key = (category, hint.item.lower().strip())
        if key in seen:
            return
        seen.add(key)
        buckets[category].append(hint)

    for day in trip.days:
        for item in day.items:
            for hint, category in _hints_from_item_notes(item, day_label(day.date.isoformat())):
                add(category, hint)
            for hint, category in _hints_from_item_metadata(
                item,
                day_label(day.date.isoformat()),
            ):
                add(category, hint)

    # Trip-wide defaults that don't depend on per-item mining.
    for hint, category in _trip_wide_defaults(trip):
        add(category, hint)

    # Drop empty categories. Convert to the public dict-of-dict shape.
    return {cat: [h.to_dict() for h in buckets[cat]] for cat in CATEGORY_ORDER if buckets[cat]}


def day_label(iso_date: str) -> str:
    """Short label used as the source field on hints."""
    return iso_date


# -- Hint extraction ----------------------------------------------------


def _hints_from_item_notes(item: Item, day: str) -> list[tuple[_Hint, str]]:
    """Mine real hints out of the item's free-text notes."""
    if not item.notes:
        return []

    text = item.notes
    sentences = _SENTENCE_SPLIT.split(text)
    sentence_for_match = _build_sentence_lookup(sentences)
    out: list[tuple[_Hint, str]] = []

    title_short = _short_title(item.title)
    src = f"{day} — {title_short}"

    # BUY <item> — almost always means "buy locally in Hawaii".
    for match in _PATTERN_BUY.finditer(text):
        gear = _normalize_gear_phrase(match.group(1))
        if not _is_useful_gear(gear):
            continue
        sentence = sentence_for_match(match.start())
        out.append(
            (
                _Hint(item=_titlecase(gear), notes=_clean_sentence(sentence), source=src),
                CAT_BUY_LOCAL,
            )
        )

    # Bring <item> — ambiguous; route to the right category by keyword.
    for match in _PATTERN_BRING.finditer(text):
        gear = _normalize_gear_phrase(match.group(1))
        if not _is_useful_gear(gear):
            continue
        sentence = sentence_for_match(match.start())
        category = _categorize_gear(gear, item)
        out.append(
            (_Hint(item=_titlecase(gear), notes=_clean_sentence(sentence), source=src), category)
        )

    # Wear <item> — typically clothing or beach-water gear.
    for match in _PATTERN_WEAR.finditer(text):
        gear = _normalize_gear_phrase(match.group(1))
        if not _is_useful_gear(gear):
            continue
        sentence = sentence_for_match(match.start())
        category = _categorize_gear(gear, item)
        out.append(
            (_Hint(item=_titlecase(gear), notes=_clean_sentence(sentence), source=src), category)
        )

    # "real <thing>" — the planner uses this for emphasis ("real down jacket,
    # not light fleece"). Always promote to Must-Bring.
    for match in _PATTERN_REAL.finditer(text):
        gear = _normalize_gear_phrase(match.group(1))
        if not gear or gear.lower() in {"hawaiian", "estate", "thing", "way", "world"}:
            continue
        sentence = sentence_for_match(match.start())
        out.append(
            (
                _Hint(
                    item=f"Real {gear}".strip(),
                    notes=_clean_sentence(sentence),
                    source=src,
                ),
                CAT_MUST_BRING,
            )
        )

    # RED flashlight / RED light — Mauna Kea astronomer rule.
    for match in _PATTERN_RED_LIGHT.finditer(text):
        gear = match.group(1).strip()
        out.append(
            (
                _Hint(
                    item=f"Red {gear.lower()}",
                    notes=(
                        "Mauna Kea VIS rule — white light disturbs telescope observations. "
                        "Phone workaround: iOS Settings → Accessibility → Color Filters → "
                        "red tint, triple-click to toggle. Or any headlamp with red mode (~$20)."
                    ),
                    source=src,
                ),
                CAT_MUST_BRING,
            )
        )

    # NO <THING> — restriction. ALL-CAPS form catches "NO BACKPACKS",
    # "NO SUNSCREEN", "NO DRONES".
    for match in _PATTERN_NO.finditer(text):
        thing = match.group(1).strip()
        # Filter out false positives: "NO BAGS TO CHECK", "NO RUSH", etc.
        if thing.lower() in _NO_PATTERN_BLOCKLIST:
            continue
        sentence = sentence_for_match(match.start())
        out.append(
            (
                _Hint(
                    item=f"NO {thing}",
                    notes=_clean_sentence(sentence),
                    source=src,
                ),
                CAT_RESTRICTIONS,
            )
        )

    # Lower-case "no sunscreen / no backpacks / no drones" — fallback for
    # planner phrasing that didn't go ALL-CAPS.
    for match in _PATTERN_NO_LOWER.finditer(text):
        thing = match.group(1).strip()
        sentence = sentence_for_match(match.start())
        out.append(
            (
                _Hint(
                    item=f"NO {thing.lower()}",
                    notes=_clean_sentence(sentence),
                    source=src,
                ),
                CAT_RESTRICTIONS,
            )
        )

    return out


_NO_PATTERN_BLOCKLIST: Final = frozenset(
    {
        "rush",
        "bags to check",
        "food or drinks",
        "facilities",
        "crowds",
        "hike needed",
        "need for suv",
    }
)


def _hints_from_item_metadata(
    item: Item,
    day: str,
) -> list[tuple[_Hint, str]]:
    """Infer hints from typed item fields and tags (no note-mining)."""
    out: list[tuple[_Hint, str]] = []
    title_short = _short_title(item.title)
    src = f"{day} — {title_short}"

    # Bookings → Documents & Confirmations
    if "must-book" in item.tags or item.booking_url:
        url = item.booking_url or "see plan"
        out.append(
            (
                _Hint(
                    item=f"{title_short} confirmation",
                    notes=f"Pre-booked — keep confirmation handy ({url}).",
                    source=src,
                ),
                CAT_DOCS,
            )
        )

    # Flights → travel docs (passports, boarding passes, insurance).
    if item.type == ItemType.FLIGHT:
        out.append(
            (
                _Hint(
                    item="Boarding pass / e-ticket",
                    notes=(f"For {title_short}. Save offline copies in case airport Wi-Fi flakes."),
                    source=src,
                ),
                CAT_DOCS,
            )
        )

    # Beach / snorkel / water-related cues from item title.
    title_lower = item.title.lower()
    if any(k in title_lower for k in ("snorkel", "beach", "bay", "ocean", "lagoon")):
        out.append(
            (
                _Hint(
                    item="Swimsuit + quick-dry towel",
                    notes=f"Implied by {title_short}.",
                    source=src,
                ),
                CAT_BEACH,
            )
        )
        if "snorkel" in title_lower:
            out.append(
                (
                    _Hint(
                        item="Snorkel + mask (or rent on-site)",
                        notes=f"For {title_short}. Rentals usually $10-20.",
                        source=src,
                    ),
                    CAT_BEACH,
                )
            )

    # Hiking-related cues.
    if any(k in title_lower for k in ("hike", "pillbox", "summit", "trail", "diamond head")):
        out.append(
            (
                _Hint(
                    item="Closed-toe trail shoes",
                    notes=(f"For {title_short}. Avoid flip-flops on stairs / scrambles."),
                    source=src,
                ),
                CAT_CLOTHING,
            )
        )

    # High-altitude items.
    if "summit" in title_lower or "mauna kea" in title_lower:
        out.append(
            (
                _Hint(
                    item="Warm layers (down or heavy fleece)",
                    notes=(f"For {title_short}. Summit can be near-freezing with wind chill."),
                    source=src,
                ),
                CAT_CLOTHING,
            )
        )

    return out


def _trip_wide_defaults(trip: Trip) -> list[tuple[_Hint, str]]:
    """Items every trip needs regardless of itinerary content."""
    headcount = max(1, len(trip.people))
    src = "Trip-wide"
    return [
        (
            _Hint(
                item="Valid passports / govt ID",
                notes=f"All {headcount} traveler(s). Even for domestic flights — REAL ID by 2025.",
                source=src,
            ),
            CAT_DOCS,
        ),
        (
            _Hint(
                item="Travel insurance card / contact",
                notes="Save your policy number and 24h emergency line offline.",
                source=src,
            ),
            CAT_DOCS,
        ),
        (
            _Hint(
                item="Reef-safe sunscreen (zinc-based)",
                notes="Hawaii bans oxybenzone / octinoxate sunscreens. Buy mineral.",
                source=src,
            ),
            CAT_BEACH,
        ),
    ]


# -- Helpers ------------------------------------------------------------


def _build_sentence_lookup(sentences: list[str]) -> Callable[[int], str]:
    """Return a function `(offset:int) -> sentence:str` for the original text.

    We accept the offset returned by ``re.match.start()`` against the
    original text, find which sentence contains that offset, and return
    it stripped.
    """
    # Reconstruct cumulative offsets for each sentence so we can map back.
    offsets: list[tuple[int, int, str]] = []
    cursor = 0
    joined = ""
    for s in sentences:
        clean = s.strip()
        if not clean:
            cursor += len(s) + 1  # account for the splitter
            continue
        start = cursor
        end = cursor + len(s)
        offsets.append((start, end, clean))
        joined += s + " "
        cursor = end + 1

    def lookup(offset: int) -> str:
        for start, end, s in offsets:
            if start <= offset <= end:
                return s
        return offsets[0][2] if offsets else ""

    return lookup


def _normalize_gear_phrase(phrase: str) -> str:
    """Trim filler tokens off both ends of a captured gear phrase."""
    if not phrase:
        return ""
    # Strip context clauses that follow the item name ("for sun protection",
    # "in the car", "from the villa") — they describe context, not the item.
    phrase_lower = phrase.lower()
    for terminator in (" for ", " or ", " in the ", " in ", " from ", " at ", " instead"):
        idx = phrase_lower.find(terminator)
        if idx != -1:
            phrase = phrase[:idx]
            phrase_lower = phrase.lower()
    tokens = phrase.split()
    # Note: "down" intentionally excluded — it can be packing material
    # ("real down jacket", "down vest"). "up/back" excluded to avoid losing
    # phrases like "back-up battery" if we ever see them.
    filler = {
        "and",
        "or",
        "for",
        "to",
        "at",
        "in",
        "on",
        "with",
        "the",
        "a",
        "an",
        "your",
        "before",
        "after",
        "during",
        "of",
        "from",
        "into",
        "by",
        "as",
        "but",
        "not",
        "is",
        "are",
        "was",
        "be",
    }
    # Trailing fillers are common (e.g. "Wear shoes (not" → "shoes").
    while tokens and tokens[-1].lower() in filler:
        tokens.pop()
    # Leading fillers are rare but happen from messy regex captures.
    while tokens and tokens[0].lower() in filler:
        tokens.pop(0)
    return " ".join(tokens).strip(" ,.;:()")


# Phrases/words that are day-operational reminders, not suitcase packing items.
_GENERIC_GEAR_BLOCKLIST: Final = frozenset(
    {
        # pronouns / fillers
        "own",
        "your own",
        "this",
        "that",
        "it",
        "them",
        "us",
        "one",
        "more",
        "less",
        "out",
        # food — meal-plan notes, not packable items
        "water",
        "lunch",
        "packed lunch",
        "food",
        "snacks",
        "snack",
        "meal",
        # overly vague — qualified versions are generated by metadata inference
        "shoes",
        "gear",
        "layers",
        "swim gear",
        "own gear",
    }
)


def _is_useful_gear(phrase: str) -> bool:
    """Reject generic / pronoun captures that the user can't pack."""
    if not phrase:
        return False
    if phrase.lower() in _GENERIC_GEAR_BLOCKLIST:
        return False
    if len(phrase) < 3:
        return False
    return True


def _categorize_gear(gear: str, item: Item) -> str:
    """Bucket a "bring/wear X" hint into the right list."""
    g = gear.lower()
    title_lower = item.title.lower()
    beach_keywords = (
        "rash",
        "reef",
        "snorkel",
        "swimsuit",
        "neoprene",
        "wetsuit",
        "swim",
    )
    clothing_keywords = (
        "shoes",
        "jacket",
        "fleece",
        "layer",
        "headlamp",
        "hat",
        "sunglasses",
        "boots",
    )
    if any(k in g for k in beach_keywords):
        return CAT_BEACH
    if any(k in g for k in clothing_keywords):
        return CAT_CLOTHING
    if "water" in g and "bottle" in g:
        return CAT_MUST_BRING
    if any(k in title_lower for k in ("beach", "snorkel", "bay", "lagoon")):
        return CAT_BEACH
    if any(k in title_lower for k in ("hike", "pillbox", "summit", "trail")):
        return CAT_CLOTHING
    return CAT_MUST_BRING


def _short_title(title: str) -> str:
    """Compact item titles for the source field."""
    cleaned = title.replace("★", "").strip()
    if " — " in cleaned:
        cleaned = cleaned.split(" — ", 1)[0].strip()
    if " - " in cleaned:
        cleaned = cleaned.split(" - ", 1)[0].strip()
    if "(" in cleaned:
        cleaned = cleaned.split("(", 1)[0].strip()
    return cleaned[:50]


def _titlecase(phrase: str) -> str:
    """Title-case while preserving common acronyms."""
    if not phrase:
        return phrase
    keep_upper = {"UV", "GPS", "ID"}
    parts = [p if p in keep_upper else p[:1].upper() + p[1:] for p in phrase.split()]
    return " ".join(parts)


def _clean_sentence(sentence: str) -> str:
    """Trim a sentence so it fits cleanly into a CLI line."""
    s = sentence.strip().strip("'\"")
    # Collapse internal whitespace.
    s = re.sub(r"\s+", " ", s)
    # Soft truncate.
    if len(s) > 140:
        s = s[:137].rstrip(",;: ") + "…"
    return s


# -- Rendering ----------------------------------------------------------


def render_packing_list(
    trip: Trip,
    packing: dict[str, list[dict[str, str]]],
    today_iso: str | None = None,
) -> str:
    """Format the packing list as a clean plain-text checklist."""
    title = trip.metadata.title
    start = trip.metadata.start_date
    end = trip.metadata.end_date
    # "%-d" (no leading zero) is Unix-only and crashes on Windows; build it portably.
    range_str = f"{start.strftime('%b')} {start.day}–{end.day}, {end.year}"
    header_lines = [
        f"PACKING LIST — {title}  ({range_str})",
    ]
    if today_iso:
        header_lines.append(f"Generated from your itinerary on {today_iso}")
    header_lines.append("=" * 60)

    body: list[str] = []
    for category in CATEGORY_ORDER:
        entries = packing.get(category, [])
        if not entries:
            continue
        body.append("")
        body.append(f"▶ {category.upper()}")
        for entry in entries:
            line = _format_entry(entry)
            body.append(line)

    return "\n".join(header_lines + body) + "\n"


def _format_entry(entry: dict[str, str]) -> str:
    item = entry["item"]
    notes = entry.get("notes", "").strip()
    if notes:
        return f"  □ {item:<34}  ({notes})"
    return f"  □ {item}"


__all__ = [
    "CATEGORY_ORDER",
    "generate_packing_list",
    "render_packing_list",
]
