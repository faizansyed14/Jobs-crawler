from __future__ import annotations

from config.portals import get_portal_config
from core.date_parser import parse_unix_timestamp
from extractors.naukrigulf import NaukrigulfExtractor, _as_bool


def test_naukrigulf_feeds_are_gulf_countries():
    from config.portals import feed_locations

    cfg = get_portal_config("naukrigulf")
    assert list(cfg.locations) == ["uae", "saudi-arabia", "qatar", "kuwait", "bahrain", "oman"]
    assert list(cfg.industries) == ["all"]
    # cities map to their country feed; "gulf" / nothing = all six
    assert feed_locations("naukrigulf", ["dubai", "sharjah", "riyadh"]) == ["uae", "saudi-arabia"]
    assert feed_locations("naukrigulf", ["gulf"]) == list(cfg.locations)
    assert feed_locations("naukrigulf", ["cairo"]) == []
    assert feed_locations("gulftalent", ["dubai"]) == ["gulf"]
    assert feed_locations("bayt", ["dubai", "uae"]) == ["dubai"]


def test_parse_unix():
    dt = parse_unix_timestamp("1787312066")
    assert dt is not None
    assert dt.year >= 2026


def test_bool_parse():
    assert _as_bool("true") is True
    assert _as_bool("false") is False


def test_normalize_job_shape():
    from config.portals import NaukrigulfConfig

    ext = NaukrigulfExtractor.__new__(NaukrigulfExtractor)
    ext.config = NaukrigulfConfig()
    country = ext.config.locations["uae"]
    job = NaukrigulfExtractor._normalize(
        ext,
        {
            "jobId": "210826000735",
            "designation": "Technical Business Analyst",
            "jdURL": "technical-business-analyst-jobs-in-dubai",
            "location": "Dubai - United Arab Emirates (UAE)",
            "latestPostedDate": "1787307475",
            "company": {"id": "277626", "name": "Finclutech Ltd FZCO"},
            "compensation": {"MinCtc": "$15,001", "MaxCtc": "$30,000", "IsCtcHidden": "false"},
            "isPremium": "false",
            "isSponsoredJob": False,
        },
        country=country,
    )
    assert job is not None
    assert job.title == "Technical Business Analyst"
    assert job.company_name == "Finclutech Ltd FZCO"
    assert job.url.startswith("https://www.naukrigulf.com/")
    assert job.salary == "$15,001 - $30,000"
    assert job.search_location == "dubai"
    assert job.country == "uae"
    assert job.segment == "uae"


def test_normalize_drops_non_gulf_jobs():
    from config.portals import NaukrigulfConfig

    ext = NaukrigulfExtractor.__new__(NaukrigulfExtractor)
    ext.config = NaukrigulfConfig()
    row = {
        "jobId": "1", "designation": "Chef", "latestPostedDate": "1787307475",
        "location": "Cairo - Egypt", "company": {"name": "X"},
    }
    assert ext._normalize(row, country=ext.config.locations["uae"]) is None