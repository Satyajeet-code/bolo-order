"""
Matching of a spoken name against a list of names (shops, products).

Pure functions, no I/O. The decision rules follow docs/PLAN.md 6.2:
- accept when the best score is at least ACCEPT_SCORE and it beats the second best by at least ACCEPT_GAP;
- ask when the best score is at least ASK_SCORE (the agent reads out up to MAX_CANDIDATES names);
- retry otherwise.

The score compares word by word, because a general fuzzy ratio ignores the thing that matters most in a product name,
the size (a plain ratio scored "surf excel 1 kg" the same for the 1 Kg and the 500 g pack):
- every spoken word looks for its best partner among the words of the Tally name (a spelling mistake is fine, 0.75 or
  better); a number or a unit must match exactly ("1" is not "500", "kg" is not "g");
- query coverage = how much of what was said was found (numbers weigh more than letters);
- the score is the coverage, lowered a little when the name has words that were not said at all;
- words that are only talk around a name ("woh", "ke liye", "order karna tha": _FILLER_WORDS) are left out first, so
  a whole sentence still finds the shop (unless a name in the list has that very word, as "Ji Traders" has "ji"). Any
  other unmatched word, and every number and unit, counts against a match.

So "surf excel" fits both sizes equally and the agent asks which one; "surf excel 1 kilo" fits only the 1 Kg pack.

Spoken sizes: a number word before a unit is a number ("ek kilo" is "1 kg", "paanch sau gram" is "500 g", "aadha kilo"
is "500 g"). A number word anywhere else is left alone: "do" or "ek" may be part of a name or of the talk around it.

Aliases: a distributor can give a shop or a product a nickname ("parle" for "Parle-G Carton"). The caller finds the
nicknames that resemble what was said (pg_trgm, in the database) and passes them in; here every nickname is scored
like a name of its own and a name takes the better of its own score and its nicknames' scores (RapidFuzz re-ranks
them all).
A nickname never replaces the Tally name that is returned: the candidate is always Tally's exact name.

Not handled yet: Hindi-script names (Devanagari is not turned into Roman letters). Quantities are not part of a name: a
tool is given the name only, and the quantity separately.
"""

import re
import unicodedata

from rapidfuzz import fuzz

from schemas.catalog import MatchCandidate, MatchResult

ACCEPT_SCORE = 0.85
ACCEPT_GAP = 0.10
ASK_SCORE = 0.60
MAX_CANDIDATES = 3

_WORD_MATCH = 0.75  # the least word similarity that still counts as the same word (a spelling mistake)
_NUMBER_WEIGHT = 3  # a number in a name (the size) weighs as much as a three-letter word
_UNKNOWN_WORD_PENALTY = 0.10  # at most this much is taken off for words in the name that were not said

# Words people say around a name ("woh Sharma General Store ke liye order karna tha") that are not part of any name.
# They are left out of what was said, unless the name being compared has that very word ("Ji Traders" keeps its "ji").
# Only talk is listed: a number, a unit or a name word that is not here still counts against a wrong match.
_FILLER_WORDS = frozenset(
    "woh wo voh vo yeh ye yaar yar ji ke ka ki ko liye lie mere mera meri mujhe main mai ek order orders karna karni "
    "karo kar do dena lena lene lelo tha thi the hai hain ho hoga ab abhi please plz ok okay haan han to toh bhi aur "
    "wala wali wale dukan dukaan chahiye chahta chahte for a of i want need is".split()
)

_SEPARATORS = re.compile(r"[\s\-_/.,;:()\[\]{}'\"!?&+*#@]+")
_DIGIT_THEN_LETTER = re.compile(r"(\d)(?=[^\W\d_])")
_LETTER_THEN_DIGIT = re.compile(r"([^\W\d_])(?=\d)")
# How people say or write a unit, mapped to one spelling, so "1 kilo", "1kg" and "1 Kg" are the same.
_UNIT_WORDS = {
    "kilo": "kg",
    "kilos": "kg",
    "kgs": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "gm": "g",
    "gms": "g",
    "gram": "g",
    "grams": "g",
    "gramme": "g",
    "litre": "l",
    "litres": "l",
    "liter": "l",
    "liters": "l",
    "ltr": "l",
}
_UNITS = frozenset(_UNIT_WORDS.values())

# Number words as people say them in Hinglish. They become digits only in front of a unit (see _spoken_numbers).
_NUMBER_WORDS = {
    "ek": 1,
    "do": 2,
    "teen": 3,
    "char": 4,
    "chaar": 4,
    "paanch": 5,
    "panch": 5,
    "chhe": 6,
    "chhah": 6,
    "chah": 6,
    "che": 6,
    "saat": 7,
    "aath": 8,
    "nau": 9,
    "das": 10,
    "pachas": 50,
}
_HALF_WORDS = frozenset({"aadha", "adha", "aadhe", "adhe"})  # "aadha kilo" is half a kilo


def _spoken_numbers(words: list[str]) -> list[str]:
    """
    "ek kg" -> "1 kg"; "paanch sau g" -> "500 g"; "sau g" -> "100 g"; "aadha kg" -> "500 g". A number word that is not
    in front of a unit (or "sau" and then a unit) stays a word.
    """
    result: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        next_word = words[index + 1] if index + 1 < len(words) else ""
        if word in _HALF_WORDS and next_word == "kg":
            result += ["500", "g"]
            index += 2
            continue
        if word == "sau" and next_word in _UNITS:
            result.append("100")
            index += 1
            continue
        if word in _NUMBER_WORDS:
            number, after = _NUMBER_WORDS[word], index + 1
            if next_word == "sau":
                number, after = number * 100, index + 2
            if after < len(words) and words[after] in _UNITS:
                result.append(str(number))
                index = after
                continue
        result.append(word)
        index += 1
    return result


def normalise(text: str) -> str:
    """
    Lower-case, ASCII digits, no punctuation, one spelling per unit, a space between a number and its unit.

    "Surf Excel Easy Wash 500g" -> "surf excel easy wash 500 g"; "Parle-G" -> "parle g"; "1 kilo" -> "1 kg".
    Hindi-script letters are kept as they are (a word is split at spaces and punctuation only).
    """
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(str(unicodedata.digit(ch)) if unicodedata.category(ch) == "Nd" else ch for ch in text)
    text = _SEPARATORS.sub(" ", text)
    text = _LETTER_THEN_DIGIT.sub(r"\1 ", _DIGIT_THEN_LETTER.sub(r"\1 ", text))
    return " ".join(_spoken_numbers([_UNIT_WORDS.get(word, word) for word in text.split()]))


def _is_exact_only(word: str) -> bool:
    return word.isdigit() or word in _UNITS


def _weight(word: str) -> int:
    return _NUMBER_WEIGHT if word.isdigit() else len(word)


def _word_similarity(spoken: str, word: str) -> float:
    """1.0 for the same word, down to 0.0 for a different one. Numbers and units are the same or they are not."""
    if _is_exact_only(spoken) or _is_exact_only(word):
        return 1.0 if spoken == word else 0.0
    similarity = fuzz.ratio(spoken, word) / 100
    return similarity if similarity >= _WORD_MATCH else 0.0


def score(spoken: str, name: str) -> float:
    """How well one Tally name fits what was said, 0 to 1. Both texts must be normalised."""
    spoken_words, name_words = spoken.split(), name.split()
    if not spoken_words or not name_words:
        return 0.0

    found = 0.0
    total = 0
    used: set[int] = set()
    for spoken_word in spoken_words:
        total += _weight(spoken_word)
        best, best_index = 0.0, -1
        for index, name_word in enumerate(name_words):
            similarity = _word_similarity(spoken_word, name_word)
            if similarity > best:
                best, best_index = similarity, index
        if best_index >= 0:
            used.add(best_index)
        found += best * _weight(spoken_word)

    coverage = found / total
    unsaid = 1 - len(used) / len(name_words)  # the share of the name's words that were never said
    return coverage * (1 - _UNKNOWN_WORD_PENALTY * unsaid)


def match_name(
    spoken: str, names: list[tuple[str, str | None]], aliases: list[tuple[str, str]] | None = None
) -> MatchResult:
    """
    Match what the salesman said against the Tally names.

    Args:
        spoken: The name as heard (a transcript fragment, not trusted)
        names: (exact Tally name, unit or None) for every shop or product
        aliases: (nickname, exact Tally name) pairs found for what was said. A pair whose Tally name is not in `names`
            (it was removed from Tally) is ignored.

    Returns:
        A MatchResult with the decision and up to MAX_CANDIDATES candidates, best first (none for "retry").
    """
    normalised_names = [normalise(name) for name, _ in names]
    position_of = {name.casefold(): position for position, (name, _) in enumerate(names)}
    nicknames: list[list[str]] = [[] for _ in names]  # the normalised nicknames of each name
    for nickname, target in aliases or []:
        position = position_of.get(target.casefold())
        if position is not None and normalise(nickname):
            nicknames[position].append(normalise(nickname))
    # Talk around the name is left out, once for every name, so no name gets a free pass. A filler word that some name
    # (or nickname) has ("Ji Traders") stays in what was said, for all of them.
    vocabulary = {
        word for text in normalised_names + [n for group in nicknames for n in group] for word in text.split()
    }
    query = " ".join(word for word in normalise(spoken).split() if word not in _FILLER_WORDS or word in vocabulary)
    if not query or not names:
        return MatchResult(decision="retry")

    scored = sorted(
        (
            (max(score(query, text) for text in [name, *nicknames[position]]), position)
            for position, name in enumerate(normalised_names)
        ),
        key=lambda pair: (-pair[0], pair[1]),  # a tie keeps Tally's own order, so the answer is stable
    )
    candidates = [
        MatchCandidate(name=names[position][0], unit=names[position][1], score=round(value, 4))
        for value, position in scored[:MAX_CANDIDATES]
        if value >= ASK_SCORE
    ]
    if not candidates:
        return MatchResult(decision="retry")

    best = candidates[0].score
    runner_up = candidates[1].score if len(candidates) > 1 else 0.0
    if best >= ACCEPT_SCORE and best - runner_up >= ACCEPT_GAP:
        return MatchResult(decision="accept", candidates=candidates[:1])
    return MatchResult(decision="ask", candidates=candidates)
