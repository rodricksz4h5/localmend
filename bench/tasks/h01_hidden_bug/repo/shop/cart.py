from shop.prices import tax_rate
from shop.discount import apply_discount

class Cart:
    def __init__(self):
        self.items = []

    def add(self, name, price, qty=1, category="default"):
        self.items.append((name, price, qty, category))

    def subtotal(self):
        return sum(p * q for _, p, q, _ in self.items)

    def total(self, code=None):
        t = 0.0
        for _, p, q, c in self.items:
            t += p * q * (1 + tax_rate(c))
        return round(apply_discount(t, code), 2)
