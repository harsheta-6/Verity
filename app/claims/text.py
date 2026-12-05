import re
from dataclasses import dataclass
from decimal import Decimal, localcontext

WORDS = {
    word: index
    for index, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
}
MONTHS = (
    "January February March April May June July August September October November December".split()
)
MONTH_PATTERN = "(?:" + "|".join(MONTHS) + ")"
CAUSAL = re.compile(
    r"\bbecause\b|\bcaus(?:e[sd]?|ing|al(?:ity)?)\b|\bdue to\b|\bdriven by\b|\bled to\b|"
    r"\bthanks to\b|\battribut(?:able|ed) to\b|\bresult(?:s|ed|ing)? from\b|\bas a result of\b",
    re.I,
)
DATE = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b|\b" + MONTH_PATTERN + r"\s+\d{4}\b", re.I)
NUMBER = re.compile(
    r"(?<![\w.])(?:(?:[-+]?[$€]?|[$€][-+]?)(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?:\s+(?:thousand|million|billion))?\s*%?|(?:" + "|".join(WORDS) + r"))(?!\w|\.\d)",
    re.I,
)


@dataclass(frozen=True)
class Mention:
    start: int
    end: int
    value: Decimal
    quantum: Decimal
    currency: str | None


def mentions(text: str) -> list[Mention]:
    dates = [(match.start(), match.end()) for match in DATE.finditer(text)]
    result = []
    for match in NUMBER.finditer(text):
        start, end = match.span()
        while end > start and text[end - 1].isspace():
            end -= 1
        if any(start >= a and end <= b for a, b in dates):
            continue
        token = text[start:end].lower().replace(",", "")
        if token in WORDS:
            value, quantum = Decimal(WORDS[token]), Decimal(1)
        else:
            scale = Decimal(1)
            for name, factor in (("thousand", 1000), ("million", 1000000), ("billion", 1000000000)):
                if name in token:
                    scale = Decimal(factor)
                    token = token.replace(name, "")
            numeric = token.replace("$", "").replace("€", "").replace("%", "").strip()
            with localcontext() as context:
                context.prec = max(50, len(numeric) + 30)
                value = Decimal(numeric) * scale
                quantum = Decimal(1).scaleb(Decimal(numeric).as_tuple().exponent) * scale
        raw = text[start:end]
        currency = (
            "usd" if "$" in raw else "eur" if "€" in raw else "percent" if "%" in raw else None
        )
        result.append(Mention(start, end, value, quantum, currency))
    return result
