"""Price models."""

from . import rules
from ..models import Offer


class BaseModel:
    """Base class of all price models."""

    def __init__(self):
        self.version = 1

    def describe(self):
        return "base model v%d" % self.version


class PriceModel(BaseModel):
    """Predicts a base price for an item."""

    def __init__(self):
        super().__init__()
        self.factor = 1.1

    def predict(self, item):
        """Predict the offer price of an item."""
        features = self._features(item)
        return Offer(item=item, price=rules.region_adj(features["price"], item.region))

    def _features(self, item):
        return {"price": item.price * self.factor}
