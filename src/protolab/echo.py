"""External SDK example. A single active synthetic peer may receive control messages."""
import asyncio
import secrets
from protolab.sdk import Decision


class Echo:
    transports = ("udp", "tcp")
    capabilities = {
        "status": {"description": "Read the current fixture generation and label", "inputSchema": {"type": "object", "additionalProperties": False}},
        "fixture_message": {
            "description": "Send bytes back to the active echo fixture, optionally updating its label",
            "inputSchema": {
                "type": "object", "required": ["generation", "hex"], "additionalProperties": False,
                "properties": {
                    "generation": {"type": "string"}, "hex": {"type": "string", "maxLength": 131014},
                    "label": {"type": "string", "maxLength": 128},
                    "order": {"enum": ["before_send", "after_send"]},
                },
            },
        },
    }

    def __init__(self):
        self.count = 0
        self.peer = None
        self.generation = None
        self.label = ""
        self.lock = asyncio.Lock()

    async def start(self, services):
        self.services = services

    async def receive(self, packet):
        async with self.lock:
            self.count += 1
            if packet.peer != self.peer:
                self.peer = packet.peer
                self.generation = secrets.token_hex(12)
            return Decision(f"echo input {self.count}", packet.payload, "unchanged echo")

    async def invoke(self, action, arguments):
        async with self.lock:
            if action == "status" and not arguments:
                return {"received": self.count, "generation": self.generation, "label": self.label}
            if action != "fixture_message" or not self.peer or arguments.get("generation") != self.generation:
                raise ValueError("unknown action or expired fixture")
            if set(arguments) - {"generation", "hex", "label", "order"}:
                raise ValueError("unknown field")
            raw = arguments.get("hex")
            label = arguments.get("label")
            order = arguments.get("order", "after_send")
            if (not isinstance(raw, str) or len(raw) > 131014 or
                    label is not None and (not isinstance(label, str) or len(label) > 128) or
                    order not in ("before_send", "after_send")):
                raise ValueError("invalid fixture message")
            data = bytes.fromhex(raw)
            if label is not None and order == "before_send":
                await self.set_label(label)
            sent = await self.services.send(self.peer, data, "manual synthetic echo fixture")
            if label is not None and order == "after_send":
                await self.set_label(label)
            return {"packet": sent["packet"], "label": self.label}

    async def set_label(self, label):
        self.label = label
        await self.services.emit("label_changed", {"label": label})

    async def disconnected(self, peer):
        async with self.lock:
            if self.peer == peer:
                self.peer = self.generation = None

    async def close(self):
        self.peer = None


def create(options, directory):
    if options:
        raise ValueError("echo accepts no options")
    return Echo()
