from importlib.metadata import entry_points

GROUP = "protolab.protocols.v1"


class StartupError(ValueError):
    """Only host-authored messages may cross the management boundary."""
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


def entries():
    return sorted(entry_points(group=GROUP), key=lambda ep: (ep.name, ep.dist.name))


def selected(protocol):
    matches = [ep for ep in entries() if ep.name == protocol]
    if not matches:
        raise StartupError("unknown_protocol", "run.protocol must name an installed protocol")
    if len(matches) > 1:
        providers = ", ".join(f"{ep.dist.name} {ep.dist.version}" for ep in matches)
        raise StartupError("duplicate_protocol_id", f"run.protocol is provided by {providers}")
    return matches[0]
