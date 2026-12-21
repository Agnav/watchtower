import ipaddress
from typing import Any
from urllib.parse import urlsplit

import httpcore

MOCK_TOOLS_HOST = "mock-tools"
MOCK_TOOLS_PORT = 8081


class ToolDestinationError(ValueError):
    """Raised when a registered tool URL violates the outbound policy."""


def validate_tool_url(url: str, *, local_demo: bool) -> None:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as error:
        raise ToolDestinationError("Tool URL has an invalid host or port") from error

    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ToolDestinationError("Tool URL must have a hostname and no embedded credentials")
    if parsed.fragment:
        raise ToolDestinationError("Tool URL must not contain a fragment")
    if parsed.scheme == "https":
        return
    if (
        local_demo
        and parsed.scheme == "http"
        and parsed.hostname.lower() == MOCK_TOOLS_HOST
        and port == MOCK_TOOLS_PORT
    ):
        return
    raise ToolDestinationError("Tool URL must use HTTPS")


def peer_is_allowed(
    host: str,
    port: int,
    peer_address: object,
    *,
    local_demo: bool,
) -> bool:
    if not isinstance(peer_address, tuple) or not peer_address:
        return False
    try:
        peer_ip = ipaddress.ip_address(str(peer_address[0]).split("%", maxsplit=1)[0])
    except ValueError:
        return False

    if (
        peer_ip.is_global
        and not peer_ip.is_multicast
        and not peer_ip.is_reserved
        and not peer_ip.is_unspecified
        and not peer_ip.is_loopback
        and not peer_ip.is_link_local
    ):
        return True
    return (
        local_demo
        and host.lower() == MOCK_TOOLS_HOST
        and port == MOCK_TOOLS_PORT
        and peer_ip.is_private
        and not peer_ip.is_multicast
        and not peer_ip.is_unspecified
        and not peer_ip.is_link_local
        and not peer_ip.is_loopback
    )


class GuardedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Reject non-public socket peers except the exact local mock service."""

    def __init__(self, *, local_demo: bool) -> None:
        self.local_demo = local_demo
        self.backend: Any = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await self.backend.connect_tcp(
            host,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        peer_address = stream.get_extra_info("server_addr")
        if not peer_is_allowed(
            host,
            port,
            peer_address,
            local_demo=self.local_demo,
        ):
            await stream.aclose()
            raise httpcore.ConnectError("Tool destination resolved to a non-public IP address")
        return stream

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("Unix socket tool destinations are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self.backend.sleep(seconds)
