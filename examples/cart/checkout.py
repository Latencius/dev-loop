from price import subtotal
from shipping import shipping_cents


def total(unit_cents, quantity, express=False):
    return subtotal(unit_cents, quantity) + shipping_cents(express)
