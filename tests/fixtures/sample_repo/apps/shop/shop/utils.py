"""Small helpers used across the shop."""

import functools
import importlib


def clamp(value, low, high):
    """Clamp a value into the range [low, high]."""
    return max(low, min(value, high))


def traced(func):
    """Decorator that marks a function as traced."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return func(*args, **kwargs)

    return wrapper


def load_plugin(name):
    """Load a plugin object by name."""
    module = importlib.import_module("shop.plugins")
    return getattr(module, name)()
