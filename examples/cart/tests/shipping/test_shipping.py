import unittest

from shipping import shipping_cents


class ShippingTests(unittest.TestCase):
    def test_rates(self):
        self.assertEqual(shipping_cents(express=False), 500)
        self.assertEqual(shipping_cents(express=True), 900)
