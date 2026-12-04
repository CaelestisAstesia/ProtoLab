from importlib.metadata import entry_points

GROUP = "protolab.protocols.v1"


def entries():
    return sorted(entry_points(group=GROUP), key=lambda ep: (ep.name, ep.dist.name))


def selected(protocol):
    matches = [ep for ep in entries() if ep.name == protocol]
    if len(matches) != 1:
        raise ValueError(f"expected one installed protocol named {protocol!r}, found {len(matches)}")
    return matches[0]
