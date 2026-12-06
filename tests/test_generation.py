import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from generate_tree import (card_colors, make_questions, primary_creature_face,
                           mana_and_activation_features, build_tree,
                           power_toughness_changes, make_power_toughness_change_questions)


class FrontFaceRoutingTests(unittest.TestCase):
    def setUp(self):
        self.back_creature = {
            "name": "Noncreature front // Creature back",
            "type_line": "Artifact // Creature — Spirit",
            "cmc": 3,
            "card_faces": [
                {"type_line": "Artifact", "colors": []},
                {"type_line": "Creature — Spirit", "power": "1", "toughness": "2", "colors": ["G"]},
            ],
        }

    def test_v2_never_uses_a_back_creature_when_front_is_not_a_creature(self):
        self.assertIsNone(primary_creature_face(self.back_creature, "v2"))
        questions = dict((text, predicate) for predicate, text in make_questions([self.back_creature], version="v2"))
        self.assertFalse(questions["Does its front creature face have power 1?"](self.back_creature))
        self.assertFalse(questions["Does its front creature face have toughness 2?"](self.back_creature))

    def test_v1_keeps_its_original_back_creature_behavior(self):
        self.assertEqual(primary_creature_face(self.back_creature, "v1")["power"], "1")
        questions = dict((text, predicate) for predicate, text in make_questions([self.back_creature], version="v1"))
        self.assertTrue(questions["Does its front creature face have power 1?"](self.back_creature))

    def test_v2_uses_front_creature_power_even_if_back_differs(self):
        card = {**self.back_creature, "card_faces": [
            {"type_line": "Creature — Human", "power": "2", "toughness": "1", "colors": ["U"]},
            self.back_creature["card_faces"][1],
        ]}
        self.assertEqual(primary_creature_face(card, "v2")["power"], "2")

    def test_v2_card_color_uses_front_face_and_v1_keeps_combined_colors(self):
        self.assertEqual(card_colors(self.back_creature, "v2"), set())
        self.assertEqual(card_colors(self.back_creature, "v1"), {"G"})


class ManaAndActivationTests(unittest.TestCase):
    def features(self, text, **fields):
        return mana_and_activation_features({"oracle_text": text, **fields})

    def test_output_is_gross_and_not_the_activation_cost(self):
        f = self.features("{2}, {T}: Add three mana of any one color.", produced_mana=list("WUBRG"))
        self.assertEqual(f["amounts"], {3})
        self.assertEqual(f["fixed_costs"], {2})
        self.assertTrue(f["any_color"])
        self.assertTrue(f["mana_cost"])
        self.assertTrue(f["tap_cost"])

    def test_choices_are_not_summed_and_variable_output_is_not_fixed(self):
        self.assertEqual(self.features("{T}: Add {G}, {W}, or {U}.")["amounts"], {1})
        self.assertEqual(self.features("{T}: Add {R}{G}.")["amounts"], {2})
        self.assertEqual(self.features("{T}: Add {C}{C} for each artifact you control.")["amounts"], set())
        self.assertEqual(self.features("{T}: Add {C}, plus an additional {C} for each counter on this land.")["amounts"], set())
        self.assertEqual(self.features("Add {R}{R}, then add {R} for each card named Rite of Flame in each graveyard.")["amounts"], {2})
        f = self.features("{T}: Add {C}.\n{2}, {T}: Add an amount of mana equal to your devotion.")
        self.assertEqual(f["amounts"], {1})
        self.assertTrue(f["variable_output"])

    def test_commander_any_type_and_mana_cost_are_separate(self):
        f = self.features("{T}: Add one mana of any color in your commander's color identity.", produced_mana=list("WUBRG"))
        self.assertTrue(f["commander"])
        self.assertTrue(f["any_color"])
        self.assertFalse(f["mana_cost"])
        self.assertEqual(f["fixed_costs"], {0})
        self.assertEqual(f["produced"], set("WUBRG"))
        reflected = self.features("{T}: Add one mana of any type that a land you control could produce.", produced_mana=list("WUBRG"))
        self.assertTrue(reflected["any_type"])
        self.assertIn("C", reflected["produced"])
        self.assertNotIn("C", f["produced"])
        self.assertFalse(self.features("Pay {G}: Draw a card.")["produced"])

    def test_nonmana_costs_variable_costs_and_cost_effect_boundary(self):
        f = self.features('{2}{G}, {T}, Pay 1 life, Discard a card, Sacrifice this artifact: Add {R}{R}.')
        self.assertEqual(f["fixed_costs"], {3})
        self.assertTrue(all(f[k] for k in ("tap_cost", "life_cost", "discard_cost", "sacrifice_cost")))
        self.assertFalse(self.features("{T}: Add {G}.")["mana_cost"])
        self.assertFalse(self.features("{0}: Return this land to its owner's hand.")["mana_cost"])
        self.assertEqual(self.features("{0}: Return this land to its owner's hand.")["fixed_costs"], {0})
        for cost in ("{X}", "{W/P}", "{2/W}"):
            f = self.features(cost + ": Add {G}.")
            self.assertTrue(f["mana_cost"])
            self.assertEqual(f["fixed_costs"], set())
        self.assertEqual(self.features("{W/U}: Draw a card.")["fixed_costs"], {1})
        self.assertEqual(self.features("Cycling {2} ({2}, Discard this card: Draw a card.)")["fixed_costs"], {2})
        self.assertEqual(self.features("Equip {2} ({2}: Attach to target creature you control.)")["fixed_costs"], {2})

    def test_colon_counts_cover_faces_reminders_and_granted_abilities(self):
        f = mana_and_activation_features({"card_faces": [
            {"oracle_text": 'Creatures you control have "{T}: Add {G}."'},
            {"oracle_text": "Cycling {2} ({2}, Discard this card: Draw a card.)\n{1}: Untap this creature."},
        ]})
        self.assertEqual(f["colon_count"], 3)
        self.assertEqual(self.features("Equip {2}")["colon_count"], 0)
        self.assertEqual(self.features("({T}: Add {G}.)")["colon_count"], 1)

    def test_new_questions_only_extend_v2(self):
        cards = [{"oracle_text": "{T}: Add {G}.", "produced_mana": ["G"]}]
        v1 = {q for _, q in make_questions(cards, version="v1")}
        v2 = {q for _, q in make_questions(cards, version="v2")}
        self.assertGreater(len(v2), len(v1))
        self.assertNotIn("Can it add green mana?", v1)
        self.assertIn("Can it add green mana?", v2)

    def test_a_question_can_be_reused_on_sibling_branches(self):
        cards = [{"name": name, "a": a, "b": b} for name, a, b in
                 [("A", True, True), ("B", True, False), ("C", False, True), ("D", False, False)]]
        tree, _, _ = build_tree(cards, [(lambda c: c["a"], "A?"), (lambda c: c["b"], "B?")])
        self.assertEqual(tree["question"], "A?")
        self.assertEqual(tree["yes"]["question"], "B?")
        self.assertEqual(tree["no"]["question"], "B?")


class PowerToughnessChangeTests(unittest.TestCase):
    def changes(self, text, **fields):
        return power_toughness_changes({"oracle_text": text, **fields})

    def test_counters_tokens_base_stats_and_printed_stats_are_excluded(self):
        for text in (
            "Put a +1/+1 counter on target creature.",
            "Create a 2/2 green Bear creature token.",
            "Target creature has base power and toughness 3/3 until end of turn.",
            "Target creature gets a +1/+1 counter.",
            "Target creature gets +1/+1 counters.",
        ):
            self.assertEqual(self.changes(text, power="2", toughness="2"), set(), text)

    def test_alternatives_and_separate_changes_are_not_added_together(self):
        card = {"oracle_text": "Target creature gets +3/+0 until end of turn.\nTarget creature gets +0/+3 until end of turn."}
        self.assertEqual(power_toughness_changes(card), {(3, 0), (0, 3)})
        predicates = {q: fn for fn, q in make_power_toughness_change_questions()}
        self.assertFalse(predicates["Does it give +3/+3?"](card))
        self.assertTrue(predicates["Does one of its effects change only power?"](card))
        self.assertTrue(predicates["Does one of its effects change only toughness?"](card))
        self.assertEqual(self.changes("Choose one —\n• Target creature gets +2/+2.\n• Target creature gets -1/-1."), {(2, 2), (-1, -1)})

    def test_variable_negative_and_multiple_face_changes(self):
        card = {"card_faces": [{"oracle_text": "Target creature gets +X/+0."},
                                {"oracle_text": "Creatures your opponents control get −2/−1."}]}
        self.assertEqual(power_toughness_changes(card), {("+X", 0), (-2, -1)})
        predicates = {q: fn for fn, q in make_power_toughness_change_questions()}
        self.assertTrue(predicates["Does a power or toughness change use X, Y, or Z?"](card))
        self.assertTrue(predicates["Does it give -2 power?"](card))
        self.assertFalse(predicates["Does it give +2 power?"](card))

    def test_amounts_use_written_units_and_full_numbers(self):
        self.assertEqual(self.changes("This creature gets +1/+1 for each other creature you control."), {(1, 1)})
        self.assertEqual(self.changes("Equipped creature gets +10/+10."), {(10, 10)})
        self.assertEqual(self.changes("This creature gets -0.5/-0.5."), {(-0.5, -0.5)})

    def test_new_questions_are_unique_and_v2_only(self):
        card = {"oracle_text": "Target creature gets +2/+2 until end of turn."}
        questions = make_power_toughness_change_questions()
        self.assertEqual(len(questions), 40)
        self.assertEqual(len({q for _, q in questions}), 40)
        v1 = {q for _, q in make_questions([card], version="v1")}
        v2 = {q for _, q in make_questions([card], version="v2")}
        self.assertNotIn("Does it give +2/+2?", v1)
        self.assertIn("Does it give +2/+2?", v2)


if __name__ == "__main__":
    unittest.main()
