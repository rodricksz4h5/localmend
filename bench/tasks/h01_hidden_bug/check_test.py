from shop.cart import Cart
from shop.discount import apply_discount
def test_h():
    c = Cart(); c.add("bread", 2.0, 2, "food"); c.add("pen", 10.0)
    assert c.total("SAVE10") == round((4*1.05 + 10*1.18) * 0.9, 2)
    assert c.total("HALF") == round((4*1.05 + 10*1.18) * 0.5, 2)
    assert c.total("NOPE") == round(4*1.05 + 10*1.18, 2)
    assert apply_discount(100, None) == 100
