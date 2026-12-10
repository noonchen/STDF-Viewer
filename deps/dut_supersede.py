"""Multi-file, wafer-aware DUT supersede engine (issues #207 & #208).

Pure-Python, Qt-free logic used by `DataInterface` for the 3-way supersede
mode in the "DUT Selection" tab:

- **Default**: current STDF `PART_FLG` single-file supersede.
- **Latest Only** (#208): wafer-aware multi-file supersede:
  - *Merge utility loads*: merge order is authoritative (`rank = fid`, and
    within a single merged `Fid` ascending `DUTIndex` is the merge order).
  - *Open button loads*: file completion timestamp (`MRR.FINISH_T`, falling
    back to `MIR.START_T`, tie-broken by `Fid`) determines which run is latest.
  - *Wafer-aware matching*: keys on `(WAFER_ID, PART_ID)` by default, or
    `(WAFER_ID, X, Y)` for coordinate-bearing wafer dies when
    `match_wafer_xy=True` (handling partial wafer retests where probers reset
    `PART_ID` numbering).
- **Keep All (R&R)** (#207): ignores single-file `Supersede=1` flags and
  restores each run's true Pass/Failed/Unknown status from its raw
  `PRR.PART_FLG` byte so repeated measurements stay visible for R&R / GRR.
- **Result filter & manual exclusion** (#210): `compute_result_exclusions`
  builds the `{fid: {dutIndex}}` set for the Pass Only / Fail Only /
  Exclude Aborted filters, composing with the supersede modes and with the
  manually excluded DUT set kept by `DataInterface`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from enum import StrEnum
from typing import Any

import numpy as np

_HEAD_SITE_RE = re.compile(r"Head\s+(-?\d+)\s+-\s+Site\s+(-?\d+)")
_BIN_RE = re.compile(r"^Bin\s+(-?\d+)$")
_XY_RE = re.compile(r"^\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)$")
_HEX_FLAG_RE = re.compile(r"0x([0-9a-fA-F]+)\s*$")
_STDF_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})\s*\(UTC([+-])(\d{1,2})(?::?(\d{2}))?\)$"
)
_PLAIN_DT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})$")


class SupersedeMode(StrEnum):
    """DUT supersede policy selected in the DUT Selection tab."""

    DEFAULT = "default"
    LATEST_ONLY = "latest"
    KEEP_ALL = "keep_all"


class ResultMode(StrEnum):
    """DUT result filter selected in the DUT Selection tab (issue #210)."""

    ALL = "all"
    PASS_ONLY = "pass_only"
    FAIL_ONLY = "fail_only"


@dataclass(frozen=True, slots=True)
class DutRecord:
    """Compact per-DUT metadata parsed from `FETCH_SELECT_DUT_SUMMARY`."""

    fid: int
    dut_index: int
    part_id: str | None
    head: int | None
    site: int | None
    hbin: int | None
    sbin: int | None
    wafer_id: str | None
    wafer_index: int | None
    x: int | None
    y: int | None
    status: str  # "Pass" | "Failed" | "Unknown" | "Superseded"
    stdf_superseded: bool
    raw_status: str = "Unknown"  # "Pass" | "Failed" | "Unknown" (decoded from PRR.PART_FLG)
    aborted: bool = False  # PRR.PART_FLG bit 2: abnormal end of testing
    temperature: float | None = None  # resolved °C (#212): Part-ID tag wins, file TST_TEMP fallback


def normalize_stdf_timestamp(value: str | None) -> str:
    """Normalize an STDF timestamp string to a chronologically sortable UTC key.

    Real STDF `START_T` / `FINISH_T` values arrive formatted by Rust's
    `u32_to_localtime` as ``"YYYY-MM-DD HH:MM:SS (UTC±HH:MM)"``. Converting
    them to UTC ``"YYYY-MM-DDTHH:MM:SS"`` ensures DST fallback transitions
    sort by exact instant while remaining compatible with plain ISO dates.
    """
    if not value:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    match = _STDF_TS_RE.match(text)
    if match:
        date_part, time_part, sign, hours_str, mins_str = match.groups()
        sign_mult = 1 if sign == "+" else -1
        offset = timedelta(hours=int(hours_str), minutes=int(mins_str or 0)) * sign_mult
        dt = datetime.fromisoformat(f"{date_part}T{time_part}").replace(tzinfo=timezone(offset))
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
    plain = _PLAIN_DT_RE.match(text)
    if plain:
        return f"{plain.group(1)}T{plain.group(2)}"
    return text


def file_dates_from_rows(
    rows: Sequence[tuple[int, str, int, str]],
    group_lengths: Mapping[int, int],
) -> dict[int, tuple[int, str, str]]:
    """Shape raw `File_Info` rows `(Fid, Field, SubFid, Value)` into
    `{fid: (n_subfids, FINISH_T, START_T)}`.

    For multi-subfile groups, the chronologically greatest timestamp wins.
    Missing fields map to `""`.
    """
    finish: dict[int, str] = {}
    start: dict[int, str] = {}
    for fid, field, _subfid, value in rows:
        if field == "FINISH_T":
            if normalize_stdf_timestamp(value) > normalize_stdf_timestamp(finish.get(fid, "")):
                finish[fid] = value
        elif field == "START_T" and normalize_stdf_timestamp(value) > normalize_stdf_timestamp(
            start.get(fid, "")
        ):
            start[fid] = value
    return {
        fid: (group_lengths.get(fid, 1), finish.get(fid, ""), start.get(fid, ""))
        for fid in group_lengths
    }


def compute_latest_fid_ranks(
    file_dates: Mapping[int, tuple[int, str, str]],
    force_merge_order: bool | None = None,
) -> dict[int, int]:
    """Return ascending supersede rank per `Fid` (higher rank = later run).

    Args:
        file_dates: ``{fid: (n_subfids, FINISH_T, START_T)}`` from
            `DatabaseFetcherRust.getFileDates()`.
        force_merge_order:
            - ``True``: files were loaded via the Merge utility; `Fid` order is
              authoritative even when each merge group has only 1 file.
            - ``False``: files were loaded via Open; rank by `FINISH_T`
              (fallback `START_T`, tie-break `Fid`).
            - ``None``: infer from `n_subfids > 1` (used when reloading a saved
              `.db` session).
    """
    use_merge = (
        force_merge_order
        if force_merge_order is not None
        else any(n_subfids > 1 for n_subfids, _finish, _start in file_dates.values())
    )
    if use_merge:
        return {fid: fid for fid in file_dates}
    ordered = sorted(
        file_dates,
        key=lambda fid: (
            normalize_stdf_timestamp(file_dates[fid][1] or file_dates[fid][2]),
            fid,
        ),
    )
    return {fid: rank for rank, fid in enumerate(ordered)}


def _parse_head_site(value: Any) -> tuple[int | None, int | None]:
    if not isinstance(value, str):
        return None, None
    match = _HEAD_SITE_RE.search(value)
    if not match:
        return None, None
    return int(match.group(1)), int(match.group(2))


def _parse_bin(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        match = _BIN_RE.match(value.strip())
        if match:
            return int(match.group(1))
    return None


def _parse_xy(value: Any) -> tuple[int | None, int | None]:
    if isinstance(value, (tuple, list)) and len(value) == 2:
        try:
            return int(value[0]), int(value[1])
        except (TypeError, ValueError):
            return None, None
    if isinstance(value, str):
        match = _XY_RE.match(value.strip())
        if match:
            return int(match.group(1)), int(match.group(2))
    return None, None


def _status_from_part_flg(flag: int) -> str:
    """Classify Pass/Failed/Unknown from raw `PRR.PART_FLG` bits 3 and 4."""
    if flag & 24 == 0:
        return "Pass"
    if flag & 24 == 8:
        return "Failed"
    return "Unknown"


def resolve_superseded_flag_text(value: Any) -> Any:
    """Rewrite `"Superseded - 0xNN"` to its true `"Pass|Failed|Unknown - 0xNN"` status.

    Used in Keep All (R&R) mode so previously superseded runs show their real
    Pass/Fail/Unknown result decoded from the `PRR.PART_FLG` hex byte.
    Non-superseded values are returned unchanged.
    """
    if not isinstance(value, str) or not value.startswith("Superseded"):
        return value
    match = _HEX_FLAG_RE.search(value)
    if not match:
        return value
    flag = int(match.group(1), 16)
    status = _status_from_part_flg(flag)
    return f"{status} - 0x{match.group(1)}"


def _parse_status(value: Any) -> tuple[str, bool, str, bool]:
    """Return `(status, stdf_superseded, raw_status, aborted)` for a DUT flag text."""
    if not isinstance(value, str) or not value:
        return "Unknown", False, "Unknown", False
    match = _HEX_FLAG_RE.search(value)
    flag = int(match.group(1), 16) if match else None
    # PRR.PART_FLG bit 2: abnormal end of testing (issue #210 Exclude Aborted)
    aborted = bool(flag & 0x04) if flag is not None else False
    if value.startswith("Superseded"):
        raw_status = _status_from_part_flg(flag) if flag is not None else "Unknown"
        return "Superseded", True, raw_status, aborted
    if value.startswith("Pass"):
        return "Pass", False, "Pass", aborted
    if value.startswith("Fail"):
        return "Failed", False, "Failed", aborted
    return "Unknown", False, "Unknown", aborted


def parse_dut_record(
    fid: int,
    dut_index: int,
    info: Sequence[Any],
    wafer_index: int | None = None,
) -> DutRecord:
    """Parse one 11-slot row from `getFullDUTInfoFromDutArray` into a `DutRecord`."""
    raw_part_id = info[1] if len(info) > 1 else None
    part_id = str(raw_part_id) if raw_part_id else None
    head, site = _parse_head_site(info[3] if len(info) > 3 else None)
    hbin = _parse_bin(info[6] if len(info) > 6 else None)
    sbin = _parse_bin(info[7] if len(info) > 7 else None)
    raw_wafer_id = info[8] if len(info) > 8 else None
    wafer_id = str(raw_wafer_id) if raw_wafer_id else None
    x, y = _parse_xy(info[9] if len(info) > 9 else None)
    status, stdf_superseded, raw_status, aborted = _parse_status(info[10] if len(info) > 10 else None)
    return DutRecord(
        fid=int(fid),
        dut_index=int(dut_index),
        part_id=part_id,
        head=head,
        site=site,
        hbin=hbin,
        sbin=sbin,
        wafer_id=wafer_id,
        wafer_index=wafer_index,
        x=x,
        y=y,
        status=status,
        stdf_superseded=stdf_superseded,
        raw_status=raw_status,
        aborted=aborted,
    )


def _unique_wafer_index_lookup(
    wafer_info_dict: Mapping[tuple[int, int], Mapping[str, Any]] | None,
) -> tuple[dict[tuple[int, str], int], dict[int, int]]:
    """Build fallback `(fid, wafer_id) -> wafer_index` and single-wafer `fid -> wafer_index` maps."""
    if not wafer_info_dict:
        return {}, {}
    by_fid_wid: dict[tuple[int, str], list[int]] = {}
    by_fid: dict[int, list[int]] = {}
    for (wafer_index, fid), meta in wafer_info_dict.items():
        by_fid.setdefault(int(fid), []).append(int(wafer_index))
        wid = meta.get("WAFER_ID")
        if wid and wid != "N/A":
            by_fid_wid.setdefault((int(fid), str(wid)), []).append(int(wafer_index))
    unique_by_wid = {key: vals[0] for key, vals in by_fid_wid.items() if len(vals) == 1}
    single_by_fid = {fid: vals[0] for fid, vals in by_fid.items() if len(vals) == 1}
    return unique_by_wid, single_by_fid


def build_dut_records(
    full_dut_info: Mapping[int, Mapping[int, Sequence[Any]]],
    wafer_index_map: Mapping[tuple[int, int], int] | None = None,
    wafer_info_dict: Mapping[tuple[int, int], Mapping[str, Any]] | None = None,
    file_temperatures: Mapping[int, float | None] | None = None,
    part_id_pattern: "re.Pattern | None" = None,
) -> dict[int, list[DutRecord]]:
    """Convert `{fid: {dutIndex: full_info_seq}}` into sorted `{fid: [DutRecord]}`.

    Issue #30: `file_temperatures` maps fid -> the file's recorded MIR
    `TST_TEMP` (the untagged fallback) and `part_id_pattern` optionally
    replaces the built-in Part-ID grammar (custom setting); every record
    resolves its `temperature` once here, so the Latest Only keys, the
    temperature groups and the temperature filter all read the SAME value.
    """
    from deps.temperature import resolve_dut_temperature  # lazy: keeps this module import-light

    unique_by_wid, single_by_fid = _unique_wafer_index_lookup(wafer_info_dict)
    temps = file_temperatures or {}
    records_by_fid: dict[int, list[DutRecord]] = {}
    for fid, dut_map in full_dut_info.items():
        fid_int = int(fid)
        file_temp = temps.get(fid_int)
        records: list[DutRecord] = []
        for dut_index in sorted(dut_map):
            info = dut_map[dut_index]
            if not info:
                continue
            dut_int = int(dut_index)
            widx = wafer_index_map.get((fid_int, dut_int)) if wafer_index_map is not None else None
            if widx is None:
                raw_wid = info[8] if len(info) > 8 else None
                if raw_wid:
                    widx = unique_by_wid.get((fid_int, str(raw_wid)))
                if widx is None and len(info) > 9 and info[9] is not None:
                    widx = single_by_fid.get(fid_int)
            rec = parse_dut_record(fid_int, dut_int, info, wafer_index=widx)
            # issue #212: one resolver for the whole app — Part-ID tag wins,
            # the file's recorded TST_TEMP covers untagged IDs
            records.append(
                replace(
                    rec,
                    temperature=resolve_dut_temperature(rec.part_id, file_temp, part_id_pattern),
                )
            )
        records_by_fid[fid_int] = records
    return records_by_fid


def _match_key(rec: DutRecord, match_wafer_xy: bool) -> tuple[Any, ...] | None:
    """The Latest Only supersede key, temperature-scoped (#212): the
    resolved temperature is PREPENDED so a run at one temperature never
    supersedes the same device/die tested at another. Keys keep the RAW
    `PART_ID` (no `part_id_base` normalization — `SN001_T25C` and
    `SN001_T25.0C` keep superseding each other exactly as before, and
    single-temperature sessions behave byte-identically: every record
    carries the same temp value, which cannot split or merge buckets)."""
    wafer_key = rec.wafer_id or ""
    if match_wafer_xy and rec.x is not None and rec.y is not None:
        return ("xy", rec.temperature, wafer_key, rec.x, rec.y)
    if rec.part_id:
        return ("pid", rec.temperature, wafer_key, rec.part_id)
    return None


def compute_latest_only_exclusions(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    selected_fids: Iterable[int],
    fid_ranks: Mapping[int, int] | None = None,
    match_wafer_xy: bool = False,
) -> dict[int, set[int]]:
    """Return `{fid: {excluded_dut_index, ...}}` for wafer-aware Latest Only mode.

    Within `selected_fids` (across all heads and sites):
    - Every STDF-superseded record (`stdf_superseded=True`) is always excluded.
    - Non-STDF-superseded records are bucketed by `(WAFER_ID, PART_ID)` by
      default, or `(WAFER_ID, X, Y)` when `match_wafer_xy=True` and `(X, Y)`
      coordinates are present (falling back to `(WAFER_ID, PART_ID)` for
      non-coordinate DUTs). Every occurrence except the strictly latest one in
      `(fid_rank, dut_index)` order is added to the exclusion map.
    - Records with no matching key (empty/None `part_id` and no `(X, Y)` under
      `match_wafer_xy`) are never cross-superseded.
    """
    selected = set(selected_fids)
    ranks = fid_ranks or {}
    excluded: dict[int, set[int]] = {}
    buckets: dict[tuple[Any, ...], list[tuple[int, int, int]]] = {}

    for fid in selected:
        rank = ranks.get(fid, fid)
        for rec in records_by_fid.get(fid, ()):
            if rec.stdf_superseded:
                excluded.setdefault(fid, set()).add(rec.dut_index)
            else:
                key = _match_key(rec, match_wafer_xy)
                if key is not None:
                    buckets.setdefault(key, []).append((rank, rec.dut_index, fid))

    for occurrences in buckets.values():
        if len(occurrences) <= 1:
            continue
        occurrences.sort()
        for _rank, dut_index, fid in occurrences[:-1]:
            excluded.setdefault(fid, set()).add(dut_index)

    return excluded


def compute_result_exclusions(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    selected_fids: Iterable[int],
    mode: ResultMode = ResultMode.ALL,
    exclude_aborted: bool = False,
    include_superseded: bool = False,
) -> dict[int, set[int]]:
    """Return `{fid: {excluded_dut_index}}` for the result filter (issue #210).

    - `mode = PASS_ONLY` keeps only DUTs whose effective status is "Pass";
      `FAIL_ONLY` keeps only "Failed". "Unknown" (invalid / missing pass-fail
      flag) runs are dropped by both, "All" keeps everything.
    - `exclude_aborted` additionally drops incomplete runs: DUTs whose
      `PRR.PART_FLG` bit 2 (abnormal end of testing) is set, and DUTs with an
      "Unknown" status.
    - With `include_superseded` (Keep All R&R mode) statuses are decoded from
      the raw `PART_FLG` byte, so previously superseded runs classify by their
      true result; otherwise a superseded record is simply excluded.
    """
    if mode == ResultMode.ALL and not exclude_aborted:
        return {}
    excluded: dict[int, set[int]] = {}
    for fid in set(selected_fids):
        for rec in records_by_fid.get(fid, ()):
            status = _effective_status(rec, include_superseded)
            if exclude_aborted and (rec.aborted or status == "Unknown"):
                excluded.setdefault(fid, set()).add(rec.dut_index)
                continue
            if mode == ResultMode.PASS_ONLY and status != "Pass":
                excluded.setdefault(fid, set()).add(rec.dut_index)
            elif mode == ResultMode.FAIL_ONLY and status != "Failed":
                excluded.setdefault(fid, set()).add(rec.dut_index)
    return excluded


def compute_temperature_exclusions(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    selected_fids: Iterable[int],
    checked_temps: Iterable[float | None],
) -> dict[int, set[int]]:
    """Return `{fid: {excluded_dut_index}}` for the temperature filter (#212).

    `checked_temps` lists every CHECKED temperature group (the unresolved
    group participates as ``None``); every DUT whose resolved temperature
    is absent from that set is excluded. Records with ``temperature=None``
    count as the ``None`` group — so a session with no resolvable
    temperatures at all behaves exactly like today when `checked_temps`
    contains ``None`` (its single group).
    """
    checked = set(checked_temps)
    excluded: dict[int, set[int]] = {}
    for fid in set(selected_fids):
        for rec in records_by_fid.get(fid, ()):
            if rec.temperature not in checked:
                excluded.setdefault(fid, set()).add(rec.dut_index)
    return excluded


def _is_superseded(
    rec: DutRecord,
    dut_exclusion: Mapping[int, set[int]],
    include_superseded: bool = False,
) -> bool:
    if rec.dut_index in dut_exclusion.get(rec.fid, ()):
        return True
    return False if include_superseded else rec.stdf_superseded


def _effective_status(rec: DutRecord, include_superseded: bool = False) -> str:
    return rec.raw_status if include_superseded else rec.status


def compute_dut_counts(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    num_files: int,
    dut_exclusion: Mapping[int, set[int]],
    include_superseded: bool = False,
    result_dropped: Mapping[int, set[int]] | None = None,
    manual_dropped: Mapping[int, set[int]] | None = None,
) -> dict[str, list[int]]:
    """Recompute `getDUTCountDict()` with `dut_exclusion` / `include_superseded` applied.

    Issue #210 buckets beyond the supersede policy:
    - `result_dropped` (Pass/Fail/Aborted filter subset) and `manual_dropped`
      (manually excluded DUTs) surface in their own "Excluded" bucket instead
      of being mislabeled as "Superseded".
    - `Total` keeps counting every DUT record, so all buckets still sum to it.
    """
    res_dropped = result_dropped or {}
    man_dropped = manual_dropped or {}
    total = [0] * num_files
    passed = [0] * num_files
    failed = [0] * num_files
    unknown = [0] * num_files
    superseded = [0] * num_files
    excluded = [0] * num_files

    for fid in range(num_files):
        for rec in records_by_fid.get(fid, ()):
            total[fid] += 1
            if (
                rec.dut_index in res_dropped.get(fid, ())
                or rec.dut_index in man_dropped.get(fid, ())
            ):
                # hidden by the issue #210 filters, not by the supersede policy
                excluded[fid] += 1
            elif _is_superseded(rec, dut_exclusion, include_superseded):
                superseded[fid] += 1
            else:
                status = _effective_status(rec, include_superseded)
                if status == "Pass":
                    passed[fid] += 1
                elif status == "Failed":
                    failed[fid] += 1
                else:
                    unknown[fid] += 1

    return {
        "Total": total,
        "Pass": passed,
        "Failed": failed,
        "Unknown": unknown,
        "Superseded": superseded,
        "Excluded": excluded,
    }


def compute_dut_counts_on_conditions(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    head: int,
    site: int,
    wafer_index: int,
    fid: int,
    dut_exclusion: Mapping[int, set[int]],
    include_superseded: bool = False,
    result_dropped: Mapping[int, set[int]] | None = None,
    manual_dropped: Mapping[int, set[int]] | None = None,
) -> list[int]:
    """Recompute `[Pass, Failed, Unknown, Superseded, Excluded]` matching `getDUTCountOnConditions`.

    The issue #210 `Excluded` bucket holds DUTs hidden by the result filter
    (`result_dropped`) or by a manual exclusion (`manual_dropped`) so they are
    not mislabeled as "Superseded"; all buckets still sum to the total.
    """
    res_dropped = result_dropped or {}
    man_dropped = manual_dropped or {}
    passed = 0
    failed = 0
    unknown = 0
    superseded = 0
    excluded = 0

    fids = [fid] if fid != -1 else list(records_by_fid.keys())
    for cur_fid in fids:
        for rec in records_by_fid.get(cur_fid, ()):
            if head not in (-1, rec.head):
                continue
            if site not in (-1, rec.site):
                continue
            if wafer_index not in (-1, rec.wafer_index):
                continue
            if (
                rec.dut_index in res_dropped.get(cur_fid, ())
                or rec.dut_index in man_dropped.get(cur_fid, ())
            ):
                # hidden by the issue #210 filters, not by the supersede policy
                excluded += 1
            elif _is_superseded(rec, dut_exclusion, include_superseded):
                superseded += 1
            else:
                status = _effective_status(rec, include_superseded)
                if status == "Pass":
                    passed += 1
                elif status == "Failed":
                    failed += 1
                else:
                    unknown += 1

    return [passed, failed, unknown, superseded, excluded]


def compute_bin_stats(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    num_files: int,
    head: int,
    site: int,
    is_hbin: bool,
    dut_exclusion: Mapping[int, set[int]],
    include_superseded: bool = False,
) -> dict[int, list[int]]:
    """Recompute `{bin_num: [count per file]}` matching `DatabaseFetcherRust.getBinStats`."""
    stats: dict[int, list[int]] = {}
    for fid in range(num_files):
        for rec in records_by_fid.get(fid, ()):
            if rec.head != head:
                continue
            if site not in (-1, rec.site):
                continue
            if _is_superseded(rec, dut_exclusion, include_superseded):
                continue
            bin_num = rec.hbin if is_hbin else rec.sbin
            if bin_num is None:
                continue
            counts = stats.setdefault(bin_num, [0] * num_files)
            counts[fid] += 1
    return stats


def compute_wafer_coords(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    wafer_index: int,
    sites: Sequence[int],
    fid: int,
    dut_exclusion: Mapping[int, set[int]],
    include_superseded: bool = False,
) -> dict[int, dict[str, np.ndarray]]:
    """Recompute `{sbin: {"x": ndarray, "y": ndarray}}` matching `getWaferCoordsDict`."""
    if not sites:
        return {}
    all_sites = -1 in sites
    site_set = set(sites)
    grouped: dict[int, tuple[list[int], list[int]]] = {}

    for rec in records_by_fid.get(fid, ()):
        if rec.wafer_index != wafer_index:
            continue
        if _is_superseded(rec, dut_exclusion, include_superseded):
            continue
        if rec.x is None or rec.y is None or rec.sbin is None or rec.site is None:
            continue
        if all_sites:
            if rec.site < 0:
                continue
        elif rec.site not in site_set:
            continue
        xs, ys = grouped.setdefault(rec.sbin, ([], []))
        xs.append(rec.x)
        ys.append(rec.y)

    return {
        sbin: {"x": np.array(xs), "y": np.array(ys)}
        for sbin, (xs, ys) in grouped.items()
    }


def compute_stacked_wafer(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    sites: Sequence[int],
    file_ids: Sequence[int],
    dut_exclusion: Mapping[int, set[int]],
    include_superseded: bool = False,
) -> dict[int, dict[str, np.ndarray]]:
    """Recompute `{fail_count: {"x": ndarray, "y": ndarray}}` matching `getStackedWaferData`."""
    if not sites or not file_ids:
        return {}
    all_sites = -1 in sites
    site_set = set(sites)
    fail_dist: dict[tuple[int, int], int] = {}

    for fid in file_ids:
        for rec in records_by_fid.get(fid, ()):
            if rec.head is None or rec.head < 0:
                continue
            if _is_superseded(rec, dut_exclusion, include_superseded):
                continue
            if rec.x is None or rec.y is None or rec.site is None:
                continue
            if all_sites:
                if rec.site < 0:
                    continue
            elif rec.site not in site_set:
                continue
            coord = (rec.x, rec.y)
            prev = fail_dist.setdefault(coord, 0)
            if _effective_status(rec, include_superseded) == "Failed":
                fail_dist[coord] = prev + 1

    grouped: dict[int, tuple[list[int], list[int]]] = {}
    for (x, y), count in fail_dist.items():
        xs, ys = grouped.setdefault(count, ([], []))
        xs.append(x)
        ys.append(y)

    return {
        count: {"x": np.array(xs), "y": np.array(ys)}
        for count, (xs, ys) in grouped.items()
    }
