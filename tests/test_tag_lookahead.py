import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from experiment_tag_lookahead import interaction


class LookaheadInteractionTests(unittest.TestCase):
    def test_common_search_improvement_does_not_inflate_tag_value(self):
        self.assertEqual(interaction(10,9,8,7),0)

    def test_extra_tag_specific_improvement_is_positive(self):
        self.assertEqual(interaction(10,9,8,6),1)

    def test_larger_control_gain_reduces_relative_tag_value(self):
        self.assertEqual(interaction(10,8,8,7),-1)

    def test_weighted_average_interactions_keep_fractional_values(self):
        self.assertAlmostEqual(interaction(5.4,5.2,5.1,4.7),0.2)


if __name__=='__main__':unittest.main()
