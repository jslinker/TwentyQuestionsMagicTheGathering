"""Rebuild V2 name tiebreakers while preserving all card-property branches."""
import json

from generate_tree import (ROOT, annotate_flavor, calculate_tree_metrics,
                           expand_name_fallbacks, load_semantic_questions,
                           make_questions, normal_deck_card_exclusion,
                           validate_card_routes, validate_tree)
from pipeline import BUILD_DIR, latest_tag_snapshot, package_site, write_json
from question_review import annotate_question_metadata


def collapse_name_tiebreakers(node):
    if node.get("phase") == "name":
        def names(current):
            if "card_name" in current:
                return [current["card_name"]] * current.get("record_count", 1)
            return names(current["yes"]) + names(current["no"])
        return {"remainingPossibleCardNames": names(node), "depth": node["depth"]}
    if "question" in node:
        return {**node, "yes": collapse_name_tiebreakers(node["yes"]),
                "no": collapse_name_tiebreakers(node["no"])}
    return dict(node)


def main():
    tree = json.loads((ROOT / "decision-tree-v2.json").read_text())
    metrics = json.loads((ROOT / "build-metrics-v2.json").read_text())
    semantic = collapse_name_tiebreakers(tree)
    metrics["semantic_phase"] = calculate_tree_metrics(semantic)
    tree, metrics["name_fallback"] = expand_name_fallbacks(semantic)
    annotate_question_metadata(tree, json.loads((ROOT/'config/semantic-questions.json').read_text())['questions'])
    annotate_flavor(tree)
    cards = json.loads((ROOT / "data/card-data.json").read_text())
    cards = [card for card in cards if normal_deck_card_exclusion(card) is None]
    snapshot = latest_tag_snapshot()
    questions, _ = load_semantic_questions(snapshot, ROOT / "config/semantic-questions.json")
    questions = make_questions(cards, questions, version="v2")
    validate_tree(tree, len(cards))
    validate_card_routes(cards, tree, questions)
    metrics.update(calculate_tree_metrics(tree))
    write_json(BUILD_DIR / "decision-tree-v2.json", tree)
    write_json(BUILD_DIR / "build-metrics-v2.json", metrics, indent=2)
    package_site(snapshot)


if __name__ == "__main__":
    main()
