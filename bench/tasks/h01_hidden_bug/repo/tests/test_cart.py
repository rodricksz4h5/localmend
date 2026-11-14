from shop.cart import Cart

def test_total_with_code():
    c = Cart()
    c.add("bread", 2.0, 2, "food")
    c.add("pen", 10.0)
    assert c.total("SAVE10") == round((4 * 1.05 + 10 * 1.18) * 0.9, 2)
