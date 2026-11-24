"""M6-2 credibility (docs/contracts/M6.md section 3.3): one case per factor row. Hermetic; reads web_authority.csv
from this checkout."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.knowledge import credibility as cred
from ds_agents.knowledge.credibility import assess, credibility

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setenv("DS_AGENTS_HOME", str(ROOT))
    cred._authority_table.cache_clear()
    yield
    cred._authority_table.cache_clear()


def facts(source_kind, provenance, **more):
    return {"source_kind": source_kind, "provenance": provenance, **more}


def web(published, domain="numpy.org"):
    return facts("web_page", "web", registrable_domain=domain, host=domain, published=published, retrieved_at=NOW.isoformat())


def test_authored_noetrix_is_owner_09():
    a = assess(facts("noetrix_chunk", "authored"), "method")
    assert (a.credibility.base, a.credibility.score, a.authority, a.flags) == (0.9, 0.9, "owner", ())


def test_source_noetrix_is_book_paper_085():
    a = assess(facts("noetrix_chunk", "source"), "method")
    assert (a.credibility.score, a.authority) == (0.85, "book_paper")


@pytest.mark.parametrize(("domain", "authority", "score"), [("numpy.org", "official", 0.85), ("arxiv.org", "book_paper", 0.85),
                                                             ("realpython.com", "blog", 0.5),
                                                             ("stackoverflow.com", "forum", 0.35),
                                                             ("unknown-site.net", "forum", 0.35)])
def test_web_page_takes_its_domains_class(domain, authority, score):
    a = assess(web("2026-01-01", domain), "method")
    assert (a.authority, a.credibility.score) == (authority, score)


@pytest.mark.parametrize(("domain", "host", "authority", "score"), [
    ("posit.co", "forum.posit.co", "forum", 0.35), ("posit.co", "community.posit.co", "forum", 0.35),
    ("mc-stan.org", "discourse.mc-stan.org", "forum", 0.35), ("pymc.io", "discourse.pymc.io", "forum", 0.35),
    ("python.org", "discuss.python.org", "forum", 0.35), ("pytorch.org", "discuss.pytorch.org", "forum", 0.35),
    ("jupyter.org", "discourse.jupyter.org", "forum", 0.35), ("plos.org", "blogs.plos.org", "forum", 0.35),
    ("posit.co", "docs.posit.co", "official", 0.85), ("python.org", "docs.python.org", "official", 0.85),
    ("plos.org", "journals.plos.org", "book_paper", 0.85), ("numpy.org", "numpy.org", "official", 0.85),
    ("matplotlib.org", "discourse.matplotlib.org", "forum", 0.35), ("tensorflow.org", "discuss.tensorflow.org", "forum", 0.35),
    ("tensorflow.org", "blog.tensorflow.org", "forum", 0.35), ("jupyter.org", "blog.jupyter.org", "forum", 0.35),
    ("r-project.org", "blog.r-project.org", "forum", 0.35), ("nature.com", "blogs.nature.com", "forum", 0.35),
    ("python.org", "mail.python.org", "forum", 0.35), ("apache.org", "lists.apache.org", "forum", 0.35),
    ("w3.org", "lists.w3.org", "forum", 0.35), ("realpython.com", "blog.realpython.com", "blog", 0.5),
    ("example.org", "blog.example.org", "forum", 0.35)])
def test_a_forum_or_blog_host_of_an_official_site_scores_as_its_class(domain, host, authority, score):
    """The owner's ruling 2 (2026-11-23; Erratum 2 item 4's addendum, the subdomain rows): the table's source.host input."""
    a = assess(facts("web_page", "web", registrable_domain=domain, host=host), "method")
    assert (a.authority, a.credibility.score) == (authority, score)
    assert assess(facts("argus_finding", "web", registrable_domain=domain, host=host, argus_score=1.0),
                  "method").authority == authority


@pytest.mark.parametrize("kind", ["web_page", "argus_finding"])
def test_lead_l1_a_domain_without_a_host_fails_closed(kind):
    """The lead's ruling L1 (2026-11-23): forum.posit.co must never score as posit.co because a caller left the host out."""
    with pytest.raises(ValidationError, match="host"):
        assess(facts(kind, "web", registrable_domain="posit.co"), "method")


def test_web_page_without_a_domain_is_a_forum():
    assert assess(facts("web_page", "web"), "method").authority == "forum"


def test_owner_model_and_computed_bases():
    assert credibility(facts("owner", "owner"), "method").score == 0.9
    assert credibility(facts("model", "model"), "method").score == 0.3
    assert credibility(facts("artifact", "computed"), "method").score == 1.0
    assert credibility(facts("computation", "computed"), "empirical").score == 1.0
    assert assess(facts("owner", "owner"), "method").authority is None


def test_an_official_2024_page_asked_in_2026_under_tooling_is_stale_08():
    a = assess(web("2024-05-01"), "tooling")
    assert (a.credibility.freshness, a.credibility.score, a.flags) == (0.8, pytest.approx(0.68), ("stale",))


def test_a_very_old_page_under_current_fact_is_06_stale():
    a = assess(web("2019-05-01T10:00:00Z"), "current_fact")
    assert (a.credibility.freshness, a.flags) == (0.6, ("stale",))


def test_the_same_page_under_method_is_fresh_with_no_flag():
    a = assess(web("2024-05-01"), "method")
    assert (a.credibility.freshness, a.credibility.score, a.flags) == (1.0, 0.85, ())


def test_a_recent_page_under_current_fact_is_fresh():
    assert assess(web("2026-03-01"), "current_fact").credibility.freshness == 1.0


def test_no_published_date_under_current_fact_is_undated_06():
    a = assess(web(None), "current_fact")
    assert (a.credibility.freshness, a.flags) == (0.6, ("undated",))


def test_a_document_without_retrieved_at_under_a_time_sensitive_kind_raises():
    with pytest.raises(ValueError, match="retrieved_at"):
        assess(facts("web_page", "web", registrable_domain="numpy.org", host="numpy.org", published="2026-01-01"), "tooling")


def test_freshness_does_not_apply_to_non_documents():
    assert assess(facts("owner", "owner"), "current_fact").credibility.freshness == 1.0


def argus(**more):
    return facts("argus_finding", "web", registrable_domain="numpy.org", host="numpy.org", published="2026-01-01",
                 retrieved_at=NOW.isoformat(),
                 **more)


def test_argus_score_scales_base_and_stays_in_base():
    c = credibility(argus(argus_score=0.5), "method")
    assert (c.base, c.verdict, c.score) == (pytest.approx(0.4), 1.0, pytest.approx(0.4))


def test_an_unjudged_argus_item_is_capped_at_exactly_05_and_flagged():
    a = assess(argus(argus_score=0.9, argus_judged=False), "method")
    assert (a.credibility.score, a.credibility.cap, a.flags) == (0.5, 0.5, ("unjudged",))


def test_a_null_argus_score_is_base_08_verdict_05():
    c = credibility(argus(), "method")
    assert (c.base, c.verdict, c.score) == (0.8, 0.5, pytest.approx(0.4))


def test_two_domains_corroborate_11_and_the_score_is_clipped_at_1():
    c = credibility(argus(argus_score=1.0, argus_domains=2), "method")
    assert (c.corroboration, c.score) == (1.1, pytest.approx(0.88))
    assert credibility(facts("owner", "owner"), "method").corroboration == 1.0


def test_extra_or_missing_facts_raise_validation_error():
    with pytest.raises(ValidationError):
        assess({**facts("owner", "owner"), "surprise": 1}, "method")
    with pytest.raises(ValidationError):
        assess({"provenance": "owner"}, "method")
    with pytest.raises(ValidationError):
        assess(argus(argus_score=1.5), "method")


def test_the_book_paper_row_does_not_call_a_preprint_reviewed():
    """M6 Erratum 2 item 5: the why_not wording (no behaviour change)."""
    text = (ROOT / "skills/knowledge.navigator/tables/web_authority.csv").read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if ln.startswith("book_paper,"))
    assert "a paper (a preprint or a reviewed article) or a publisher's book is weighted like official documentation" in line
    assert "reviewed or authored reference" not in line


@pytest.mark.parametrize(("url", "authority", "score"), [
    ("https://mailarchive.ietf.org/arch/browse/", "forum", 0.35), ("https://dev-discuss.pytorch.org/t/x", "forum", 0.35),
    ("https://mail-archives.apache.org/mod_mbox/", "forum", 0.35), ("https://en.forum.posit.co/x", "forum", 0.35),
    ("https://bugs.python.org/issue1", "forum", 0.35), ("https://issues.apache.org/jira/browse/SPARK-1", "forum", 0.35),
    ("https://wiki.python.org/moin/x", "forum", 0.35), ("https://wiki.postgresql.org/wiki/x", "forum", 0.35),
    ("https://spark.apache.org/docs/", "official", 0.85), ("https://dev-discuss.pytorch.org/t/y", "forum", 0.35),
    ("https://docs.python.org/3/", "official", 0.85), ("https://numpy.org/doc/", "official", 0.85),
    ("https://pandas.pydata.org/docs/", "official", 0.85), ("https://www.tensorflow.org/api", "official", 0.85),
    ("https://journals.plos.org/plosone/", "book_paper", 0.85), ("https://blog.realpython.com/x", "blog", 0.5)])
def test_ruling_2_every_label_part_left_of_the_domain_is_a_candidate_and_the_weakest_wins(url, authority, score):
    """Ruling 2 fails closed: a hyphen part ("dev-discuss"), a compound label ("mailarchive") or a forum label that is not the
    leftmost ("en.forum") scores as a forum, not as its site."""
    from ds_agents.knowledge import light_web
    domain, host = light_web.registrable_domain(url), light_web.domain(url)
    a = assess(facts("web_page", "web", registrable_domain=domain, host=host), "method")
    assert (a.authority, a.credibility.score) == (authority, score)


@pytest.mark.parametrize("kind", ["web_page", "argus_finding"])
@pytest.mark.parametrize("host", ["forum.posit.com", "Forum.posit.co", "forum.posit.co.", "evil.example"])
def test_a_host_inconsistent_with_its_domain_fails_closed(kind, host):
    """L1's sibling: a host that is not the registrable domain or a lower-case subdomain of it never scores by the domain."""
    with pytest.raises(ValidationError, match="host"):
        assess(facts(kind, "web", registrable_domain="posit.co", host=host), "method")
