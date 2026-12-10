import httpx
import pytest

from parlamento_mcp import ar_site


def test_parliament_hosts_only():
    assert ar_site.is_parliament_url("https://app.parlamento.pt/webutils/docs/doc.pdf?path=x")
    assert ar_site.is_parliament_url("http://www.parlamento.pt/DAR/Paginas/DAR1Serie.aspx")
    assert not ar_site.is_parliament_url("https://parlamento.pt.evil.example/x")
    assert not ar_site.is_parliament_url("https://parlamento.pt@evil.example/x")
    assert not ar_site.is_parliament_url("http://169.254.169.254/latest/meta-data")


def test_redirect_away_from_parliament_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "app.parlamento.pt":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data"})
        return httpx.Response(200, text="secret")

    client = ar_site.http_client()
    client._transport = httpx.MockTransport(handler)
    with pytest.raises(ar_site.ForbiddenHost):
        client.get("https://app.parlamento.pt/webutils/docs/doc.pdf?path=x")


def test_oversized_download_is_refused(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 5000)

    original = ar_site.http_client

    def mocked_client():
        client = original()
        client._transport = httpx.MockTransport(handler)
        return client

    monkeypatch.setattr(ar_site, "http_client", mocked_client)
    with pytest.raises(ValueError, match="larger than"):
        ar_site.fetch_bytes("https://app.parlamento.pt/big.pdf", limit=1000)
    assert ar_site.fetch_bytes("https://app.parlamento.pt/small.pdf", limit=10000) == b"x" * 5000
