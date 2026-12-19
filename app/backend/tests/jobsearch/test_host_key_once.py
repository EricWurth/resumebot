"""One host key: the registry, the added sites, bot checks and the Cloudflare marks read a host the same way."""
import pytest

from app.jobsearch.fetch import bot_checks, cloudflare
from app.sites import added, registry

CASES = [("Example.TEST", "example.test"), ("www.example.test", "example.test"), ("example.test.", "example.test"),
         ("WWW.Example.Test.", "example.test"), ("example.test", "example.test"), ("", ""), (None, "")]


@pytest.mark.parametrize(("host", "key"), CASES)
def test_every_host_key_reads_a_host_the_same_way(host, key):
    assert registry.key_of(host) == added.key_of(host) == key
    assert bot_checks._host(host) == cloudflare._host(host) == key


def test_the_two_marks_keep_their_own_length_cap():
    assert len(bot_checks._host("a" * 400)) == len(cloudflare._host("a" * 400)) == 300


def test_the_registrys_key_is_the_added_sites_key():
    assert registry.key_of is added.key_of
