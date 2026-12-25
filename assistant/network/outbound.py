"""Restrict production inference and discovery to the resolved public peer."""

import asyncio
import ipaddress
import socket
from contextlib import nullcontext

import httpx
import httpx2

from assistant import AssistantError
from assistant.inspection import traces as inspector
from assistant.models.endpoints import DEFAULT_LLM_PROTOCOL
from assistant.models.settings import UserSettings, service


def public_ip(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and (
        ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96")
    ):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


async def resolve(url):
    if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
        raise AssistantError("请填写不带账号和参数的公网 HTTPS 地址")
    try:
        records = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(
                url.host, url.port or 443, type=socket.SOCK_STREAM
            ),
            5,
        )
    except (OSError, TimeoutError):
        raise AssistantError("无法解析服务地址") from None
    addresses = [record[4][0] for record in records]
    if not addresses or not all(map(public_ip, addresses)):
        raise AssistantError("仅允许公网 HTTPS 地址")
    return next((a for a in addresses if ":" not in a), addresses[0])


class _PinnedTransport:
    def __init__(self):
        super().__init__(trust_env=False, limits=self.http.Limits(max_keepalive_connections=0))

    allow_query = False

    async def handle_async_request(self, request):
        url = request.url
        peer = await resolve(url.copy_with(query=None) if self.allow_query else url)
        # Connect to the inspected IP, preserving the original Host header and TLS identity.
        direct = self.http.Request(
            request.method,
            url.copy_with(host=peer),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": url.raw_host.decode()},
        )
        result = await super().handle_async_request(direct)
        if result.is_redirect:
            await result.aclose()
            raise self.http.RequestError("服务地址不允许重定向", request=request)
        return result


class PublicTransport(_PinnedTransport, httpx.AsyncHTTPTransport):
    http = httpx


class FeedTransport(PublicTransport):
    allow_query = True


class MessagesTransport(_PinnedTransport, httpx2.AsyncHTTPTransport):
    http = httpx2


def chat_http(settings):
    protocol = (
        (service("LLM", saved=settings).get("LLM_PROTOCOL") or DEFAULT_LLM_PROTOCOL).strip().lower()
    )
    if protocol in ("openai-completions", "openai-responses"):
        if isinstance(settings, UserSettings):
            return httpx.AsyncClient(
                transport=PublicTransport(),
                trust_env=False,
                timeout=70,
                follow_redirects=False,
                event_hooks={"request": [inspector.wire]},
            )
        return httpx.AsyncClient(
            timeout=70,
            follow_redirects=False,
            event_hooks={"request": [inspector.wire]},
        )
    if isinstance(settings, UserSettings):
        return httpx2.AsyncClient(
            transport=MessagesTransport(),
            trust_env=False,
            timeout=70,
            event_hooks={"request": [inspector.wire]},
        )
    if inspector.current.get():
        return httpx2.AsyncClient(timeout=70, event_hooks={"request": [inspector.wire]})
    return nullcontext()
