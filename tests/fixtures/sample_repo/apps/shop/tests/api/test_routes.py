from shop.api.routes import get_offer


def test_get_offer():
    offer = get_offer("pen", 3.0)
    assert offer.price > 0
