"""What can go wrong on the adapter's side of the wire, named so a turn record can say which."""


class UnsupportedRequest(RuntimeError):
    """Claude Code asked for something the proxy could never carry (a schema-less tool, say)."""
