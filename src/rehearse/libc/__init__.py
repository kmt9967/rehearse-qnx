"""Handlers for the libc and kernel calls a QNX program imports.

Importing this package fills ``rehearse.machine.REGISTRY``.
"""
from . import ipc, pthread, std, stdio, timers  # noqa: F401
from .std import DATA_OBJECTS  # noqa: F401
