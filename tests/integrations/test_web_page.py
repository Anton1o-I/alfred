"""Links can't be used to reach the home network, directly or by redirect."""

from __future__ import annotations

import asyncio
import socket

import httpx
import pytest

from scaffold.integrations import web_page
from scaffold.integrations.web_page import PageError, fetch_page

PUBLIC = "93.184.216.34"
HOSTS = {"good.test": PUBLIC, "inside.test": "192.168.1.1", "loop.test": "127.0.0.1"}


@pytest.fixture(autouse=True)
def _dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def getaddrinfo(_loop: object, host: str, port: int, **_: object) -> list:
        try:
            socket.inet_pton(socket.AF_INET6 if ":" in host else socket.AF_INET, host)
            address = host
        except OSError:
            if host not in HOSTS:
                raise socket.gaierror from None
            address = HOSTS[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", getaddrinfo)


def _serve(*responses: httpx.Response) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    queue = list(responses)

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return queue.pop(0)

    return httpx.MockTransport(handle), seen


async def test_connects_to_the_address_that_was_checked() -> None:
    transport, seen = _serve(httpx.Response(200, html="<p>hi</p>"))
    assert await fetch_page("https://good.test/a?b=1", transport) == "<p>hi</p>"
    assert seen[0].url == f"https://{PUBLIC}/a?b=1"
    assert seen[0].headers["host"] == "good.test"
    assert seen[0].extensions["sni_hostname"] == "good.test"


@pytest.mark.parametrize(
    "url",
    [
        "http://inside.test/", "http://loop.test/", "http://10.0.0.5/", "http://[::1]/",
        "http://169.254.169.254/latest/meta-data", "http://[::ffff:192.168.1.1]/",
        "http://100.100.1.1/",
    ],
)  # fmt: skip
async def test_private_addresses_are_never_requested(url: str) -> None:
    transport, seen = _serve()
    with pytest.raises(PageError, match="private network"):
        await fetch_page(url, transport)
    assert seen == []


@pytest.mark.parametrize("url", ["http://good.test:8080/", "ftp://good.test/", "https:///x"])
async def test_only_ordinary_web_links(url: str) -> None:
    with pytest.raises(PageError, match="ordinary web links"):
        await fetch_page(url, _serve()[0])


async def test_a_redirect_inside_is_refused() -> None:
    transport, seen = _serve(httpx.Response(302, headers={"location": "http://inside.test/"}))
    with pytest.raises(PageError, match="private network"):
        await fetch_page("https://good.test/", transport)
    assert len(seen) == 1


async def test_redirects_are_followed_but_not_forever() -> None:
    hop = httpx.Response(301, headers={"location": "/next"})
    transport, seen = _serve(hop, httpx.Response(200, html="done"))
    assert await fetch_page("https://good.test/", transport) == "done"
    assert seen[1].url.path == "/next"
    hops = [httpx.Response(301, headers={"location": "/next"}) for _ in range(9)]
    with pytest.raises(PageError, match="too many times"):
        await fetch_page("https://good.test/", _serve(*hops)[0])


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(403), "error 403"),
        (httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"}),
         "isn't a web page"),
        (httpx.Response(200, html="x" * 200), "too big"),
    ],
)  # fmt: skip
async def test_unusable_pages(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response, message: str
) -> None:
    monkeypatch.setattr(web_page, "_MAX_BYTES", 100)
    with pytest.raises(PageError, match=message):
        await fetch_page("https://good.test/", _serve(response)[0])


async def test_unknown_host() -> None:
    with pytest.raises(PageError, match="doesn't exist"):
        await fetch_page("https://nowhere.test/", _serve()[0])
