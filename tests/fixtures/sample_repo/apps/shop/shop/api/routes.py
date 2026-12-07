"""HTTP routes of the shop."""

from shop.models import Offer, Item
from shop.pricing.model import PriceModel
from shop.pricing.rules import apply_pricing_rules
from shop.utils import traced


@traced
def get_offer(name, price, segment="retail", region="eu"):
    """Return the offer for one item."""
    item = Item(name, price, segment, region)
    m = PriceModel()
    base = m.predict(item)
    final = apply_pricing_rules(base.price, segment, region)
    return Offer(item=item, price=final)


def health():
    """Liveness check."""
    return {"status": "ok"}
