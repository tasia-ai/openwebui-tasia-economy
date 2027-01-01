import os
import tempfile
import unittest
from unittest.mock import patch

import tasia_units as units


class Denominations(unittest.TestCase):
    def setUp(self):
        private=self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ,TASIA_PRIVATE_DIR=private))

    def test_exact_conversions(self):
        self.assertEqual(units.conversion("0.000001 doritos in agi")[-1],"0.000000000001 Agi")
        self.assertEqual(units.conversion("100 bags in sheepies")[-1],"1 Sheepy")
        self.assertEqual(units.equivalent(99,units.DEFAULTS),"")
        self.assertIsNone(units.conversion("1 bag in kilograms"))

    def test_settings(self):
        before=units.catalog()
        changed=[dict(row) for row in before]
        changed[2].update(name="Coin",plural="Coins",value=1000)
        units.catalog(before,changed)
        self.assertEqual(units.conversion("1 agi in coins")[-1],"1,000 Coins")
        with self.assertRaises(ValueError):
            units.catalog(before,before)
        for i,edit in [(0,dict(value=10)),(1,dict(value=0)),(2,dict(value=100)),
                       (3,dict(name="Bag")),(1,dict(symbol="<script>"))]:
            invalid=[dict(row) for row in before]
            invalid[i].update(edit)
            with self.assertRaises(ValueError):
                units.catalog(changed,invalid)
        self.assertEqual(units.catalog(),changed)
