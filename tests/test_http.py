"""Tests for scrapers/http.py: failure classification, retries, robots.txt, decoding, cache."""

import gzip

import pytest
import requests
from conftest import FakeSession, fake_client, make_response
from protego import Protego

from higgs_agent.scrapers.http import (
    BlockedError,
    PoliteClient,
    RobotsDisallowed,
    UnreachableError,
    is_challenge,
)

ROBOTS = "https://x.ge/robots.txt"
PAGE = "https://x.ge/p/1"


def robots(body: str = "User-agent: *\nDisallow:\n"):
    """A robots.txt response (default: everything allowed)."""
    return make_response(ROBOTS, body=body, headers={"content-type": "text/plain"})


def test_challenge_detection():
    """Cloudflare's header or a challenge page = blocked; a normal 200 page never is."""
    assert is_challenge(403, {"cf-mitigated": "challenge"}, "")
    assert is_challenge(403, {}, "<title>Just a moment...</title>")
    # Normal Cloudflare pages load challenge-platform scripts too: not a challenge.
    assert not is_challenge(200, {}, "/cdn-cgi/challenge-platform/scripts/jsd/main.js")


def test_bot_challenge_is_blocked_and_never_retried():
    """Retrying a bot wall only annoys the store: one request, then BlockedError."""
    challenge = make_response(PAGE, 403, "<title>Just a moment...</title>")
    client = fake_client({ROBOTS: robots(), PAGE: challenge})
    with pytest.raises(BlockedError):
        client.fetch(PAGE)
    assert client.session.calls.count(PAGE) == 1


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.SSLError("certificate has expired"),
        requests.exceptions.ConnectionError("NameResolutionError: Failed to resolve 'x.ge'"),
    ],
)
def test_tls_and_dns_failures_are_unreachable_immediately(error):
    """A broken certificate or a domain that doesn't resolve won't fix itself in seconds."""
    client = fake_client({ROBOTS: error})
    with pytest.raises(UnreachableError):
        client.robots(PAGE)
    assert len(client.session.calls) == 1


def test_connection_failures_are_retried_then_unreachable():
    """Refused connections may be temporary: 3 attempts, then the store is unreachable."""
    client = fake_client({ROBOTS: requests.exceptions.ConnectionError("Connection refused")})
    with pytest.raises(UnreachableError):
        client.robots(PAGE)
    assert len(client.session.calls) == 3


def test_server_errors_are_retried():
    """A 503 followed by a 200 is a successful fetch."""
    client = fake_client({ROBOTS: robots(), PAGE: [make_response(PAGE, 503), "<html>ok</html>"]})
    assert client.fetch(PAGE).text == "<html>ok</html>"


def test_robots_wildcards():
    """pcshop.ge disallows every URL with a query string ('/*?'); the stdlib parser misses this."""
    rules = Protego.parse("User-agent: *\nDisallow: /*?\n")
    assert rules.can_fetch("https://pcshop.ge/shop/ram/", "higgs-agent")
    assert not rules.can_fetch("https://pcshop.ge/shop/?orderby=price", "higgs-agent")
    client = fake_client({ROBOTS: robots("User-agent: *\nDisallow: /*?\n")})
    with pytest.raises(RobotsDisallowed):
        client.fetch("https://x.ge/shop/?orderby=price")


def test_utf8_without_charset_and_gzipped_sitemaps():
    """Georgian text must survive a missing charset header; .xml.gz sitemaps are unpacked."""
    georgian = "ლეპტოპი 1 299 ₾"
    gz_url = "https://x.ge/sitemap.xml.gz"
    client = fake_client(
        {
            ROBOTS: robots(),
            PAGE: make_response(
                PAGE, body=georgian.encode(), headers={"content-type": "text/html"}
            ),
            gz_url: make_response(
                gz_url,
                body=gzip.compress(b"<urlset></urlset>"),
                headers={"content-type": "application/x-gzip"},
            ),
        }
    )
    assert client.fetch(PAGE).text == georgian
    assert client.fetch(gz_url).text == "<urlset></urlset>"


def test_page_cache_round_trip(tmp_path):
    """A cached page is served from disk: the second fetch makes no request."""
    session = FakeSession({ROBOTS: robots(), PAGE: "<html>cached</html>"})
    client = PoliteClient(delay_s=0, cache_dir=tmp_path, session=session)
    assert client.fetch(PAGE).text == client.fetch(PAGE).text == "<html>cached</html>"
    assert session.calls.count(PAGE) == 1
    assert list(tmp_path.glob("x.ge/*.html.gz"))
