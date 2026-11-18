"""Name rules for tables and ingestions."""

from __future__ import annotations

import re

_INVALID = re.compile(r"[^a-z0-9_]+")
_REPEAT = re.compile(r"_+")
TABLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,127}$")
INGESTION_NAME = re.compile(r"^[a-z][a-z0-9_]{2,39}$")
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,254}$")
_EXTENSION = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,9}$")

# Words that are not good as table names on their own.
_RESERVED = {"select", "from", "where", "table", "group", "order", "by", "join", "limit", "union"}

# One date or number at the end of a file name, after a separator.
_SEPARATED_END = re.compile(
    r"[-_. ](?:\d{4}[-_.]?\d{2}[-_.]?\d{2}(?:[T_ -]?\d{2}(?:[-.]?\d{2}){0,2})?|\d{4}[-_]\d{2}|\d+)$"
)
# A date or a long number joined to the name, for example employees20261022. Short numbers
# joined to a word (table1, gl2) are part of the name.
_JOINED_END = re.compile(r"(?<=[A-Za-z])\d{6,14}(?:T\d{2,6})?$")


def clean_name(text: str) -> str:
    """Make a valid table name from any text."""
    name = _REPEAT.sub("_", _INVALID.sub("_", text.lower())).strip("_")
    if not name:
        name = "table"
    if name[0].isdigit():
        name = "t_" + name
    if name in _RESERVED:
        name = name + "_data"
    return name[:128]


def family_split(file_name: str) -> tuple[str, str]:
    """Return (family in the original case, family key in lower case).

    The family is the file name without the extension and without one date
    or number at the end. The number must follow a separator (- _ . or a
    space), or have at least 6 digits. Spark part files have no family.
    The family is always the start of the file name, in the same case.
    """
    if file_name.lower().startswith("part-"):
        return "", ""
    extension = extension_of(file_name)
    stem = file_name[: len(file_name) - len(extension)] if extension else file_name
    family = _SEPARATED_END.sub("", stem)
    if family == stem:
        family = _JOINED_END.sub("", stem)
    if not family:
        family = stem
    return family, family.lower()


def family_of(file_name: str) -> str:
    """Return the family key of a file name (lower case)."""
    return family_split(file_name)[1]


def extension_of(file_name: str, keep_case: bool = False) -> str:
    """Return the full extension chain, for example '.csv.gz'. Return '' when there is none."""
    name = file_name if keep_case else file_name.lower()
    if "." not in name.lstrip("."):
        return ""
    parts = name.split(".")
    # An extension starts with a letter, so a date such as .2024-01-15 is not an extension.
    if not _EXTENSION.match(parts[-1]):
        return ""
    # Keep at most two parts, for example .csv.gz or .json.bz2.
    if parts[-1].lower() in {"gz", "bz2"} and len(parts) > 2 and _EXTENSION.match(parts[-2]):
        return "." + ".".join(parts[-2:])
    return "." + parts[-1]


def unique_names(candidates: list[tuple[str, list[str]]]) -> list[str]:
    """Make the names unique.

    Each candidate is (base name, parent folder names from the nearest up).
    When names are the same, the parent folder name is added at the start,
    one level at a time.
    """
    names = [clean_name(base) for base, _ in candidates]
    level = [0] * len(names)
    for _ in range(12):
        seen: dict[str, list[int]] = {}
        for index, name in enumerate(names):
            seen.setdefault(name, []).append(index)
        duplicates = [indexes for indexes in seen.values() if len(indexes) > 1]
        if not duplicates:
            return names
        for indexes in duplicates:
            for index in indexes:
                parents = candidates[index][1]
                if level[index] < len(parents):
                    names[index] = clean_name(parents[level[index]] + "_" + names[index])
                    level[index] += 1
    counts: dict[str, int] = {}
    result = []
    for name in names:
        counts[name] = counts.get(name, 0) + 1
        result.append(name if counts[name] == 1 else f"{name}_{counts[name]}")
    return result


def valid_table_name(name: str) -> bool:
    return bool(TABLE_NAME.match(name))


def valid_ingestion_name(name: str) -> bool:
    return bool(INGESTION_NAME.match(name))
