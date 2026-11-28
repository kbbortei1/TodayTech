"""Countries, the regions they belong to, and matching a listing's "who can apply" list.

Listings state their geographic rules loosely: "African students", "Sub-Saharan Africa",
"Commonwealth countries", "USA", "developing nations".  This module turns those phrases
into sets of countries so the eligibility check can tell whether the user is in or out,
and says "unknown" (rather than guessing) for anything it can't read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Country sets
# ---------------------------------------------------------------------------

NORTH_AFRICA = {"algeria", "egypt", "libya", "morocco", "tunisia"}
WEST_AFRICA = {
    "benin", "burkina faso", "cabo verde", "gambia", "ghana", "guinea", "guinea bissau",
    "ivory coast", "liberia", "mali", "mauritania", "niger", "nigeria", "senegal",
    "sierra leone", "togo",
}  # fmt: skip
EAST_AFRICA = {
    "burundi", "comoros", "djibouti", "eritrea", "ethiopia", "kenya", "madagascar",
    "mauritius", "rwanda", "seychelles", "somalia", "south sudan", "sudan", "tanzania",
    "uganda",
}  # fmt: skip
CENTRAL_AFRICA = {
    "cameroon", "central african republic", "chad", "congo",
    "democratic republic of the congo", "equatorial guinea", "gabon",
    "sao tome and principe",
}  # fmt: skip
SOUTHERN_AFRICA = {
    "angola", "botswana", "eswatini", "lesotho", "malawi", "mozambique", "namibia",
    "south africa", "zambia", "zimbabwe",
}  # fmt: skip
AFRICA = NORTH_AFRICA | WEST_AFRICA | EAST_AFRICA | CENTRAL_AFRICA | SOUTHERN_AFRICA
SUB_SAHARAN_AFRICA = AFRICA - NORTH_AFRICA

EUROPEAN_UNION = {
    "austria", "belgium", "bulgaria", "croatia", "cyprus", "czech republic", "denmark",
    "estonia", "finland", "france", "germany", "greece", "hungary", "ireland", "italy",
    "latvia", "lithuania", "luxembourg", "malta", "netherlands", "poland", "portugal",
    "romania", "slovakia", "slovenia", "spain", "sweden",
}  # fmt: skip
EUROPE = EUROPEAN_UNION | {
    "united kingdom", "norway", "switzerland", "iceland", "ukraine", "serbia", "albania",
    "bosnia and herzegovina", "montenegro", "north macedonia", "moldova", "belarus",
    "kosovo", "liechtenstein", "monaco", "andorra", "san marino",
}  # fmt: skip
MIDDLE_EAST = {
    "saudi arabia", "united arab emirates", "qatar", "kuwait", "bahrain", "oman", "jordan",
    "lebanon", "israel", "palestine", "iraq", "iran", "syria", "yemen", "turkey",
}  # fmt: skip
NORTH_AMERICA = {"united states", "canada", "mexico"}
LATIN_AMERICA = {
    "mexico", "guatemala", "honduras", "el salvador", "nicaragua", "costa rica", "panama",
    "cuba", "dominican republic", "haiti", "colombia", "venezuela", "ecuador", "peru",
    "bolivia", "brazil", "paraguay", "uruguay", "argentina", "chile", "jamaica",
    "trinidad and tobago", "guyana", "suriname", "belize", "barbados", "bahamas",
}  # fmt: skip
SOUTH_ASIA = {
    "india", "pakistan", "bangladesh", "sri lanka", "nepal", "bhutan", "maldives",
    "afghanistan",
}  # fmt: skip
SOUTHEAST_ASIA = {
    "indonesia", "malaysia", "philippines", "thailand", "vietnam", "singapore", "myanmar",
    "cambodia", "laos", "brunei", "timor leste",
}  # fmt: skip
EAST_ASIA = {"china", "japan", "south korea", "taiwan", "hong kong", "mongolia"}
CENTRAL_ASIA = {"kazakhstan", "uzbekistan", "kyrgyzstan", "tajikistan", "turkmenistan"}
OCEANIA = {
    "australia", "new zealand", "fiji", "papua new guinea", "samoa", "tonga", "vanuatu",
    "solomon islands", "kiribati", "tuvalu", "nauru",
}  # fmt: skip
ASIA = SOUTH_ASIA | SOUTHEAST_ASIA | EAST_ASIA | CENTRAL_ASIA
COMMONWEALTH = {
    "antigua and barbuda", "australia", "bahamas", "bangladesh", "barbados", "belize",
    "botswana", "brunei", "cameroon", "canada", "cyprus", "dominica", "eswatini", "fiji",
    "gabon", "gambia", "ghana", "grenada", "guyana", "india", "jamaica", "kenya",
    "kiribati", "lesotho", "malawi", "malaysia", "maldives", "malta", "mauritius",
    "mozambique", "namibia", "nauru", "new zealand", "nigeria", "pakistan",
    "papua new guinea", "rwanda", "saint kitts and nevis", "saint lucia",
    "saint vincent and the grenadines", "samoa", "seychelles", "sierra leone", "singapore",
    "solomon islands", "south africa", "sri lanka", "tanzania", "togo", "tonga",
    "trinidad and tobago", "tuvalu", "uganda", "united kingdom", "vanuatu", "zambia",
}  # fmt: skip
# "Developing countries" / "Global South" / LMICs: an approximation, but a fair one for
# deciding whether a listing aimed at them includes the user.
DEVELOPING = (
    AFRICA
    | SOUTH_ASIA
    | (SOUTHEAST_ASIA - {"singapore", "brunei"})
    | (LATIN_AMERICA - {"chile", "uruguay", "panama", "bahamas", "barbados"})
    | {"yemen", "syria", "iraq", "jordan", "lebanon", "palestine", "iran", "mongolia"}
    | (OCEANIA - {"australia", "new zealand"})
    | CENTRAL_ASIA
)

REGIONS: dict[str, set[str]] = {
    "africa": AFRICA,
    "sub-saharan africa": SUB_SAHARAN_AFRICA,
    "west africa": WEST_AFRICA,
    "east africa": EAST_AFRICA,
    "central africa": CENTRAL_AFRICA,
    "southern africa": SOUTHERN_AFRICA,
    "north africa": NORTH_AFRICA,
    "europe": EUROPE,
    "european union": EUROPEAN_UNION,
    "middle east": MIDDLE_EAST,
    "mena": MIDDLE_EAST | NORTH_AFRICA,
    "emea": EUROPE | MIDDLE_EAST | AFRICA,
    "north america": NORTH_AMERICA,
    "latin america": LATIN_AMERICA,
    "americas": NORTH_AMERICA | LATIN_AMERICA,
    "asia": ASIA,
    "south asia": SOUTH_ASIA,
    "southeast asia": SOUTHEAST_ASIA,
    "east asia": EAST_ASIA,
    "central asia": CENTRAL_ASIA,
    "asia pacific": ASIA | OCEANIA,
    "oceania": OCEANIA,
    "commonwealth": COMMONWEALTH,
    "developing countries": DEVELOPING,
}

ALL_COUNTRIES = set().union(*REGIONS.values()) | {"russia", "georgia", "armenia", "azerbaijan"}

# ---------------------------------------------------------------------------
# Name normalisation
# ---------------------------------------------------------------------------

_COUNTRY_ALIASES = {
    "usa": "united states", "us": "united states", "u s": "united states",
    "u s a": "united states", "united states of america": "united states",
    "america": "united states",
    "uk": "united kingdom", "u k": "united kingdom", "great britain": "united kingdom",
    "britain": "united kingdom", "england": "united kingdom", "scotland": "united kingdom",
    "wales": "united kingdom", "northern ireland": "united kingdom",
    "uae": "united arab emirates",
    "drc": "democratic republic of the congo", "dr congo": "democratic republic of the congo",
    "dem rep congo": "democratic republic of the congo",
    "congo kinshasa": "democratic republic of the congo",
    "republic of the congo": "congo", "congo brazzaville": "congo",
    "cote d ivoire": "ivory coast", "cote divoire": "ivory coast",
    "cape verde": "cabo verde", "swaziland": "eswatini", "czechia": "czech republic",
    "korea": "south korea", "republic of korea": "south korea",
    "the gambia": "gambia", "east timor": "timor leste", "turkiye": "turkey",
    "holland": "netherlands", "the netherlands": "netherlands", "viet nam": "vietnam",
    "burma": "myanmar", "macedonia": "north macedonia", "russian federation": "russia",
    # nationalities ("Ghanaian students", "US nationals", ...)
    "ghanaian": "ghana", "nigerian": "nigeria", "kenyan": "kenya", "ugandan": "uganda",
    "rwandan": "rwanda", "tanzanian": "tanzania", "ethiopian": "ethiopia",
    "egyptian": "egypt", "moroccan": "morocco", "cameroonian": "cameroon",
    "senegalese": "senegal", "ivorian": "ivory coast", "togolese": "togo",
    "beninese": "benin", "malian": "mali", "zambian": "zambia", "zimbabwean": "zimbabwe",
    "malawian": "malawi", "south african": "south africa", "sierra leonean": "sierra leone",
    "liberian": "liberia", "gambian": "gambia", "botswanan": "botswana",
    "namibian": "namibia", "american": "united states", "canadian": "canada",
    "mexican": "mexico", "brazilian": "brazil", "british": "united kingdom",
    "irish": "ireland", "french": "france", "german": "germany", "dutch": "netherlands",
    "spanish": "spain", "italian": "italy", "indian": "india", "pakistani": "pakistan",
    "bangladeshi": "bangladesh", "chinese": "china", "japanese": "japan",
    "filipino": "philippines", "indonesian": "indonesia", "australian": "australia",
}  # fmt: skip

_REGION_ALIASES = {
    "african countries": "africa", "african nations": "africa", "african students": "africa",
    "africans": "africa", "african": "africa", "pan african": "africa", "pan africa": "africa",
    "sub saharan africa": "sub-saharan africa", "subsaharan africa": "sub-saharan africa",
    "sub saharan": "sub-saharan africa", "ssa": "sub-saharan africa",
    "west african countries": "west africa", "ecowas": "west africa",
    "east african countries": "east africa", "eac": "east africa",
    "eu": "european union", "eu member states": "european union", "eea": "european union",
    "european countries": "europe", "european": "europe",
    "mena region": "mena", "middle east and north africa": "mena",
    "latam": "latin america", "latin america and the caribbean": "latin america",
    "caribbean": "latin america", "south america": "latin america",
    "apac": "asia pacific", "asia-pacific": "asia pacific", "asean": "southeast asia",
    "commonwealth countries": "commonwealth", "commonwealth nations": "commonwealth",
    "the commonwealth": "commonwealth", "commonwealth citizens": "commonwealth",
    "global south": "developing countries", "developing nations": "developing countries",
    "developing country": "developing countries", "emerging markets": "developing countries",
    "emerging economies": "developing countries", "lmic": "developing countries",
    "lmics": "developing countries",
    "low and middle income countries": "developing countries",
    "low income countries": "developing countries",
    "middle income countries": "developing countries",
}  # fmt: skip

_OPEN_WORDS = (
    "all", "global", "globally", "worldwide", "world wide", "international",
    "any country", "all countries", "anywhere", "everyone", "open to all", "any",
    "all nationalities", "any nationality", "global applicants", "international students",
)  # fmt: skip

_FILLER = re.compile(
    r"^(?:the |students? (?:from|in) |citizens? of |residents? of |nationals? of |"
    r"applicants? from |based in |open to |only |people from )+"
)
_TRAILING = re.compile(r"(?: only| residents| citizens| nationals| students| applicants)+$")


def _norm(text: str) -> str:
    t = text.lower().replace("’", "'").replace("'", " ")
    t = re.sub(r"[^a-z0-9& ]+", " ", t.replace("-", " "))
    t = re.sub(r"\s+", " ", t).strip()
    t = _FILLER.sub("", t)
    return _TRAILING.sub("", t).strip()


_REGION_KEYS = {_norm(k): k for k in REGIONS}
_REGION_ALIAS_KEYS = {_norm(k): v for k, v in _REGION_ALIASES.items()}
_COUNTRY_ALIAS_KEYS = {_norm(k): v for k, v in _COUNTRY_ALIASES.items()}
_COUNTRY_KEYS = {_norm(c): c for c in ALL_COUNTRIES}
_OPEN_KEYS = {_norm(w) for w in _OPEN_WORDS}


def country_of(name: str) -> str | None:
    """Canonical country name, or None if ``name`` isn't a country we know."""
    key = _norm(name)
    return _COUNTRY_ALIAS_KEYS.get(key) or _COUNTRY_KEYS.get(key)


def region_of(name: str) -> str | None:
    """Canonical region name, or None if ``name`` isn't a region we know."""
    key = _norm(name)
    return _REGION_ALIAS_KEYS.get(key) or _REGION_KEYS.get(key)


def regions_containing(country: str) -> list[str]:
    """The regions (from :data:`REGIONS`) a country belongs to, most specific first."""
    c = country_of(country)
    if not c:
        return []
    found = [name for name, members in REGIONS.items() if c in members]
    return sorted(found, key=lambda name: len(REGIONS[name]))


_OPEN_PHRASES = re.compile(
    r"\b(?:worldwide|world wide|globally|global|all countries|any country|all nationalities|"
    r"any nationality|anywhere|open to all|international)\b"
)


def is_open_to_all(name: str) -> bool:
    key = _norm(name)
    return key in _OPEN_KEYS or bool(_OPEN_PHRASES.search(key))


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


@dataclass
class PlaceMatch:
    """Result of comparing a listing's allowed places with the user's countries."""

    outcome: str  # "in", "out" or "unknown"
    matched: str = ""  # the allowed entry that let the user in
    unreadable: tuple[str, ...] = ()  # entries we couldn't interpret


def match_places(allowed: list[str], user_countries: list[str]) -> PlaceMatch:
    """Is a user from ``user_countries`` inside a listing's ``allowed`` list?

    "in" when any entry is open to all, names one of the user's countries, or names a
    region containing one; "out" only when every entry was understood and none fits;
    otherwise "unknown" (the caller should say "check", never "not eligible").
    """
    mine = {c for c in (country_of(u) for u in user_countries) if c}
    unreadable: list[str] = []
    for entry in allowed:
        if not entry or not entry.strip():
            continue
        if is_open_to_all(entry):
            return PlaceMatch("in", entry)
        country = country_of(entry)
        if country is not None:
            if country in mine:
                return PlaceMatch("in", entry)
            continue
        region = region_of(entry)
        if region is not None:
            if mine & REGIONS[region]:
                return PlaceMatch("in", entry)
            continue
        unreadable.append(entry)
    if unreadable:
        return PlaceMatch("unknown", unreadable=tuple(unreadable))
    return PlaceMatch("out")


def in_regions(text: str, regions: list[str]) -> bool:
    """True if ``text`` (a location) names a country or region inside any of ``regions``."""
    wanted: set[str] = set()
    for r in regions:
        if is_open_to_all(r):
            continue
        reg = region_of(r)
        if reg:
            wanted |= REGIONS[reg]
        elif c := country_of(r):
            wanted.add(c)
    if not wanted:
        return False
    for part in re.split(r"[,/|;·()]+| - ", text or ""):
        c = country_of(part)
        if c and c in wanted:
            return True
        reg = region_of(part)
        if reg and REGIONS[reg] & wanted:
            return True
    return False
