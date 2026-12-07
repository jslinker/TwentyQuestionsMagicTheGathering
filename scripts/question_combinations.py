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
    if test.get("kind") == "property_group":
        field, mode = test["field"], test["mode"]
        if field == "keywords":
            actual = set(card.get("keywords", []))
        elif field in ("types", "subtypes"):
            # Reuse the existing structured type-line handling, including faces.
            from generate_tree import type_parts
            actual = type_parts(card)[field == "subtypes"]
        else:
            raise ValueError(f"Unknown property field: {field}")
        wanted = set(test["values"])
        if not wanted or mode not in ("and", "or"):
            raise ValueError(f"Invalid property group: {test}")
        return wanted <= actual if mode == "and" else bool(wanted & actual)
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


class PropertyGroups:
    """Bounded, pool-specific keyword/type combinations from existing metadata.

    This is a deterministic beam, not exhaustive combination enumeration. Only
    varying atoms participate; equivalent raw masks are merged before expansion.
    No new Oracle-text parsing or tagging is performed.
    """
    def __init__(self, cards, *, atom_limit=12, beam_width=8, max_terms=3):
        if min(atom_limit, beam_width) < 1 or max_terms < 2:
            raise ValueError("Property group limits must be positive, with at least two terms")
        from generate_tree import type_parts
        self.atom_limit, self.beam_width, self.max_terms = atom_limit, beam_width, max_terms
        self.atoms = {field: {} for field in ("keywords", "types", "subtypes")}
        for index, card in enumerate(cards):
            types, subtypes = type_parts(card)
            for field, values in (("keywords", card.get("keywords", [])),
                                  ("types", types), ("subtypes", subtypes)):
                for value in values:
                    self.atoms[field][value] = self.atoms[field].get(value, 0) | (1 << index)
        self.stats = {"pools": 0, "mask_combinations_tested": 0, "candidates_emitted": 0}

    @staticmethod
    def describe(field, mode, values):
        labels = {"keywords": "keywords", "types": "types/supertypes", "subtypes": "subtypes"}
        quantifier = "all" if mode == "and" else "at least one"
        text = f"Does it have {quantifier} of these {labels[field]}: {joined(list(values), mode)}?"
        return text, {"kind": "property_group", "field": field, "mode": mode, "values": list(values)}

    def candidates(self, mask):
        self.stats["pools"] += 1
        size = mask.bit_count()

        def rank(row):
            values, yes = row
            return (-min(yes.bit_count(), size - yes.bit_count()), len(values), values)

        for field, atoms in self.atoms.items():
            distinct = {}
            for value, bits in sorted(atoms.items()):
                yes = mask & bits
                if yes and yes != mask:
                    distinct.setdefault(yes, ((value,), yes))
            active = sorted(distinct.values(), key=rank)[:self.atom_limit]
            if len(active) < 2:
                continue
            atom_masks = set(distinct)
            for mode in ("and", "or"):
                layer = active
                retained = {}
                seen = set(atom_masks)
                for _ in range(2, self.max_terms + 1):
                    next_layer = {}
                    for values, bits in layer:
                        for (value,), atom in active:
                            if value in values:
                                continue
                            self.stats["mask_combinations_tested"] += 1
                            yes = bits & atom if mode == "and" else bits | atom
                            if not yes or yes == mask or yes in atom_masks:
                                continue
                            names = tuple(sorted((*values, value)))
                            old = next_layer.get(yes)
                            if old is None or names < old[0]:
                                next_layer[yes] = (names, yes)
                    layer = sorted((row for yes, row in next_layer.items() if yes not in seen), key=rank)[:self.beam_width]
                    if not layer:
                        break
                    for values, yes in layer:
                        seen.add(yes)
                        retained.setdefault(yes, (values, yes))
                for values, yes in sorted(retained.values(), key=rank)[:self.beam_width]:
                    self.stats["candidates_emitted"] += 1
                    text, test = self.describe(field, mode, values)
                    yield yes, text, test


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
