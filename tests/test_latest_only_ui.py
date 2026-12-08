"""End-to-end DB + offscreen Qt tests for issue #208 ("Latest Only" DUT selection).

Builds real SQLite session databases matching `deps/rust_stdf_helper/src/database/schema.rs`,
opens them through the real `DataInterface` + `DatabaseFetcherRust`, and verifies:
- Open-mode timestamp ordering (FINISH_T / START_T)
- Merge-mode ordering (single-group DUTIndex order & multi-group Fid order)
- Wafer-aware `(WAFER_ID, PART_ID)` supersede across wafer maps, stacked map,
  File Info, Test Data, Test Statistics, Trend/Histogram, Bin Summary, and Fail Marker
- Offscreen Qt UI verification of the "DUT Selection" tab, "Latest Only" checkbox,
  and `DutSortFilter` row exclusion
"""

import os
import sqlite3

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtCore, QtGui, QtSql, QtWidgets

from deps.customizedQtClass import ColorSqlQueryModel, DutSortFilter
from deps.DataInterface import DataInterface, apply_dut_exclusion
from deps.SharedSrc import DUT_SUMMARY_QUERY, FAIL_DUT_COLOR, OVRD_DUT_COLOR, REC
from deps.ui.stdfViewer_MainWindows import Ui_MainWindow

# Minimal schema subset matching deps/rust_stdf_helper/src/database/schema.rs.
_SCHEMA_SQL = """
CREATE TABLE File_List (
    Fid INTEGER, SubFid INTEGER, Filename TEXT,
    Lot_ID TEXT, Sublot_ID TEXT, Product_ID TEXT, Flow_ID TEXT,
    PRIMARY KEY (Fid, SubFid)
);
CREATE TABLE File_Info (
    Fid INTEGER, SubFid INTEGER, Field TEXT, Value TEXT,
    PRIMARY KEY (Fid, SubFid, Field)
);
CREATE TABLE Wafer_Info (
    Fid INTEGER, HEAD_NUM INTEGER, WaferIndex INTEGER,
    PART_CNT INTEGER, RTST_CNT INTEGER, ABRT_CNT INTEGER,
    GOOD_CNT INTEGER, FUNC_CNT INTEGER,
    WAFER_ID TEXT, FABWF_ID TEXT, FRAME_ID TEXT, MASK_ID TEXT,
    USR_DESC TEXT, EXC_DESC TEXT,
    PRIMARY KEY (Fid, WaferIndex)
) WITHOUT ROWID;
CREATE TABLE Dut_Info (
    Fid INTEGER, HEAD_NUM INTEGER, SITE_NUM INTEGER, DUTIndex INTEGER,
    TestCount INTEGER, TestTime INTEGER, PartID TEXT, PartText TEXT,
    HBIN INTEGER, SBIN INTEGER, Flag INTEGER,
    WaferIndex INTEGER, XCOORD INTEGER, YCOORD INTEGER, Supersede INTEGER,
    PRIMARY KEY (Fid, DUTIndex)
) WITHOUT ROWID;
CREATE TABLE Dut_Counts (
    Fid INTEGER, HEAD_NUM INTEGER, SITE_NUM INTEGER,
    PART_CNT INTEGER, RTST_CNT INTEGER, ABRT_CNT INTEGER,
    GOOD_CNT INTEGER, FUNC_CNT INTEGER
);
CREATE TABLE Test_Info (
    Fid INTEGER, TEST_ID INTEGER, TEST_NUM INTEGER, SUB_CODE INTEGER,
    TEST_NAME TEXT, RES_SCAL INTEGER, LLimit REAL, HLimit REAL, Unit TEXT,
    OPT_FLAG INTEGER, FailCount INTEGER, RTN_ICNT INTEGER, RSLT_PGM_CNT INTEGER,
    LSpec REAL, HSpec REAL, VECT_NAM TEXT, SEQ_NAME TEXT,
    PRIMARY KEY (Fid, TEST_NUM, TEST_NAME)
) WITHOUT ROWID;
CREATE TABLE PTR_Data (
    DUTIndex INTEGER, TEST_ID INTEGER, RESULT REAL, TEST_FLAG INTEGER,
    PRIMARY KEY (DUTIndex, TEST_ID)
) WITHOUT ROWID;
CREATE TABLE MPR_Data (
    DUTIndex INTEGER, TEST_ID INTEGER, RTN_RSLT BLOB, RTN_STAT BLOB, TEST_FLAG INTEGER,
    PRIMARY KEY (DUTIndex, TEST_ID)
) WITHOUT ROWID;
CREATE TABLE FTR_Data (
    DUTIndex INTEGER, TEST_ID INTEGER, TEST_FLAG INTEGER,
    PRIMARY KEY (DUTIndex, TEST_ID)
) WITHOUT ROWID;
CREATE TABLE Bin_Info (
    Fid INTEGER, BIN_TYPE TEXT, BIN_NUM INTEGER, BIN_NAME TEXT, BIN_PF TEXT,
    PRIMARY KEY (Fid, BIN_TYPE, BIN_NUM)
);
CREATE TABLE Pin_Map (
    Fid INTEGER, HEAD_NUM INTEGER, SITE_NUM INTEGER, PMR_INDX INTEGER,
    CHAN_TYP INTEGER, CHAN_NAM TEXT, PHY_NAM TEXT, LOG_NAM TEXT, From_GRP INTEGER
);
CREATE TABLE Pin_Info (
    Fid INTEGER, P_PG_INDX INTEGER, GRP_NAM TEXT, GRP_MODE INTEGER,
    GRP_RADX INTEGER, PGM_CHAR TEXT, PGM_CHAL TEXT, RTN_CHAR TEXT, RTN_CHAL TEXT,
    PRIMARY KEY (Fid, P_PG_INDX)
);
CREATE TABLE TestPin_Map (
    TEST_ID INTEGER, PMR_INDX INTEGER, PIN_TYPE TEXT,
    PRIMARY KEY (TEST_ID, PMR_INDX, PIN_TYPE)
);
CREATE TABLE Dynamic_Limits (
    DUTIndex INTEGER, TEST_ID INTEGER, LLimit REAL, HLimit REAL,
    PRIMARY KEY (DUTIndex, TEST_ID)
) WITHOUT ROWID;
CREATE TABLE Datalog (
    Fid INTEGER, RecordType TEXT, Value TEXT, AfterDUTIndex INTEGER, isBeforePRR INTEGER
);
"""


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _create_db(path: str, populate) -> DataInterface:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(_SCHEMA_SQL)
        populate(conn)
        conn.commit()
    finally:
        conn.close()
    di = DataInterface()
    di.dbPath = path
    di.loadDatabase()
    return di


def _open_mode_db(tmp_path):
    """Two opened files where Fid 0 has a LATER FINISH_T than Fid 1."""

    def populate(conn: sqlite3.Connection):
        conn.executemany(
            "INSERT INTO File_List VALUES (?, ?, ?, '', '', '', '')",
            [
                (0, 0, "/tmp/lot_day2.stdf"),
                (1, 0, "/tmp/lot_day1.stdf"),
            ],
        )
        conn.executemany(
            "INSERT INTO File_Info VALUES (?, ?, ?, ?)",
            [
                (0, 0, "BYTE_ORD", "Little endian"),
                (0, 0, "START_T", "2026-01-03 08:00:00 (UTC+00:00)"),
                (0, 0, "FINISH_T", "2026-01-03 10:00:00 (UTC+00:00)"),
                (1, 0, "BYTE_ORD", "Little endian"),
                (1, 0, "START_T", "2026-01-01 08:00:00 (UTC+00:00)"),
                (1, 0, "FINISH_T", "2026-01-01 10:00:00 (UTC+00:00)"),
            ],
        )
        conn.executemany(
            "INSERT INTO Bin_Info VALUES (?, ?, ?, ?, ?)",
            [
                (0, "H", 1, "PASS", "P"),
                (0, "H", 2, "FAIL", "F"),
                (0, "S", 1, "PASS_S", "P"),
                (0, "S", 2, "FAIL_S", "F"),
                (1, "H", 1, "PASS", "P"),
                (1, "H", 2, "FAIL", "F"),
                (1, "S", 1, "PASS_S", "P"),
                (1, "S", 2, "FAIL_S", "F"),
            ],
        )
        # Fid 0 (newer): SN1 pass, SN2 pass
        # Fid 1 (older): SN1 FAIL (must be superseded by Fid 0), SN3 pass
        conn.executemany(
            "INSERT INTO Dut_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (0, 1, 0, 1, 1, 10, "SN1", "", 1, 1, 0, None, None, None, 0),
                (0, 1, 0, 2, 1, 10, "SN2", "", 1, 1, 0, None, None, None, 0),
                (1, 1, 0, 1, 1, 10, "SN1", "", 2, 2, 8, None, None, None, 0),
                (1, 1, 0, 2, 1, 10, "SN3", "", 1, 1, 0, None, None, None, 0),
            ],
        )
        # Test 100 "VDD" (PTR): Fid 0 TEST_ID=1, Fid 1 TEST_ID=2
        conn.executemany(
            "INSERT INTO Test_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (0, 1, 100, int(REC.PTR), "VDD", 0, 0.5, 2.0, "V", 0, 0, 0, 0, None, None, "", ""),
                (1, 2, 100, int(REC.PTR), "VDD", 0, 0.5, 2.0, "V", 0, 1, 0, 0, None, None, "", ""),
            ],
        )
        conn.executemany(
            "INSERT INTO PTR_Data VALUES (?, ?, ?, ?)",
            [
                (1, 1, 1.2, 0),
                (2, 1, 1.4, 0),
                (1, 2, 9.9, 0x88),  # failed on older SN1
                (2, 2, 1.1, 0),
            ],
        )

    return _create_db(str(tmp_path / "open_mode.db"), populate)


def _wafer_db(tmp_path):
    """Three wafer files: W01 run 1 (fail die 1), W01 run 2 (pass die 1), W02 run 1 (fail die 1)."""

    def populate(conn: sqlite3.Connection):
        conn.executemany(
            "INSERT INTO File_List VALUES (?, ?, ?, '', '', '', '')",
            [
                (0, 0, "/tmp/w01_run1.stdf"),
                (1, 0, "/tmp/w01_run2.stdf"),
                (2, 0, "/tmp/w02_run1.stdf"),
            ],
        )
        conn.executemany(
            "INSERT INTO File_Info VALUES (?, ?, ?, ?)",
            [
                (0, 0, "BYTE_ORD", "Little endian"),
                (0, 0, "FINISH_T", "2026-01-01 10:00:00 (UTC+00:00)"),
                (1, 0, "BYTE_ORD", "Little endian"),
                (1, 0, "FINISH_T", "2026-01-02 10:00:00 (UTC+00:00)"),
                (2, 0, "BYTE_ORD", "Little endian"),
                (2, 0, "FINISH_T", "2026-01-03 10:00:00 (UTC+00:00)"),
            ],
        )
        conn.executemany(
            "INSERT INTO Wafer_Info VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?, '', '', '', '', '')",
            [
                (0, 1, 1, "W01"),
                (1, 1, 1, "W01"),
                (2, 1, 1, "W02"),
            ],
        )
        for fid in (0, 1, 2):
            conn.executemany(
                "INSERT INTO Bin_Info VALUES (?, ?, ?, ?, ?)",
                [
                    (fid, "H", 1, "PASS", "P"),
                    (fid, "H", 2, "FAIL", "F"),
                    (fid, "S", 1, "PASS_S", "P"),
                    (fid, "S", 2, "FAIL_S", "F"),
                ],
            )
        conn.executemany(
            "INSERT INTO Dut_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                # File 0 (W01 run 1): die "1" fails, die "2" passes
                (0, 1, 0, 1, 1, 10, "1", "", 2, 2, 8, 1, 0, 0, 0),
                (0, 1, 0, 2, 1, 10, "2", "", 1, 1, 0, 1, 1, 0, 0),
                # File 1 (W01 run 2): die "1" retested and passes
                (1, 1, 0, 1, 1, 10, "1", "", 1, 1, 0, 1, 0, 0, 0),
                # File 2 (W02 run 1): reuses PART_ID "1" and "2" on a DIFFERENT wafer
                (2, 1, 0, 1, 1, 10, "1", "", 2, 2, 8, 1, 0, 0, 0),
                (2, 1, 0, 2, 1, 10, "2", "", 1, 1, 0, 1, 1, 0, 0),
            ],
        )

    return _create_db(str(tmp_path / "wafer_mode.db"), populate)


def _single_group_merge_db(tmp_path):
    """One merged file group (Fid=0, SubFid 0 and 1) with unflagged duplicate PART_ID."""

    def populate(conn: sqlite3.Connection):
        conn.executemany(
            "INSERT INTO File_List VALUES (?, ?, ?, '', '', '', '')",
            [
                (0, 0, "/tmp/first_in_merge.stdf"),
                (0, 1, "/tmp/second_in_merge.stdf"),
            ],
        )
        conn.executemany(
            "INSERT INTO File_Info VALUES (?, ?, ?, ?)",
            [
                (0, 0, "BYTE_ORD", "Little endian"),
                # First file in merge even has a LATER timestamp than second file:
                # merge order must still win!
                (0, 0, "FINISH_T", "2026-01-09 10:00:00 (UTC+00:00)"),
                (0, 1, "FINISH_T", "2026-01-01 10:00:00 (UTC+00:00)"),
            ],
        )
        conn.executemany(
            "INSERT INTO Bin_Info VALUES (?, ?, ?, ?, ?)",
            [
                (0, "H", 1, "PASS", "P"),
                (0, "H", 2, "FAIL", "F"),
                (0, "S", 1, "PASS_S", "P"),
                (0, "S", 2, "FAIL_S", "F"),
            ],
        )
        conn.executemany(
            "INSERT INTO Dut_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (0, 1, 0, 1, 1, 10, "SN1", "", 2, 2, 8, None, None, None, 0),
                (0, 1, 0, 2, 1, 10, "SN1", "", 1, 1, 0, None, None, None, 0),
            ],
        )

    return _create_db(str(tmp_path / "merge_group.db"), populate)


def _meta_row(rows: list[list], label: str) -> list:
    for row in rows:
        if row[0] == label:
            return row[1:]
    raise KeyError(label)


class TestDataInterfaceLatestOnly:
    def test_open_mode_end_to_end_all_views(self, tmp_path):
        di = _open_mode_db(tmp_path)
        try:
            di.setMergeMode(False)
            test_tup = (100, 0, "VDD")

            # --- Latest Only OFF (baseline) ---
            off_meta = di.getFileMetaData()
            assert _meta_row(off_meta, "DUTs Passed: ") == ["2", "1"]
            assert _meta_row(off_meta, "DUTs Failed: ") == ["0", "1"]
            assert _meta_row(off_meta, "DUTs Superseded: ") == ["0", "0"]
            assert di.checkTestPassFail(test_tup) is False

            # --- Latest Only ON ---
            excl = di.getLatestOnlyExclusions([0, 1])
            assert excl == {1: {1}}  # Fid 0 is newer -> Fid 1 DUT 1 superseded

            # File Info
            on_meta = di.getFileMetaData(dut_exclusion=excl)
            assert _meta_row(on_meta, "DUTs Tested: ") == ["2", "2"]
            assert _meta_row(on_meta, "DUTs Passed: ") == ["2", "1"]
            assert _meta_row(on_meta, "DUTs Failed: ") == ["0", "0"]
            assert _meta_row(on_meta, "DUTs Superseded: ") == ["0", "1"]
            assert _meta_row(on_meta, "Yield: ") == ["100.00%", "100.00%"]

            # Test Data table
            td_table = di.getTestDataTableContent([test_tup], [1], [-1], [0, 1], dut_exclusion=excl)
            assert td_table["VHeader"] == ["File0 #1", "File0 #2", "File1 #2"]

            # Test Statistics
            stats = di.getTestStatistics([test_tup], [1], [-1], [0, 1], dut_exclusion=excl)
            fail_col = stats["HHeader"].index("Fail Num")
            max_col = stats["HHeader"].index("Max")
            assert stats["Rows"][1][fail_col] == "0"
            assert float(stats["Rows"][1][max_col]) == pytest.approx(1.1, abs=1e-3)

            # Trend / Histogram data
            trend = di.getTrendChartData(test_tup, 1, [-1], [0, 1], dut_exclusion=excl)
            assert trend["Data"][1][-1]["dutList"].tolist() == [2]
            assert trend["Data"][1][-1]["dataList"].tolist() == pytest.approx([1.1], abs=1e-5)

            # Bin Chart & Bin Statistics
            bin_chart = di.getBinChartData(1, -1, [0, 1], dut_exclusion=excl)
            assert bin_chart["HBIN"] == {0: {1: 2}, 1: {1: 1}}
            assert bin_chart["SBIN"] == {0: {1: 2}, 1: {1: 1}}
            bin_stats = di.getBinStatistics([1], [-1], [0, 1], dut_exclusion=excl)
            # Row 1 is File 1 Hardware Bin
            f1_cells = [cell[0] for cell in bin_stats["Rows"][1]]
            assert "Yield: 100.00%" in f1_cells
            assert "Total: 2" in f1_cells
            assert "Pass: 1" in f1_cells
            assert "Failed: 0" in f1_cells
            assert "Superseded: 1" in f1_cells

            # Fail Marker honors Latest Only without corrupting baseline cache
            assert di.checkTestPassFail(test_tup, selectFiles=[0, 1], dut_exclusion=excl) is True
            assert di.checkTestPassFail(test_tup) is False

            # Unchecking File 0 un-supersedes File 1 DUT 1
            assert di.getLatestOnlyExclusions([1]) == {}
        finally:
            di.close()

    def test_merge_mode_overrides_timestamps_both_single_and_multi_group(self, tmp_path):
        # Single merge group (Fid=0, SubFid=0,1): later DUTIndex wins
        di_single = _single_group_merge_db(tmp_path)
        try:
            di_single.setMergeMode(True)
            excl = di_single.getLatestOnlyExclusions([0])
            assert excl == {0: {1}}
            meta = di_single.getFileMetaData(dut_exclusion=excl)
            assert _meta_row(meta, "DUTs Passed: ") == ["1"]
            assert _meta_row(meta, "DUTs Failed: ") == ["0"]
            assert _meta_row(meta, "DUTs Superseded: ") == ["1"]
        finally:
            di_single.close()

        # Multi-group merge (Fid 0 newer timestamp than Fid 1): Fid 1 still wins in merge mode!
        di_multi = _open_mode_db(tmp_path)
        try:
            di_multi.setMergeMode(True)
            excl = di_multi.getLatestOnlyExclusions([0, 1])
            assert excl == {0: {1}}
        finally:
            di_multi.close()

    def test_wafer_files_keep_every_wafer_represented(self, tmp_path):
        di = _wafer_db(tmp_path)
        try:
            di.setMergeMode(False)
            excl = di.getLatestOnlyExclusions([0, 1, 2])
            # Only W01 run 1 die "1" is superseded; W02 die "1" is NOT!
            assert excl == {0: {1}}

            meta = di.getFileMetaData(dut_exclusion=excl)
            assert _meta_row(meta, "DUTs Passed: ") == ["1", "1", "1"]
            assert _meta_row(meta, "DUTs Failed: ") == ["0", "0", "1"]
            assert _meta_row(meta, "DUTs Superseded: ") == ["1", "0", "0"]

            # Per-wafer maps: W01 file 0 keeps die (1, 0), W01 file 1 keeps (0, 0), W02 keeps both
            w0 = di.getWaferMapData((1, 0, "W01"), [-1], [0, 1, 2], dut_exclusion=excl)
            assert set(w0["Data"].keys()) == {1}
            assert w0["Data"][1]["x"].tolist() == [1]

            w1 = di.getWaferMapData((1, 1, "W01"), [-1], [0, 1, 2], dut_exclusion=excl)
            assert set(w1["Data"].keys()) == {1}
            assert w1["Data"][1]["x"].tolist() == [0]

            w2 = di.getWaferMapData((1, 2, "W02"), [-1], [0, 1, 2], dut_exclusion=excl)
            assert set(w2["Data"].keys()) == {1, 2}

            # Wafer statistics stay consistent
            wstats = di.getWaferStatistics([(1, 0, "W01"), (1, 2, "W02")], [-1], dut_exclusion=excl)
            w0_cells = [c[0] for c in wstats["Rows"][0]]
            w2_cells = [c[0] for c in wstats["Rows"][1]]
            assert "Yield: 100.00%" in w0_cells
            assert "Superseded: 1" in w0_cells
            assert "Yield: 50.00%" in w2_cells
            assert "Superseded: 0" in w2_cells

            # Stacked wafer map: (0, 0) fails once (W02), not twice!
            stacked = di.getWaferMapData((-1, -1, "Stacked Wafer Map"), [-1], [0, 1, 2], dut_exclusion=excl)
            assert set(stacked["Data"].keys()) == {0, 1}
            assert stacked["Data"][1]["x"].tolist() == [0]
            assert stacked["Data"][1]["y"].tolist() == [0]
            assert stacked["Data"][0]["x"].tolist() == [1]
            assert stacked["Data"][0]["y"].tolist() == [0]
        finally:
            di.close()

    def test_merged_duplicate_wafer_id_uses_exact_wafer_index_map(self, tmp_path):
        """Two runs of the SAME WAFER_ID merged into one Fid=0 get distinct WaferIndex values."""

        def populate(conn: sqlite3.Connection):
            conn.executemany(
                "INSERT INTO File_List VALUES (?, ?, ?, '', '', '', '')",
                [(0, 0, "/tmp/w01_a.stdf"), (0, 1, "/tmp/w01_b.stdf")],
            )
            conn.executemany(
                "INSERT INTO File_Info VALUES (?, ?, ?, ?)",
                [
                    (0, 0, "BYTE_ORD", "Little endian"),
                    (0, 0, "FINISH_T", "2026-01-01 10:00:00 (UTC+00:00)"),
                    (0, 1, "FINISH_T", "2026-01-02 10:00:00 (UTC+00:00)"),
                ],
            )
            conn.executemany(
                "INSERT INTO Wafer_Info VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?, '', '', '', '', '')",
                [(0, 1, 1, "W01"), (0, 1, 2, "W01")],
            )
            conn.executemany(
                "INSERT INTO Bin_Info VALUES (?, ?, ?, ?, ?)",
                [
                    (0, "H", 1, "PASS", "P"),
                    (0, "H", 2, "FAIL", "F"),
                    (0, "S", 1, "PASS_S", "P"),
                    (0, "S", 2, "FAIL_S", "F"),
                ],
            )
            conn.executemany(
                "INSERT INTO Dut_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (0, 1, 0, 1, 1, 10, "1", "", 2, 2, 8, 1, 0, 0, 0),  # WaferIndex 1 (superseded)
                    (0, 1, 0, 2, 1, 10, "1", "", 1, 1, 0, 2, 0, 0, 0),  # WaferIndex 2 (kept)
                ],
            )

        di = _create_db(str(tmp_path / "merged_same_wafer.db"), populate)
        try:
            di.setMergeMode(True)
            di.setWaferIndexMap({(0, 1): 1, (0, 2): 2})
            excl = di.getLatestOnlyExclusions([0])
            assert excl == {0: {1}}

            w1 = di.getWaferMapData((1, 0, "W01"), [-1], [0], dut_exclusion=excl)
            w2 = di.getWaferMapData((2, 0, "W01"), [-1], [0], dut_exclusion=excl)
            assert w1["Data"] == {}
            assert set(w2["Data"].keys()) == {1}
            assert w2["Data"][1]["x"].tolist() == [0]

            wstats = di.getWaferStatistics([(1, 0, "W01"), (2, 0, "W01")], [-1], dut_exclusion=excl)
            assert "Superseded: 1" in [c[0] for c in wstats["Rows"][0]]
            assert "Pass: 1" in [c[0] for c in wstats["Rows"][1]]
        finally:
            di.close()

    def test_keep_all_rr_mode_recovers_superseded_runs_across_all_views(self, tmp_path):
        """Issue #207: Keep All (R&R) keeps all single-file Supersede=1 runs everywhere."""

        def populate(conn: sqlite3.Connection):
            conn.execute("INSERT INTO File_List VALUES (0, 0, '/tmp/rr_study.stdf', '', '', '', '')")
            conn.executemany(
                "INSERT INTO File_Info VALUES (0, 0, ?, ?)",
                [
                    ("BYTE_ORD", "Little endian"),
                    ("FINISH_T", "2026-01-01 10:00:00 (UTC+00:00)"),
                ],
            )
            conn.executemany(
                "INSERT INTO Bin_Info VALUES (0, ?, ?, ?, ?)",
                [
                    ("H", 1, "PASS", "P"),
                    ("H", 2, "FAIL", "F"),
                    ("S", 1, "PASS_S", "P"),
                    ("S", 2, "FAIL_S", "F"),
                ],
            )
            # 4 repeated runs of SN1: runs 1-3 STDF-superseded (run 1 failed 0x09, runs 2-3 passed 0x01),
            # run 4 active pass (0x00).
            conn.executemany(
                "INSERT INTO Dut_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (0, 1, 0, 1, 2, 10, "SN1", "", 2, 2, 0x09, None, None, None, 1),
                    (0, 1, 0, 2, 2, 10, "SN1", "", 1, 1, 0x01, None, None, None, 1),
                    (0, 1, 0, 3, 2, 10, "SN1", "", 1, 1, 0x01, None, None, None, 1),
                    (0, 1, 0, 4, 2, 10, "SN1", "", 1, 1, 0x00, None, None, None, 0),
                ],
            )
            conn.executemany(
                "INSERT INTO Test_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (0, 1, 100, int(REC.PTR), "VDD", 0, 0.5, 2.0, "V", 0, 0, 0, 0, None, None, "", ""),
                    (0, 2, 200, int(REC.PTR), "IDD", 0, 0.0, 5.0, "mA", 0, 0, 0, 0, None, None, "", ""),
                ],
            )
            conn.executemany(
                "INSERT INTO PTR_Data VALUES (?, ?, ?, ?)",
                [
                    # Test 100 ran on all 4 runs (run 1 failed)
                    (1, 1, 9.9, 0x88),
                    (2, 1, 1.1, 0),
                    (3, 1, 1.2, 0),
                    (4, 1, 1.3, 0),
                    # Test 200 only executed on runs 2 and 4 (verifies untested runs stay dropped)
                    (2, 2, 2.5, 0),
                    (4, 2, 2.7, 0),
                ],
            )

        di = _create_db(str(tmp_path / "rr_mode.db"), populate)
        try:
            vdd = (100, 0, "VDD")
            idd = (200, 0, "IDD")

            # --- Default mode: only run 4 visible, 3 superseded ---
            default_meta = di.getFileMetaData()
            assert _meta_row(default_meta, "DUTs Tested: ") == ["4"]
            assert _meta_row(default_meta, "DUTs Passed: ") == ["1"]
            assert _meta_row(default_meta, "DUTs Failed: ") == ["0"]
            assert _meta_row(default_meta, "DUTs Superseded: ") == ["3"]
            default_trend = di.getTrendChartData(vdd, 1, [-1], [0])
            assert default_trend["Data"][0][-1]["dutList"].tolist() == [4]

            # --- Keep All (R&R) mode: all 4 runs visible, 0 superseded ---
            rr_meta = di.getFileMetaData(include_superseded=True)
            assert _meta_row(rr_meta, "DUTs Tested: ") == ["4"]
            assert _meta_row(rr_meta, "DUTs Passed: ") == ["3"]
            assert _meta_row(rr_meta, "DUTs Failed: ") == ["1"]
            assert _meta_row(rr_meta, "DUTs Superseded: ") == ["0"]
            assert _meta_row(rr_meta, "Yield: ") == ["75.00%"]

            rr_trend = di.getTrendChartData(vdd, 1, [-1], [0], include_superseded=True)
            assert rr_trend["Data"][0][-1]["dutList"].tolist() == [1, 2, 3, 4]
            assert rr_trend["Data"][0][-1]["dataList"].tolist() == pytest.approx(
                [9.9, 1.1, 1.2, 1.3], abs=1e-5
            )

            # Untested DUTs (1, 3) on test 200 are NOT included as NaN placeholders
            rr_idd = di.getTrendChartData(idd, 1, [-1], [0], include_superseded=True)
            assert rr_idd["Data"][0][-1]["dutList"].tolist() == [2, 4]
            assert rr_idd["Data"][0][-1]["dataList"].tolist() == pytest.approx([2.5, 2.7], abs=1e-5)

            rr_stats = di.getTestStatistics([vdd], [1], [-1], [0], include_superseded=True)
            fail_col = rr_stats["HHeader"].index("Fail Num")
            max_col = rr_stats["HHeader"].index("Max")
            assert rr_stats["Rows"][0][fail_col] == "1"
            assert float(rr_stats["Rows"][0][max_col]) == pytest.approx(9.9, abs=1e-3)

            rr_table = di.getTestDataTableContent([vdd], [1], [-1], [0], include_superseded=True)
            assert rr_table["VHeader"] == ["File0 #1", "File0 #2", "File0 #3", "File0 #4"]
            assert rr_table["dutInfo"][0][1][-1] == "Failed - 0x09"
            assert rr_table["dutInfo"][0][2][-1] == "Pass - 0x01"

            rr_bins = di.getBinChartData(1, -1, [0], include_superseded=True)
            assert rr_bins["HBIN"] == {0: {1: 3, 2: 1}}
            rr_bin_stats = di.getBinStatistics([1], [-1], [0], include_superseded=True)
            hbin_cells = [c[0] for c in rr_bin_stats["Rows"][0]]
            assert "Yield: 75.00%" in hbin_cells
            assert "Pass: 3" in hbin_cells
            assert "Failed: 1" in hbin_cells
            assert "Superseded: 0" in hbin_cells

            assert di.checkTestPassFail(vdd, selectFiles=[0], include_superseded=True) is False
            assert di.checkTestPassFail(vdd) is True  # TSR baseline uncorrupted
        finally:
            di.close()

    def test_wafer_xy_matching_partial_retest_e2e(self, tmp_path):
        """Partial wafer retest where prober resets PART_ID: (WAFER_ID, X, Y) wins."""

        def populate(conn: sqlite3.Connection):
            conn.executemany(
                "INSERT INTO File_List VALUES (?, ?, ?, '', '', '', '')",
                [
                    (0, 0, "/tmp/w01_pass1.stdf"),
                    (1, 0, "/tmp/w01_pass2_retest.stdf"),
                    (2, 0, "/tmp/w02_pass1.stdf"),
                ],
            )
            conn.executemany(
                "INSERT INTO File_Info VALUES (?, ?, ?, ?)",
                [
                    (0, 0, "BYTE_ORD", "Little endian"),
                    (0, 0, "FINISH_T", "2026-01-01 10:00:00 (UTC+00:00)"),
                    (1, 0, "BYTE_ORD", "Little endian"),
                    (1, 0, "FINISH_T", "2026-01-02 10:00:00 (UTC+00:00)"),
                    (2, 0, "BYTE_ORD", "Little endian"),
                    (2, 0, "FINISH_T", "2026-01-03 10:00:00 (UTC+00:00)"),
                ],
            )
            conn.executemany(
                "INSERT INTO Wafer_Info VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?, '', '', '', '', '')",
                [(0, 1, 1, "W01"), (1, 1, 1, "W01"), (2, 1, 1, "W02")],
            )
            for fid in (0, 1, 2):
                conn.executemany(
                    "INSERT INTO Bin_Info VALUES (?, ?, ?, ?, ?)",
                    [(fid, "H", 1, "PASS", "P"), (fid, "H", 2, "FAIL", "F"),
                     (fid, "S", 1, "PASS_S", "P"), (fid, "S", 2, "FAIL_S", "F")],
                )
            conn.executemany(
                "INSERT INTO Dut_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    # W01 pass 1: (0,0) PART_ID="1" Pass, (5,12) PART_ID="42" Fail
                    (0, 1, 0, 1, 1, 10, "1", "", 1, 1, 0, 1, 0, 0, 0),
                    (0, 1, 0, 2, 1, 10, "42", "", 2, 2, 8, 1, 5, 12, 0),
                    # W01 pass 2: retest of (5,12) with prober-reset PART_ID="1" Pass
                    (1, 1, 0, 1, 1, 10, "1", "", 1, 1, 0, 1, 5, 12, 0),
                    # W02 pass 1: same (5,12) on different wafer W02 Fail
                    (2, 1, 0, 1, 1, 10, "1", "", 2, 2, 8, 1, 5, 12, 0),
                ],
            )

        di = _create_db(str(tmp_path / "wafer_xy_retest.db"), populate)
        try:
            di.setMergeMode(False)
            excl_xy = di.getLatestOnlyExclusions([0, 1, 2], match_wafer_xy=True)
            # Drops W01 pass 1's (5, 12) (dut 2), keeps (0, 0) (dut 1) AND W02's (5, 12)
            assert excl_xy == {0: {2}}

            meta = di.getFileMetaData(dut_exclusion=excl_xy)
            assert _meta_row(meta, "DUTs Passed: ") == ["1", "1", "0"]
            assert _meta_row(meta, "DUTs Failed: ") == ["0", "0", "1"]
            assert _meta_row(meta, "DUTs Superseded: ") == ["1", "0", "0"]

            stacked = di.getWaferMapData(
                (-1, -1, "Stacked Wafer Map"), [-1], [0, 1, 2], dut_exclusion=excl_xy
            )
            assert set(stacked["Data"].keys()) == {0, 1}
            assert stacked["Data"][1]["x"].tolist() == [5]
            assert stacked["Data"][1]["y"].tolist() == [12]
        finally:
            di.close()

    def test_apply_dut_exclusion_tolerates_empty_mpr_arrays(self):
        td = {
            "dutList": np.array([1, 2], dtype=np.uint64),
            "flagList": np.array([0, 0]),
            "dataList": np.array([]),
            "stateList": np.array([]),
            "LLimit": np.nan,
            "HLimit": np.nan,
        }
        masked = apply_dut_exclusion(td, 0, {0: {1}})
        assert masked["dutList"].tolist() == [2]
        assert masked["dataList"].size == 0
        assert np.isnan(masked["Mean"])


class TestQtDutSelectionUiAndFilter:
    def test_main_window_has_dut_selection_tab_with_three_modes_and_xy_checkbox(self, qapp):
        del qapp
        win = QtWidgets.QMainWindow()
        ui = Ui_MainWindow()
        ui.setupUi(win)

        tabs = ui.site_head_selection
        tab_titles = [tabs.tabText(i) for i in range(tabs.count())]
        assert tab_titles == ["Site Selection", "Test Head Selection", "DUT Selection"]
        assert ui.supersedeDefault_rb.text() == "Default"
        assert ui.supersedeDefault_rb.isChecked() is True
        assert ui.supersedeLatest_rb.text() == "Latest Only"
        assert ui.supersedeLatest_rb.isChecked() is False
        assert ui.supersedeKeepAll_rb.text() == "Keep All (R&R)"
        assert ui.supersedeKeepAll_rb.isChecked() is False
        assert ui.matchWaferXY_cb.text() == "Match wafer dies by (X, Y)"
        assert ui.matchWaferXY_cb.isChecked() is False
        assert ui.matchWaferXY_cb.isEnabled() is False
        assert ui.matchWaferXY_cb.testAttribute(QtCore.Qt.WA_AlwaysShowToolTips) is True
        # Every control and the DUT Selection tab header carry explanatory tooltips
        assert tabs.tabToolTip(2)
        for widget in (
            ui.supersedeDefault_rb,
            ui.supersedeLatest_rb,
            ui.supersedeKeepAll_rb,
            ui.matchWaferXY_cb,
        ):
            assert widget.toolTip()
        win.deleteLater()

    def test_color_sql_query_model_decodes_superseded_rows_in_keep_all_mode(self, qapp, tmp_path):
        del qapp
        db_path = str(tmp_path / "color_model.db")
        conn = sqlite3.connect(db_path)
        conn.executescript(_SCHEMA_SQL)
        conn.execute("INSERT INTO File_List VALUES (0, 0, '/tmp/rr.stdf', '', '', '', '')")
        conn.executemany(
            "INSERT INTO Dut_Info VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (0, 1, 0, 1, 1, 10, "SN1", "", 2, 2, 0x09, None, None, None, 1),
                (0, 1, 0, 2, 1, 10, "SN1", "", 1, 1, 0x01, None, None, None, 1),
            ],
        )
        conn.commit()
        conn.close()

        conn_name = "test_keep_all_color_model"
        db = QtSql.QSqlDatabase.addDatabase("QSQLITE", conn_name)
        db.setDatabaseName(db_path)
        assert db.open()
        try:
            model = ColorSqlQueryModel(None)
            model.setQuery(QtSql.QSqlQuery(DUT_SUMMARY_QUERY, db))
            flag_col = model.columnCount() - 1

            # Default mode: Superseded text + gray background
            assert model.data(model.index(0, flag_col), QtCore.Qt.ItemDataRole.DisplayRole) == "Superseded - 0x09"
            assert model.data(model.index(0, 0), QtCore.Qt.ItemDataRole.BackgroundColorRole) == QtGui.QColor(OVRD_DUT_COLOR)

            # Keep All (R&R) mode: decoded Failed (red) and Pass (no fill)
            model.setKeepAllSuperseded(True)
            assert model.data(model.index(0, flag_col), QtCore.Qt.ItemDataRole.DisplayRole) == "Failed - 0x09"
            assert model.data(model.index(0, 0), QtCore.Qt.ItemDataRole.BackgroundColorRole) == QtGui.QColor(FAIL_DUT_COLOR)
            assert model.data(model.index(1, flag_col), QtCore.Qt.ItemDataRole.DisplayRole) == "Pass - 0x01"
            assert model.data(model.index(1, 0), QtCore.Qt.ItemDataRole.BackgroundColorRole) is None

            # Turning back OFF restores Superseded rendering
            model.setKeepAllSuperseded(False)
            assert model.data(model.index(0, flag_col), QtCore.Qt.ItemDataRole.DisplayRole) == "Superseded - 0x09"
        finally:
            model.clear()
            db.close()
            del db
            QtSql.QSqlDatabase.removeDatabase(conn_name)

    def test_dut_sort_filter_hides_and_restores_excluded_duts(self, qapp):
        del qapp
        model = QtGui.QStandardItemModel(3, 12)
        rows = [
            # DutIndex, FileID, PartID, PartText, HeadSite, ...
            ("1", "0", "SN1", "", "Head 1 - Site 0", "1", "10 ms", "Bin 1", "Bin 1", "", "", "Pass - 0x00"),
            ("1", "1", "SN1", "", "Head 1 - Site 0", "1", "10 ms", "Bin 2", "Bin 2", "", "", "Failed - 0x08"),
            ("2", "1", "SN3", "", "Head 1 - Site 0", "1", "10 ms", "Bin 1", "Bin 1", "", "", "Pass - 0x00"),
        ]
        for r, values in enumerate(rows):
            for c, val in enumerate(values):
                model.setItem(r, c, QtGui.QStandardItem(val))

        proxy = DutSortFilter()
        proxy.setSourceModel(model)
        proxy.updateHeadsSites([1], [-1])
        proxy.setSelectedFiles([0, 1])
        assert proxy.rowCount() == 3

        # Exclude (fid=1, dutIndex=1)
        proxy.setExcludedDuts({1: {1}})
        assert proxy.rowCount() == 2
        visible_pairs = [
            (
                int(proxy.data(proxy.index(r, 1))),
                int(proxy.data(proxy.index(r, 0))),
            )
            for r in range(proxy.rowCount())
        ]
        assert visible_pairs == [(0, 1), (1, 2)]

        # Toggle OFF restores all rows
        proxy.setExcludedDuts(None)
        assert proxy.rowCount() == 3
