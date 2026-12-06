"""Readable mana/color identity combinations and compact mana-value groups."""
import itertools
import re


COLORS = (("W", "white"), ("U", "blue"), ("B", "black"), ("R", "red"), ("G", "green"))


def value_label(value):
    return str(int(value)) if float(value).is_integer() else str(value)


def joined(items, conjunction="or"):
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} {conjunction} {items[1]}"
    return ", ".join(items[:-1]) + f", {conjunction} {items[-1]}"


def mana_group_question(values):
    labels = [value_label(v) for v in sorted(values)]
    if len(labels) == 1:
        return f"Is its mana value exactly {labels[0]}?"
    return f"Is its mana value {joined(labels)}?"


def evaluate_card_test(card, test):
    if test.get("kind") == "mana_value_in":
        return card.get("cmc") in test["values"]
    raise ValueError(f"Unknown card test: {test}")


def cost_color_sets(card):
    """Colors shown by mana symbols, keeping each face/half separate."""
    costs = [card.get("mana_cost", "")]
    costs.extend(face.get("mana_cost", "") for face in card.get("card_faces", []))
    result = []
    for cost in costs:
        for half in cost.split(" // "):
            symbols = re.findall(r"\{([^}]+)\}", half)
            result.append(frozenset(c for symbol in symbols for c in symbol.split("/") if c in "WUBRG" and len(c) == 1))
    return result


def make_combination_questions(cards):
    questions = []
    values = sorted({c["cmc"] for c in cards if c.get("cmc") is not None})
    for pair in itertools.combinations(values, 2):
        questions.append((lambda c, pair=pair: c.get("cmc") in pair, mana_group_question(pair)))
    for parity, label in ((1, "odd"), (0, "even")):
        questions.append((lambda c, parity=parity: c.get("cmc") is not None and float(c["cmc"]).is_integer() and int(c["cmc"]) % 2 == parity,
                          f"Is its mana value {label}?"))
    cache = {}

    def colors(card):
        key = id(card)
        if key not in cache:
            cache[key] = (card, cost_color_sets(card))
        return cache[key][1]

    for size in range(1, 6):
        for group in itertools.combinations(COLORS, size):
            wanted = frozenset(symbol for symbol, _ in group)
            names = [name for _, name in group]
            questions.extend([
                (lambda c, wanted=wanted: any(wanted <= face for face in colors(c)),
                 f"Does its mana cost include {joined(names, 'and')}?"),
                (lambda c, wanted=wanted: any(wanted == face for face in colors(c)),
                 f"Does its mana cost contain {joined(names, 'and')}, with no other colors?"),
            ])
            if size > 1:
                questions.append((lambda c, wanted=wanted: any(wanted & face for face in colors(c)),
                                  f"Does its mana cost include {joined(names, 'or')}?"))
                questions.extend([
                    (lambda c, wanted=wanted: wanted <= set(c.get("color_identity", [])),
                     f"Does its color identity include {joined(names, 'and')}?"),
                    (lambda c, wanted=wanted: bool(wanted & set(c.get("color_identity", []))),
                     f"Does its color identity include {joined(names, 'or')}?"),
                ])
    return questions


class ManaValueGroups:
    """Enumerate every distinct value-group split of a pool, without a giant pool.

    Complement groups describe the same yes/no partition and are visited once.
    Gray-code updates change one value bin at a time. Text is created only for
    candidates actually retained by the search.
    """
    def __init__(self, cards):
        self.bins = {}
        for index, card in enumerate(cards):
            value = card.get("cmc")
            if value is not None:
                self.bins[value] = self.bins.get(value, 0) | (1 << index)
        self.bins = sorted(self.bins.items())
        if self.bins and any(card.get('cmc') is None for card in cards):
            raise ValueError('Every card needs a mana value to enumerate every mana-value partition.')

    def partitions(self, mask):
        active = [(v, bits & mask) for v, bits in self.bins if bits & mask]
        if len(active) < 2:
            return
        values = tuple(v for v, _ in active)
        bits = [b for _, b in active]
        yes = bits[0]
        previous = 0
        for index in range(1 << (len(active) - 1)):
            gray = index ^ (index >> 1)
            if index:
                changed = gray ^ previous
                yes ^= bits[changed.bit_length()]
            previous = gray
            if yes != mask:
                selected = (gray << 1) | 1
                if selected.bit_count() > len(active)/2:
                    yield mask^yes,values,selected^((1 << len(active))-1)
                else:
                    yield yes,values,selected

    @staticmethod
    def describe(values, selected):
        yes = [v for i, v in enumerate(values) if selected & (1 << i)]
        return mana_group_question(yes), {"kind": "mana_value_in", "values": yes}
