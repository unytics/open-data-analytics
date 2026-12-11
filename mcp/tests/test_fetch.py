"""The guards of the downloads: https only, public addresses only (SSRF), redirections checked, sizes bounded."""

import pytest

from oda_mcp.fetch import FetchError, check_url, extension_of, is_public


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
    "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:169.254.169.254", "224.0.0.1", "240.0.0.1",
])
def test_private_and_reserved_addresses_are_not_public(address):
    assert not is_public(address)


@pytest.mark.parametrize("address", ["93.184.216.34", "8.8.8.8", "2606:4700::6810:84e5"])
def test_public_addresses(address):
    assert is_public(address)


@pytest.mark.parametrize("url, message", [
    ("http://example.com/a.csv", "Only https"),
    ("file:///etc/passwd", "Only https"),
    ("s3://bucket/key", "Only https"),
    ("/etc/passwd", "Only https"),
    ("https://user:pw@example.com/a.csv", "user name"),
    ("https://example.com:8443/a.csv", "port"),
    ("https://localhost/a.csv", "not a public"),
    ("https://metadata.google.internal/computeMetadata/v1/", "not a public"),
    ("https://169.254.169.254/latest/meta-data/", "private"),
    ("https://[::1]/a.csv", "private"),
    ("https://10.0.0.8/a.csv", "private"),
])
def test_refused_urls(url, message):
    with pytest.raises(FetchError, match=message):
        check_url(url, resolver=lambda host, port: ["93.184.216.34"])


def test_a_host_that_resolves_to_a_private_address_is_refused():
    with pytest.raises(FetchError, match="private"):
        check_url("https://internal.example.com/a.csv", resolver=lambda host, port: ["93.184.216.34", "10.0.0.5"])


def test_the_connection_goes_to_the_address_that_was_checked(settings, net):
    net.dns["data.example.org"] = ["203.0.113.7"]  # TEST-NET-3 is not global: refused
    with pytest.raises(FetchError, match="private or reserved"):
        net.fetcher(settings).fetch("https://data.example.org/a.csv")
    net.dns["data.example.org"] = ["93.184.216.34"]
    net.pages[("GET", "https://data.example.org/a.csv")] = (200, {"Content-Length": "4"}, b"a\n1\n")
    fetched = net.fetcher(settings).fetch("https://data.example.org/a.csv")
    assert fetched.path.read_bytes() == b"a\n1\n"
    assert all(address == "93.184.216.34" for _, _, address, _ in net.requests)


@pytest.mark.parametrize("location", [
    "http://example.org/a.csv",                       # not https
    "https://169.254.169.254/latest/meta-data/",       # metadata
    "https://rebind.example.org/a.csv",                # resolves to a private address
    "https://[::ffff:10.0.0.1]/a.csv",
])
def test_redirections_to_private_addresses_are_refused(settings, net, location):
    net.dns["rebind.example.org"] = ["192.168.0.10"]
    net.pages[("GET", "https://public.example.org/a.csv")] = (302, {"Location": location}, b"")
    with pytest.raises(FetchError):
        net.fetcher(settings).fetch("https://public.example.org/a.csv")
    assert not any("169.254" in url or "192.168" in address for _, url, address, _ in net.requests)


def test_redirections_are_followed_and_bounded(settings, net):
    net.pages[("GET", "https://a.example.org/x.csv")] = (301, {"Location": "/y.csv"}, b"")
    net.pages[("GET", "https://a.example.org/y.csv")] = (200, {}, b"a\n2\n")
    assert net.fetcher(settings).fetch("https://a.example.org/x.csv").path.read_bytes() == b"a\n2\n"
    net.pages[("GET", "https://loop.example.org/x")] = (302, {"Location": "https://loop.example.org/x"}, b"")
    with pytest.raises(FetchError, match="redirections"):
        net.fetcher(settings).fetch("https://loop.example.org/x")


def test_a_file_announced_too_big_is_refused_before_reading(settings, net):
    net.pages[("HEAD", "https://big.example.org/a.csv")] = (200, {"Content-Length": str(300_000_000)}, b"")
    with pytest.raises(FetchError, match="more than 200 MB"):
        net.fetcher(settings).fetch("https://big.example.org/a.csv")
    assert [method for method, *_ in net.requests] == ["HEAD"]


def test_a_file_bigger_than_announced_is_cut(settings, net):
    net.pages[("GET", "https://liar.example.org/a.csv")] = (200, {}, b"x" * 5000)
    with pytest.raises(FetchError, match="larger than"):
        net.fetcher(settings, max_bytes=3000).fetch("https://liar.example.org/a.csv")
    assert not list((settings.cache_dir / "downloads").glob("*"))


def test_errors_and_compressed_answers_are_refused(settings, net):
    net.pages[("GET", "https://e.example.org/missing.csv")] = (404, {}, b"")
    with pytest.raises(FetchError, match="404"):
        net.fetcher(settings).fetch("https://e.example.org/missing.csv")
    net.pages[("GET", "https://e.example.org/gz.csv")] = (200, {"Content-Encoding": "gzip"}, b"\x1f\x8b")
    with pytest.raises(FetchError, match="Content-Encoding"):
        net.fetcher(settings).fetch("https://e.example.org/gz.csv")


def test_the_cache_answers_a_second_time(settings, net):
    net.pages[("GET", "https://c.example.org/a.csv")] = (200, {}, b"a\n1\n")
    fetcher = net.fetcher(settings)
    fetcher.fetch("https://c.example.org/a.csv")
    count = len(net.requests)
    fetcher.fetch("https://c.example.org/a.csv")
    assert len(net.requests) == count


def test_extension_of_the_local_copy():
    assert extension_of("https://x.org/a.csv.gz") == ".csv.gz"
    assert extension_of("https://x.org/export?format=csv") == ""
    assert extension_of("https://x.org/export", "parquet") == ".parquet"
