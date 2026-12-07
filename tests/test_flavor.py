import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from generate_tree import annotate_flavor


def leaf(size=1):
    return {"card_name": "Example", "record_count": size}


def split(yes, no, **extra):
    return {"question": "Example?", "yes": yes, "no": no, **extra}


class FlavorTests(unittest.TestCase):
    def test_crossing_multiple_thresholds_uses_smallest(self):
        tree = split(split(leaf(3), leaf(3)), leaf(20000))
        annotate_flavor(tree)
        self.assertEqual(tree["yes"]["flavor"]["threshold"], 10)
        self.assertNotIn("flavor", tree["yes"]["yes"])
        self.assertNotIn("flavor", tree)

    def test_weak_split_and_name_entry(self):
        for child, kind in [(split(leaf(1), leaf(19)), "difficult"),
                            (split(leaf(10), leaf(10), phase="name"), "name")]:
            tree = split(child, leaf(20))
            annotate_flavor(tree)
            self.assertEqual(child["flavor"]["kind"], kind)

    def test_balanced_questions_do_not_get_hesitation(self):
        tree = split(split(leaf(10), leaf(10)), leaf(20))
        annotate_flavor(tree)
        self.assertNotIn("flavor", tree["yes"])

    def test_reannotation_is_deterministic_and_removes_stale_beats(self):
        tree = split(split(leaf(1), leaf(19)), leaf(20))
        annotate_flavor(tree)
        previous = copy.deepcopy(tree)
        annotate_flavor(tree)
        self.assertEqual(tree, previous)
        tree["yes"]["yes"]["record_count"] = 10
        tree["yes"]["no"]["record_count"] = 10
        annotate_flavor(tree)
        self.assertNotIn("flavor", tree["yes"])

    def test_routes_and_record_counts_are_unchanged(self):
        tree = split(split(leaf(1), leaf(19)), leaf(200))
        original = copy.deepcopy(tree)
        annotate_flavor(tree)

        def strip(node):
            node.pop("flavor", None)
            if "question" in node:
                strip(node["yes"])
                strip(node["no"])
        strip(tree)
        self.assertEqual(tree, original)
