"""Unit tests for deps/dut_supersede.py (issue #208 multi-file Latest Only).

Pure Python tests covering:
- Timestamp normalization (DST/UTC offsets, FINISH_T/START_T fallback, plain strings)
- Merge vs. Open file ranking
- Wafer-aware `(WAFER_ID, PART_ID)` supersede across opened and merged files
- DUT count, bin stat, wafer coordinate, and stacked wafer aggregation parity
"""

import numpy as np

from deps.dut_supersede import (
    ResultMode,
    SupersedeMode,
    build_dut_records,
    compute_bin_stats,
    compute_dut_counts,
    compute_dut_counts_on_conditions,
    compute_latest_fid_ranks,
    compute_latest_only_exclusions,
    compute_result_exclusions,
    compute_stacked_wafer,
    compute_wafer_coords,
    file_dates_from_rows,
    normalize_stdf_timestamp,
    parse_dut_record,
    resolve_superseded_flag_text,
)


def make_full_row(
    fid: int = 0,
    part_id: str | None = "P1",
    head: int = 1,
    site: int = 0,
    hbin: int | None = 1,
    sbin: int | None = 1,
    wafer_id: str | None = None,
    xy: tuple[int, int] | None = None,
    dut_flag: str | None = "Pass - 0x00",
) -> list:
    """Build an 11-slot list matching `DatabaseFetcherRust.getFullDUTInfoFromDutArray`."""
    return [
        fid,
        part_id,
        "",
        f"Head {head} - Site {site}",
        10,
        "12 ms",
        f"Bin {hbin}" if hbin is not None else None,
        f"Bin {sbin}" if sbin is not None else None,
        wafer_id,
        f"({xy[0]}, {xy[1]})" if xy is not None else None,
        dut_flag,
    ]


class TestTimestampAndRanking:
    def test_dst_fallback_orders_by_utc_instant(self):
        # 02:30 UTC+02:00 == 00:30 UTC (earlier)
        # 02:15 UTC+01:00 == 01:15 UTC (later, after DST fallback)
        earlier = normalize_stdf_timestamp("2026-10-25 02:30:00 (UTC+02:00)")
        later = normalize_stdf_timestamp("2026-10-25 02:15:00 (UTC+01:00)")
        assert earlier < later

    def test_short_utc_offset_normalizes(self):
        t0 = normalize_stdf_timestamp("2026-01-01 10:00:00 (UTC+0)")
        t1 = normalize_stdf_timestamp("2026-01-01 10:00:00 (UTC-05:00)")
        # 10:00 UTC+0 < 15:00 UTC
        assert t0 < t1

    def test_open_mode_ranks_by_finish_t_ignoring_fid(self):
        file_dates = {
            0: (1, "2026-01-03 10:00:00 (UTC+00:00)", "2026-01-03 08:00:00 (UTC+00:00)"),
            1: (1, "2026-01-01 10:00:00 (UTC+00:00)", "2026-01-01 08:00:00 (UTC+00:00)"),
            2: (1, "2026-01-02 10:00:00 (UTC+00:00)", ""),
        }
        assert compute_latest_fid_ranks(file_dates, force_merge_order=False) == {1: 0, 2: 1, 0: 2}

    def test_open_mode_falls_back_to_start_t(self):
        file_dates = {
            0: (1, "", "2026-01-05 09:00:00 (UTC+00:00)"),
            1: (1, "2026-01-04 12:00:00 (UTC+00:00)", "2026-01-04 10:00:00 (UTC+00:00)"),
        }
        assert compute_latest_fid_ranks(file_dates, force_merge_order=False) == {1: 0, 0: 1}

    def test_open_mode_breaks_timestamp_ties_by_fid(self):
        file_dates = {
            0: (1, "2026-01-01 10:00:00 (UTC+00:00)", ""),
            1: (1, "2026-01-01 10:00:00 (UTC+00:00)", ""),
        }
        assert compute_latest_fid_ranks(file_dates, force_merge_order=False) == {0: 0, 1: 1}

    def test_merge_mode_implicit_from_subfids_ignores_timestamps(self):
        # Fid 0 has 2 merged subfiles and a later timestamp than Fid 1,
        # but merge order keeps Fid 0 < Fid 1.
        file_dates = {
            0: (2, "2026-01-09 10:00:00 (UTC+00:00)", ""),
            1: (1, "2026-01-01 10:00:00 (UTC+00:00)", ""),
        }
        assert compute_latest_fid_ranks(file_dates, force_merge_order=None) == {0: 0, 1: 1}

    def test_merge_mode_explicit_overrides_single_file_groups(self):
        # MergePanel with 2 groups of 1 file each: Fid order wins over timestamps.
        file_dates = {
            0: (1, "2026-01-09 10:00:00 (UTC+00:00)", ""),
            1: (1, "2026-01-01 10:00:00 (UTC+00:00)", ""),
        }
        assert compute_latest_fid_ranks(file_dates, force_merge_order=True) == {0: 0, 1: 1}

    def test_file_dates_from_rows_takes_latest_per_fid(self):
        rows = [
            (0, "FINISH_T", 0, "2026-01-01 10:00:00 (UTC+00:00)"),
            (0, "FINISH_T", 1, "2026-01-05 10:00:00 (UTC+00:00)"),
            (1, "START_T", 0, "2026-01-02 08:00:00 (UTC+00:00)"),
        ]
        out = file_dates_from_rows(rows, {0: 2, 1: 1})
        assert out == {
            0: (2, "2026-01-05 10:00:00 (UTC+00:00)", ""),
            1: (1, "", "2026-01-02 08:00:00 (UTC+00:00)"),
        }


class TestParseDutRecord:
    def test_parses_all_fields(self):
        row = make_full_row(
            fid=2,
            part_id="SN-42",
            head=1,
            site=3,
            hbin=5,
            sbin=12,
            wafer_id="W01",
            xy=(-4, 9),
            dut_flag="Failed - 0x08",
        )
        rec = parse_dut_record(2, 7, row, wafer_index=1)
        assert rec.fid == 2
        assert rec.dut_index == 7
        assert rec.part_id == "SN-42"
        assert rec.head == 1
        assert rec.site == 3
        assert rec.hbin == 5
        assert rec.sbin == 12
        assert rec.wafer_id == "W01"
        assert rec.wafer_index == 1
        assert rec.x == -4
        assert rec.y == 9
        assert rec.status == "Failed"
        assert rec.stdf_superseded is False

    def test_unknown_with_null_flag_uses_prefix_not_hex(self):
        # SQLite printf("%s - 0x%02X", 'Unknown', NULL) renders "Unknown - 0x00".
        row = make_full_row(dut_flag="Unknown - 0x00")
        rec = parse_dut_record(0, 1, row)
        assert rec.status == "Unknown"
        assert rec.stdf_superseded is False

    def test_superseded_flag_detected(self):
        row = make_full_row(dut_flag="Superseded - 0x01")
        rec = parse_dut_record(0, 1, row)
        assert rec.status == "Superseded"
        assert rec.stdf_superseded is True


class TestComputeLatestOnlyExclusions:
    def test_open_files_latest_timestamp_wins(self):
        full = {
            0: {1: make_full_row(0, "SN1", dut_flag="Pass - 0x00")},
            1: {1: make_full_row(1, "SN1", dut_flag="Failed - 0x08")},
        }
        records = build_dut_records(full)
        # File 0 is newer than File 1 -> File 1 is superseded even though Fid 1 > Fid 0.
        ranks = {1: 0, 0: 1}
        excl = compute_latest_only_exclusions(records, [0, 1], ranks)
        assert excl == {1: {1}}

    def test_merged_single_group_last_dut_index_wins(self):
        # Single merge group (Fid=0): file A (DUT 1,2) followed by file B (DUT 3,4).
        full = {
            0: {
                1: make_full_row(0, "SN1", dut_flag="Failed - 0x08"),
                2: make_full_row(0, "SN2", dut_flag="Pass - 0x00"),
                3: make_full_row(0, "SN1", dut_flag="Pass - 0x00"),
            }
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0], {0: 0})
        assert excl == {0: {1}}

    def test_wafer_aware_same_part_different_wafer_kept(self):
        full = {
            0: {
                1: make_full_row(0, "1", wafer_id="W01", xy=(0, 0)),
                2: make_full_row(0, "2", wafer_id="W01", xy=(1, 0)),
            },
            1: {
                1: make_full_row(1, "1", wafer_id="W02", xy=(0, 0)),
                2: make_full_row(1, "2", wafer_id="W02", xy=(1, 0)),
            },
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1})
        assert excl == {}

    def test_wafer_aware_same_part_same_wafer_superseded_while_other_wafer_kept(self):
        full = {
            0: {1: make_full_row(0, "1", wafer_id="W01", xy=(0, 0), dut_flag="Failed - 0x08")},
            1: {1: make_full_row(1, "1", wafer_id="W01", xy=(0, 0), dut_flag="Pass - 0x00")},
            2: {1: make_full_row(2, "1", wafer_id="W02", xy=(0, 0), dut_flag="Pass - 0x00")},
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1, 2], {0: 0, 1: 1, 2: 2})
        assert excl == {0: {1}}

    def test_no_wafer_none_and_empty_share_bare_part_id_bucket(self):
        full = {
            0: {1: make_full_row(0, "SN1", wafer_id=None)},
            1: {1: make_full_row(1, "SN1", wafer_id="")},
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1})
        assert excl == {0: {1}}

    def test_wafer_dut_does_not_collide_with_no_wafer_dut(self):
        full = {
            0: {1: make_full_row(0, "1", wafer_id="W01")},
            1: {1: make_full_row(1, "1", wafer_id=None)},
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1})
        assert excl == {}

    def test_empty_and_none_part_ids_never_cross_supersede(self):
        full = {
            0: {
                1: make_full_row(0, ""),
                2: make_full_row(0, None),
            },
            1: {
                1: make_full_row(1, ""),
                2: make_full_row(1, None),
            },
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1})
        assert excl == {}

    def test_case_sensitive_part_id_matching(self):
        full = {
            0: {1: make_full_row(0, "sn1")},
            1: {1: make_full_row(1, "SN1")},
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1})
        assert excl == {}

    def test_cross_site_retest_still_supersedes_earlier_site(self):
        full = {
            0: {1: make_full_row(0, "SN1", head=1, site=0, dut_flag="Failed - 0x08")},
            1: {1: make_full_row(1, "SN1", head=1, site=1, dut_flag="Pass - 0x00")},
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1})
        assert excl == {0: {1}}

    def test_unselected_file_neither_supersedes_nor_gets_excluded(self):
        full = {
            0: {1: make_full_row(0, "SN1", dut_flag="Failed - 0x08")},
            1: {1: make_full_row(1, "SN1", dut_flag="Pass - 0x00")},
        }
        records = build_dut_records(full)
        assert compute_latest_only_exclusions(records, [0], {0: 0, 1: 1}) == {}
        assert compute_latest_only_exclusions(records, [1], {0: 0, 1: 1}) == {}

    def test_stdf_superseded_excluded_without_killing_valid_earlier_row(self):
        full = {
            0: {
                1: make_full_row(0, "SN1", dut_flag="Superseded - 0x01"),
                2: make_full_row(0, "SN1", dut_flag="Pass - 0x00"),
            },
            1: {
                1: make_full_row(1, "SN1", dut_flag="Superseded - 0x01"),
            },
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1})
        # (0, 2) is the only non-STDF-superseded row, so it survives.
        assert excl == {0: {1}, 1: {1}}


class TestAggregations:
    def _sample_records(self):
        full = {
            0: {
                1: make_full_row(
                    0, "1", head=1, site=0, hbin=2, sbin=20, wafer_id="W01", xy=(0, 0),
                    dut_flag="Failed - 0x08",
                ),
                2: make_full_row(
                    0, "2", head=1, site=1, hbin=1, sbin=10, wafer_id="W01", xy=(1, 0),
                    dut_flag="Pass - 0x00",
                ),
                3: make_full_row(
                    0, "3", head=1, site=0, hbin=3, sbin=30, wafer_id="W01", xy=(2, 0),
                    dut_flag="Unknown - 0x10",
                ),
            },
            1: {
                1: make_full_row(
                    1, "1", head=1, site=0, hbin=1, sbin=10, wafer_id="W01", xy=(0, 0),
                    dut_flag="Pass - 0x00",
                ),
                2: make_full_row(
                    1, "1", head=1, site=1, hbin=2, sbin=20, wafer_id="W02", xy=(0, 0),
                    dut_flag="Failed - 0x08",
                ),
            },
        }
        wafer_index_map = {
            (0, 1): 1,
            (0, 2): 1,
            (0, 3): 1,
            (1, 1): 1,
            (1, 2): 2,
        }
        records = build_dut_records(full, wafer_index_map=wafer_index_map)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1})
        return records, excl

    def test_compute_dut_counts(self):
        records, excl = self._sample_records()
        # (0, 1) superseded by (1, 1); (1, 2) on W02 kept.
        counts = compute_dut_counts(records, 2, excl)
        assert counts == {
            "Total": [3, 2],
            "Pass": [1, 1],
            "Failed": [0, 1],
            "Unknown": [1, 0],
            "Superseded": [1, 0],
            "Excluded": [0, 0],
        }

    def test_compute_dut_counts_on_conditions(self):
        records, excl = self._sample_records()
        # File 0, head 1, all sites: Pass=1, Failed=0, Unknown=1, Superseded=1
        assert compute_dut_counts_on_conditions(records, 1, -1, -1, 0, excl) == [1, 0, 1, 1, 0]
        # File 0, site 0 only: Pass=0, Failed=0, Unknown=1, Superseded=1
        assert compute_dut_counts_on_conditions(records, 1, 0, -1, 0, excl) == [0, 0, 1, 1, 0]
        # File 1, wafer 2: Pass=0, Failed=1, Unknown=0, Superseded=0
        assert compute_dut_counts_on_conditions(records, -1, -1, 2, 1, excl) == [0, 1, 0, 0, 0]

    def test_compute_bin_stats(self):
        records, excl = self._sample_records()
        # HBIN all sites: file 0 keeps HBIN 1 (dut 2) & 3 (dut 3); file 1 keeps HBIN 1 & 2.
        hbins = compute_bin_stats(records, 2, 1, -1, is_hbin=True, dut_exclusion=excl)
        assert hbins == {1: [1, 1], 2: [0, 1], 3: [1, 0]}
        # SBIN site 0 only: file 0 keeps SBIN 30; file 1 keeps SBIN 10.
        sbins = compute_bin_stats(records, 2, 1, 0, is_hbin=False, dut_exclusion=excl)
        assert sbins == {10: [0, 1], 30: [1, 0]}

    def test_compute_wafer_coords(self):
        records, excl = self._sample_records()
        coords = compute_wafer_coords(records, 1, [-1], 0, excl)
        # (0, 1) at (0, 0) was superseded, so only SBIN 10 at (1, 0) and SBIN 30 at (2, 0) remain.
        assert set(coords.keys()) == {10, 30}
        assert np.array_equal(coords[10]["x"], np.array([1]))
        assert np.array_equal(coords[10]["y"], np.array([0]))
        assert np.array_equal(coords[30]["x"], np.array([2]))

    def test_compute_stacked_wafer_seeds_zero_and_excludes_superseded(self):
        records, excl = self._sample_records()
        stacked = compute_stacked_wafer(records, [-1], [0, 1], excl)
        # Active dies:
        #   (0, 2) Pass at (1, 0) -> fail_count 0
        #   (0, 3) Unknown at (2, 0) -> fail_count 0
        #   (1, 1) Pass at (0, 0) -> fail_count 0
        #   (1, 2) Failed at (0, 0) -> fail_count 1 at (0, 0)
        # Superseded (0, 1) Failed at (0, 0) MUST NOT add a second fail!
        assert set(stacked.keys()) == {0, 1}
        zeros = set(zip(stacked[0]["x"].tolist(), stacked[0]["y"].tolist(), strict=True))
        ones = set(zip(stacked[1]["x"].tolist(), stacked[1]["y"].tolist(), strict=True))
        assert zeros == {(1, 0), (2, 0)}
        assert ones == {(0, 0)}


class TestKeepAllAndWaferXY:
    def test_supersede_mode_values(self):
        assert SupersedeMode.DEFAULT == "default"
        assert SupersedeMode.LATEST_ONLY == "latest"
        assert SupersedeMode.KEEP_ALL == "keep_all"

    def test_resolve_superseded_flag_text_decodes_raw_part_flg_bits(self):
        assert resolve_superseded_flag_text("Superseded - 0x01") == "Pass - 0x01"
        assert resolve_superseded_flag_text("Superseded - 0x03") == "Pass - 0x03"
        assert resolve_superseded_flag_text("Superseded - 0x09") == "Failed - 0x09"
        assert resolve_superseded_flag_text("Superseded - 0x11") == "Unknown - 0x11"
        assert resolve_superseded_flag_text("Superseded - 0x19") == "Unknown - 0x19"
        # Non-superseded text is preserved unchanged
        assert resolve_superseded_flag_text("Pass - 0x00") == "Pass - 0x00"
        assert resolve_superseded_flag_text("Failed - 0x08") == "Failed - 0x08"
        assert resolve_superseded_flag_text("Unknown - 0x00") == "Unknown - 0x00"

    def test_parse_dut_record_preserves_raw_status_on_superseded_rows(self):
        rec_pass = parse_dut_record(0, 1, make_full_row(dut_flag="Superseded - 0x01"))
        rec_fail = parse_dut_record(0, 2, make_full_row(dut_flag="Superseded - 0x09"))
        rec_unkn = parse_dut_record(0, 3, make_full_row(dut_flag="Superseded - 0x11"))
        assert (rec_pass.status, rec_pass.raw_status, rec_pass.stdf_superseded) == (
            "Superseded",
            "Pass",
            True,
        )
        assert (rec_fail.status, rec_fail.raw_status, rec_fail.stdf_superseded) == (
            "Superseded",
            "Failed",
            True,
        )
        assert (rec_unkn.status, rec_unkn.raw_status, rec_unkn.stdf_superseded) == (
            "Superseded",
            "Unknown",
            True,
        )

    def test_wafer_xy_match_handles_reset_part_ids_on_partial_retest(self):
        # Pass 1 (fid 0, W01): die (0, 0) PART_ID="1" Pass, die (5, 12) PART_ID="42" Failed
        # Pass 2 (fid 1, W01): retest of die (5, 12) with prober-reset PART_ID="1" Pass
        # Pass 3 (fid 2, W02): different wafer W02 die (5, 12) PART_ID="1" Failed
        full = {
            0: {
                1: make_full_row(0, "1", wafer_id="W01", xy=(0, 0), dut_flag="Pass - 0x00"),
                2: make_full_row(0, "42", wafer_id="W01", xy=(5, 12), dut_flag="Failed - 0x08"),
            },
            1: {
                1: make_full_row(1, "1", wafer_id="W01", xy=(5, 12), dut_flag="Pass - 0x00"),
            },
            2: {
                1: make_full_row(2, "1", wafer_id="W02", xy=(5, 12), dut_flag="Failed - 0x08"),
            },
        }
        records = build_dut_records(full)
        ranks = {0: 0, 1: 1, 2: 2}

        # Default PART_ID mode wrongly drops (0, 1) (PART_ID="1" at (0, 0))
        excl_pid = compute_latest_only_exclusions(records, [0, 1, 2], ranks, match_wafer_xy=False)
        assert excl_pid == {0: {1}}

        # Wafer (X, Y) mode drops (0, 2) (die (5, 12) on W01) and keeps (0, 1) and W02 (2, 1)!
        excl_xy = compute_latest_only_exclusions(records, [0, 1, 2], ranks, match_wafer_xy=True)
        assert excl_xy == {0: {2}}

    def test_wafer_xy_match_dedups_blank_part_id_and_falls_back_for_ft_duts(self):
        full = {
            0: {
                1: make_full_row(0, "", wafer_id="W01", xy=(3, 4), dut_flag="Failed - 0x08"),
                2: make_full_row(0, "FT-1", wafer_id=None, xy=None, dut_flag="Failed - 0x08"),
            },
            1: {
                1: make_full_row(1, None, wafer_id="W01", xy=(3, 4), dut_flag="Pass - 0x00"),
                2: make_full_row(1, "FT-1", wafer_id=None, xy=None, dut_flag="Pass - 0x00"),
            },
        }
        records = build_dut_records(full)
        excl = compute_latest_only_exclusions(records, [0, 1], {0: 0, 1: 1}, match_wafer_xy=True)
        assert excl == {0: {1, 2}}

    def test_keep_all_aggregations_restore_stdf_superseded_runs(self):
        # Single file R&R study: 3 runs of SN1, first two STDF-superseded (1 fail, 1 pass),
        # third active (pass).
        full = {
            0: {
                1: make_full_row(
                    0, "SN1", head=1, site=0, hbin=2, sbin=20, wafer_id="W01", xy=(0, 0),
                    dut_flag="Superseded - 0x09",
                ),
                2: make_full_row(
                    0, "SN1", head=1, site=0, hbin=1, sbin=10, wafer_id="W01", xy=(0, 0),
                    dut_flag="Superseded - 0x01",
                ),
                3: make_full_row(
                    0, "SN1", head=1, site=0, hbin=1, sbin=10, wafer_id="W01", xy=(0, 0),
                    dut_flag="Pass - 0x00",
                ),
            }
        }
        records = build_dut_records(full, wafer_index_map={(0, 1): 1, (0, 2): 1, (0, 3): 1})

        # Keep All (include_superseded=True): 0 superseded, 2 pass, 1 failed!
        counts = compute_dut_counts(records, 1, {}, include_superseded=True)
        assert counts == {
            "Total": [3],
            "Pass": [2],
            "Failed": [1],
            "Unknown": [0],
            "Superseded": [0],
            "Excluded": [0],
        }
        assert compute_dut_counts_on_conditions(
            records, 1, 0, -1, 0, {}, include_superseded=True
        ) == [2, 1, 0, 0, 0]
        assert compute_bin_stats(
            records, 1, 1, -1, is_hbin=True, dut_exclusion={}, include_superseded=True
        ) == {1: [2], 2: [1]}
        coords = compute_wafer_coords(records, 1, [-1], 0, {}, include_superseded=True)
        assert len(coords[10]["x"]) == 2
        assert len(coords[20]["x"]) == 1
        stacked = compute_stacked_wafer(records, [-1], [0], {}, include_superseded=True)
        assert set(stacked.keys()) == {1}  # 1 failed run at (0, 0)
        assert stacked[1]["x"].tolist() == [0]


class TestResultFilter:
    """Issue #210: Pass Only / Fail Only / Exclude Aborted + manual exclusion."""

    def test_result_mode_values(self):
        assert ResultMode.ALL == "all"
        assert ResultMode.PASS_ONLY == "pass_only"
        assert ResultMode.FAIL_ONLY == "fail_only"

    def test_parse_dut_record_decodes_aborted_bit(self):
        # PRR.PART_FLG bit 2 (0x04): abnormal end of testing
        assert parse_dut_record(0, 1, make_full_row(dut_flag="Pass - 0x00")).aborted is False
        assert parse_dut_record(0, 1, make_full_row(dut_flag="Failed - 0x08")).aborted is False
        assert parse_dut_record(0, 1, make_full_row(dut_flag="Pass - 0x04")).aborted is True
        assert parse_dut_record(0, 1, make_full_row(dut_flag="Failed - 0x0C")).aborted is True
        # aborted + failed bits on a superseded row keep the decoded raw status
        rec = parse_dut_record(0, 1, make_full_row(dut_flag="Superseded - 0x0C"))
        assert rec.status == "Superseded"
        assert rec.raw_status == "Failed"
        assert rec.aborted is True
        # NULL flag renders "Unknown - 0x00": no abort bit, Unknown status
        rec = parse_dut_record(0, 1, make_full_row(dut_flag="Unknown - 0x00"))
        assert rec.status == "Unknown"
        assert rec.aborted is False

    def _result_records(self):
        full = {
            0: {
                1: make_full_row(0, "P-PASS", hbin=1, sbin=1, dut_flag="Pass - 0x00"),
                2: make_full_row(0, "P-FAIL", hbin=2, sbin=2, dut_flag="Failed - 0x08"),
                3: make_full_row(0, "P-UNK", hbin=3, sbin=3, dut_flag="Unknown - 0x10"),
                4: make_full_row(0, "P-ABRT", hbin=4, sbin=4, dut_flag="Failed - 0x04"),
                5: make_full_row(0, None, hbin=5, sbin=5, dut_flag="Unknown - 0x00"),
            }
        }
        return build_dut_records(full)

    def test_result_filter_off_returns_empty(self):
        records = self._result_records()
        assert compute_result_exclusions(records, [0], ResultMode.ALL) == {}
        assert compute_result_exclusions(records, [0], ResultMode.ALL, exclude_aborted=False) == {}

    def test_pass_only_drops_fails_and_unknowns(self):
        records = self._result_records()
        excl = compute_result_exclusions(records, [0], ResultMode.PASS_ONLY)
        assert excl == {0: {2, 3, 4, 5}}

    def test_fail_only_drops_passes_and_unknowns(self):
        records = self._result_records()
        excl = compute_result_exclusions(records, [0], ResultMode.FAIL_ONLY)
        assert excl == {0: {1, 3, 5}}

    def test_exclude_aborted_alone_drops_aborted_and_unknown(self):
        records = self._result_records()
        # DUT 4 carries PART_FLG bit 2 (aborted), DUT 3 & 5 have no valid result
        assert compute_result_exclusions(records, [0], ResultMode.ALL, exclude_aborted=True) == {
            0: {3, 4, 5}
        }

    def test_exclude_aborted_composes_with_fail_only(self):
        records = self._result_records()
        excl = compute_result_exclusions(records, [0], ResultMode.FAIL_ONLY, exclude_aborted=True)
        # failed DUT 2 kept, aborted failed DUT 4 dropped by the abort filter
        assert excl == {0: {1, 3, 4, 5}}

    def test_exclude_aborted_ignores_unselected_files(self):
        records = self._result_records()
        assert compute_result_exclusions(records, [], ResultMode.PASS_ONLY) == {}
        assert compute_result_exclusions(records, [1], ResultMode.PASS_ONLY) == {}

    def test_keep_all_classifies_superseded_runs_by_raw_status(self):
        # R&R study: STDF-superseded fail run + active pass run
        full = {
            0: {
                1: make_full_row(0, "SN1", dut_flag="Superseded - 0x08"),
                2: make_full_row(0, "SN1", dut_flag="Pass - 0x00"),
            }
        }
        records = build_dut_records(full)

        # Without Keep All the superseded run is excluded in every non-ALL mode
        assert compute_result_exclusions(records, [0], ResultMode.PASS_ONLY) == {0: {1}}
        # FAIL_ONLY excludes both the superseded run and the active pass run
        assert compute_result_exclusions(records, [0], ResultMode.FAIL_ONLY) == {0: {1, 2}}

        # With Keep All the true raw statuses decide
        assert compute_result_exclusions(
            records, [0], ResultMode.PASS_ONLY, include_superseded=True
        ) == {0: {1}}
        assert compute_result_exclusions(
            records, [0], ResultMode.FAIL_ONLY, include_superseded=True
        ) == {0: {2}}

    def test_compute_dut_counts_result_dropped_leaves_all_buckets(self):
        records = self._result_records()
        res = compute_result_exclusions(records, [0], ResultMode.PASS_ONLY)
        counts = compute_dut_counts(records, 1, {}, result_dropped=res)
        # Total keeps counting every record; the filter drops surface in "Excluded"
        assert counts == {
            "Total": [5],
            "Pass": [1],
            "Failed": [0],
            "Unknown": [0],
            "Superseded": [0],
            "Excluded": [4],
        }

    def test_compute_dut_counts_result_dropped_with_supersede_exclusions(self):
        records = self._result_records()
        res = compute_result_exclusions(records, [0], ResultMode.PASS_ONLY)
        # DUT 1 passes the result filter but is excluded by a Latest-Only style
        # supersede map: it must land in the "Superseded" bucket, not vanish
        counts = compute_dut_counts(records, 1, {0: {1}}, result_dropped=res)
        assert counts == {
            "Total": [5],
            "Pass": [0],
            "Failed": [0],
            "Unknown": [0],
            "Superseded": [1],
            "Excluded": [4],
        }

    def test_compute_dut_counts_on_conditions_result_dropped(self):
        records = self._result_records()
        res = compute_result_exclusions(records, [0], ResultMode.FAIL_ONLY)
        # FAIL_ONLY keeps the failed DUT 2 and the aborted failed DUT 4
        assert compute_dut_counts_on_conditions(
            records, 1, -1, -1, 0, {}, result_dropped=res
        ) == [0, 2, 0, 0, 3]
        # the aborted DUT 4 is dropped from the condition counters too
        res_abort = compute_result_exclusions(records, [0], ResultMode.FAIL_ONLY, exclude_aborted=True)
        assert compute_dut_counts_on_conditions(
            records, 1, -1, -1, 0, {}, result_dropped=res_abort
        ) == [0, 1, 0, 0, 4]
