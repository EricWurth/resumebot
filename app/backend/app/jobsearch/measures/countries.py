"""Whether a place a posting names is in another country (docs/PRD.md 28.10): a remote role is only open to the
owner when it is remote in a country they can work from (Remote.countries in the profile). Names only, no lookup: a
place in no list is not called abroad, so the scout still judges it."""

import functools
import re

US_STATES = (
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware", "Florida",
    "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana", "Maine",
    "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada",
    "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma",
    "Oregon", "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah",
    "Vermont", "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming", "District of Columbia",
)
US_CODES = ("AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA",
            "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
            "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC")
#: Ways a posting says the United States ("North America" takes the United States in; a bare "America" would take in
#: "Latin America" too).
US_WORDS = ("United States", "USA", "U.S.A.", "U.S.", "US", "North America", "Nationwide")
#: A state's code counts only as the tail of a "City, ST" place: "DE" in "Berlin, DE" is Germany, and an all-capitals
#: "WORK IN CANADA" holds no state.
_TAIL_CODE = re.compile(r",\s*(" + "|".join(US_CODES) + r")\b(?![A-Za-z])")
#: The codes that are a state's and a listed country's too: after a place that names that country they mean the country.
COUNTRY_CODE = {"Canada": "CA", "Germany": "DE", "India": "IN", "Israel": "IL", "Argentina": "AR", "Colombia": "CO"}

#: Countries, with the regions and cities postings most often name instead of the country.
ABROAD: dict[str, tuple[str, ...]] = {
    # A name that is also a US town or state (Georgia, Lebanon, Peru IN, Victoria, Valencia CA, Santiago, Athens,
    # Cairo, Vienna, Moscow, Lima) is never listed bare: the country's own name carries it. The three-letter words are
    # ISO country codes, matched as whole upper-case tokens only (`_compiled`), never a two-letter state code.
    "Canada": ("Canada", "Ontario", "Quebec", "Quebec City", "British Columbia", "Alberta", "Manitoba", "Nova Scotia",
               "Saskatchewan", "Toronto", "Vancouver", "Montreal", "Montral", "Calgary", "Ottawa", "Mississauga",
               "Halifax", "Winnipeg", "Edmonton", "Saskatoon", "QC"),
    "Mexico": ("Mexico", "Ciudad de México", "Guadalajara", "Monterrey"),
    "United Kingdom": ("United Kingdom", "UK", "England", "Scotland", "Wales", "Northern Ireland", "London",
                       "Manchester", "Edinburgh", "Birmingham, UK", "Nottingham", "Derby", "Welwyn", "Glasgow",
                       "Cardiff", "Belfast", "GBR"),
    "Ireland": ("Ireland", "Dublin", "IRL"),
    "India": ("India", "Bengaluru", "Bangalore", "Hyderabad", "Pune", "Chennai", "Mumbai", "Gurugram", "Gurgaon",
              "Noida", "New Delhi", "Haryana", "Karnataka", "Maharashtra", "Telangana", "Tamil Nadu", "Kolkata",
              "IND"),
    "Philippines": ("Philippines", "Manila", "Cebu", "Taguig", "Makati"),
    "Australia": ("Australia", "Sydney", "Melbourne", "Brisbane", "Perth", "New South Wales", "Victoria, AU"),
    "New Zealand": ("New Zealand", "Auckland", "Wellington", "NZL"),
    "Germany": ("Germany", "Deutschland", "Berlin", "Munich", "München", "Frankfurt", "Hamburg", "Mannheim",
                "Stuttgart", "Cologne", "Köln", "Düsseldorf", "Dusseldorf", "Leipzig", "Dresden", "DEU"),
    "France": ("France", "Paris", "FRA"),
    "Spain": ("Spain", "Madrid", "Barcelona", "ESP"),
    "Portugal": ("Portugal", "Lisbon", "PRT"),
    "Netherlands": ("Netherlands", "Amsterdam", "Rotterdam", "NLD"),
    "Belgium": ("Belgium", "Brussels", "BEL"),
    "Switzerland": ("Switzerland", "Zurich", "Zürich", "Geneva", "CHE"),
    "Italy": ("Italy", "Milan", "Rome", "ITA"),
    "Poland": ("Poland", "Warsaw", "Krakow", "Kraków", "POL"),
    "Romania": ("Romania", "Bucharest", "ROU"),
    "Sweden": ("Sweden", "Stockholm", "SWE"),
    "Denmark": ("Denmark", "Copenhagen", "DNK"),
    "Norway": ("Norway", "Oslo"),
    "Finland": ("Finland", "Helsinki"),
    "Israel": ("Israel", "Tel Aviv", "ISR"),
    "United Arab Emirates": ("United Arab Emirates", "UAE", "Dubai", "Abu Dhabi"),
    "Singapore": ("Singapore", "SGP"),
    "Japan": ("Japan", "Tokyo", "JPN"),
    "China": ("China", "Shanghai", "Beijing", "Shenzhen", "CHN"),
    "Hong Kong": ("Hong Kong",),
    "South Korea": ("South Korea", "Seoul", "KOR"),
    "Brazil": ("Brazil", "São Paulo", "Sao Paulo", "BRA"),
    "Argentina": ("Argentina", "Buenos Aires", "ARG"),
    "Colombia": ("Colombia", "Bogotá", "Bogota", "Medellín", "Cartagena"),
    "Costa Rica": ("Costa Rica",),
    "South Africa": ("South Africa", "Cape Town", "Johannesburg", "ZAF"),
    "Hungary": ("Hungary", "Budapest", "HUN"),
    "Indonesia": ("Indonesia", "Jakarta", "Batam", "IDN"),
    "Thailand": ("Thailand", "Bangkok", "Rayong", "THA"),
    "Malaysia": ("Malaysia", "Kuala Lumpur", "Selangor", "Penang", "MYS"),
    "Vietnam": ("Vietnam", "Viet Nam", "Hanoi", "Ho Chi Minh", "HoChiMinhCity", "Saigon", "VNM"),
    "Serbia": ("Serbia", "Belgrade", "SRB"),
    "Bulgaria": ("Bulgaria", "BGR"),
    "Czech Republic": ("Czech Republic", "Czechia", "Prague", "CZE"),
    "Austria": ("Austria", "Wien", "AUT"),
    "Turkey": ("Turkey", "Türkiye", "Istanbul", "Ankara", "TUR"),
    "Taiwan": ("Taiwan", "Taipei", "TWN"),
    "Greece": ("Greece", "GRC"),
    "Ukraine": ("Ukraine", "Kyiv", "Kiev", "UKR"),
    "Chile": ("Chile", "CHL"),
    "Peru": ("Peru",),
    "Egypt": ("Egypt", "EGY"),
    "Saudi Arabia": ("Saudi Arabia", "Riyadh", "Jeddah", "SAU"),
    "Qatar": ("Qatar", "Doha", "QAT"),
    "Kenya": ("Kenya", "Nairobi"),
    "Nigeria": ("Nigeria", "Lagos", "NGA"),
    "Croatia": ("Croatia", "Zagreb", "HRV"),
    "Slovakia": ("Slovakia", "Bratislava", "SVK"),
    "Slovenia": ("Slovenia", "Ljubljana", "SVN"),
    "Lithuania": ("Lithuania", "Vilnius", "LTU"),
    "Latvia": ("Latvia", "Riga", "LVA"),
    "Estonia": ("Estonia", "Tallinn"),
    "Luxembourg": ("Luxembourg", "LUX"),
    "Sri Lanka": ("Sri Lanka", "Colombo"),
    "Pakistan": ("Pakistan", "Karachi", "Lahore", "Islamabad"),
    "Bangladesh": ("Bangladesh", "Dhaka"),
    "Uruguay": ("Uruguay", "Montevideo"),
    "EMEA": ("EMEA", "APAC", "LATAM"),
}

#: Words in a country's list that are also US towns: one counts for the country only when the place gives the
#: country another way (its name, its ISO code or another word of its list), never alone or beside a US state code
#: ("Manchester", "Manchester, NH"). Bigger names (London, Paris, Berlin, Dublin, Rome, Madrid) stay abroad when bare.
AMBIGUOUS: dict[str, tuple[str, ...]] = {
    "United Kingdom": ("Manchester", "Derby", "Nottingham"),
    "Australia": ("Perth",),
}
#: A province's name that is also a US town: with only the country's code beside it, as a US state's ("Ontario, CA"),
#: it is the town. The name alone, or with any other word of the country's list, stays the country's.
_CODE_AMBIGUOUS: dict[str, tuple[str, ...]] = {"Canada": ("Ontario",)}


@functools.cache
def _firm_words(country: str) -> tuple[str, ...]:
    """The country's words that name it without help: its list less the ambiguous towns."""
    skip = {w.lower() for w in AMBIGUOUS.get(country, ())}
    return tuple(w for w in ABROAD[country] if w.lower() not in skip)


def _names_country(text: str, country: str) -> bool:
    """Whether the place names `country`, the ambiguous words aside (see AMBIGUOUS)."""
    code = COUNTRY_CODE.get(country)
    soft = _CODE_AMBIGUOUS.get(country, ())
    words = tuple(w for w in _firm_words(country) if w not in soft)
    if _has(text, words):
        return True
    if not _has(text, soft):
        return False
    # Only the province's name is there: a country code that is a US state's code ("CA") makes it that state's town.
    return not (code and code in _TAIL_CODE.findall(text))


@functools.lru_cache(maxsize=2048)
def _compiled(words: tuple[str, ...]) -> tuple[re.Pattern | None, re.Pattern | None]:
    """The two patterns for a group of words: one in any case for the words over 3 characters, one in the exact case
    for the shorter (codes), each a whole-word alternation. None for a half with no words."""
    def build(group: list[str], flags: int) -> re.Pattern | None:
        if not group:
            return None
        return re.compile(r"(?<![A-Za-z])(?:" + "|".join(re.escape(w) for w in group) + r")(?![A-Za-z])", flags)
    return (build([w for w in words if len(w) > 3], re.IGNORECASE), build([w for w in words if len(w) <= 3], 0))


def _has(text: str, words) -> bool:
    words = tuple(words)
    if not words:
        return False
    return any(rx.search(text) for rx in _compiled(words) if rx is not None)


def says_us(location: str) -> bool:
    """Whether a place says the United States in words or by a state's name (no code alone)."""
    return _has(location, US_WORDS) or _has(location, US_STATES)


def abroad(location: str | None, allowed: list[str]) -> str | None:
    """The other country a place names, or None: when it names none, names an allowed one, or (with the United States
    allowed) names a US state or says the United States anywhere, as in "remote in Canada or the United States"."""
    text = (location or "").strip()
    if not text or not allowed:
        return None
    allowed_l = {a.strip().lower() for a in allowed}
    us_allowed = bool(allowed_l & {"united states", "usa", "us", "u.s."})
    # A place that names another country is abroad: "Berlin, DE" is Germany, not Delaware. It is not when it also says
    # the United States in words ("Canada or the United States"), or ends in a state's code that is not that country's
    # own ("Manchester, NH").
    for country in ABROAD:
        if country.lower() in allowed_l:
            continue
        if _names_country(text, country):
            others = [a for a in allowed if a.lower() != country.lower()]
            if any(_has(text, _firm_words(a) if a in ABROAD else (a,)) for a in others):
                return None
            if us_allowed and (says_us(text) or _other_state_code(text, country)):
                return None
            return country
    return None


def _other_state_code(text: str, country: str) -> bool:
    """Whether the place ends in a state's code that is not `country`'s own code."""
    return any(code != COUNTRY_CODE.get(country) for code in _TAIL_CODE.findall(text))
