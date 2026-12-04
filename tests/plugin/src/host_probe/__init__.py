"""Synthetic third-party distribution used by the host compatibility suite."""
from protolab.sdk import Decision


class Probe:
    capabilities = {"count": {"description": "Read packet count", "inputSchema": {"type": "object"}}}

    def __init__(self, prefix):
        self.prefix = prefix.encode()
        self.count = 0

    async def start(self, services):
        await services.emit("probe_started", {})

    async def receive(self, packet):
        self.count += 1
        return Decision("probe input", self.prefix + packet.payload)

    async def invoke(self, action, arguments):
        if action != "count" or arguments:
            raise ValueError("invalid action")
        return {"count": self.count}

    async def close(self):
        pass


def create(options, directory):
    return Probe(options["prefix"])
