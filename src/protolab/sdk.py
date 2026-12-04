"""Version 1 of the local datagram plugin contract."""
from dataclasses import dataclass
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Protocol
import asyncio
from contextvars import ContextVar

current_request: ContextVar[str | None] = ContextVar("protolab_request", default=None)

Address = tuple[str, int]


class DatagramSendError(OSError):
    """Local socket rejected this submission and its failure was recorded."""


@dataclass(frozen=True)
class Datagram:
    packet_id: int
    payload: bytes
    peer: Address
    local: Address


@dataclass(frozen=True)
class Decision:
    comment: str
    reply: bytes | None = None
    reply_comment: str = ""


class Plugin(Protocol):
    """One instance per run. Plugins own all mutable protocol state."""

    capabilities: dict

    async def receive(self, packet: Datagram) -> Decision: ...

    async def invoke(self, action: str, arguments: dict) -> dict: ...

    async def close(self) -> None: ...


@dataclass(frozen=True)
class Services:
    """Optional start(services) hook. Send only to an observed local peer."""
    emit: Callable[[str, dict], Awaitable[dict]]
    send: Callable[[Address, bytes, str], Awaitable[dict]]
    spawn: Callable[[Coroutine[Any, Any, Any]], asyncio.Task]
