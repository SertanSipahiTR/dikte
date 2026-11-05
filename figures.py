"""The figures two tellings of a text do not share.

A cleanup model that writes 3,75 where 3,60 was said hands back a sentence
that reads well and is wrong, and in a finance email nothing else would
notice. So the figures of the transcript and of its cleaned text are
compared, and a cleaned text that changed, dropped, added or swapped one is
not used.

Figures written in digits are the authority. A number said in words mostly
only vouches for a figure written in digits on the other side ("on iki
buçuk" for 12,5): Turkish has verbs and words that read as numbers ("yedi",
"altında", "onun"), and one that the cleanup rephrased must raise nothing.
A said number is held to account only where it cannot be anything else:
two or more number words, one after "yüzde", or one before a unit such as
"gün" or "lira".

Both texts become a row of figures, each with the ways it can be read, and
the two rows are lined up in order (see _unbacked); a figure of one row that
lines up with nothing in the other is what changed.
"""

import re
from collections import Counter
from decimal import Decimal
from itertools import accumulate

HALF = Decimal("0.5")
UNITS = {"sıfır": 0, "bir": 1, "iki": 2, "üç": 3, "dört": 4, "dörd": 4,
         "beş": 5, "altı": 6, "yedi": 7, "sekiz": 8, "dokuz": 9}
TENS = {"on": 10, "yirmi": 20, "otuz": 30, "kırk": 40, "elli": 50,
        "altmış": 60, "yetmiş": 70, "seksen": 80, "doksan": 90}
SCALES = {"bin": 10 ** 3, "milyon": 10 ** 6, "milyar": 10 ** 9,
          "trilyon": 10 ** 12}
ORDINALS = {"ilk": 1, "birinci": 1, "ikinci": 2, "üçüncü": 3, "dördüncü": 4,
            "beşinci": 5, "altıncı": 6, "yedinci": 7, "sekizinci": 8,
            "dokuzuncu": 9, "onuncu": 10, "yirminci": 20, "otuzuncu": 30,
            "kırkıncı": 40, "ellinci": 50, "altmışıncı": 60,
            "yetmişinci": 70, "sekseninci": 80, "doksanıncı": 90,
            "yüzüncü": 100, "bininci": 1000}
MONTHS = {"ocak": 1, "şubat": 2, "mart": 3, "nisan": 4, "mayıs": 5,
          "haziran": 6, "temmuz": 7, "ağustos": 8, "eylül": 9, "ekim": 10,
          "kasım": 11, "aralık": 12}
# English, for a dictation in it: the words alone, as for Turkish.
EN_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9}
EN_TENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
           "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
           "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
           "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
           "ninety": 90}
EN_SCALES = {"thousand": 10 ** 3, "million": 10 ** 6, "billion": 10 ** 9,
             "trillion": 10 ** 12}
# Words that go on inside a number: "one hundred and twenty", "forty-two".
JOINERS = frozenset({"and", "-"})
# What marks the number after it as a share: "yüzde on iki" is 12, said.
MARKERS = frozenset({"yüzde", "binde"})

# Readings that line up only with their own kind: a pair said in the other
# order with one written with a slash ("yirmi dört yedi", 7/24), a share said
# with a percent ("dörtte bir", %25). Read as plain figures they would back
# two written ones swapped (2/3 for 3/2), or a bare 25.
SWAPPED, PERCENT = "/", "%"
CURRENCIES = frozenset({"lira", "tl", "₺", "dolar", "euro", "avro", "$", "€"})
# A said number before one of these is a quantity, not a turn of phrase.
QUANTITIES = CURRENCIES | {"kuruş", "gün", "hafta", "ay", "yıl", "sene",
                           "saat", "dakika", "adet", "tane", "koli", "palet",
                           "kişi", "kilo", "ton", "litre", "metre", "puan",
                           "percent", "dollar", "dollars", "euros", "pounds",
                           "days", "weeks", "months", "years", "hours",
                           "minutes", "people", "boxes", "pallets", "units",
                           "pieces", "tons", "kilos"}

# The endings Turkish strings after a number, any number of them in a row:
# "on beşinde" (beş-i-n-de), "yirmi dörtlü", "altıdaki", "dörde".
_ENDINGS = (
    "a e ı i u ü ya ye yı yi yu yü da de ta te dan den tan ten ın in un ün "
    "nın nin nun nün la le yla yle lık lik luk lük lı li lu lü lar ler "
    "sı si su sü ar er şar şer ki n ca ce ça çe dır dir dur dür tır tir "
    "tur tür dı di du dü tı ti tu tü m ım im um üm mız miz muz müz").split()
SUFFIX = re.compile("(?:" + "|".join(sorted(_ENDINGS, key=len, reverse=True))
                    + ")+")

TOKEN = re.compile(r"\d+(?:[.,:]\d+)*|[^\W\d_]+|\S")
DIGITS = re.compile(r"\d+(?:[.,:]\d+)*")
# A line's time stamp in a meeting or file transcript, and the speaker's
# label after it: where the line goes and whose voice it is ("Karşı taraf
# 2"), not a figure anybody said. A label is a few words and the voice's
# number; a file transcript has stamps and no labels, and a line of it that
# says "toplam 250 koli:" keeps its figure.
_NAME = r"[^\W\d_](?:[^\W\d_]|[.'’()-])*"
STAMP = re.compile(r"(?m)^[ \t]*\[\d{1,2}(?::\d{2}){1,2}\]"
                   rf"(?:[ \t]*{_NAME}(?:[ \t]+{_NAME}){{0,4}}(?:[ \t]+\d{{1,2}})?:(?!\d))?")
SEPARATOR = re.compile(r"[.,:]")
# A line that starts "1." or "2)": the number of a list, when the lines go
# 1, 2, 3 in turn.
LIST_MARK = re.compile(r"(?m)^[ \t]*(\d{1,2})[.)](?=[ \t])")

# How many figures in a row may stand for one figure on the other side:
# "15 Kasım 2026" for 15.11.2026, "1, 2, 3" for 1,2,3.
RUN = 6
# How big the table lining two rows up may grow: 2,000 figures a side is
# about a second and 30 MB. Past it the figures are counted instead.
CELLS = 4_000_000


def _kind(value):
    if value < 10:
        return "unit"
    if value < 100:
        return "tens"
    return "hundred" if value == 100 else "scale"


_STEMS = {**{word: (_kind(value), value)
             for table in (UNITS, TENS, SCALES, EN_UNITS, EN_TENS, EN_SCALES)
             for word, value in table.items()},
          "yüz": ("hundred", 100), "hundred": ("hundred", 100),
          "yarım": ("unit", HALF),
          "çeyrek": ("unit", Decimal("0.25")),
          "buçuk": ("half", HALF),
          **{word: ("ordinal", value) for word, value in ORDINALS.items()},
          **{word: ("month", value) for word, value in MONTHS.items()}}
_BY_LENGTH = sorted(_STEMS, key=len, reverse=True)


def _lower(text):
    return text.replace("I", "ı").replace("İ", "i").lower()


def _stem(word):
    """(stem, ending) when `word` is a stem with nothing or endings after it."""
    for stem in _BY_LENGTH:
        if word.startswith(stem):
            ending = word[len(stem):]
            if not ending or SUFFIX.fullmatch(ending):
                return stem, ending
    return None, None


def _word(word):
    """(kind, value, ends, alone) for a number word, or None.

    `ends` is a word that closes the number it is in: an ordinal, or one with
    an ending after it ("yüzde on iki" is a percent sign and twelve, not 112).
    `alone` is a word no number goes on through: a month, and "on" with an
    ending, which is far more often "onu", "ona" and "onlar" than ten.
    """
    if word in MARKERS:
        return "marker", None, True, True
    if word in ("virgül", "nokta", "point"):
        return "point", 0, False, False
    stem, ending = _stem(word)
    if stem is None:
        return None
    kind, value = _STEMS[stem]
    if kind == "month":
        return "month", value, True, True
    if kind == "ordinal":
        return _kind(value), value, True, False
    if stem == "on" and ending:
        return "tens", value, True, True
    return kind, value, bool(ending), False


def _compound(word):
    """The number words of one written together ("beşyüz", "onbeşinde"),
    each (kind, value, ends), when they make a single number; or None."""
    parts = []
    while word:
        for stem in _BY_LENGTH:
            kind, value = _STEMS[stem]
            if word.startswith(stem) and kind in ("unit", "tens", "hundred", "scale"):
                word = word[len(stem):]
                ends = bool(word) and bool(SUFFIX.fullmatch(word))
                parts.append((kind, value, ends))
                if ends:
                    word = ""
                break
        else:
            return None
    if len(parts) < 2 or len(_numbers(parts)) != 1:
        return None
    return parts


def _numbers(words):
    """The numbers in a run of number words, in the order they are said, each
    (value, its first word, its last word).

    A smaller part followed by one as large or larger starts a new number:
    "on dört otuz" is 14 and 30, the way a time is said, and "iki yüz üç
    yüz" and "bin iki bin" are a range, 200 and 300, 1000 and 2000.
    """
    out = []
    total = group = Decimal(0)
    last = start = scale = begun = None

    def flush(end):
        nonlocal total, group, last, start, scale, begun
        if start is not None:
            out.append((total + group, start, end))
        total = group = Decimal(0)
        last = start = scale = begun = None

    for at, (kind, value, *_) in enumerate(words):
        if kind == "unit":
            if last in ("unit", "half"):
                flush(at - 1)
            group += value
        elif kind == "tens":
            if last in ("unit", "tens", "half"):
                flush(at - 1)
            group += value
        elif kind == "hundred":
            if last in ("tens", "hundred", "half"):
                flush(at - 1)
            elif last == "unit" and group >= 100:
                unit = words[at - 1][1]
                out.append((total + group - unit, start, at - 2))
                total, group, start, scale, begun = Decimal(0), unit, at - 1, None, at - 1
            group = (group or 1) * 100
        elif kind == "scale":
            if scale is not None and value >= scale:
                if begun is None:
                    flush(at - 1)
                else:
                    out.append((total, start, begun - 1))
                    total, start = Decimal(0), begun
            total += (group or 1) * value
            group = Decimal(0)
            scale, begun = value, None
        elif kind == "half":
            if start is None:
                continue
            if last == "scale":
                total += scale * HALF  # "bin buçuk" is 1500
            else:
                group += HALF
        if start is None:
            start = at
        if begun is None and kind in ("unit", "tens", "hundred"):
            begun = at  # where the part a scale word will take starts
        last = kind
    flush(len(words) - 1)
    return out


def _spoken(phrase):
    """_numbers, with "virgül" (or "nokta") read as the decimal point, and a
    scale word after the decimals taking all of it: "bir virgül beş milyon"
    is 1.500.000."""
    kinds = [word[0] for word in phrase]
    if "point" not in kinds:
        return _numbers(phrase)
    at = kinds.index("point")
    if "point" in kinds[at + 1:]:
        # "on virgül yirmi virgül otuz": a list said with its commas.
        second = at + 1 + kinds[at + 1:].index("point")
        return _spoken(phrase[:second]) + [
            (value, first + second + 1, last + second + 1)
            for value, first, last in _spoken(phrase[second + 1:])]
    whole = _numbers(phrase[:at])
    fraction = phrase[at + 1:]
    scaled = next((index for index, word in enumerate(fraction)
                   if word[0] == "scale"), None)
    if scaled is not None:
        fraction = fraction[:scaled]
    if not whole or not fraction:
        return whole
    if all(kind == "unit" and value == int(value) for kind, value, *_ in fraction):
        # "sıfır virgül iki beş" is 0,25: the digits one by one.
        digits, end, rest = ("".join(str(int(word[1])) for word in fraction),
                             at + len(fraction), [])
    else:
        zeros = 0
        while zeros < len(fraction) and fraction[zeros][:2] == ("unit", 0):
            zeros += 1
        parts = _numbers(fraction[zeros:])
        if not parts or parts[0][0] != int(parts[0][0]):
            return whole
        digits = "0" * zeros + str(int(parts[0][0]))
        end = at + 1 + zeros + parts[0][2]
        rest = [(value, at + 1 + zeros + first, at + 1 + zeros + last)
                for value, first, last in parts[1:]]
    value, first, _ = whole[-1]
    value += Decimal(f"0.{digits}")
    if scaled is not None and not rest and end == at + scaled:
        value *= phrase[at + 1 + scaled][1]
        end += 1
        rest = [(more, at + 2 + scaled + one, at + 2 + scaled + two)
                for more, one, two in _numbers(phrase[at + 2 + scaled:])]
    whole[-1] = (value, first, end)
    return whole + rest


def _written(token):
    """The ways a figure in digits can be read, each a tuple of numbers."""
    groups = SEPARATOR.split(token)
    marks = SEPARATOR.findall(token)
    if not marks:
        if len(token) > 1 and token[0] == "0":
            # 0532 is not 532; 05 may be 5
            ways = [(Decimal(0), Decimal(token))]
            return ways + [(Decimal(token),)] if len(token) == 2 else ways
        return [(Decimal(token),)]
    thousands = all(len(group) == 3 for group in groups[1:-1])
    if set(marks) == {"."}:
        if len(groups[-1]) == 3 and thousands:
            return [(Decimal("".join(groups)),)]  # 3.500, 1.250.000
        if len(groups) == 2:  # 3.75, or 14.30 for a time
            return [(Decimal(f"{groups[0]}.{groups[1]}"),),
                    (Decimal(groups[0]), Decimal(groups[1]))]
    if marks == [":"] and groups[1] == "00":  # 09:00 is nine o'clock
        return [(Decimal(groups[0]), Decimal(0)), (Decimal(groups[0]),)]
    if marks[-1] == "," and set(marks[:-1]) <= {"."} and thousands:
        return [(Decimal(f"{''.join(groups[:-1])}.{groups[-1]}"),)]  # 1.250,50
    if set(marks) == {","} and len(groups[-1]) == 3 and thousands:
        return [(Decimal("".join(groups)),)]  # 1,250,000 as English writes it
    if marks[-1] == "." and set(marks[:-1]) == {","} and thousands:
        return [(Decimal(f"{''.join(groups[:-1])}.{groups[-1]}"),)]  # 1,250.50
    ways = [tuple(Decimal(group) for group in groups)]  # 15.11.2026, 14:30
    if set(marks) == {"."} and len(groups) == 3 and len(groups[2]) == 4:
        ways.append(ways[0][::-1])  # 05.11.2026 is 2026-11-05
    return ways


class Unit:
    """One figure: as written, the ways to read it - each (numbers, how many
    figures from here it covers) - and the tokens it came from."""

    __slots__ = ("text", "readings", "written", "firm", "first", "last",
                 "phrase", "scale")

    def __init__(self, text, readings, written, first, last, phrase=None,
                 scale=None):
        self.text, self.readings, self.written = text, readings, written
        self.first, self.last, self.phrase, self.scale = first, last, phrase, scale
        self.firm = False

    @property
    def value(self):
        numbers = self.readings[0][0]
        return numbers[0] if len(numbers) == 1 else None


def _scale(tokens, at):
    if at < len(tokens):
        if tokens[at] == "k":
            return 1000  # 150K
        word = _word(tokens[at])
        if word and word[0] == "scale":
            return word[1]
    return None


def _digits(tokens, at, units):
    """The figure in digits at `at`, with the scale words after it ("12
    milyon 500 bin" is one figure); where the next token starts."""
    ways = _written(tokens[at])
    half = _word(tokens[at + 1]) if at + 1 < len(tokens) and tokens[at + 1][0].isalpha() \
        else None
    if half and half[0] == "half" and tokens[at].isdigit():
        # "2 buçuk ton" is 2,5, "3 buçuk milyon" 3.500.000, "2 buçukta" 2.30
        value, end = Decimal(tokens[at]) + HALF, at + 1
        scale = None if half[2] else _scale(tokens, at + 2)
        if scale:
            value, end = value * scale, at + 2
        readings = [((value,), 1)]
        if not scale and value < 24:
            readings.append(((value - HALF, Decimal(30)), 1))
        units.append(Unit(" ".join(tokens[at:end + 1]), readings, True, at, end,
                          scale=scale))
        return end + 1
    scale = _scale(tokens, at + 1)
    single = [way[0] for way in ways if len(way) == 1]
    if scale is None or not single:
        units.append(Unit(tokens[at], [(way, 1) for way in ways], True, at, at))
        return at + 1
    total, end = single[0] * scale, at + 1
    while end + 2 < len(tokens) and DIGITS.fullmatch(tokens[end + 1]):
        more = [way[0] for way in _written(tokens[end + 1]) if len(way) == 1]
        after = _scale(tokens, end + 2)
        if not more or after is None or after >= scale:
            break
        total, scale, end = total + more[0] * after, after, end + 2
    units.append(Unit(" ".join(tokens[at:end + 1]), [((total,), 1)], True,
                      at, end, scale=scale))
    return end + 1


def _unlisted(text):
    """`text` without the numbers of a numbered list: lines that start 1.,
    2., 3. in turn are a list the cleanup laid out, not figures anybody
    said. A line that starts "3." on its own is a figure ("3. çeyrekte")."""
    runs, run = [], []
    for mark in LIST_MARK.finditer(text):
        number = int(mark.group(1))
        if number == len(run) + 1:
            run.append(mark)
        else:
            runs.append(run)
            run = [mark] if number == 1 else []
    runs.append(run)
    for start, end in sorted((mark.span(1) for run in runs if len(run) > 1
                              for mark in run), reverse=True):
        text = text[:start] + " " * (end - start) + text[end:]
    return text


def _units(text):
    """The figures of `text` in order, said or written."""
    tokens = TOKEN.findall(_lower(_unlisted(STAMP.sub(" ", text))))
    units, phrase = [], []
    marked = -2
    phrases = 0

    def close():
        nonlocal phrases
        if not phrase:
            return
        phrases += 1
        numbers = _spoken(phrase)
        for number, (value, first, last) in enumerate(numbers):
            start, end = phrase[first][2], phrase[last][2]
            readings = [((value,), 1)]
            if value % 1 == HALF and value < 24:
                readings.append(((Decimal(int(value)), Decimal(30)), 1))  # 14.30
            after = numbers[number + 1] if number + 1 < len(numbers) else None
            if after and after[1] == last + 1 and value < 100 and value % 1 == 0 \
                    and phrase[after[2]][0] in ("hundred", "scale") \
                    and after[0] > value * phrase[after[2]][1]:
                # "dört beş yüz" is four or five hundred
                readings.append(((value * phrase[after[2]][1],), 1))
            unit = Unit(" ".join(tokens[start:end + 1]), readings, False,
                        start, end, phrase=phrases)
            unit.firm = last > first or (number == 0 and start == marked + 1)
            units.append(unit)
        phrase.clear()

    at = 0
    while at < len(tokens):
        token = tokens[at]
        if DIGITS.fullmatch(token):
            close()
            at = _digits(tokens, at, units)
            continue
        word = _word(token) if token[0].isalpha() else None
        parts = _compound(token) if word is None and token[0].isalpha() else None
        if parts:
            for kind, value, ends in parts:
                phrase.append((kind, Decimal(value), at))
            if parts[-1][2]:
                close()
        elif word is None:
            following = (_word(tokens[at + 1])
                         if at + 1 < len(tokens) and tokens[at + 1][0].isalpha() else None)
            if not (token in JOINERS and phrase and following
                    and following[0] in ("unit", "tens", "hundred", "scale")):
                close()
        elif word[0] == "marker":
            close()
            marked = at
        elif word[0] == "month":
            close()
            units.append(Unit(token, [((Decimal(word[1]),), 1)], False, at, at))
        else:
            if word[3]:
                close()
            phrase.append((word[0], Decimal(word[1]), at))
            if word[2]:
                close()
        at += 1
    close()
    return _joined(units, tokens)


def _quantity(word):
    return any(word == unit or (word.startswith(unit)
                                and SUFFIX.fullmatch(word[len(unit):]))
               for unit in QUANTITIES)


def _digit_runs(units):
    """The figures that are one of three or more groups of digits in a row,
    the way a phone number is written ("0532 123 45 67")."""
    grouped, run = set(), []
    for unit in units + [None]:
        if unit is not None and unit.written and unit.text.isdigit() \
                and run and unit.first == run[-1].last + 1:
            run.append(unit)
            continue
        if len(run) > 2:
            grouped.update(map(id, run))
        run = [unit] if unit is not None and unit.written and unit.text.isdigit() else []
    return grouped


def _joined(units, tokens):
    """The ways two figures in a row read as one, a said repeat dropped, and
    which said numbers are firm."""
    grouped = _digit_runs(units)
    kept = []
    for unit in units:
        before = kept[-1] if kept else None
        between = tokens[before.last + 1:unit.first] if before else []
        if before and before.text == unit.text and not between:
            continue  # "3,60 3,60", "on iki on iki": said twice, meant once
        if before and before.value is not None and unit.value is not None:
            first, second = before.value, unit.value
            cents = second == int(second) and 1 <= second <= 99
            if between in ([","], ["virgül"]) and before.written and unit.written \
                    and before.text.isdigit() and unit.text.isdigit():
                before.readings.append(((Decimal(f"{before.text}.{unit.text}"),), 2))
            elif not between and before.scale and second < before.scale:
                before.readings.append(((first + second,), 2))  # 2 bin 500
            elif cents and first == int(first) and (
                    (len(between) == 1 and between[0] in CURRENCIES)
                    or (not between and before.phrase is not None
                        and before.phrase == unit.phrase and second >= 10)):
                # "iki lira elli", "üç altmış": 2,50 and 3,60
                before.readings.append(((first + second / 100,), 2))
            if not between and not before.written and not unit.written:
                # Said in the order a slash is not: "yirmi dört yedi" is 7/24
                before.readings.append(((SWAPPED, first, second), 2))
                if _stem(tokens[before.last])[1] in ("de", "da", "te", "ta"):
                    before.readings.append(((second, first), 2))  # "üçte bir" is 1/3
                    if first and (second * 100) % first == 0:
                        # "dörtte bir" is %25 and 0,25 too
                        before.readings.append(((PERCENT, second * 100 / first), 2))
                        before.readings.append(((second / first,), 2))
            if between == ["/"] and before.written and unit.written:
                before.readings.append(((SWAPPED, second, first), 2))
            if not between and before.written and unit.written \
                    and before.text.isdigit() and unit.text.isdigit() \
                    and len(before.text) > 1 and len(unit.text) > 1 \
                    and (len(unit.text) == 3 or id(unit) in grouped):
                # "12 500" written as 12.500, "0532 123 45 67" as 0532 123 4567;
                # "20 25 kişi" is twenty to twenty-five, not 2025
                before.readings.append(((Decimal(before.text + unit.text),), 2))
        kept.append(unit)
    for unit in kept:
        if unit.value is not None and (
                (unit.first and tokens[unit.first - 1] in ("%", "yüzde"))
                or (unit.last + 1 < len(tokens) and tokens[unit.last + 1] == "%")):
            unit.readings.append(((PERCENT, unit.value), 1))
    for unit in kept:
        if not unit.written and not unit.firm and unit.last + 1 < len(tokens):
            unit.firm = (_quantity(tokens[unit.last + 1])
                         and unit.value is not None and unit.value >= 2)
    return kept


def _paths(units, wanted):
    """Every way to read on from each figure: its own readings, and runs of
    figures whose numbers together are one figure in `wanted`."""
    prefixes = {numbers[:size] for numbers in wanted
                for size in range(1, len(numbers))}
    out = []
    for at in range(len(units)):
        found = {(numbers, at + span) for numbers, span in units[at].readings
                 if at + span <= len(units)}
        stack = [(numbers, end, 1) for numbers, end in found if numbers in prefixes]
        while stack:
            numbers, end, size = stack.pop()
            if size >= RUN or end >= len(units):
                continue
            for more, span in units[end].readings:
                joined = numbers + more
                if end + span > len(units):
                    continue
                if joined in wanted:
                    found.add((joined, end + span))
                if joined in prefixes:
                    stack.append((joined, end + span, size + 1))
        out.append(found)
    return out


def _unbacked(side, checked, other, excuse):
    """The figures of `side` that are `checked` and line up with nothing in
    `other`.

    The two rows are lined up in order, the way two versions of a text are
    compared, with as many checked figures matched as can be: a stretch of
    one row matches a stretch of the other when they read as the same
    numbers. A figure is matched once, so two that swapped places are left
    over. With `excuse`, one left over that reads the same as a figure of
    `other` that did line up is a repeat the cleanup dropped, the way it
    drops a false start ("Ama 13 Tem-- bu Temmuz olmuyor"): every figure said
    is still there. Only what was lost is excused so: a figure the cleanup
    added is a copy put where another figure was, or one nobody said.
    """
    if not side:
        return []
    wanted = {numbers for unit in side for numbers, _ in unit.readings}
    theirs = {numbers for unit in other for numbers, _ in unit.readings}
    ours, others = _paths(side, theirs), _paths(other, wanted)
    count = [0]
    for flag in checked:
        count.append(count[-1] + flag)
    # Where each reading starts in `other`, and the nearest it can end.
    nearest = []
    starts = {}
    for at, found in enumerate(others):
        best = {}
        for numbers, end in found:
            if end < best.get(numbers, end + 1):
                best[numbers] = end
        nearest.append(best)
        for numbers, end in best.items():
            starts.setdefault(numbers, []).append((at, end))

    width = len(other) + 1
    rows = [None] * len(side) + [[0] * width]
    for at in range(len(side) - 1, -1, -1):
        below = rows[at + 1]
        best = None
        for numbers, end in ours[at]:
            gain = count[end] - count[at]
            if not gain or numbers not in starts:
                continue
            row = rows[end]
            if best is None:
                best = [0] * width
            for start, stop in starts[numbers]:
                if gain + row[stop] > best[start]:
                    best[start] = gain + row[stop]
        if best is None:
            rows[at] = below
            continue
        # Each row only falls from left to right, so a match anywhere to the
        # right is as good here.
        best.reverse()
        best = list(accumulate(best, max))
        best.reverse()
        rows[at] = list(map(max, below, best))

    matched, theirs_matched = set(), set()
    at = there = 0
    while at < len(side) and there < len(other) and rows[at][there]:
        here = rows[at][there]
        if here == rows[at + 1][there]:
            at += 1
        elif here == rows[at][there + 1]:
            there += 1
        else:
            for numbers, end in ours[at]:
                gain = count[end] - count[at]
                stop = nearest[there].get(numbers)
                if gain and stop is not None and gain + rows[end][stop] == here:
                    matched.update(range(at, end))
                    theirs_matched.update(range(there, stop))
                    at, there = end, stop
                    break
            else:
                raise AssertionError("figures: the rows no longer line up")
    kept = {numbers for index in theirs_matched
            for numbers, _ in other[index].readings} if excuse else set()
    return [unit for index, unit in enumerate(side)
            if checked[index] and index not in matched
            and not any(numbers in kept for numbers, _ in unit.readings)]


def _bagged(heard, cleaned):
    """changed() for a block with too many figures to line up in time: each
    figure by its readings, counted, out of order. A figure lost whose
    reading is still there is a repeat dropped, as in the lining up."""
    have = Counter(numbers for unit in heard for numbers, _ in unit.readings)
    added = []
    for unit in cleaned:
        backed = next((numbers for numbers, _ in unit.readings if have[numbers]), None)
        if backed is not None:
            have[backed] -= 1
        elif unit.written:
            added.append(unit)
    kept = {numbers for unit in cleaned for numbers, _ in unit.readings}
    lost = [unit for unit in heard if (unit.written or unit.firm)
            and not any(numbers in kept for numbers, _ in unit.readings)]
    return [unit.text for unit in added + lost]


def changed(raw, clean):
    """The figures `clean` has that `raw` does not, then the ones it lost,
    as they are written."""
    heard, cleaned = _units(raw), _units(clean)
    if len(heard) * len(cleaned) > CELLS:
        return _bagged(heard, cleaned)
    added = _unbacked(cleaned, [unit.written for unit in cleaned], heard, False)
    lost = _unbacked(heard, [unit.written or unit.firm for unit in heard], cleaned,
                     True)
    return [unit.text for unit in added + lost]
