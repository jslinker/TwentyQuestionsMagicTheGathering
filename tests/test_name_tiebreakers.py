import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from generate_tree import (evaluate_name_test, expand_name_fallbacks,
                           name_prefix_test, validate_card_routes)
from rebuild_name_tiebreakers import collapse_name_tiebreakers


class NameTiebreakerTests(unittest.TestCase):
    def build(self, names):
        tree, _ = expand_name_fallbacks({"remainingPossibleCardNames": names, "depth": 0})
        validate_card_routes([{"name": name} for name in names], tree, [])
        return tree

    def test_prefixes_split_shared_openings_and_shorter_names(self):
        for names in (["Black Cat", "Black Rat"], ["Fire", "Fireball"],
                      ["Alpha", "Beta", "Gamma", "Delta"], ["Æther", "Ætherling"]):
            with self.subTest(names=names):
                test, text = name_prefix_test(names)
                answers = [evaluate_name_test(name, test) for name in names]
                self.assertIn(True, answers)
                self.assertIn(False, answers)
                self.assertTrue(text.startswith("Does its name start with"))
                self.build(names)

    def test_prefix_is_case_insensitive(self):
        self.assertTrue(evaluate_name_test("Black Lotus", {"kind": "starts_with", "prefixes": ["bl"]}))

    def test_combination_boolean_semantics(self):
        parts = [{"kind": "apostrophe"}, {"kind": "hyphen"}]
        for name, both, either in [("Bob's-Cat", True, True), ("Bob's", False, True),
                                   ("Black-Cat", False, True), ("Cat", False, False)]:
            for mode, expected in [("and", both), ("or", either)]:
                with self.subTest(name=name, mode=mode):
                    self.assertEqual(evaluate_name_test(name, {
                        "kind": "combination", "mode": mode, "tests": parts}), expected)

    def test_combination_is_used_for_a_better_split(self):
        names = ["Bob's", "Cat's", "Dog-Fox", "Pig-Ram", "Hen", "Yak", "Cow", "Bee"]
        tree = self.build(names)
        self.assertEqual(tree["name_test"]["kind"], "combination")
        self.assertEqual(tree["name_test"]["mode"], "or")
        self.assertEqual(sum(evaluate_name_test(name, tree["name_test"]) for name in names), 4)
        self.assertIn(" or ", tree["question"])

    def test_equally_good_single_condition_stays_preferred(self):
        tree = self.build(["Bob's", "Cat's", "Hen", "Yak"])
        self.assertEqual(tree["name_test"]["kind"], "apostrophe")

    def test_even_a_weak_name_shape_split_precedes_prefixes(self):
        names = ["Bob's", "Cat", "Dog", "Fox", "Pig", "Ram", "Yak", "Hen"]
        tree = self.build(names)
        self.assertEqual(tree["name_test"]["kind"], "apostrophe")
        self.assertEqual(tree["no"]["name_test"]["kind"], "starts_with")

    def test_rebuild_preserves_property_branches_and_duplicate_records(self):
        names = ["Black Cat", "Black Rat", "Black Rat"]
        original = {"question": "Property?", "depth": 0,
                    "yes": self.build(names), "no": {"card_name": "Other", "depth": 1}}
        collapsed = collapse_name_tiebreakers(original)
        self.assertEqual(collapsed["question"], "Property?")
        self.assertEqual(collapsed["no"], original["no"])
        self.assertCountEqual(collapsed["yes"]["remainingPossibleCardNames"], names)
