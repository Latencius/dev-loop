import unittest

from price import subtotal


class PriceTests(unittest.TestCase):
    def test_single_item(self):
        self.assertEqual(subtotal(1200, 1), 1200)

    def test_three_items(self):
        self.assertEqual(subtotal(1200, 3), 3600)
