"""State (`province`) and registration link (`registration_url`) for the India crawlers (Dec 2026).

Both are sent only when the source states them; nothing here guesses.

State: the source's own location names it as a part of its own: "Mussoorie, Uttarakhand", "Changanassery,Kerala",
a state field such as "JAMMU & KASHMIR", or "City · State". A state name inside a longer name ("Delhi Public School,
Bengaluru", "Old Delhi Road", "Bank of Maharashtra") doesn't count, and two different states mean "". A city is never
turned into a state, except where the city is itself the state or territory (Delhi, New Delhi, Chandigarh,
Puducherry, Goa), since then the text names it.

Registration link: each crawler reads its source's own Register or Book link. is_registration_page() is for a race
whose only link is one page: that page is a registration page when its address says so (".../register") or it is a
race's page on a ticketing website (KonfHub, CityWoofer, ...).
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

STATES = [  # the 28 states and 8 union territories, as the Government of India names them
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya",
    "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura",
    "Uttar Pradesh", "Uttarakhand", "West Bengal",
    "Andaman and Nicobar Islands", "Chandigarh", "Dadra and Nagar Haveli and Daman and Diu", "Delhi",
    "Jammu and Kashmir", "Ladakh", "Lakshadweep", "Puducherry",
]
OTHER_NAMES = {  # older names, short forms and a common misspelling a page may use
    "Orissa": "Odisha", "Pondicherry": "Puducherry", "Uttaranchal": "Uttarakhand", "Chattisgarh": "Chhattisgarh",
    "Jammu & Kashmir": "Jammu and Kashmir", "J&K": "Jammu and Kashmir",
    "Andaman & Nicobar Islands": "Andaman and Nicobar Islands", "Andaman and Nicobar": "Andaman and Nicobar Islands",
    "Andaman & Nicobar": "Andaman and Nicobar Islands", "NCT of Delhi": "Delhi", "New Delhi": "Delhi",
    "Daman and Diu": "Dadra and Nagar Haveli and Daman and Diu",
    "Dadra and Nagar Haveli": "Dadra and Nagar Haveli and Daman and Diu",
}
# Websites whose race pages are where people register (tickets), not the race's own website.
TICKETING_SITES = {"konfhub.com", "citywoofer.com", "allevents.in", "townscript.com", "insider.in",
                   "bookmyshow.com", "eventbrite.com", "eventbrite.co.in", "mysamay.in"}


def _key(name: str) -> str:
    """Case and spaces don't matter: "TAMIL NADU", "Tamilnadu" and "J & K" are found too."""
    return re.sub(r"\s+", "", name.casefold())


_NAMES = {_key(name): name for name in STATES} | {_key(k): v for k, v in OTHER_NAMES.items()}
_ANY_STATE = "|".join(r"\s*".join(re.escape(word) for word in name.split())
                      for name in sorted({*STATES, *OTHER_NAMES}, key=len, reverse=True))
# The parts of a location line: "Thane, Maharashtra, India", "Pune - Maharashtra", "Chennai · Tamil Nadu".
_PARTS = re.compile(r"[,;|·•/\n\r\t]|\s[-–—]\s")
# "Delhi NCR" / "NCR" is a region across Delhi, Haryana and Uttar Pradesh, not the state of Delhi.
_NCR = re.compile(r"\b(?:delhi[\s-]*)?n\.?c\.?r\b\.?", re.I)
# Words around a state name that don't change it: the country, a PIN code, a "State:" label, brackets.
_NOISE = re.compile(r"\b(?:india|bharat)\b|\b(?:state|province|pin(?:\s*code)?)\s*:|\d+|[()\[\]]", re.I)


def _one(found: set[str]) -> str:
    return next(iter(found)) if len(found) == 1 else ""


def state_from_text(*texts: str) -> str:
    """The one state or union territory that these location texts (address, location line, state field, city)
    name as a part of their own, or ""."""
    found = set()
    for text in texts:
        for part in _PARTS.split(str(text or "")):
            name = _NAMES.get(_key(_NOISE.sub(" ", _NCR.sub(" ", part)).strip(" .:-–—")))
            if name:
                found.add(name)
    return _one(found)


def state_after_city(text: str, city: str) -> str:
    """The state a page names right after the race's city: "Agra, Uttar Pradesh 282001", "Coimbatore - Tamilnadu".
    For pages without an address field. Two different ones (towns with the same name) mean ""."""
    words = str(city or "").split()
    if not words or not text:
        return ""
    city_pattern = r"\s*".join(re.escape(word) for word in words)
    pattern = re.compile(rf"(?<![\w&]){city_pattern}\s*(?:[,(·|\-–—]\s*)+({_ANY_STATE})"
                         rf"(?=\s*(?:$|[,.;:|)·\-–—]|\d|india\b))", re.I)
    return _one({_NAMES[_key(m.group(1))] for m in pattern.finditer(_NCR.sub(" ", " ".join(str(text).split())))})


def is_registration_page(url: str) -> bool:
    """True when this page is itself where people register: its address says register/registration/signup, or it is
    a race's page on a ticketing website."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:  # a malformed address, e.g. "http://[x"
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    host = parts.netloc.lower().split(":")[0].removeprefix("www.")
    if re.search(r"(?:^|[/_-])(?:register|registration|registrations|signup|sign-up)(?:$|[/._-])", parts.path, re.I):
        return True
    return host in TICKETING_SITES and parts.path.strip("/") != ""
