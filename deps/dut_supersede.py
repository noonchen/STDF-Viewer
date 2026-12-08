"""Multi-file, wafer-aware "Latest Only" DUT supersede engine (issue #208).

Pure-Python, Qt-free logic used by `DataInterface` when the user enables the
"Latest Only" toggle in the "DUT Selection" tab:

- **Merge utility loads**: merge order is authoritative (`rank = fid`, and
  within a single merged `Fid` the ascending `DUTIndex` order is the merge
  order — no timestamp re-ordering).
- **Open button loads**: file completion timestamp (`MRR.FINISH_T`, falling
  back to `MIR.START_T`, tie-broken by `Fid`) determines which run is latest.
- **Wafer-aware matching**: keys are `(WAFER_ID, PART_ID)` (case-sensitive).
  Same `PART_ID` on two different wafers stays distinct; no-wafer DUTs
  (`None`/`""`) share the bare-`PART_ID` bucket `("", PART_ID)`. Empty or
  missing `PART_ID`s are never cross-superseded.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import numpy as np

_HEAD_SITE_RE = re.compile(r"Head\s+(-?\d+)\s+-\s+Site\s+(-?\d+)")
_BIN_RE = re.compile(r"^Bin\s+(-?\d+)$")
_XY_RE = re.compile(r"^\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)$")
_STDF_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})\s*\(UTC([+-])(\d{1,2})(?::?(\d{2}))?\)$"
)
_PLAIN_DT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})$")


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


def _parse_status(value: Any) -> tuple[str, bool]:
    if not isinstance(value, str) or not value:
        return "Unknown", False
    if value.startswith("Superseded"):
        return "Superseded", True
    if value.startswith("Pass"):
        return "Pass", False
    if value.startswith("Fail"):
        return "Failed", False
    return "Unknown", False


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
    status, stdf_superseded = _parse_status(info[10] if len(info) > 10 else None)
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
) -> dict[int, list[DutRecord]]:
    """Convert `{fid: {dutIndex: full_info_seq}}` into sorted `{fid: [DutRecord]}`."""
    unique_by_wid, single_by_fid = _unique_wafer_index_lookup(wafer_info_dict)
    records_by_fid: dict[int, list[DutRecord]] = {}
    for fid, dut_map in full_dut_info.items():
        fid_int = int(fid)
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
            records.append(parse_dut_record(fid_int, dut_int, info, wafer_index=widx))
        records_by_fid[fid_int] = records
    return records_by_fid


def compute_latest_only_exclusions(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    selected_fids: Iterable[int],
    fid_ranks: Mapping[int, int] | None = None,
) -> dict[int, set[int]]:
    """Return `{fid: {excluded_dut_index, ...}}` for wafer-aware Latest Only mode.

    Within `selected_fids` (across all heads and sites):
    - Every STDF-superseded record (`stdf_superseded=True`) is always excluded.
    - Non-STDF-superseded records with a non-empty `part_id` are bucketed by
      `(wafer_id or "", part_id)` and ordered by `(fid_rank, dut_index)`. Every
      occurrence except the strictly latest one is added to the exclusion map.
    - Empty/None `part_id` records are never cross-superseded.
    """
    selected = set(selected_fids)
    ranks = fid_ranks or {}
    excluded: dict[int, set[int]] = {}
    buckets: dict[tuple[str, str], list[tuple[int, int, int]]] = {}

    for fid in selected:
        rank = ranks.get(fid, fid)
        for rec in records_by_fid.get(fid, ()):
            if rec.stdf_superseded:
                excluded.setdefault(fid, set()).add(rec.dut_index)
            elif rec.part_id:
                key = (rec.wafer_id or "", rec.part_id)
                buckets.setdefault(key, []).append((rank, rec.dut_index, fid))

    for occurrences in buckets.values():
        if len(occurrences) <= 1:
            continue
        occurrences.sort()
        for _rank, dut_index, fid in occurrences[:-1]:
            excluded.setdefault(fid, set()).add(dut_index)

    return excluded


def _is_superseded(rec: DutRecord, dut_exclusion: Mapping[int, set[int]]) -> bool:
    return rec.stdf_superseded or rec.dut_index in dut_exclusion.get(rec.fid, ())


def compute_dut_counts(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    num_files: int,
    dut_exclusion: Mapping[int, set[int]],
) -> dict[str, list[int]]:
    """Recompute `getDUTCountDict()` with `dut_exclusion` applied."""
    total = [0] * num_files
    passed = [0] * num_files
    failed = [0] * num_files
    unknown = [0] * num_files
    superseded = [0] * num_files

    for fid in range(num_files):
        for rec in records_by_fid.get(fid, ()):
            total[fid] += 1
            if _is_superseded(rec, dut_exclusion):
                superseded[fid] += 1
            elif rec.status == "Pass":
                passed[fid] += 1
            elif rec.status == "Failed":
                failed[fid] += 1
            else:
                unknown[fid] += 1

    return {
        "Total": total,
        "Pass": passed,
        "Failed": failed,
        "Unknown": unknown,
        "Superseded": superseded,
    }


def compute_dut_counts_on_conditions(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    head: int,
    site: int,
    wafer_index: int,
    fid: int,
    dut_exclusion: Mapping[int, set[int]],
) -> list[int]:
    """Recompute `[Pass, Failed, Unknown, Superseded]` matching `getDUTCountOnConditions`."""
    passed = 0
    failed = 0
    unknown = 0
    superseded = 0

    fids = [fid] if fid != -1 else list(records_by_fid.keys())
    for cur_fid in fids:
        for rec in records_by_fid.get(cur_fid, ()):
            if head not in (-1, rec.head):
                continue
            if site not in (-1, rec.site):
                continue
            if wafer_index not in (-1, rec.wafer_index):
                continue
            if _is_superseded(rec, dut_exclusion):
                superseded += 1
            elif rec.status == "Pass":
                passed += 1
            elif rec.status == "Failed":
                failed += 1
            else:
                unknown += 1

    return [passed, failed, unknown, superseded]


def compute_bin_stats(
    records_by_fid: Mapping[int, Sequence[DutRecord]],
    num_files: int,
    head: int,
    site: int,
    is_hbin: bool,
    dut_exclusion: Mapping[int, set[int]],
) -> dict[int, list[int]]:
    """Recompute `{bin_num: [count per file]}` matching `DatabaseFetcherRust.getBinStats`."""
    stats: dict[int, list[int]] = {}
    for fid in range(num_files):
        for rec in records_by_fid.get(fid, ()):
            if rec.head != head:
                continue
            if site not in (-1, rec.site):
                continue
            if _is_superseded(rec, dut_exclusion):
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
        if _is_superseded(rec, dut_exclusion):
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
            if _is_superseded(rec, dut_exclusion):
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
            if rec.status == "Failed":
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
