"""Token estimate used everywhere in EsWorkflow."""

import math


def tokens(text: str) -> int:
    """Estimated token count: ceil(len(text) / 4)."""
    return math.ceil(len(text) / 4)
