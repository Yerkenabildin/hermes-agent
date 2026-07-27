"""Borrow the real python-telegram-bot inside a suite conftest has mocked.

``tests/gateway/conftest.py`` installs a MagicMock ``telegram`` package at
collection time so adapter imports work without the SDK. That is the right
default, but a handful of suites assert on real SDK behaviour — how
``BotCommand`` serializes ``api_kwargs``, what survives ``Message.de_json`` —
and a MagicMock answers every such question with another MagicMock.

Use :func:`real_telegram` around those assertions. It swaps the stand-in out and
restores it afterwards, so running the whole gateway suite in a single pytest
process leaves every other module seeing exactly what it saw before.

Adapter code imports ``telegram`` names inside the functions that need them, so
the swap is visible to production code called within the context.
"""

import sys
from contextlib import contextmanager
from importlib.machinery import PathFinder


def _telegram_module_names():
    return [n for n in list(sys.modules) if n == "telegram" or n.startswith("telegram.")]


def real_telegram_installed() -> bool:
    """Whether the real SDK is importable, ignoring anything in sys.modules."""
    spec = PathFinder.find_spec("telegram")
    return spec is not None and spec.origin is not None


@contextmanager
def real_telegram():
    """Make ``import telegram`` resolve to the real SDK for the duration."""
    saved = {name: sys.modules[name] for name in _telegram_module_names()}
    for name, module in saved.items():
        if not hasattr(module, "__file__"):
            del sys.modules[name]
    try:
        import telegram

        yield telegram
    finally:
        for name in _telegram_module_names():
            del sys.modules[name]
        sys.modules.update(saved)
