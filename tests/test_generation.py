import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from generate_tree import card_colors, make_questions, primary_creature_face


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


if __name__ == "__main__":
    unittest.main()
