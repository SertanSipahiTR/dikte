"""The figures two tellings of a text do not share.

A cleanup model that writes 3,75 where 3,60 was said hands back a sentence
that reads well and is wrong, and in a finance email nothing else would
notice. So the figures of the transcript and of its cleaned text are
compared, and a cleaned text that changed, dropped or added one is not used.

Figures written in digits are the authority. A number said in words only
vouches for a figure written in digits on the other side ("on iki buçuk"
for 12,5): Turkish has verbs and words that read as numbers ("yedi",
"altında", "ona"), and one that the cleanup rephrased must raise nothing.
"""

import re
from decimal import Decimal

UNITS = {"sıfır": 0, "bir": 1, "iki": 2, "üç": 3, "dört": 4, "beş": 5,
         "altı": 6, "yedi": 7, "sekiz": 8, "dokuz": 9}
TENS = {"on": 10, "yirmi": 20, "otuz": 30, "kırk": 40, "elli": 50,
        "altmış": 60, "yetmiş": 70, "seksen": 80, "doksan": 90}
SCALES = {"bin": 10 ** 3, "milyon": 10 ** 6, "milyar": 10 ** 9,
          "trilyon": 10 ** 12}
ORDINALS = {"birinci": 1, "ikinci": 2, "üçüncü": 3, "dördüncü": 4,
            "beşinci": 5, "altıncı": 6, "yedinci": 7, "sekizinci": 8,
            "dokuzuncu": 9, "onuncu": 10, "yirminci": 20, "otuzuncu": 30,
            "kırkıncı": 40, "ellinci": 50, "altmışıncı": 60,
            "yetmişinci": 70, "sekseninci": 80, "doksanıncı": 90,
            "yüzüncü": 100, "bininci": 1000}
# What Turkish puts after a number: "ikiye", "otuzda", "milyonluk", "yüzde".
SUFFIXES = frozenset(
    "a e ı i u ü ya ye yı yi yu yü da de ta te dan den tan ten ın in un ün "
    "nın nin nun nün la le yla yle lık lik luk lük lar ler sı si su sü "
    "ar er şar şer".split())

TOKEN = re.compile(r"\d+(?:[.,:]\d+)*|[^\W\d_]+|\S")
# A line's time stamp in a meeting or file transcript: where the line goes,
# not a figure anybody said.
STAMP = re.compile(r"\[\d{1,2}(?::\d{2}){1,2}\]")
SEPARATOR = re.compile(r"[.,:]")


def _lower(text):
    return text.replace("I", "ı").replace("İ", "i").lower()


def _kind(value):
    if value < 10:
        return "unit"
    if value < 100:
        return "tens"
    return "hundred" if value == 100 else "scale"


def _word(word):
    """(kind, value, ends) for a number word, or None.

    `ends` is a word that closes the number it is in: an ordinal, or one with
    a suffix after it ("yüzde on iki" is a percent sign and twelve, not 112).
    """
    for table in (UNITS, TENS, SCALES):
        if word in table:
            return _kind(table[word]), table[word], False
    if word == "yüz":
        return "hundred", 100, False
    if word == "buçuk":
        return "half", Decimal("0.5"), False
    if word == "virgül":
        return "point", 0, False
    if word in ORDINALS:
        return _kind(ORDINALS[word]), ORDINALS[word], True
    vocabulary = {**UNITS, **TENS, **SCALES, "yüz": 100}
    for stem in sorted(vocabulary, key=len, reverse=True):
        if word.startswith(stem) and word[len(stem):] in SUFFIXES:
            return _kind(vocabulary[stem]), vocabulary[stem], True
    return None


def _numbers(words):
    """The numbers in a run of number words, in the order they are said.

    A smaller part followed by one as large or larger starts a new number:
    "on dört otuz" is 14 and 30, the way a time is said.
    """
    out = []
    total = group = Decimal(0)
    last = None
    started = False

    def flush():
        nonlocal total, group, last, started
        if started:
            out.append(total + group)
        total = group = Decimal(0)
        last, started = None, False

    for kind, value in words:
        if kind == "unit":
            if last in ("unit", "half"):
                flush()
            group += value
        elif kind == "tens":
            if last in ("unit", "tens", "half"):
                flush()
            group += value
        elif kind == "hundred":
            if last in ("tens", "hundred", "half"):
                flush()
            group = (group or 1) * 100
        elif kind == "scale":
            total += (group or 1) * value
            group = Decimal(0)
        elif kind == "half":
            if not started:
                continue
            group += value
        last, started = kind, True
    flush()
    return out


def _spoken(phrase):
    """The numbers of one run of number words, "virgül" read as the point."""
    kinds = [kind for kind, _ in phrase]
    if "point" not in kinds:
        return _numbers(phrase)
    at = kinds.index("point")
    whole, fraction = _numbers(phrase[:at]), phrase[at + 1:]
    zeros = 0
    while zeros < len(fraction) and fraction[zeros] == ("unit", 0):
        zeros += 1
    digits = _numbers([word for word in fraction[zeros:] if word[0] != "point"])
    if whole and digits:
        whole[-1] += Decimal(f"0.{'0' * zeros}{int(digits[0])}")
        whole += digits[1:]
    return whole


def _written(token):
    """The ways a figure in digits can be read, each a tuple of numbers."""
    groups = SEPARATOR.split(token)
    marks = SEPARATOR.findall(token)
    if not marks:
        return [(Decimal(token),)]
    if marks[-1] == "," and marks.count(",") == 1 and all(
            len(group) == 3 for group in groups[1:-1]):
        return [(Decimal(f"{''.join(groups[:-1])}.{groups[-1]}"),)]
    if set(marks) <= {".", ":"}:
        if all(len(group) == 3 for group in groups[1:]):
            ways = [(Decimal("".join(groups)),)]
            if len(groups) == 2:
                ways.append((Decimal(f"{groups[0]}.{groups[1]}"),))
            return ways
        if len(groups) == 2:
            return [(Decimal(f"{groups[0]}.{groups[1]}"),),
                    (Decimal(groups[0]), Decimal(groups[1]))]
    return [tuple(Decimal(group) for group in groups)]


def _figures(text):
    """The figures written in digits, each (as written, ways to read it), and
    every number the text can vouch for."""
    written, vouched = [], set()
    tokens = TOKEN.findall(_lower(STAMP.sub(" ", text)))
    phrase = []

    def close():
        vouched.update(_spoken(phrase))
        phrase.clear()

    for index, token in enumerate(tokens):
        if token[0].isdigit():
            close()
            ways = _written(token)
            after = _word(tokens[index + 1]) if index + 1 < len(tokens) else None
            if after and after[0] == "scale":
                # "186,4 milyon" is 186.400.000 as well.
                ways += [(way[0] * after[1],) for way in ways if len(way) == 1]
            written.append((token, ways))
            for way in ways:
                vouched.update(way)
            continue
        word = _word(token) if token[0].isalpha() else None
        if word is None:
            close()
            continue
        phrase.append(word[:2])
        if word[2]:
            close()
    close()
    return written, vouched


def changed(raw, clean):
    """The figures `clean` has that `raw` does not, then the ones it lost,
    as they are written."""
    raw_written, raw_vouched = _figures(raw)
    clean_written, clean_vouched = _figures(clean)

    def unbacked(written, vouched):
        return [token for token, ways in written
                if not any(set(way) <= vouched for way in ways)]

    return unbacked(clean_written, raw_vouched) + unbacked(raw_written, clean_vouched)
