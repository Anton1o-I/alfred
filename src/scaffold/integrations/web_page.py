"""Downloads a public web page someone linked, without letting the link reach
anything on the home network."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx

_MAX_BYTES = 5_000_000
_MAX_REDIRECTS = 5
_TIMEOUT_SECONDS = 15
_TOTAL_SECONDS = 30
_PORTS = {"http": 80, "https": 443}
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; recipe-import)",
    "Accept": "text/html,application/xhtml+xml",
}


class PageError(Exception):
    """The page can't be read. The message is fit to show the user."""


async def _public_address(host: str, port: int) -> str:
    """Resolve a host, refusing it if any of its addresses isn't public."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise PageError("That web address doesn't exist.") from None
    addresses = [str(info[4][0]) for info in found]
    if not addresses or not all(_is_public(a) for a in addresses):
        raise PageError("That address is on a private network, so I won't open it.")
    return addresses[0]


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_global and not ip.is_multicast


async def _get(client: httpx.AsyncClient, url: str) -> httpx.Response:
    parts = urlsplit(url)
    try:
        port = parts.port or _PORTS.get(parts.scheme, 0)
    except ValueError:
        port = 0
    if not parts.hostname or _PORTS.get(parts.scheme) != port:
        raise PageError("I can only open ordinary web links.")
    address = await _public_address(parts.hostname, port)
    # Connect to the address that was checked. Looking the name up again could
    # give a different one.
    pinned = httpx.URL(url).copy_with(host=address, username=None, password=None)
    request = client.build_request(
        "GET", pinned, headers={"Host": parts.hostname},
        extensions={"sni_hostname": parts.hostname},
    )  # fmt: skip
    return await client.send(request, stream=True)


async def _read(response: httpx.Response) -> str:
    if response.status_code != httpx.codes.OK:
        raise PageError(f"The site didn't give me the page (error {response.status_code}).")
    if "html" not in response.headers.get("content-type", "html"):
        raise PageError("That link isn't a web page.")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > _MAX_BYTES:
            raise PageError("That page is too big to read.")
    return body.decode(response.charset_encoding or "utf-8", errors="replace")


async def fetch_page(url: str, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """The page's HTML, or a PageError. Every redirect gets the same checks."""
    try:
        # trust_env off: a proxy from the environment would skip the address check.
        async with (
            asyncio.timeout(_TOTAL_SECONDS),
            httpx.AsyncClient(
                timeout=_TIMEOUT_SECONDS, headers=_HEADERS, transport=transport, trust_env=False
            ) as client,
        ):
            for _ in range(_MAX_REDIRECTS + 1):
                response = await _get(client, url)
                try:
                    if not response.has_redirect_location:
                        return await _read(response)
                    url = urljoin(url, response.headers["location"])
                finally:
                    await response.aclose()
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError):
        raise PageError("The page didn't load.") from None
    raise PageError("That link redirects too many times.")
