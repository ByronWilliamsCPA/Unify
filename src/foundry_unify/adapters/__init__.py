"""Adapters hold every bit of I/O: artifact storage and docling-serve.

No business logic lives here. Each adapter satisfies a ``Protocol``, so tests and
alternative deployments can swap it without inheritance.
"""
