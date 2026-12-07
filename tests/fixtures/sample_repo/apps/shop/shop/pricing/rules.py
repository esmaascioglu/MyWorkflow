"""Pricing rules applied to every offer."""

import math
from decimal import Decimal

import shop.utils as u

SEGMENT_FLOORS = {"retail": 5.0, "wholesale": 2.0}
REGION_FACTORS = {"eu": 1.0, "us": 1.05}


def apply_pricing_rules(price, segment, region):
    """Apply the segment floor, the region adjustment and rounding to a price."""

    def _round(value):
        return float(Decimal(str(value)).quantize(Decimal("0.01")))

    floor = _segment_floor(segment)
    price = u.clamp(price, floor, 10_000)
    price = region_adj(price, region)
    price = u.clamp(price, floor, 10_000)
    return _round(math.floor(price * 100) / 100)


def region_adj(price, region):
    """Adjust a price for the region of the buyer."""
    return price * REGION_FACTORS.get(region, 1.0)


def adjust_all(prices, regions):
    """Adjust many prices at once."""
    return list(map(region_adj, prices, regions))


def _segment_floor(segment):
    """Lowest allowed offer price for a customer segment."""
    return SEGMENT_FLOORS[segment]
