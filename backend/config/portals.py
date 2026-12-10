from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class IndustryDef:
    label: str
    cluster_ind: str  # portal-specific filter id (Naukrigulf ClusterInd / GulfTalent industry_id)


@dataclass(frozen=True)
class LocationDef:
    key: str
    label: str
    api_value: str
    country: str
    lat: float = 0.0
    lng: float = 0.0


def _normalize_location_key(raw: str) -> str:
    return raw.strip().lower().replace(" ", "-").replace("_", "-")


def _normalize_industry_key(raw: str) -> str:
    return raw.strip().lower().replace(" ", "_").replace("-", "_")


@dataclass
class _PortalMixin:
    name: str
    locations: dict[str, LocationDef]
    industries: dict[str, IndustryDef]
    industry_aliases: dict[str, str] = field(default_factory=dict)

    def resolve_locations(self, keys: list[str]) -> list[LocationDef]:
        out: list[LocationDef] = []
        for raw in keys:
            key = _normalize_location_key(raw)
            if key not in self.locations:
                known = ", ".join(sorted(self.locations))
                raise ValueError(f"Unknown location {raw!r}. Known: {known}")
            out.append(self.locations[key])
        return out

    def resolve_industry_keys(
        self,
        *,
        industry: str | None = None,
        industries: list[str] | None = None,
    ) -> list[str]:
        """Canonical industry keys from single or multi selection."""
        raw = list(industries or [])
        if not raw and industry:
            raw = [industry]
        if not raw:
            raise ValueError("Select at least one industry")
        out: list[str] = []
        seen: set[str] = set()
        for item in raw:
            normalized = _normalize_industry_key(item)
            normalized = self.industry_aliases.get(normalized, normalized)
            if normalized not in self.industries:
                known = ", ".join(sorted(self.industries))
                raise ValueError(f"Unknown industry {item!r}. Known: {known}")
            if normalized not in seen:
                seen.add(normalized)
                out.append(normalized)
        return out


ALL_CATEGORIES = "all"

# Portals read through their JSON API: one pass returns every category, so the
# crawl is per Gulf country (Naukrigulf) or one feed (GulfTalent), not per
# city × industry. Bayt has no API and is still read page by page.
API_FEED = "api_feed"
PAGES = "pages"


def _all_categories() -> dict[str, IndustryDef]:
    return {ALL_CATEGORIES: IndustryDef(label="All categories (ICT + non-ICT)", cluster_ind="")}


def _gulf_country_locations() -> dict[str, LocationDef]:
    from core.gulf import GULF_COUNTRIES

    return {
        c.key: LocationDef(c.key, f"All {c.label}", c.key, c.label, c.lat, c.lng)
        for c in GULF_COUNTRIES.values()
    }


@dataclass
class NaukrigulfConfig(_PortalMixin):
    """Naukrigulf search API, one Gulf country at a time, newest first.

    Live-checked limits: at most 50 jobs per request, offset below 45,000.
    `Location=<country>` works (uae, saudi-arabia, …). Industry filters only
    cover part of the jobs, so the crawl does not split by industry.
    """

    name: str = "naukrigulf"
    mode: str = API_FEED
    base_url: str = "https://www.naukrigulf.com"
    robots_url: str = "https://www.naukrigulf.com/robots.txt"
    search_path: str = "/spapi/jobapi/search"
    app_id: str = "205"
    system_id: str = "2323"
    page_size: int = 50
    # Each page starts 5 jobs before the previous one ended: a job that
    # expires mid-read shifts the feed, and the overlap keeps the job at the
    # page boundary from being skipped. Repeats are skipped by the extractor.
    page_overlap: int = 5
    max_offset: int = 45_000
    sort_preference_date: str = "1"
    industries: dict[str, IndustryDef] = field(default_factory=_all_categories)
    # key = core.gulf country key; api_value = the API's Location value
    locations: dict[str, LocationDef] = field(default_factory=_gulf_country_locations)

    @property
    def search_url(self) -> str:
        return f"{self.base_url}{self.search_path}"


@dataclass
class GulfTalentConfig(_PortalMixin):
    """GulfTalent jobs API: the whole job feed, read in big pages.

    `/api/jobs/search?limit=N&offset=M` returns every live job with city,
    country, industry and job category (live-checked: 1,000 per request works;
    filters are ignored, so non-Gulf jobs are dropped after reading). The feed
    is not sorted newest-first, so every crawl reads it to the end.
    """

    name: str = "gulftalent"
    mode: str = API_FEED
    base_url: str = "https://www.gulftalent.com"
    robots_url: str = "https://www.gulftalent.com/robots.txt"
    search_path: str = "/api/jobs/search"
    warmup_path: str = "/jobs"
    page_size: int = 500
    page_overlap: int = 25  # see NaukrigulfConfig.page_overlap
    industries: dict[str, IndustryDef] = field(default_factory=_all_categories)
    locations: dict[str, LocationDef] = field(
        default_factory=lambda: {
            "gulf": LocationDef("gulf", "All Gulf countries", "gulf", "Gulf", 25.0, 51.5)
        }
    )

    @property
    def search_url(self) -> str:
        return f"{self.base_url}{self.search_path}"


@dataclass
class BaytConfig(_PortalMixin):
    """Bayt.com - Cloudflare-protected server-rendered pages, 30 jobs each.

    No JSON API and no page-size setting (live-checked), so it is read page by
    page through real Chrome (BAYT_TRANSPORT), per city × category.

    Robots-safe SEO URLs only (no /en/jobs/?, no filters[, no options[):
      /en/{country}/jobs/jobs-in-{city}/?page=N
      /en/{country}/jobs/{industry}-jobs-in-{city}/?page=N
    """

    name: str = "bayt"
    mode: str = PAGES
    base_url: str = "https://www.bayt.com"
    robots_url: str = "https://www.bayt.com/robots.txt"
    locale: str = "en"
    country_slugs: dict[str, str] = field(
        default_factory=lambda: {
            "UAE": "uae",
            "Saudi Arabia": "saudi-arabia",
            "Qatar": "qatar",
            "Kuwait": "kuwait",
            "Bahrain": "bahrain",
            "Oman": "oman",
        }
    )
    # industry key -> SEO slug segment before "-jobs-in-{city}"
    # Validated live against Dubai listings (Aug 2026).
    industry_slugs: dict[str, str] = field(
        default_factory=lambda: {
            "it": "information-technology",
            "software": "software",
            "cyber_security": "cyber-security",
            "devops": "devops",
            "cloud_computing": "cloud-computing",
            "data_science": "data-science",
            "artificial_intelligence": "artificial-intelligence",
            "network_engineering": "network-engineering",
            "telecommunications": "telecommunications",
            "it_support": "it-support",
            "hospitality": "hospitality",
            "construction": "construction",
            "healthcare": "healthcare",
            "education": "education",
            "retail": "retail",
            "banking": "banking",
            "finance": "finance",
            "engineering": "engineering",
            "oil_gas": "oil-and-gas",
            "real_estate": "real-estate",
            "hr": "human-resources",
            "marketing": "marketing",
            "sales": "sales",
            "accounting": "accounting",
            "customer_service": "customer-service",
            "administration": "administration",
            "legal": "legal",
            "media": "media",
            "insurance": "insurance",
            "manufacturing": "manufacturing",
            "logistics": "logistics",
            "aviation": "aviation",
            "automotive": "automotive",
            "government": "government",
            "security": "security",
            "tourism": "tourism",
            "travel": "travel",
            "fmcg": "fmcg",
            "pharmaceutical": "pharmaceutical",
            "architecture": "architecture",
            "design": "design",
            "qa_qc": "quality-control-qa-and-qc",
            "procurement": "procurement",
            "supply_chain": "supply-chain",
            "secretarial": "secretarial",
            "training": "training",
            "sports": "sports",
            "beauty": "beauty",
            "fashion": "fashion",
            "entertainment": "entertainment",
            "publishing": "publishing",
            "ngo": "ngo",
            "non_profit": "non-profit",
            "facilities_management": "facilities-management",
            "maintenance": "maintenance",
            "mechanical_engineering": "mechanical-engineering",
            "civil_engineering": "civil-engineering",
            "electrical_engineering": "electrical-engineering",
        }
    )
    industry_aliases: dict[str, str] = field(
        default_factory=lambda: {
            "information_technology": "it",
            "tech": "it",
            "oil_and_gas": "oil_gas",
            "realestate": "real_estate",
            "human_resources": "hr",
            "quality_control": "qa_qc",
            "qa": "qa_qc",
            "customer_service": "customer_service",
            "admin": "administration",
        }
    )
    industries: dict[str, IndustryDef] = field(
        default_factory=lambda: {
            "it": IndustryDef(label="IT", cluster_ind="information-technology"),
            "software": IndustryDef(label="Software", cluster_ind="software"),
            "cyber_security": IndustryDef(
                label="Cyber Security", cluster_ind="cyber-security"
            ),
            "devops": IndustryDef(label="DevOps", cluster_ind="devops"),
            "cloud_computing": IndustryDef(
                label="Cloud Computing", cluster_ind="cloud-computing"
            ),
            "data_science": IndustryDef(
                label="Data Science", cluster_ind="data-science"
            ),
            "artificial_intelligence": IndustryDef(
                label="AI", cluster_ind="artificial-intelligence"
            ),
            "network_engineering": IndustryDef(
                label="Network Engineering", cluster_ind="network-engineering"
            ),
            "telecommunications": IndustryDef(
                label="Telecom", cluster_ind="telecommunications"
            ),
            "it_support": IndustryDef(label="IT Support", cluster_ind="it-support"),
            "hospitality": IndustryDef(label="Hospitality", cluster_ind="hospitality"),
            "construction": IndustryDef(label="Construction", cluster_ind="construction"),
            "healthcare": IndustryDef(label="Healthcare", cluster_ind="healthcare"),
            "education": IndustryDef(label="Education", cluster_ind="education"),
            "retail": IndustryDef(label="Retail", cluster_ind="retail"),
            "banking": IndustryDef(label="Banking", cluster_ind="banking"),
            "finance": IndustryDef(label="Finance", cluster_ind="finance"),
            "engineering": IndustryDef(label="Engineering", cluster_ind="engineering"),
            "oil_gas": IndustryDef(label="Oil & Gas", cluster_ind="oil-and-gas"),
            "real_estate": IndustryDef(label="Real Estate", cluster_ind="real-estate"),
            "hr": IndustryDef(label="HR", cluster_ind="human-resources"),
            "marketing": IndustryDef(label="Marketing", cluster_ind="marketing"),
            "sales": IndustryDef(label="Sales", cluster_ind="sales"),
            "accounting": IndustryDef(label="Accounting", cluster_ind="accounting"),
            "customer_service": IndustryDef(
                label="Customer Service", cluster_ind="customer-service"
            ),
            "administration": IndustryDef(
                label="Administration", cluster_ind="administration"
            ),
            "legal": IndustryDef(label="Legal", cluster_ind="legal"),
            "media": IndustryDef(label="Media", cluster_ind="media"),
            "insurance": IndustryDef(label="Insurance", cluster_ind="insurance"),
            "manufacturing": IndustryDef(
                label="Manufacturing", cluster_ind="manufacturing"
            ),
            "logistics": IndustryDef(label="Logistics", cluster_ind="logistics"),
            "aviation": IndustryDef(label="Aviation", cluster_ind="aviation"),
            "automotive": IndustryDef(label="Automotive", cluster_ind="automotive"),
            "government": IndustryDef(label="Government", cluster_ind="government"),
            "security": IndustryDef(label="Security", cluster_ind="security"),
            "tourism": IndustryDef(label="Tourism", cluster_ind="tourism"),
            "travel": IndustryDef(label="Travel", cluster_ind="travel"),
            "fmcg": IndustryDef(label="FMCG", cluster_ind="fmcg"),
            "pharmaceutical": IndustryDef(
                label="Pharmaceutical", cluster_ind="pharmaceutical"
            ),
            "architecture": IndustryDef(
                label="Architecture", cluster_ind="architecture"
            ),
            "design": IndustryDef(label="Design", cluster_ind="design"),
            "qa_qc": IndustryDef(
                label="QA / QC", cluster_ind="quality-control-qa-and-qc"
            ),
            "procurement": IndustryDef(label="Procurement", cluster_ind="procurement"),
            "supply_chain": IndustryDef(
                label="Supply Chain", cluster_ind="supply-chain"
            ),
            "secretarial": IndustryDef(label="Secretarial", cluster_ind="secretarial"),
            "training": IndustryDef(label="Training", cluster_ind="training"),
            "sports": IndustryDef(label="Sports", cluster_ind="sports"),
            "beauty": IndustryDef(label="Beauty", cluster_ind="beauty"),
            "fashion": IndustryDef(label="Fashion", cluster_ind="fashion"),
            "entertainment": IndustryDef(
                label="Entertainment", cluster_ind="entertainment"
            ),
            "publishing": IndustryDef(label="Publishing", cluster_ind="publishing"),
            "ngo": IndustryDef(label="NGO", cluster_ind="ngo"),
            "non_profit": IndustryDef(label="Non-Profit", cluster_ind="non-profit"),
            "facilities_management": IndustryDef(
                label="Facilities Management", cluster_ind="facilities-management"
            ),
            "maintenance": IndustryDef(label="Maintenance", cluster_ind="maintenance"),
            "mechanical_engineering": IndustryDef(
                label="Mechanical Engineering", cluster_ind="mechanical-engineering"
            ),
            "civil_engineering": IndustryDef(
                label="Civil Engineering", cluster_ind="civil-engineering"
            ),
            "electrical_engineering": IndustryDef(
                label="Electrical Engineering", cluster_ind="electrical-engineering"
            ),
        }
    )
    locations: dict[str, LocationDef] = field(
        default_factory=lambda: {
            "dubai": LocationDef("dubai", "Dubai", "dubai", "UAE", 25.2048, 55.2708),
            "abu-dhabi": LocationDef(
                "abu-dhabi", "Abu Dhabi", "abu-dhabi", "UAE", 24.4539, 54.3773
            ),
            "sharjah": LocationDef(
                "sharjah", "Sharjah", "sharjah", "UAE", 25.3463, 55.4209
            ),
            "riyadh": LocationDef(
                "riyadh", "Riyadh", "riyadh", "Saudi Arabia", 24.7136, 46.6753
            ),
            "jeddah": LocationDef(
                "jeddah", "Jeddah", "jeddah", "Saudi Arabia", 21.4858, 39.1925
            ),
            "dammam": LocationDef(
                "dammam", "Dammam", "dammam", "Saudi Arabia", 26.4207, 50.0888
            ),
            "doha": LocationDef("doha", "Doha", "doha", "Qatar", 25.2854, 51.5310),
            "kuwait": LocationDef(
                "kuwait", "Kuwait", "kuwait", "Kuwait", 29.3759, 47.9774
            ),
            "manama": LocationDef(
                "manama", "Manama", "manama", "Bahrain", 26.2285, 50.5860
            ),
            "muscat": LocationDef(
                "muscat", "Muscat", "muscat", "Oman", 23.5859, 58.4059
            ),
        }
    )

    def country_slug(self, location: LocationDef) -> str:
        slug = self.country_slugs.get(location.country)
        if not slug:
            raise ValueError(f"No Bayt country slug for {location.country!r}")
        return slug

    def listing_path(
        self,
        *,
        location: LocationDef,
        industry_key: str | None,
        page: int = 1,
    ) -> str:
        country = self.country_slug(location)
        city = location.api_value
        if industry_key:
            ind = self.industry_slugs.get(industry_key) or (
                self.industries[industry_key].cluster_ind
                if industry_key in self.industries
                else None
            )
            if not ind:
                raise ValueError(f"No Bayt industry slug for {industry_key!r}")
            path = f"/{self.locale}/{country}/jobs/{ind}-jobs-in-{city}/"
        else:
            path = f"/{self.locale}/{country}/jobs/jobs-in-{city}/"
        if page > 1:
            return f"{path}?page={page}"
        return path

    def listing_url(
        self,
        *,
        location: LocationDef,
        industry_key: str | None,
        page: int = 1,
    ) -> str:
        return f"{self.base_url}{self.listing_path(location=location, industry_key=industry_key, page=page)}"


PORTALS: dict[str, Any] = {
    "naukrigulf": NaukrigulfConfig(),
    "gulftalent": GulfTalentConfig(),
    "bayt": BaytConfig(),
}

PORTAL_LABELS: dict[str, str] = {
    "naukrigulf": "Naukrigulf",
    "gulftalent": "GulfTalent",
    "bayt": "Bayt",
}


def list_portals() -> list[dict[str, str]]:
    return [
        {"key": key, "label": PORTAL_LABELS.get(key, key), "mode": PORTALS[key].mode}
        for key in sorted(PORTALS)
    ]


def get_portal_config(name: str) -> Any:
    key = name.strip().lower().replace(" ", "").replace("_", "")
    aliases = {
        "gulf-talent": "gulftalent",
        "gulftalentcom": "gulftalent",
        "naukri": "naukrigulf",
        "naukrigulfcom": "naukrigulf",
        "baytcom": "bayt",
    }
    key = aliases.get(key, key)
    if key not in PORTALS:
        raise ValueError(f"Unknown portal {name!r}. Known: {', '.join(sorted(PORTALS))}")
    return PORTALS[key]


def feed_locations(portal: str, locations: list[str]) -> list[str]:
    """API-feed portals read whole countries, not cities: map a selection of
    cities / countries onto their feeds. Naukrigulf → the country of each
    selected city or country ("gulf" or nothing = all six); GulfTalent → its
    single Gulf feed. Bayt (page mode) → the selected cities it knows."""
    from core.gulf import search_location_country

    cfg = get_portal_config(portal)
    norm = [_normalize_location_key(x) for x in locations]
    if cfg.mode != API_FEED:
        return [k for k in norm if k in cfg.locations]
    keys = list(cfg.locations)
    if len(keys) == 1 or not norm or "gulf" in norm:
        return keys
    out: list[str] = []
    for loc in norm:
        country = loc if loc in cfg.locations else search_location_country(loc)
        if country in cfg.locations and country not in out:
            out.append(country)
    return out
