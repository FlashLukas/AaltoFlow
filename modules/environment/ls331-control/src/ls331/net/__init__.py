"""Networking: expose the Lake Shore 331 brain as a ZeroMQ service, a matching client,
and the `describe` manifest. REP for commands, PUB for status/events, on the
module's own ports (5643/5644) so it runs next to every other service.
"""
