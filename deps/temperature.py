"""Pure Part-ID / MIR temperature grammar and grouping utilities (issue #212).

STDF has no per-DUT temperature record, so multi-temperature data is
commonly encoded in the Part ID (``SN0001_T25.5C``) while the file-level
value lives in the MIR ``TST_TEMP`` free text. Pure Python — no Qt, no settings import: a custom Part-ID
pattern (setting ``gen.part_id_temp_regex``) is compiled by the caller
and passed in. The pure drop-map/pair builders also serve report
generators that prune DUT blocks by temperature.

Resolution rule (``resolve_dut_temperature``): a ``_T<n>`` tag in the
Part ID wins; the file's recorded MIR ``TST_TEMP`` covers untagged IDs;
``None`` when neither source carries a number.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence

# Default Part-ID separator. The temperature tag patterns below are built
# from it once at import — change this constant to retarget both.
PART_ID_SEPARATOR = "_"
_ESCAPED_SEPARATOR = re.escape(PART_ID_SEPARATOR)

# Loose temperature unit after the number, longest-first, case-insensitive
# (applied by the compiling flags): words, bracketed words, bracketed
# letters, degree sign, bare letters.
_TEMP_UNIT = (
    r"\[?\s*+°?\s*+(?:CELSIUS|KELVIN)\s*+\]?"
    r"|\[\s*+°?\s*+[CK]\s*+\]"
    r"|°\s*+[CK]?"
    r"|[CK]"
)

# Part-ID temperature tag, e.g. the "_T25C" in "SN541_T25C": optional sign
# and decimal, spaces allowed around the number and unit, unit optional
# (word / [word] / [C] / [K] / ° / °C / °K / C / K, optionally after a
# separator); without a unit the tag must be followed by the separator or
# end of string ("_T25_", "_T25_DIE1", "_T25"). Case-insensitive; signed
# so cold temperatures ("_T-5.5C") match.
TEMPERATURE_RE = re.compile(
    rf"{_ESCAPED_SEPARATOR}T\s*+(?P<temp>[+-]?\d+(?:\.\d+)?)\s*+"
    rf"(?:{_ESCAPED_SEPARATOR}?\s*+(?P<unit>{_TEMP_UNIT})"
    rf"|(?=\s*+{_ESCAPED_SEPARATOR}|\s*+$))",
    re.IGNORECASE,
)

# Kelvin unit tokens, normalized (strip brackets/degree/spaces, upper).
_KELVIN_UNITS = frozenset(("K", "KELVIN"))
_KELVIN_OFFSET = 273.15

# Free-text temperature (MIR TST_TEMP): first number, optional loose unit,
# no separator/anchor requirement — "25", "25C", "25.5 °C", "298 K".
_TEMPERATURE_TEXT_RE = re.compile(
    rf"(?P<temp>[+-]?\d+(?:\.\d+)?)\s*+{_ESCAPED_SEPARATOR}?\s*+"
    rf"(?P<unit>{_TEMP_UNIT})?",
    re.IGNORECASE,
)

# The named groups a custom Part-ID pattern must provide / may provide.
_CUSTOM_REQUIRED_GROUP = "temp"
_CUSTOM_OPTIONAL_GROUP = "unit"


def _to_celsius(value: float, unit: str | None) -> float:
    """Value as Celsius: Kelvin units shift by 273.15, rounded to 2
    decimals so float noise never reaches a sheet label; Celsius units and
    an absent unit pass through."""
    if unit is None:
        return value
    if unit.strip("[]° \t").upper() in _KELVIN_UNITS:
        return round(value - _KELVIN_OFFSET, 2)
    return value


def compile_part_id_pattern(custom: str | None) -> re.Pattern | None:
    """Compile (and cache, by the caller) a custom Part-ID temperature
    pattern. ``None`` (the default ``""`` setting) means the built-in
    ``TEMPERATURE_RE``. An un-compilable pattern or one violating the
    contract — it must provide a ``temp`` named group and may provide
    ``unit`` — is rejected with a ONE-TIME printed warning and ``None``
    (the built-in grammar takes over); it never raises during load."""
    global _custom_pattern_warned
    text = (custom or "").strip()
    if not text:
        return None
    try:
        pattern = re.compile(text, re.IGNORECASE)
        if _CUSTOM_REQUIRED_GROUP not in pattern.groupindex:
            raise ValueError(f"missing required named group '{_CUSTOM_REQUIRED_GROUP}'")
        return pattern
    except (re.error, ValueError) as exc:
        if not _custom_pattern_warned:
            _custom_pattern_warned = True
            print(
                f"[temperature] ignoring invalid custom Part-ID temperature "
                f"regex ({exc}); the built-in grammar is used instead"
            )
        return None


# module-level one-time-warning latch (reset never needed: one bad pattern
# is reported once per session, per the spec's "one-time warning" ruling)
_custom_pattern_warned = False


def parse_temperature(part_id: str | None, pattern: re.Pattern | None = None) -> float | None:
    """Return the temperature encoded in a part ID as Celsius, last match
    wins. ``pattern`` replaces the built-in ``TEMPERATURE_RE`` (custom
    setting; ``None`` = built-in). Accepts the loose unit grammar (C/K
    words, brackets, degree sign, spaces, or no unit before the
    separator/end) and converts Kelvin tags (``"_T298K"`` -> ``24.85``).
    ``None`` when the ID is ``None``/empty or carries no tag."""
    if not part_id:
        return None
    regex = pattern if pattern is not None else TEMPERATURE_RE
    last = None
    for match in regex.finditer(part_id):
        last = match
    if last is None or _CUSTOM_REQUIRED_GROUP not in regex.groupindex:
        return None
    return _to_celsius(float(last.group(_CUSTOM_REQUIRED_GROUP)), last.groupdict().get(_CUSTOM_OPTIONAL_GROUP))


def parse_temperature_text(value) -> float | None:
    """Temperature as a float in Celsius from a File Info "Test
    Temperature:" cell. MIR TST_TEMP is free text: the first number wins,
    an adjacent loose unit is honored (``"298 K"`` -> ``24.85``), a bare
    number parses as-is. A multi-subfile group cell collapses per
    formatFileGroupValues into ``"#1 → 25C\\n#2 → -40C"`` — the first
    subfile's line is taken (documented limitation, issue #212: every
    untagged DUT of a multi-SubFid merge group resolves to subfile #1's
    temperature). ``None`` when the value is absent or carries no number
    (blank cell, "N/A"). Always the built-in grammar — the custom Part-ID
    regex does not apply to free text."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return None if math.isnan(value) else float(value)  # NaN -> None
    text = str(value).strip()
    if "\n" in text:
        # multi-subfile composite ("#1 → 25C\n#2 → -40C"): first subfile wins
        text = text.split("\n", 1)[0]
    if text.startswith("#") and "→" in text:
        # drop the "#n →" source prefix so its index never parses as a number
        text = text.split("→", 1)[1]
    match = _TEMPERATURE_TEXT_RE.search(text)
    if match is None:
        return None
    return _to_celsius(float(match.group("temp")), match.group("unit"))


def resolve_dut_temperature(
    part_id: str | None,
    file_temperature: float | None,
    pattern: re.Pattern | None = None,
) -> float | None:
    """One resolver, many consumers (DUT Summary Temperature row, split
    groups, viewer selection): a ``_T<n>`` tag in the Part ID wins; the
    file's recorded MIR TST_TEMP covers untagged IDs; ``None`` when
    neither source carries a number. ``0.0`` is a value, never a fallback
    trigger."""
    tagged = parse_temperature(part_id, pattern)
    return tagged if tagged is not None else file_temperature


def format_temperature_label(value: float) -> str:
    """The ``T<n>`` label of a split sheet name: the float with a trimmed
    trailing ``.0`` — ``25.0`` -> ``"25"``, ``125.5`` -> ``"125.5"``,
    ``-55.0`` -> ``"-55"``. Float rendering cannot produce a forbidden
    sheet-name character, and every label stays far under Excel's
    31-character sheet-name cap."""
    if value == int(value):
        return str(int(value))
    return repr(float(value))


def part_id_base(part_id: str | None, pattern: re.Pattern | None = None) -> str:
    """Return the part ID without its (last) temperature tag.

    ``"SN541_T25C"`` -> ``"SN541"`` — the strip removes the tag including a
    matched unit; with the no-unit lookahead form the separator survives
    (``"SN541_T25_DIE1"`` -> ``"SN541_DIE1"``, ``"SN541_T25_"`` stays
    ``"SN541_"``). Returns the full original ID unchanged when no tag is
    present (``""`` for a ``None`` ID). Custom-pattern aware like
    `parse_temperature`.
    """
    if part_id is None:
        return ""
    regex = pattern if pattern is not None else TEMPERATURE_RE
    matches = list(regex.finditer(part_id))
    if not matches:
        return part_id
    last = matches[-1]
    return part_id[: last.start()] + part_id[last.end() :]


def temperature_sort_key(temp: float | None) -> tuple:
    """Sort key putting resolved temperatures in ascending numeric order
    and the unresolved group (``None``) LAST."""
    return (1,) if temp is None else (0, temp)


def format_temperature_group(temp: float | None) -> str:
    """The checkbox / label of one temperature group: ``"T25°C"``,
    ``"T-5°C"``, ``"T85.5°C"`` — or literally ``"T?"`` for the unresolved
    group."""
    if temp is None:
        return "T?"
    return f"T{format_temperature_label(temp)}°C"


def distinct_temperature_groups(temps: Iterable[float | None]) -> list[float | None]:
    """Sorted distinct temperatures (ascending, ``None`` last) from any
    iterable of resolved per-DUT temperatures."""
    return sorted(set(temps), key=temperature_sort_key)


def temperature_drop_map_from_records(
    records_by_fid: Mapping[int, Iterable],
    selected_fids: Iterable[int],
    checked_temps: Iterable[float | None],
) -> dict[int, set[int]]:
    """``{fid: {dutIndex}}`` of DUTs whose resolved temperature is NOT in
    `checked_temps` — the viewer-side temperature filter, derived from
    records that carry a ``temperature`` attribute (issue #212).

    `checked_temps` lists every CHECKED group (``None`` included when the
    ``T?`` checkbox is checked); a DUT is dropped when its temperature is
    absent from that set. Records without a resolved temperature attribute
    (``None``) behave like any other group value.
    """
    checked = set(checked_temps)
    excluded: dict[int, set[int]] = {}
    for fid in set(selected_fids):
        for rec in records_by_fid.get(int(fid), ()):
            if getattr(rec, "temperature", None) not in checked:
                excluded.setdefault(int(fid), set()).add(int(rec.dut_index))
    return excluded


def temperature_drop_pairs_from_dut_info(
    dut_info_by_fid: Mapping[int, Mapping[int, Sequence]],
    selected_fids: Iterable[int],
    checked_temps: Iterable[float | None],
    file_temperatures: Mapping[int, float | None] | None = None,
    pattern: re.Pattern | None = None,
) -> set[tuple[int, int]]:
    """Export-side ``(fid, dutIndex)`` drop-pairs for the DUT-block prune
    (filter-only parity, issue #212): every selected DUT whose resolved
    temperature is not in `checked_temps`. Raw 11-slot ``dutInfo`` rows
    (PartID at slot 1) — the same shape the exporter's summaryTable
    carries. `file_temperatures` maps fid -> the file's recorded MIR
    ``TST_TEMP`` (the untagged fallback)."""
    checked = set(checked_temps)
    temps = file_temperatures or {}
    drops: set[tuple[int, int]] = set()
    for fid in set(selected_fids):
        fid = int(fid)
        file_temp = temps.get(fid)
        for dut_index, info in dut_info_by_fid.get(fid, {}).items():
            if info is None:
                continue
            part_id = info[1] if len(info) > 1 else None
            part_id = str(part_id) if part_id else None
            if resolve_dut_temperature(part_id, file_temp, pattern) not in checked:
                drops.add((fid, int(dut_index)))
    return drops
