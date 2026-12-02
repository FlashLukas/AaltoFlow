"""Networking: expose the modulator as a ZeroMQ service, and a matching client.

The suite's shape -- REP for commands, PUB for status/events -- on this
module's own default ports (5639/5640), so it runs side by side with every
other service and a coordinator can drive them together.
"""
