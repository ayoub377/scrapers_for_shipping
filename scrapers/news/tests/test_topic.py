import re

import pytest

from gdelt_news import queries

TABLE = "gdelt-bq.gdeltv2.gkg_partitioned"
STRONG, WEAK, CTX = (re.compile(r) for r in queries.topic_regexes())


def norm(title, url=""):
    return re.sub(r"[^a-z0-9]+", " ", f"{title or ''} {url}".lower())


def hit(title, url=""):
    t = norm(title, url)
    return bool(STRONG.search(t) or (WEAK.search(t) and CTX.search(t)))


@pytest.mark.parametrize("title", [
    "Container freight rates jump on Red Sea diversions",
    "Maersk warns of blank sailings",
    "Hapag-Lloyd and CMA CGM add capacity",
    "Dockworkers strike hits port",
    "Drewry's World Container Index rises",
    "Houthi attacks push ships around the Cape of Good Hope",
    "Panama Canal drought cuts transits",
])
def test_matches_shipping_titles(title):
    assert hit(title)


@pytest.mark.parametrize("title", [
    "How to run a Docker container on Kubernetes",
    "Red Sea holiday resorts reopen to tourists",
    "Houthi leader gives televised speech",
    "MSC releases new software update",
    "Airport passport queues grow",
    "Great leadership starts with support",
    "Evergreen content strategy for bloggers",
])
def test_rejects_ambiguous_non_shipping(title):
    assert not hit(title)


def test_url_slug_alone_can_match():
    assert hit(None, "https://www.reuters.com/article/us-shipping-maersk-idUSKCN1BB37X")
    assert hit(None, "https://x.com/news/container-shipping-rates-surge")


def test_domain_name_does_not_match_by_itself():
    assert not hit("Greek shipowners meet", "https://www.hellenicshippingnews.com/greek-owners-meet")


def test_topic_sql_shape():
    sql = queries.topic_sql(TABLE, "2024-01-01", "2024-02-01")
    assert "_PARTITIONTIME" in sql
    assert "@domains" not in sql  # topic mode searches every site
    assert "PAGE_TITLE" in sql
