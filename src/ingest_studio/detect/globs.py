"""Hadoop style file name globs, as Auto Loader uses them in ``pathGlobFilter``.

The matcher translates a glob into one regular expression, so the time is
linear in the name length. Names from landing folders are escaped before
they go into a glob.
"""

from __future__ import annotations

import re
from functools import lru_cache

SPECIAL = set("\\{}[]*?,^!")
_CLASS_SPECIAL = set("\\[]^-!")
MAX_GLOB = 1024
MAX_STARS = 3
MAX_GROUPS = 3
MAX_ALTERNATIVES = 20
SEPARATORS = "-_. "


def escape(text: str) -> str:
    """Escape the characters that have a meaning in a Hadoop glob."""
    return "".join("\\" + ch if ch in SPECIAL else ch for ch in text)


def _class(chars: set[str]) -> str:
    return "[" + "".join("\\" + c if c in _CLASS_SPECIAL else c for c in sorted(chars)) + "]"


@lru_cache(maxsize=512)
def to_regex(pattern: str) -> re.Pattern:
    """Translate a glob to a compiled regular expression."""
    if len(pattern) > MAX_GLOB:
        raise ValueError("The glob is too long.")
    out: list[str] = []
    i = 0
    depth = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            end = i + 1
            body: list[str] = []
            if end < len(pattern) and pattern[end] in "^!":
                # Hadoop reads both [^...] and [!...] as "not one of".
                body.append("^")
                end += 1
            while end < len(pattern) and pattern[end] != "]":
                if pattern[end] == "\\" and end + 1 < len(pattern):
                    body.append(re.escape(pattern[end + 1]))
                    end += 2
                    continue
                body.append(pattern[end] if pattern[end] == "-" else re.escape(pattern[end]))
                end += 1
            if end >= len(pattern):
                raise ValueError("The glob has a '[' without ']'.")
            out.append("[" + "".join(body) + "]")
            i = end
        elif ch == "{":
            depth += 1
            out.append("(?:")
        elif ch == "}" and depth:
            depth -= 1
            out.append(")")
        elif ch == "," and depth:
            out.append("|")
        else:
            out.append(re.escape(ch))
        i += 1
    if depth:
        raise ValueError("The glob has a '{' without '}'.")
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def match(name: str, pattern: str) -> bool:
    return bool(to_regex(pattern).match(name))


def _prefix(names: list[str], length: int) -> str | None:
    """A glob prefix that matches the first ``length`` characters of all names, case by case."""
    if any(len(n) < length for n in names):
        return None
    parts = []
    for i in range(length):
        chars = {n[i] for n in names}
        parts.append(escape(chars.pop()) if len(chars) == 1 else _class(chars))
    return "".join(parts)


def _extensions(exts: list[str]) -> str:
    unique = sorted(set(exts))
    if len(unique) == 1:
        return escape(unique[0])
    return "{" + ",".join(escape(e) for e in unique) + "}"


def check(pattern: str) -> None:
    """Check a glob from a stored plan. Raise ValueError when it is not safe to use."""
    if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_GLOB:
        raise ValueError("The file name filter is empty or too long.")
    if "/" in pattern or any(ord(ch) < 32 for ch in pattern):
        raise ValueError("The file name filter has characters that are not allowed.")
    stars = sum(1 for i, ch in enumerate(pattern) if ch == "*" and (i == 0 or pattern[i - 1] != "\\"))
    if stars > MAX_STARS:
        raise ValueError("The file name filter has too many '*'.")
    # Groups {a,b} become alternatives. Many groups take exponential time to match, so they are limited.
    depth = groups = 0
    alternatives = 1
    escaped = False
    for ch in pattern:
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "{":
            depth += 1
            groups += 1
            alternatives = 1
            if depth > 1 or groups > MAX_GROUPS:
                raise ValueError("The file name filter has too many groups.")
        elif ch == "}" and depth:
            depth -= 1
        elif ch == "," and depth:
            alternatives += 1
            if alternatives > MAX_ALTERNATIVES:
                raise ValueError("The file name filter has too many choices.")
    to_regex(pattern)


DIGIT = "[0-9]"
COUNTER_MAX = 5  # a number of up to 5 digits after the family is a counter, for example orders_9


def _shape(middle: str) -> list[str]:
    """Glob forms for the date or number after a family, with the exact digit count.

    ``[0-9]*`` would also match orders_2026_returns.csv, so each digit is one ``[0-9]``.
    A counter can grow by one digit (orders_9 to orders_10), so it also gets one more digit.
    """
    parts: list[tuple[str, int]] = []  # ("d", length) for digit runs, (char, 0) for other characters
    for ch in middle:
        if ch.isdigit() and ch.isascii():
            if parts and parts[-1][0] == "d":
                parts[-1] = ("d", parts[-1][1] + 1)
            else:
                parts.append(("d", 1))
        else:
            parts.append((ch, 0))

    def render(grow: bool) -> str:
        return "".join(DIGIT * (n + (1 if grow else 0)) if kind == "d" else escape(kind) for kind, n in parts)

    forms = [render(False)]
    runs = [n for kind, n in parts if kind == "d"]
    if len(runs) == 1 and runs[0] <= COUNTER_MAX:
        forms.append(render(True))
    return forms


def build(own: list[str], family_length: int, exts: list[str], others: list[str]) -> str | None:
    """Make a glob that matches all ``own`` file names and no name in ``others``.

    ``family_length`` is the length of the file family at the start of each own name.
    ``exts`` are the extensions of the own names, in their own case.
    After the family, the glob allows only the date or number forms that the files have,
    so a later file of another family (sales_returns, orders_2026_returns) does not match.
    A family without a number also allows a later date: _20261023 or _2026-10-23.
    Return None when no glob separates the names.
    """
    if not own or len(exts) != len(own):
        return None
    prefix = _prefix(own, family_length)
    if prefix is None:
        return None
    ext = _extensions(exts) if any(exts) else ""
    if not family_length:
        # Spark output files (part-00000...) have no family: the folder is the table.
        candidates = ["*" + ext]
    else:
        middles = [n[family_length : len(n) - len(e)] for n, e in zip(own, exts, strict=True)]
        if any(any(not (c.isdigit() and c.isascii()) and c not in SEPARATORS + "T" for c in m) for m in middles):
            return None
        forms: set[str] = set()
        for middle in middles:
            forms.update(_shape(middle) if middle else [""])
        if "" in forms:
            sep = _class(set(SEPARATORS))
            forms.update({sep + DIGIT * 8, sep + DIGIT * 4 + "-" + DIGIT * 2 + "-" + DIGIT * 2})
        ordered = sorted(forms)
        middle_glob = ordered[0] if len(ordered) == 1 else "{" + ",".join(ordered) + "}"
        candidates = [prefix + middle_glob + ext]
    own_set = set(own)
    for glob in candidates:
        if len(glob) > MAX_GLOB:
            continue
        try:
            matched = {n for n in own + others if match(n, glob)}
        except ValueError:
            continue
        if matched == own_set:
            return glob
    return None
