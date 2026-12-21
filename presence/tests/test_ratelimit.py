"""Tests for how the rate limiter identifies a client.

A client can send any ``X-Forwarded-For`` header it likes. Only the entries
that our own proxies add can be trusted, and each proxy adds its entry on
the right. So ``client_ip`` takes the entry ``PRESENCE_TRUSTED_PROXIES``
places from the right, and uses ``REMOTE_ADDR`` when there is no proxy (0)
or when the header has fewer entries than there are proxies.
"""
import pytest
from django.test import RequestFactory
from django.urls import reverse

from presence.ratelimit import client_ip


def _request(forwarded_for=None, remote_addr="10.0.0.1"):
    extra = {"REMOTE_ADDR": remote_addr}
    if forwarded_for is not None:
        extra["HTTP_X_FORWARDED_FOR"] = forwarded_for
    return RequestFactory().get("/", **extra)


class TestClientIp:
    def test_one_proxy_uses_the_entry_it_added(self, settings):
        settings.PRESENCE_TRUSTED_PROXIES = 1
        assert client_ip(_request("203.0.113.9")) == "203.0.113.9"

    def test_one_proxy_ignores_entries_the_client_forged(self, settings):
        settings.PRESENCE_TRUSTED_PROXIES = 1
        request = _request("198.51.100.1, 198.51.100.2, 203.0.113.9")
        assert client_ip(request) == "203.0.113.9"

    def test_two_proxies_use_the_second_entry_from_the_right(self, settings):
        settings.PRESENCE_TRUSTED_PROXIES = 2
        request = _request("198.51.100.1, 203.0.113.9, 10.1.0.5")
        assert client_ip(request) == "203.0.113.9"

    def test_entries_are_stripped_and_blanks_ignored(self, settings):
        settings.PRESENCE_TRUSTED_PROXIES = 1
        assert client_ip(_request(" 198.51.100.1 ,, 203.0.113.9 ,")) == "203.0.113.9"

    def test_too_few_entries_falls_back_to_remote_addr(self, settings):
        # Fewer entries than proxies means the request did not pass through
        # all of them, so no entry in the header can be trusted.
        settings.PRESENCE_TRUSTED_PROXIES = 2
        assert client_ip(_request("198.51.100.1")) == "10.0.0.1"

    def test_no_header_uses_remote_addr(self, settings):
        settings.PRESENCE_TRUSTED_PROXIES = 1
        assert client_ip(_request()) == "10.0.0.1"

    def test_zero_proxies_never_reads_the_header(self, settings):
        settings.PRESENCE_TRUSTED_PROXIES = 0
        assert client_ip(_request("203.0.113.9")) == "10.0.0.1"

    def test_unknown_when_there_is_no_address_at_all(self, settings):
        settings.PRESENCE_TRUSTED_PROXIES = 0
        assert client_ip(_request(remote_addr="")) == "unknown"


@pytest.mark.django_db
def test_forged_header_entries_do_not_avoid_the_login_throttle(
    client, django_user_model, settings
):
    # A client that changes a forged X-Forwarded-For entry on every attempt
    # still reaches the limit, because the proxy-added entry stays the same.
    from presence.views import LOGIN_FAIL_LIMIT

    settings.PRESENCE_TRUSTED_PROXIES = 1
    django_user_model.objects.create_user(username="staff", password="pw")
    for attempt in range(LOGIN_FAIL_LIMIT):
        client.post(
            reverse("login"),
            {"username": "staff", "password": "wrong"},
            HTTP_X_FORWARDED_FOR=f"198.51.100.{attempt}, 203.0.113.9",
        )

    blocked = client.post(
        reverse("login"),
        {"username": "staff", "password": "pw"},
        HTTP_X_FORWARDED_FOR="198.51.100.99, 203.0.113.9",
    )

    assert blocked.status_code == 429
