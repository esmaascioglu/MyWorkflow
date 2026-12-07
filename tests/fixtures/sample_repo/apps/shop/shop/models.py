"""Domain models of the shop."""

from dataclasses import dataclass


class Item:
    """An item for sale."""

    def __init__(self, name, price, segment="retail", region="eu"):
        self.name = name
        self.price = price
        self.segment = segment
        self.region = region


@dataclass
class Offer:
    """A priced offer for one item."""

    item: Item
    price: float
