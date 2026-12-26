import unittest

from checkout import total


class CheckoutTests(unittest.TestCase):
    def test_shipping_is_added_once(self):
        self.assertEqual(total(1200, 3), 4100)
