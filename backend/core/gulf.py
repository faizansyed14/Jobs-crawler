"""Gulf (GCC) countries and cities - the only places this crawler collects.

Every stored job gets:
  country          → one of GULF_COUNTRIES' keys (uae, saudi-arabia, …)
  search_location  → a city key below, or the country key when the city is
                     not one we know (e.g. "oman" for "Nizwa - Oman")

`resolve()` turns any portal's free-text location ("Dubai , Sharjah - United
Arab Emirates (UAE)", "Riyadh, Saudi Arabia", "Kuwait") into those keys.
Jobs outside the six GCC countries resolve to country=None and are dropped by
the API feeds.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Country:
    key: str
    label: str
    lat: float
    lng: float
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class City:
    key: str
    label: str
    country: str  # Country.key
    lat: float
    lng: float
    aliases: tuple[str, ...] = ()


GULF_COUNTRIES: dict[str, Country] = {
    c.key: c
    for c in (
        Country("uae", "UAE", 24.4539, 54.3773,
                ("united arab emirates", "uae", "u.a.e", "emirates")),
        Country("saudi-arabia", "Saudi Arabia", 24.7136, 46.6753,
                ("saudi arabia", "saudi", "ksa", "kingdom of saudi arabia")),
        Country("qatar", "Qatar", 25.2854, 51.5310, ("qatar",)),
        Country("kuwait", "Kuwait", 29.3759, 47.9774, ("kuwait",)),
        Country("bahrain", "Bahrain", 26.2285, 50.5860, ("bahrain",)),
        Country("oman", "Oman", 23.5859, 58.4059, ("oman", "sultanate of oman")),
    )
}

GULF_CITIES: dict[str, City] = {
    c.key: c
    for c in (
        # UAE
        City("dubai", "Dubai", "uae", 25.2048, 55.2708),
        City("abu-dhabi", "Abu Dhabi", "uae", 24.4539, 54.3773, ("abu dhabi", "abudhabi")),
        City("sharjah", "Sharjah", "uae", 25.3463, 55.4209),
        City("ajman", "Ajman", "uae", 25.4052, 55.5136),
        City("ras-al-khaimah", "Ras Al Khaimah", "uae", 25.7895, 55.9432,
             ("ras al khaimah", "ras al-khaimah", "ras alkhaimah", "rak")),
        City("fujairah", "Fujairah", "uae", 25.1288, 56.3265),
        City("umm-al-quwain", "Umm Al Quwain", "uae", 25.5647, 55.5552,
             ("umm al quwain", "umm al-quwain", "umm al qaiwain")),
        City("al-ain", "Al Ain", "uae", 24.2075, 55.7447, ("al ain",)),
        # Saudi Arabia
        City("riyadh", "Riyadh", "saudi-arabia", 24.7136, 46.6753),
        City("jeddah", "Jeddah", "saudi-arabia", 21.4858, 39.1925, ("jeddah", "jiddah", "jidda")),
        City("dammam", "Dammam", "saudi-arabia", 26.4207, 50.0888),
        City("al-khobar", "Al Khobar", "saudi-arabia", 26.2172, 50.1971, ("al khobar", "khobar")),
        City("dhahran", "Dhahran", "saudi-arabia", 26.2361, 50.0393),
        City("jubail", "Jubail", "saudi-arabia", 27.0046, 49.6460, ("al jubail",)),
        City("mecca", "Makkah", "saudi-arabia", 21.3891, 39.8579, ("makkah", "mecca")),
        City("medina", "Madinah", "saudi-arabia", 24.5247, 39.5692, ("madinah", "medina")),
        City("tabuk", "Tabuk", "saudi-arabia", 28.3835, 36.5662),
        City("yanbu", "Yanbu", "saudi-arabia", 24.0895, 38.0618),
        City("abha", "Abha", "saudi-arabia", 18.2465, 42.5117),
        City("neom", "NEOM", "saudi-arabia", 28.0, 35.2),
        # Qatar
        City("doha", "Doha", "qatar", 25.2854, 51.5310),
        City("lusail", "Lusail", "qatar", 25.4207, 51.4904),
        City("al-wakrah", "Al Wakrah", "qatar", 25.1659, 51.5976, ("al wakrah", "wakrah")),
        # Kuwait ("kuwait" is both the country and Kuwait City)
        City("kuwait", "Kuwait City", "kuwait", 29.3759, 47.9774, ("kuwait city",)),
        City("ahmadi", "Ahmadi", "kuwait", 29.0769, 48.0838, ("al ahmadi",)),
        City("farwaniya", "Farwaniya", "kuwait", 29.2775, 47.9586, ("al farwaniyah", "farwaniyah")),
        City("hawalli", "Hawalli", "kuwait", 29.3328, 48.0286),
        # Bahrain
        City("manama", "Manama", "bahrain", 26.2285, 50.5860),
        City("muharraq", "Muharraq", "bahrain", 26.2572, 50.6119),
        City("riffa", "Riffa", "bahrain", 26.1300, 50.5550),
        # Oman
        City("muscat", "Muscat", "oman", 23.5859, 58.4059),
        City("salalah", "Salalah", "oman", 17.0151, 54.0924),
        City("sohar", "Sohar", "oman", 24.3470, 56.7090),
        City("nizwa", "Nizwa", "oman", 22.9333, 57.5333),
        City("duqm", "Duqm", "oman", 19.6600, 57.7000),
    )
}

GULF_COUNTRY_KEYS: tuple[str, ...] = tuple(GULF_COUNTRIES)


def _pattern(names: list[tuple[str, str]]) -> re.Pattern[str]:
    # Longest first so "abu dhabi" wins over shorter overlaps.
    alts = sorted({n for n, _ in names}, key=len, reverse=True)
    return re.compile(r"(?<![a-z])(" + "|".join(re.escape(a) for a in alts) + r")(?![a-z])")


@lru_cache(maxsize=1)
def _city_index() -> tuple[re.Pattern[str], dict[str, str]]:
    names: list[tuple[str, str]] = []
    for city in GULF_CITIES.values():
        for alias in (city.label.lower(), city.key.replace("-", " "), *city.aliases):
            names.append((alias, city.key))
    lookup: dict[str, str] = {}
    for alias, key in names:
        lookup.setdefault(alias, key)
    return _pattern(names), lookup


@lru_cache(maxsize=1)
def _country_index() -> tuple[re.Pattern[str], dict[str, str]]:
    names = [(alias, c.key) for c in GULF_COUNTRIES.values() for alias in c.aliases]
    return _pattern(names), dict(names)


def _norm(text: str | None) -> str:
    return re.sub(r"[\s,;/|()\-]+", " ", (text or "").lower()).strip()


def country_of(text: str | None) -> str | None:
    """Gulf country key named in `text`, else None."""
    t = _norm(text)
    if not t:
        return None
    pat, lookup = _country_index()
    m = pat.search(t)
    return lookup[m.group(1)] if m else None


# Non-Gulf countries the portals list. A location naming one of these (and no
# Gulf place) is foreign even inside a Gulf-filtered feed.
_FOREIGN = re.compile(
    r"\b(egypt|cairo|jordan|amman|lebanon|beirut|iraq|baghdad|erbil|syria|yemen"
    r"|libya|tunisia|algeria|morocco|sudan|turkey|iran|armenia|georgia|azerbaijan"
    r"|india|pakistan|bangladesh|sri lanka|nepal|philippines|malaysia|singapore"
    r"|indonesia|china|hong kong|japan|united kingdom|uk|england|ireland|germany"
    r"|france|netherlands|spain|italy|poland|romania|usa|united states|canada"
    r"|australia|south africa|nigeria|kenya|ghana|ethiopia)\b"
)


def resolve(text: str | None, *, country_hint: str | None = None) -> tuple[str | None, str | None]:
    """(search_location, country) for a free-text location.

    The first city named wins ("Dubai , Sharjah - UAE" → dubai). A city must
    belong to the country named in the text, if one is named. When no known
    city matches, search_location is the country key. `country_hint` (the
    feed's country) fills in only when the text names no foreign place.
    """
    t = _norm(text)
    country = country_of(t)
    pat, lookup = _city_index()
    if country is None:
        m = pat.search(t)
        if m:  # a Gulf city named without its country: the city decides
            city = GULF_CITIES[lookup[m.group(1)]]
            return city.key, city.country
        if country_hint in GULF_COUNTRIES and not _FOREIGN.search(t):
            country = country_hint
    for m in pat.finditer(t):
        city = GULF_CITIES[lookup[m.group(1)]]
        if country is None or city.country == country:
            return city.key, city.country
    return country, country


def search_location_country(key: str | None) -> str | None:
    """Country of a stored search_location key (city key or country key)."""
    if not key:
        return None
    if key in GULF_CITIES:
        return GULF_CITIES[key].country
    if key in GULF_COUNTRIES:
        return key
    return None


def meta() -> list[dict[str, object]]:
    """Countries with their cities, for the UI filters and the globe."""
    out: list[dict[str, object]] = []
    for c in GULF_COUNTRIES.values():
        out.append({
            "key": c.key,
            "label": c.label,
            "lat": c.lat,
            "lng": c.lng,
            "cities": [
                {"key": city.key, "label": city.label, "lat": city.lat, "lng": city.lng}
                for city in GULF_CITIES.values()
                if city.country == c.key
            ],
        })
    return out
