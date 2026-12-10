#
# StdfFile.py - STDF Viewer
# 
# Author: noonchen - chennoon233@foxmail.com
# Created Date: November 3rd 2022
# -----
# Last Modified: Thu Oct 08 2026
# Modified By: noonchen
# -----
# Copyright (c) 2022 noonchen
# <<licensetext>>
#


import os, itertools
import numpy as np
from deps.DatabaseFetcherRust import DatabaseFetcherRust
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
    compute_temperature_exclusions,
    compute_wafer_coords,
    resolve_superseded_flag_text,
)
from deps.temperature import (  # issue #212: one grammar for viewer & exporter
    compile_part_id_pattern,
    distinct_temperature_groups,
    format_temperature_group,
    parse_temperature_text,
    resolve_dut_temperature,
    temperature_sort_key,
)
from deps.SharedSrc import *


def apply_dut_exclusion(testDataDict: dict, fid: int, dut_exclusion: dict | None) -> dict:
    """Filter excluded DUT indices from a single-file test data dict and recompute stats."""
    if not dut_exclusion:
        return testDataDict
    excluded = dut_exclusion.get(fid)
    if not excluded:
        return testDataDict
    keep = np.asarray([dut not in excluded for dut in testDataDict.get("dutList", [])])
    if not keep.any():
        return {}
    masked = dict(testDataDict)
    for key in ("dutList", "dataList", "flagList", "stateList"):
        if key in testDataDict:
            arr = np.asarray(testDataDict[key])
            if arr.shape[0] == keep.shape[0]:
                masked[key] = arr[keep]
    data = masked.get("dataList", np.array([]))
    if data.size > 0 and not np.all(np.isnan(data)):
        masked["Min"] = np.nanmin(data)
        masked["Max"] = np.nanmax(data)
        masked["Median"] = np.nanmedian(data)
    else:
        masked["Min"] = np.nan
        masked["Max"] = np.nan
        masked["Median"] = np.nan
    masked["Mean"], masked["SDev"], masked["Cpk"] = calc_cpk(
        masked.get("LLimit", np.nan), masked.get("HLimit", np.nan), data
    )
    return masked


# issue #212: per-(file, temperature) site masking for the
# split Trend/Histo data path. `keep` is a boolean mask over the per-DUT
# arrays of ONE (fid, site) nest (already globally excluded + nan-filtered);
# the mask recomputes the stats exactly like `apply_dut_exclusion` so every
# panel's scalars agree with its own points, and masks the dynamic-limit
# arrays too (apply_dut_exclusion never sees them — they are fetched after
# it in the legacy path).
def apply_dut_temperature_mask(siteData: dict, keep: np.ndarray) -> dict | None:
    if siteData is None or not keep.any():
        return None
    masked = dict(siteData)
    for key in ("dutList", "dataList", "flagList", "stateList", "rankList", "dyLLimit", "dyHLimit"):
        if key in siteData:
            arr = np.asarray(siteData[key])
            if arr.shape[0] == keep.shape[0]:
                masked[key] = arr[keep]
    data = masked.get("dataList", np.array([]))
    if data.size > 0 and not np.all(np.isnan(data)):
        masked["Min"] = np.nanmin(data)
        masked["Max"] = np.nanmax(data)
        masked["Median"] = np.nanmedian(data)
    else:
        masked["Min"] = np.nan
        masked["Max"] = np.nan
        masked["Median"] = np.nan
    masked["Mean"], masked["SDev"], masked["Cpk"] = calc_cpk(
        masked.get("LLimit", np.nan), masked.get("HLimit", np.nan), data
    )
    return masked


class DataInterface:
    '''
    `DataInterface` provides APIs for STDF-Viewer UI to retrieve
    data from database or underlying file stream.
    
    The main purpose is to decouple IO code from GUI logic...
    '''
    
    def __init__(self):
        # Rust-backed fetcher
        self.DatabaseFetcher = DatabaseFetcherRust()
        self.file_paths = []
        self.file_names = []
        self.file_sizes = []
        self.num_files = 0
        self.dbPath = ""
        self.dbConnected = False
        self.containsWafer = False
        
        self.availableSites = []
        self.availableHeads = []
        self.testRecTypeDict = {}       # used for get test record type
        self.waferInfoDict = {}
        self.failCntDict = {}
        # dict to store H/SBIN info
        self.HBIN_dict = {}
        self.SBIN_dict = {}
        # all test list or wafers in the database
        self.completeTestList = []
        self.completeWaferList = []
        # cache test pin list and names for MPR
        self.pinInfoDictCache = {}
        # lazy caches for multi-file Latest Only DUT selection
        self._mergeMode: bool | None = None
        self._waferIndexMap: dict[tuple[int, int], int] | None = None
        self._dutRecordsCache: dict | None = None
        self._latestExclusionCache: dict[tuple[int, ...], dict[int, set[int]]] = {}
        # issue #210 result filter + manual DUT exclusion set.
        # The stamp invalidates `getActiveDutExclusions` cache keys whenever
        # the manual set mutates; it is never reset so a stale selection
        # tracker cannot mistake a cleared set for the old one.
        self._manualDutExclusions: dict[int, set[int]] = {}
        self._manualExclusionStamp: int = 0
        self._dutExclusionCache: dict[tuple[int, ...], dict[int, set[int]]] = {}
        # issue #212 temperature caches — per-fid MIR
        # temperatures, the distinct groups, the per-DUT map and the
        # compiled custom Part-ID pattern (keyed by the raw setting string;
        # all invalidated by `refreshTemperatureResolution` on a live
        # regex change or by close()).
        self._fileTemperatures: dict[int, float | None] | None = None
        self._temperatureGroups: list | None = None
        self._dutTemperatureMap: dict[int, dict[int, float | None]] | None = None
        self._partIdPatternCache: tuple[str, object] | None = None

        
    def loadDatabase(self):
        if not os.path.isfile(self.dbPath):
            raise ValueError("Invalid database path")

        self._dutRecordsCache = None
        self._latestExclusionCache = {}
        self._dutExclusionCache = {}
        # a new database invalidates every manual exclusion of the previous one
        self._manualDutExclusions = {}
        self._manualExclusionStamp += 1
        self.DatabaseFetcher.connectDB(self.dbPath)
        self.dbConnected = True
        self.file_paths = self.DatabaseFetcher.file_paths
        self.num_files = self.DatabaseFetcher.num_files
        # get file name and size str for display
        self.file_names = [joinFileGroup(list(map(os.path.basename, fg))) for fg in self.file_paths]
        self.file_sizes = [joinFileGroup(list(map(get_file_size, fg))) for fg in self.file_paths]
        self.containsWafer = any(map(lambda c: c>0, self.DatabaseFetcher.getWaferCount()))
        # for site/head selection
        self.availableSites = self.DatabaseFetcher.getSiteList()
        self.availableHeads = self.DatabaseFetcher.getHeadList()        
        # get all MPR test numbers
        self.testRecTypeDict = self.DatabaseFetcher.getTestRecordTypeDict()
        # wafer info
        self.waferInfoDict = self.DatabaseFetcher.getWaferInfo()
        # update fail cnt dict
        self.failCntDict = self.DatabaseFetcher.getTestFailCnt()
        # update Bin dict
        self.HBIN_dict = self.DatabaseFetcher.getBinInfo(isHBIN=True)
        self.SBIN_dict = self.DatabaseFetcher.getBinInfo(isHBIN=False)
        # for UI display
        self.completeTestList = self.DatabaseFetcher.getTestItemsList()
        self.completeWaferList = self.DatabaseFetcher.getWaferList()
        # for dut summary
        self.noPartTXT = self.DatabaseFetcher.isDutInfoColumnEmpty("PartText")
        self.noWaferID = self.DatabaseFetcher.isDutInfoColumnEmpty("WaferIndex")
        self.noWaferXY = self.DatabaseFetcher.isDutInfoColumnEmpty("XCOORD")
        # issue #212: a new session invalidates every temperature cache
        self.refreshTemperatureResolution()


    def close(self):
        if self.dbConnected:
            # disconnect database
            self.DatabaseFetcher.closeDB()
            self.dbConnected = False
        self._dutRecordsCache = None
        self._latestExclusionCache = {}
        self._dutExclusionCache = {}
        self._manualDutExclusions = {}
        self._manualExclusionStamp += 1
        self.refreshTemperatureResolution()

    def setMergeMode(self, is_merged: bool | None):
        """Record whether files were loaded via the Merge utility."""
        self._mergeMode = is_merged
        self._latestExclusionCache = {}
        self._dutExclusionCache = {}

    def isMergeMode(self) -> bool | None:
        """Return whether the loaded session came from the Merge utility."""
        return self._mergeMode

    def setWaferIndexMap(self, wafer_index_map: dict[tuple[int, int], int] | None):
        """Attach exact `(fid, dutIndex) -> WaferIndex` lookup for wafer queries."""
        self._waferIndexMap = wafer_index_map
        self._dutRecordsCache = None
        self._latestExclusionCache = {}
        self._dutExclusionCache = {}

    # ------------------------------------------------------------------
    # issue #212: DUT temperature resolution & grouping
    # ------------------------------------------------------------------

    def getPartIdPattern(self):
        """The compiled custom Part-ID temperature pattern (None = the
        built-in grammar). Compiled once per distinct setting string; an
        invalid pattern degrades to the built-in grammar with a one-time
        warning inside `compile_part_id_pattern`."""
        custom = str(getSetting().gen.part_id_temp_regex or "").strip()
        if not custom:
            return None
        cached = self._partIdPatternCache
        if cached is None or cached[0] != custom:
            cached = (custom, compile_part_id_pattern(custom))
            self._partIdPatternCache = cached
        return cached[1]

    def refreshTemperatureResolution(self):
        """Live re-resolution after a Part-ID regex change (issue #212,
        user ruling 9): records carry the resolved temperature, so every
        temperature cache — and every exclusion cache keyed on them —
        rebuilds on the next access."""
        self._fileTemperatures = None
        self._temperatureGroups = None
        self._dutTemperatureMap = None
        self._partIdPatternCache = None
        self._dutRecordsCache = None
        self._latestExclusionCache = {}
        self._dutExclusionCache = {}

    def getFileTemperatures(self) -> dict[int, float | None]:
        """`{fid: temperature °C}` from the File Info "Test Temperature"
        row (MIR TST_TEMP), cached per session. Known limitation (issue
        #30): a multi-SubFid merge group collapses to the FIRST subfile's
        value (parse_temperature_text takes the first line), so untagged
        DUTs of such a group resolve to subfile #1's temperature."""
        if self._fileTemperatures is None:
            temps: dict[int, float | None] = {}
            if self.dbConnected:
                row = self.DatabaseFetcher.getFileInfo().get("Test Temperature")
                if row:
                    for fid in range(self.num_files):
                        value = row[fid] if fid < len(row) else None
                        temps[fid] = parse_temperature_text(value)
            self._fileTemperatures = temps
        return self._fileTemperatures

    def _getDutRecords(self) -> dict:
        if self._dutRecordsCache is None:
            all_fids = list(range(self.num_files))
            dut_index_dict = self.DatabaseFetcher.getDutIndexDictFromHeadSite(
                list(self.availableHeads), [-1], all_fids
            )
            full_dut_info = {
                fid: self.DatabaseFetcher.getFullDUTInfoFromDutArray(dut_indices, fid)
                for fid, dut_indices in dut_index_dict.items()
            }
            self._dutRecordsCache = build_dut_records(
                full_dut_info,
                wafer_index_map=self._waferIndexMap,
                wafer_info_dict=self.waferInfoDict,
                file_temperatures=self.getFileTemperatures(),
                part_id_pattern=self.getPartIdPattern(),
            )
        return self._dutRecordsCache

    def getTemperatureGroups(self) -> list[float | None]:
        """Sorted distinct resolved temperatures over ALL DUTs (ascending,
        `None` = the `T?` group last), cached per session. Discovery is
        once per load (plus live regex re-resolution) and is independent
        of any later exclusion change — the same contract as
        `availableSites`."""
        if self._temperatureGroups is None:
            temps = set()
            if self.dbConnected:
                for records in self._getDutRecords().values():
                    temps.update(rec.temperature for rec in records)
            self._temperatureGroups = distinct_temperature_groups(temps)
        return self._temperatureGroups

    def hasTemperatureSplit(self) -> bool:
        """True when ≥ 2 temperature groups resolve — the trigger for the
        Temperature Selection box, the (file, temp) chart panels and the
        table splits (T? counts as a group)."""
        return len(self.getTemperatureGroups()) >= 2

    def getTemperatureGroupCounts(self) -> dict:
        """`{temperature: dut_count}` over ALL DUTs (T? keyed as ``None``) —
        the Temperature Selection checkboxes' hover tooltips."""
        counts: dict = {}
        for records in self._getDutRecords().values():
            for rec in records:
                counts[rec.temperature] = counts.get(rec.temperature, 0) + 1
        return counts

    def getDutTemperatureMap(self) -> dict[int, dict[int, float | None]]:
        """`{fid: {dutIndex: temperature}}` for the per-panel split
        masking (cached; one pass over the records)."""
        if self._dutTemperatureMap is None:
            self._dutTemperatureMap = {
                fid: {rec.dut_index: rec.temperature for rec in records}
                for fid, records in self._getDutRecords().items()
            }
        return self._dutTemperatureMap

    def getTemperatureExclusions(
        self,
        selectFiles: list[int],
        checked_temps: list | None,
    ) -> dict[int, set[int]]:
        """Compute (and cache) `{fid: {excluded_dut_index}}` for the
        temperature filter: DUTs whose resolved temperature is NOT in
        `checked_temps`. `checked_temps=None` (box hidden / no split) or a
        set covering every group yields no exclusions."""
        if not self.dbConnected or not selectFiles or checked_temps is None:
            return {}
        fids_key = tuple(sorted(set(selectFiles)))
        temps_key = tuple(sorted(checked_temps, key=temperature_sort_key))
        key = ("temperature", fids_key, temps_key)
        cached = self._dutExclusionCache.get(key)
        if cached is not None:
            return cached
        excl = compute_temperature_exclusions(self._getDutRecords(), fids_key, temps_key)
        self._dutExclusionCache[key] = excl
        return excl

    def getLatestOnlyExclusions(
        self,
        selectFiles: list[int],
        match_wafer_xy: bool = False,
    ) -> dict[int, set[int]]:
        """Compute (and cache) `{fid: {excluded_dut_index}}` for Latest Only mode."""
        if not self.dbConnected or not selectFiles:
            return {}
        fids_key = tuple(sorted(set(selectFiles)))
        key = (fids_key, bool(match_wafer_xy))
        cached = self._latestExclusionCache.get(key)
        if cached is not None:
            return cached
        records = self._getDutRecords()
        file_dates = self.DatabaseFetcher.getFileDates()
        fid_ranks = compute_latest_fid_ranks(file_dates, force_merge_order=self._mergeMode)
        excl = compute_latest_only_exclusions(
            records, fids_key, fid_ranks, match_wafer_xy=match_wafer_xy
        )
        self._latestExclusionCache[key] = excl
        return excl

    # ------------------------------------------------------------------
    # issue #210 — result filter + manual DUT exclusion
    # ------------------------------------------------------------------

    @property
    def manualExclusionStamp(self) -> int:
        """Version of the manual exclusion set; changes whenever it mutates."""
        return self._manualExclusionStamp

    def hasManualDutExclusions(self) -> bool:
        """Whether any DUT was manually excluded (issue #210)."""
        return bool(self._manualDutExclusions)

    def getManualDutExclusions(self, selectFiles: list[int] | None = None) -> dict[int, set[int]]:
        """Copy of the manual exclusion set `{fid: {dutIndex}}`, restricted to `selectFiles`."""
        fids = None if selectFiles is None else set(selectFiles)
        return {
            fid: set(duts)
            for fid, duts in self._manualDutExclusions.items()
            if fids is None or fid in fids
        }

    def addManualDutExclusions(self, pairs) -> int:
        """Add `(fid, dutIndex)` pairs to the manual exclusion set; return how many were new."""
        added = 0
        for fid, dut in pairs:
            fid_int, dut_int = int(fid), int(dut)
            if fid_int < 0 or fid_int >= self.num_files:
                continue
            duts = self._manualDutExclusions.setdefault(fid_int, set())
            if dut_int not in duts:
                duts.add(dut_int)
                added += 1
        if added:
            self._manualExclusionStamp += 1
            self._dutExclusionCache = {}
        return added

    def clearManualDutExclusions(self) -> int:
        """Drop every manual exclusion; return how many DUTs were restored."""
        removed = sum(len(duts) for duts in self._manualDutExclusions.values())
        if removed:
            self._manualDutExclusions = {}
            self._manualExclusionStamp += 1
            self._dutExclusionCache = {}
        return removed

    def getManualDutExclusionDetails(self) -> list[tuple[int, int, str]]:
        """Return `(fid, dutIndex, "#dutIndex (part id)")` labels for the manual exclusion set.

        Powers the `Excluded: N` badge tooltip in the DUT Selection tab.
        """
        details: list[tuple[int, int, str]] = []
        if not self._manualDutExclusions:
            return details
        records = self._getDutRecords()
        for fid, duts in sorted(self._manualDutExclusions.items()):
            if fid < 0 or fid >= self.num_files:
                continue
            rec_map = {rec.dut_index: rec for rec in records.get(fid, ())}
            for dut in sorted(duts):
                rec = rec_map.get(dut)
                part = f" ({rec.part_id})" if rec is not None and rec.part_id else ""
                details.append((fid, dut, f"DUT #{dut}{part}"))
        return details

    def getResultExclusions(
        self,
        selectFiles: list[int],
        include_superseded: bool = False,
        result_mode: ResultMode = ResultMode.ALL,
        exclude_aborted: bool = False,
    ) -> dict[int, set[int]]:
        """Compute (and cache) the result-filter subset `{fid: {excluded_dut_index}}`.

        Returned separately from `getActiveDutExclusions` so the File Info /
        Bin / Wafer counters can drop filtered DUTs from every bucket instead
        of mislabeling them as "Superseded".
        """
        if not self.dbConnected or not selectFiles:
            return {}
        if result_mode == ResultMode.ALL and not exclude_aborted:
            return {}
        fids_key = tuple(sorted(set(selectFiles)))
        key = ("result", fids_key, bool(include_superseded), str(result_mode), bool(exclude_aborted))
        cached = self._dutExclusionCache.get(key)
        if cached is not None:
            return cached
        excl = compute_result_exclusions(
            self._getDutRecords(),
            fids_key,
            result_mode,
            exclude_aborted=exclude_aborted,
            include_superseded=include_superseded,
        )
        self._dutExclusionCache[key] = excl
        return excl

    def getActiveDutExclusions(
        self,
        selectFiles: list[int],
        supersede_mode: SupersedeMode = SupersedeMode.DEFAULT,
        match_wafer_xy: bool = False,
        result_mode: ResultMode = ResultMode.ALL,
        exclude_aborted: bool = False,
        checked_temps: list | None = None,
    ) -> dict[int, set[int]]:
        """Combined exclusion set `{fid: {excluded_dut_index}}` feeding every view.

        Union of the manual exclusion set (issue #210), the Latest Only
        supersede map (issue #208, only when `supersede_mode` is LATEST_ONLY),
        the Pass/Fail/Aborted result filter (issue #210, classified against
        the raw PART_FLG status in Keep All R&R mode) and the temperature
        filter (issue #212: DUTs outside `checked_temps`; `None` = inactive).
        """
        if not self.dbConnected or not selectFiles:
            return {}
        fids_key = tuple(sorted(set(selectFiles)))
        temps_key = (
            None
            if checked_temps is None
            else tuple(sorted(checked_temps, key=temperature_sort_key))
        )
        key = (
            "active",
            fids_key,
            str(supersede_mode),
            bool(match_wafer_xy),
            str(result_mode),
            bool(exclude_aborted),
            temps_key,
            self._manualExclusionStamp,
        )
        cached = self._dutExclusionCache.get(key)
        if cached is not None:
            return cached
        merged: dict[int, set[int]] = {
            fid: set(duts) for fid, duts in self._manualDutExclusions.items() if fid in fids_key
        }
        if supersede_mode == SupersedeMode.LATEST_ONLY:
            for fid, duts in self.getLatestOnlyExclusions(
                fids_key, match_wafer_xy=match_wafer_xy
            ).items():
                merged.setdefault(fid, set()).update(duts)
        if result_mode != ResultMode.ALL or exclude_aborted:
            for fid, duts in self.getResultExclusions(
                fids_key,
                include_superseded=(supersede_mode == SupersedeMode.KEEP_ALL),
                result_mode=result_mode,
                exclude_aborted=exclude_aborted,
            ).items():
                merged.setdefault(fid, set()).update(duts)
        if temps_key is not None:
            for fid, duts in self.getTemperatureExclusions(fids_key, list(temps_key)).items():
                merged.setdefault(fid, set()).update(duts)
        self._dutExclusionCache[key] = merged
        return merged
        
        
    def getFileNames(self) -> list:
        return self.file_names
    
    
    def getFileMetaData(
        self,
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
        result_dropped: dict | None = None,
        manual_dropped: dict | None = None,
    ) -> list:
        # if database is not exist,
        # return a empty list instead
        if not self.dbConnected:
            return []
        dut_counts = (
            self.DatabaseFetcher.getDUTCountDict()
            if (
                dut_exclusion is None
                and not include_superseded
                and result_dropped is None
                and manual_dropped is None
            )
            else compute_dut_counts(
                self._getDutRecords(),
                self.num_files,
                dut_exclusion or {},
                include_superseded=include_superseded,
                result_dropped=result_dropped,
                manual_dropped=manual_dropped,
            )
        )
        rows = buildFileMetaData(
            self.file_names, [fg[0] for fg in self.file_paths], self.file_sizes,
            dut_counts,
            self.DatabaseFetcher.getFileInfo(),
            self.containsWafer,
            self.DatabaseFetcher.getWaferCount())
        return rows
        
    
    def checkTestPassFail(
        self,
        testTuple: tuple,
        selectFiles: list[int] | None = None,
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
    ) -> bool:
        '''
        For fail marker
        check the failcount of testTuple in all files.
        if failcount == -1, parse flagList and update count dict
        if failcount == 0, returns True
        '''
        if dut_exclusion is not None or include_superseded:
            fids = selectFiles if selectFiles is not None else range(self.num_files)
            for fid in fids:
                testData = (
                    self.getTestDataFromHeadSite(
                        testTuple,
                        self.availableHeads,
                        self.availableSites,
                        fid,
                        include_superseded=True,
                    )
                    if include_superseded
                    else self.getTestDataFromHeadSite(
                        testTuple, self.availableHeads, self.availableSites, fid
                    )
                )
                testData = apply_dut_exclusion(testData, fid, dut_exclusion)
                flagList = testData.get("flagList", [])
                if any(f & 24 == 8 for f in flagList):
                    return False
            return True

        testID = (testTuple[0], testTuple[-1])
        failCntList = self.failCntDict[testID]
        for fid, fcnt in enumerate(failCntList):
            if fcnt == -1:
                # TSR doesn't contains
                # fail count of this test
                # parse flagList manually
                testData = self.getTestDataFromHeadSite(testTuple, 
                                                        self.availableHeads, 
                                                        self.availableSites, 
                                                        fid)
                flagList = testData.get("flagList", [])
                fcnt = sum(map(lambda f: 1 if f & 24 == 8 else 0, 
                               flagList))
                # update count
                failCntList[fid] = fcnt
        
        return all(map(lambda c: c==0, failCntList))
    
    
    def getTestCpkList(
        self,
        testTuple: tuple,
        selectFiles: list[int] | None = None,
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
        select_temps: list | None = None,
    ) -> list:
        '''
        For fail marker
        calculate Cpk of given testTuple from all heads/sites/files

        `select_temps`: issue #212 — when given, the list
        covers every (fid, head, site, temperature): the low-Cpk fail
        marker fires when ANY temperature's Cpk is below the threshold,
        instead of the mixed-population Cpk. None keeps the legacy list.
        '''
        cpkList = []
        fids = selectFiles if selectFiles is not None else range(self.num_files)
        # issue #212: per-(fid, temp) drop sets; with select_temps the
        # product gains the temperature dimension (innermost)
        temp_rows: list = [(None, None)]
        if select_temps:
            dut_temp_map = self.getDutTemperatureMap()
            temp_rows = []
            for temp in select_temps:
                drops: dict[int, set[int]] = {}
                for fid in selectFiles if selectFiles is not None else fids:
                    temp_map = dut_temp_map.get(fid, {})
                    fid_drops = {dut for dut, t in temp_map.items() if t != temp}
                    if fid_drops:
                        drops[fid] = fid_drops
                temp_rows.append((temp, drops or None))
        for temp, temp_drops in temp_rows:
            for fid, head, site in itertools.product(fids,
                                                     self.availableHeads,
                                                     self.availableSites):
                testData = (
                    self.getTestDataFromHeadSite(
                        testTuple, [head], [site], fid, include_superseded=True
                    )
                    if include_superseded
                    else self.getTestDataFromHeadSite(testTuple, [head], [site], fid)
                )
                testData = apply_dut_exclusion(testData, fid, dut_exclusion)
                if temp_drops is not None:
                    # issue #212: stats of THIS temperature only (the global
                    # exclusion is already applied); a temp with no DUTs in
                    # this (head, site, fid) contributes no entry
                    testData = apply_dut_exclusion(testData, fid, temp_drops)
                if temp_rows[0][0] is not None:
                    if testData:
                        cpkList.append(testData.get("Cpk", np.nan))
                else:
                    cpkList.append(testData.get("Cpk", np.nan))
        return cpkList
    
    
    def testDataProcessCore(self, testTuple: tuple, testInfo: dict, testData: dict, FileID: int) -> dict:
        '''
        Merge data and calculate statistic, or index PMR result from complete MPR
        
        `testTuple`: contains test number, pin index (valid for MPR) and name, e.g. (1000, 1, "name")
        `testInfo`: info of `testTuple`, from the fetcher's `getTestInfo`
        `testData`: data of `testTuple`, from the fetcher's `getTestDataFromHeadSite` or `getTestDataFromDutIndex`
        `FileID`: index of loaded files
        
        return a dictionary contains:
        `TEST_NAME` / `TEST_NUM` / `flagList` / 
        `LLimit` / `HLimit` / `Unit` / `dataList` / `DUTIndex` / 
        `LSpec` / `HSpec` / `OPT_Flag` / `VECT_NAM` / `SEQ_NAME`
        `Min` / `Max` / `Median` / `Mean` / `SDev` / `Cpk`
        '''
        outData = {}
        if len(testInfo) == 0 or len(testData) == 0:
            # if current file doesn't contain this testID
            # return empty dict
            return outData
        
        test_num, pmr, test_name = testTuple
        outData.update(testInfo)
        recHeader = testInfo["SUB_CODE"]
        # store original for testID lookup
        outData["TEST_NAME_ORIG"] = test_name
        outData["dutList"] = testData["dutList"]
        outData["flagList"] = testData["flagList"]
        
        if recHeader == REC.MPR:
            # append pmr# to test name
            if pmr > 0: 
                outData["TEST_NAME"] = f"{test_name} #{pmr}"
            # get MPR complete pin list and names
            cacheKey = (test_num, test_name, "RTN")
            if cacheKey in self.pinInfoDictCache:
                pinInfoDict = self.pinInfoDictCache[cacheKey]
            else:
                # read and cache from database if not found
                pinInfoDict = self.DatabaseFetcher.getPinNames(*cacheKey)
                self.pinInfoDictCache[cacheKey] = pinInfoDict
            # if pmr in TestPin_Map is not found in Pin_Map, 
            # the following value in pinInfoDict is empty
            PMR_list = pinInfoDict["PMR"][FileID]
            LOG_NAM_list = pinInfoDict["LOG_NAM"][FileID]
            PHY_NAM_list = pinInfoDict["PHY_NAM"][FileID]
            CHAN_NAM_dict = pinInfoDict["CHAN_NAM"][FileID]
            # get test data of current PMR
            try:
                # the index of test value is the same as the index of {pmr} in PMR list
                dataIndex = PMR_list.index(pmr)
                # channel name differs from sites, get possible (head, site) first
                ChanNames = []
                for (h, s) in testInfo["HeadSite"]:
                    if s == -1:
                        # all sites, match any sites
                        for (_h, _), cnlist in CHAN_NAM_dict.items():
                            if h == _h:
                                cn, = cnlist[dataIndex:dataIndex+1] or [""]
                                ChanNames.append(cn)
                        continue
                    if (h, s) in CHAN_NAM_dict:
                        cnlist = CHAN_NAM_dict[(h, s)]
                        cn, = cnlist[dataIndex:dataIndex+1] or [""]
                        ChanNames.append(cn)

                outData["CHAN_NAM"] = ";".join([cn for cn in ChanNames if cn != ""])
                outData["LOG_NAM"] = LOG_NAM_list[dataIndex]
                outData["PHY_NAM"] = PHY_NAM_list[dataIndex]
                outData["dataList"] = testData["dataList"][dataIndex]
                outData["stateList"] = testData["stateList"][dataIndex]
            except (ValueError, IndexError) as e:
                outData["CHAN_NAM"] = ""
                outData["LOG_NAM"] = ""
                outData["PHY_NAM"] = ""
                outData["dataList"] = np.array([])
                outData["stateList"] = np.array([])
                if isinstance(e, IndexError):
                    print(f"Cannot found test data of PMR {pmr} in MPR test {test_num}")
                else:
                    if pmr != 0:
                        # pmr != 0 indicates a valid pmr
                        print(f"PMR {pmr} is not found in {test_num}'s PMR list")
        elif recHeader == REC.PTR:
            outData["dataList"] = testData["dataList"]
        else:
            # FTR doesn't have `data`, use flag instead
            outData["dataList"] = testData["flagList"]
        
        # check Inf values
        infData = np.isinf(outData["dataList"])
        if np.any(infData):
            settings = getSetting()
            if settings.gen.hide_inf:
                # replace Inf with nan to auto hide
                outData["dataList"][infData] = np.nan
            else:
                # replace inf to float max/min for visualization
                outData["dataList"][np.logical_and(infData, outData["dataList"] > 0)] = np.finfo(np.float32).max
                outData["dataList"][np.logical_and(infData, outData["dataList"] < 0)] = np.finfo(np.float32).min
        del infData
            
        # get statistics
        if outData["dataList"].size > 0 and not np.all(np.isnan(outData["dataList"])):
            outData["Min"] = np.nanmin(outData["dataList"])
            outData["Max"] = np.nanmax(outData["dataList"])
            outData["Median"] = np.nanmedian(outData["dataList"])
        else:
            # functions above throw error on empty array,
            # manually set to nan
            outData["Min"] = np.nan
            outData["Max"] = np.nan
            outData["Median"] = np.nan
                
        outData["Mean"], outData["SDev"], outData["Cpk"] = calc_cpk(outData["LLimit"], 
                                                                    outData["HLimit"], 
                                                                    outData["dataList"])
        return outData
    
    
    def getTestDataFromHeadSite(
        self,
        testTuple: tuple,
        selectHeads: list[int],
        selectSites: list[int],
        FileID: int,
        include_superseded: bool = False,
    ) -> dict:
        '''
        Get parsed data of the given testTuple, test duts are constrained by heads & sites & fid
        
        `testTuple`: contains test number, pin index (valid for MPR) and name, e.g. (1000, 1, "name")
        `selectHeads`: list of selected STDF heads
        `selectSites`: list of selected STDF sites
        `FileID`: index of loaded files
        `include_superseded`: when True (Keep All / R&R mode), include single-file
            STDF-superseded DUTs via `getDutIndexDictFromHeadSite` + `getTestDataFromDutIndex`.
        
        return a dictionary contains:
        see `testDataProcessCore`
        '''
        # testID -> (test_num, test_name)
        testID = (testTuple[0], testTuple[-1])
        testInfo = self.DatabaseFetcher.getTestInfo(testID, FileID)
        if len(testInfo) == 0:
            return {}
        # add (head, site) list to testInfo for MPR
        # it will be used for indexing channel name dict
        if testInfo["SUB_CODE"] == REC.MPR:
            testInfo["HeadSite"] = set(itertools.product(selectHeads, 
                                                         [-1] if -1 in selectSites else selectSites))
        if not include_superseded:
            testData = self.DatabaseFetcher.getTestDataFromHeadSite(testID, 
                                                                    selectHeads, 
                                                                    selectSites, 
                                                                    FileID)
        else:
            dut_map = self.DatabaseFetcher.getDutIndexDictFromHeadSite(
                selectHeads, selectSites, [FileID]
            )
            dut_indices = dut_map.get(FileID)
            if dut_indices is None or len(dut_indices) == 0:
                return {}
            testData = self.DatabaseFetcher.getTestDataFromDutIndex(
                testID, dut_indices, FileID
            )
            if not testData:
                return {}
            # Keep only DUTs that actually executed this test (flag >= 0),
            # matching DatabaseFetcher.getTestDataFromHeadSite semantics.
            tested = np.asarray(testData["flagList"]) >= 0
            testData = dict(testData)
            testData["dutList"] = np.asarray(testData["dutList"])[tested]
            testData["flagList"] = np.asarray(testData["flagList"])[tested]
            if "dataList" in testData:
                arr = np.asarray(testData["dataList"])
                testData["dataList"] = arr[:, tested] if arr.ndim == 2 else arr[tested]
            if "stateList" in testData:
                sarr = np.asarray(testData["stateList"])
                testData["stateList"] = sarr[:, tested] if sarr.ndim == 2 else sarr[tested]
        
        return self.testDataProcessCore(testTuple, testInfo, testData, FileID)
    
    
    def getTestDataFromDutIndex(self, testTuple: tuple, selectedDutIndex: list, FileID: int) -> dict:
        '''
        Get parsed data of the given testTuple, test duts are constrained by heads & sites & fid
        
        `testTuple`: contains test number, pin index (valid for MPR) and name, e.g. (1000, 1, "name")
        `dutMask`: mask for filtering duts of interest from the complete dutArray
        
        return a dictionary contains:
        see `getTestDataCore`
        '''
        # testID -> (test_num, test_name)
        testID = (testTuple[0], testTuple[-1])
        testInfo = self.DatabaseFetcher.getTestInfo(testID, FileID)
        if len(testInfo) == 0:
            return {}        
        # add (head, site) list to testInfo for MPR
        # it will be used for indexing channel name dict
        # 
        # but channel name is only displayed in statistic table
        # this function is used only in `dutSummaryWithTestDataGenerator`
        # we can simply skip this logic
        if testInfo["SUB_CODE"] == REC.MPR:
            testInfo["HeadSite"] = set()
        testData = self.DatabaseFetcher.getTestDataFromDutIndex(testID, 
                                                                selectedDutIndex,
                                                                FileID)
        return self.testDataProcessCore(testTuple, testInfo, testData, FileID)
    
    
    def getTestDataTableContent(
        self,
        testTuples: list[tuple],
        selectHeads: list[int],
        selectSites: list[int],
        selectFiles: list[int],
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
    ) -> dict:
        '''
        Get all required test data for TestDataTable display
        
        `testTuples`: list of selected tests, e.g. [(1000, 1, "name"), ...] 
        `selectHeads`: list of selected STDF heads
        `selectSites`: list of selected STDF sites
        `selectFiles`: list of selected file ids
        
        return a dictionary contains:
        `VHeader`: dut index as vertical header
        `TestLists`: testTuples, for ordering
        `Data`: dict, key: testTuple, value: fid -> dict from `getTestDataCore`
        `TestInfo`: dict, key: testTuple, value: list of info
        `dut2ind`: fid -> map of dutIndex to list index
        `dutInfo`: fid -> map of dutIndex to info tuple
        '''
        data = {}
        testInfo = {}
        dutIndexDict = {}
        for testTup, fid in itertools.product(testTuples, selectFiles):
            test_fid = (
                self.getTestDataFromHeadSite(
                    testTup, selectHeads, selectSites, fid, include_superseded=True
                )
                if include_superseded
                else self.getTestDataFromHeadSite(testTup, selectHeads, selectSites, fid)
            )
            test_fid = apply_dut_exclusion(test_fid, fid, dut_exclusion)
            if ("TEST_NAME" in test_fid) and (testTup not in testInfo):
                testInfo[testTup] = [test_fid.pop("TEST_NAME"), 
                                     test_fid.pop("TEST_NUM"),
                                     test_fid.pop("HLimit"),
                                     test_fid.pop("LLimit"),
                                     test_fid.pop("Unit")]
            if ("dutList" in test_fid) and (fid not in dutIndexDict):
                dutIndexDict[fid] = test_fid.pop("dutList")
            nest = data.setdefault(testTup, {})
            nest[fid] = test_fid
        
        vheader = []
        dutInfo = {}
        dut2ind = {}
        for fid in selectFiles:
            if fid in dutIndexDict:
                vheader.extend(map(lambda i: f"File{fid} #{i}", dutIndexDict[fid]))
                dut2ind[fid] = dict(zip(dutIndexDict[fid], 
                                        range(len(dutIndexDict[fid]))
                                        ))
                # add dict of dut index -> (part id, part text, head site, dut flag)
                partial = self.DatabaseFetcher.getPartialDUTInfoOnCondition(
                    selectHeads, selectSites, fid
                )
                if include_superseded:
                    partial = {
                        dut_idx: (*row[:-1], resolve_superseded_flag_text(row[-1]))
                        for dut_idx, row in partial.items()
                    }
                dutInfo[fid] = partial
            else:
                # fid doesn't contain any tests in testTuples
                dut2ind[fid] = {}
                dutInfo[fid] = {}
                
        return {"VHeader": vheader, 
                "TestLists": testTuples, 
                "Data": data, 
                "TestInfo": testInfo, 
                "dut2ind": dut2ind,
                "dutInfo": dutInfo}
    
    
    def dutSummaryWithTestDataGenerator(self, testTuples: list[tuple], dutIndexDict: dict):
        '''
        Generator that yields [0, 1] progress after each test and
        returns the content dict via StopIteration.
        
        It gets all required test data for Dut Data Table or Report generator. Differ
        from `getTestDataTableContent`, `dutInfo` returned by this function is "full version",
        file id and dut of interest are determined by user's selection on the GUI. 
        This function will always return dut info even if `testsTuples` is empty. 
        
        `testTuples`: list of selected tests, e.g. [(1000, 1, "name"), ...] 
        `dutMaskDict`: dict, key: file id, value: dutIndex list
        
        return a dictionary contains:
        `VHeader`: dut index as vertical header
        `TestLists`: testTuples, for ordering
        `Data`: dict, key: testTuple, value: fid -> dict from `getTestDataCore`
        `TestInfo`: dict, key: testTuple, value: list of info
        `dut2ind`: fid -> map of dutIndex to list index
        `dutInfo`: fid -> map of dutIndex to dut summary
        '''
        data = {}
        testInfo = {}
        total = max(len(testTuples) * len(dutIndexDict), 1)
        done = 0
        for testTup, fid in itertools.product(testTuples, sorted(dutIndexDict.keys())):
            dutIndexList = dutIndexDict[fid]
            test_fid = self.getTestDataFromDutIndex(testTup, dutIndexList, fid)
            if ("TEST_NAME" in test_fid) and (testTup not in testInfo):
                testInfo[testTup] = [test_fid.pop("TEST_NAME"), 
                                     test_fid.pop("TEST_NUM"),
                                     test_fid.pop("HLimit"),
                                     test_fid.pop("LLimit"),
                                     test_fid.pop("Unit")]
                # already obtained the dutIndexList
                test_fid.pop("dutList")
            nest = data.setdefault(testTup, {})
            nest[fid] = test_fid
            done += 1
            # yield progress after each test
            yield done / total
        vheader = []
        dutInfo = {}
        dut2ind = {}
        for fid in sorted(dutIndexDict.keys()):
            dutIndexList = sorted(dutIndexDict[fid])
            vheader.extend(map(lambda i: f"File{fid} #{i}", dutIndexList))
            dut2ind[fid] = dict(zip(dutIndexList, range(len(dutIndexList))))
            # add dict of dut index -> (part id, head site, ..., dut flag)
            dutInfo[fid] = self.DatabaseFetcher.getFullDUTInfoFromDutArray(dutIndexList, fid)

        # return the final content dictionary
        return {"VHeader": vheader, 
                "TestLists": testTuples, 
                "Data": data, 
                "TestInfo": testInfo, 
                "dut2ind": dut2ind,
                "dutInfo": dutInfo}


    def dutDataDisplayerContentGenerator(self, selectedDutIndex: list):
        '''
        For Dut Data Table display.
        return a dict, see `dutSummaryWithTestDataGenerator`
        '''
        testTuples = [parseTestString(t, False) for t in self.completeTestList]
        dutIndexDict = {}
        for fid, dutIndex in selectedDutIndex:
            dutIndexDict.setdefault(fid, []).append(dutIndex)
        return self.dutSummaryWithTestDataGenerator(testTuples, dutIndexDict)
    
    
    def getDutSummaryReportContent(self,  testTuples: list[tuple], selectHeads:list[int], selectSites:list[int], selectFiles: list[int]) -> dict:
        '''
        For Report generation.
        Converts heads and sites to {fid -> [dutIndex]},
        return a dict, see `dutSummaryWithTestDataGenerator`
        '''
        dutIndexDict = self.DatabaseFetcher.getDutIndexDictFromHeadSite(selectHeads, selectSites, selectFiles)
        gen = self.dutSummaryWithTestDataGenerator(testTuples, dutIndexDict)
        try:
            while True:
                next(gen)
        except StopIteration as stop:
            # drain the generator to get the final content
            return stop.value
    
    
    def getTestStatistics(
        self,
        testTuples: list[tuple],
        selectHeads: list[int],
        selectSites: list[int],
        selectFiles: list[int],
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
        select_temps: list | None = None,
    ):
        '''
        Generate data of `Test Statistic` table when `Trend`/`Histo`/`Info` tab is activated

        `testTuples`: list of selected tests, e.g. [(1000, 1, "name"), ...]
        `selectHeads`: list of selected STDF heads
        `selectSites`: list of selected STDF sites
        `selectFiles`: list of selected file ids
        `select_temps`: issue #212 — resolved temperatures from
            `getTemperatureGroups()`; when given, rows split per (file,
            temperature) with the label gaining a `/ T25°C` segment. None
            keeps the legacy rows byte-identical.

        return a dictionary contains:
        `VHeader`: list, vertial header
        `HHeader`: list, horizontal header
        `Rows`: list[list], statistic data
        '''
        ## HHeader
        hHeaderLabels = ["Test Name", "Unit", "Low Limit", "High Limit", 
                        "Fail Num", "Cpk", "Average", "Median", 
                        "St. Dev.", "Min", "Max"]
        # if MPR or FTR is in selected tests, add columns for them as well
        testRecTypes = set([self.testRecTypeDict[ (test_num, test_name) ] for test_num, _, test_name in testTuples])
        containsFTR = REC.FTR in testRecTypes
        containsMPR = REC.MPR in testRecTypes
        if containsFTR: hHeaderLabels[1:1] = ["Pattern Name"]
        if containsMPR: hHeaderLabels[1:1] = ["PMR Index", "Logical Name", "Physical Name", "Channel Name"]
        ## VHeader
        vHeaderLabels = []
        ## Rows
        rowList = []
        
        # TODO Configurable order of rows?
        default_order = [testTuples, selectHeads, selectSites, selectFiles]
        floatFormat = getSetting().getFloatFormat()
        # issue #212: when `select_temps` is given, the rows
        # split per (file, temperature) — the innermost loop below — and
        # each row's stats come from the temp-masked population. None (or
        # a single group) keeps the legacy rows byte-identical.
        temp_drop_sets: list[tuple[float | None, dict | None]] = []
        if select_temps:
            dut_temp_map = self.getDutTemperatureMap()
            for temp in select_temps:
                drops: dict[int, set[int]] = {}
                for fid in selectFiles:
                    temp_map = dut_temp_map.get(fid, {})
                    fid_drops = {dut for dut, t in temp_map.items() if t != temp}
                    if fid_drops:
                        drops[fid] = fid_drops
                temp_drop_sets.append((temp, drops or None))
        for testTup, head, site, fid in itertools.product(*default_order):
            testDataDict = (
                self.getTestDataFromHeadSite(
                    testTup, [head], [site], fid, include_superseded=True
                )
                if include_superseded
                else self.getTestDataFromHeadSite(testTup, [head], [site], fid)
            )
            testDataDict = apply_dut_exclusion(testDataDict, fid, dut_exclusion)
            # if current file doesn't have testID, 
            # `testDataDict` will be emtpy
            for temp, temp_drops in ((None, None),) if not temp_drop_sets else temp_drop_sets:
                # issue #212: per-temperature stats — drop the OTHER
                # temperatures' DUTs (the global exclusion is already
                # applied above); a temp with no DUTs in this file yields
                # an empty dict and no row
                rowDict = apply_dut_exclusion(testDataDict, fid, temp_drops) if temp_drops else testDataDict
                if not rowDict:
                    continue
                test_num, pmr, test_name = testTup
                # if there is only one file, hide file index
                vHeaderLabels.append("{} / Head{} / {}{}{}".format(test_num,
                                                                 head,
                                                                 "All Sites" if site == -1 else f"Site{site}",
                                                                 "" if self.num_files == 1 else f" / File{fid}",
                                                                 "" if temp is None else f" / {format_temperature_group(temp)}"))
                # basic PTR stats
                CpkString = "%s" % "∞" if rowDict["Cpk"] == np.inf else ("N/A" if np.isnan(rowDict["Cpk"]) else floatFormat % rowDict["Cpk"])
                row =  [test_name,
                        rowDict["Unit"],
                        "N/A" if np.isnan(rowDict["LLimit"]) else floatFormat % rowDict["LLimit"],
                        "N/A" if np.isnan(rowDict["HLimit"]) else floatFormat % rowDict["HLimit"],
                        "%d" % list(map(isPass, rowDict["flagList"])).count(False),
                        CpkString,
                        floatFormat % rowDict["Mean"],
                        floatFormat % rowDict["Median"],
                        floatFormat % rowDict["SDev"],
                        floatFormat % rowDict["Min"],
                        floatFormat % rowDict["Max"]]
                # match the elements of hHeader
                if containsFTR:
                    row[1:1] = [rowDict["VECT_NAM"]] if rowDict["SUB_CODE"] == REC.FTR else [""]
                if containsMPR:
                    row[1:1] = [str(pmr),
                                rowDict["LOG_NAM"],
                                rowDict["PHY_NAM"],
                                rowDict["CHAN_NAM"]] if rowDict["SUB_CODE"] == REC.MPR else ["", "", "", ""]

                rowList.append(row)

        return {"VHeader": vHeaderLabels, "HHeader": hHeaderLabels, "Rows": rowList}
    
    
    def getBinStatistics(
        self,
        selectHeads: list[int],
        selectSites: list[int],
        selectFiles: list[int],
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
        result_dropped: dict | None = None,
        manual_dropped: dict | None = None,
        select_temps: list | None = None,
    ):
        '''
        Generate HBIN/SBIN distribution of selected heads and sites

        `selectHeads`: list of selected STDF heads
        `selectSites`: list of selected STDF sites
        `selectFiles`: list of selected file ids
        `select_temps`: issue #212 — resolved temperatures from
            `getTemperatureGroups()`; when given, rows split per (file,
            temperature) with per-temperature yields. None keeps the legacy
            rows byte-identical.

        return a dictionary contains:
        `VHeader`: list, vertial header
        `Rows`: 2D list, element = (data, bin_num, isHBIN)
        `maxLen`: maximum column length
        '''
        ## VHeader
        vHeaderLabels = []
        ## Rows
        rowList = []
        ## maxLen
        maxLen = 0
        use_records = (
            dut_exclusion is not None
            or include_superseded
            or result_dropped is not None
            or manual_dropped is not None
            or bool(select_temps)  # issue #212: per-temp bin stats need the records path
        )
        records = self._getDutRecords() if use_records else None
        excl = dut_exclusion or {}
        # issue #212: per-temperature rows partition the records (each row
        # covers ONLY its temperature's population — Total / Yield / bins
        # are honest per-partition numbers, and the global exclusions still
        # bucket inside each partition). The legacy row sees all records.
        rows_order: list = [(None, records)]
        if select_temps:
            rows_order = []
            for temp in select_temps:
                temp_records = {
                    fid: [rec for rec in recs if rec.temperature == temp]
                    for fid, recs in (records or {}).items()
                }
                rows_order.append((temp, temp_records))

        default_order = [["H", "S"], selectHeads, selectSites, selectFiles]
        for binType, head, site, fid in itertools.product(*default_order):
            isHbin: bool = binType == "H"
            binFullName = "Hardware Bin" if isHbin else "Software Bin"
            binInfoDict = self.HBIN_dict if isHbin else self.SBIN_dict

            for temp, temp_records in rows_order:
                vHeaderLabels.append(
                    "{}{} / Head{} / {}{}".format(
                        "" if self.num_files == 1 else f"File{fid} / ",
                        binFullName,
                        head,
                        "All Sites" if site == -1 else f"Site{site}",
                        "" if temp is None else f" / {format_temperature_group(temp)}",
                    )
                )
                # preparations for calculation
                if not use_records:
                    binSummary = self.DatabaseFetcher.getBinStats(head, site, isHbin)
                    counts = self.DatabaseFetcher.getDUTCountOnConditions(head, site, -1, fid)
                else:
                    binSummary = compute_bin_stats(
                        temp_records, self.num_files, head, site, isHbin, excl,
                        include_superseded=include_superseded,
                    )
                    counts = compute_dut_counts_on_conditions(
                        temp_records, head, site, -1, fid, excl,
                        include_superseded=include_superseded,
                        result_dropped=result_dropped,
                        manual_dropped=manual_dropped,
                    )
                totalBinCnt = sum([cntList[fid] for _, cntList in binSummary.items()])
                row = []
                # add yield and dut counts in the row
                pass_rate = 100*counts[0]/(counts[0]+counts[1]) if (counts[0]+counts[1]) > 0 else np.nan
                row.append((f"Yield: {pass_rate:.2f}%", -1, isHbin))
                row.append((f"Total: {sum(counts)}", -1, isHbin))
                for (n, c) in zip(["Pass", "Failed", "Unknown", "Superseded", "Excluded"], counts):
                    row.append((f"{n}: {c}", -1, isHbin))
                # iter thru binSummary, calculate percentage of each bin
                for bin_num in sorted(binSummary.keys()):
                    bin_cnt = binSummary[bin_num][fid]
                    if bin_cnt == 0:
                        continue
                    bin_name = binInfoDict.get(bin_num, {}).get("BIN_NAME", "NO NAME")
                    percent = 100 * bin_cnt / totalBinCnt
                    item = ("\"{}\"\nBin {}: {:.1f}%".format(bin_name, bin_num, percent),
                            bin_num,
                            isHbin)
                    row.append(item)
                rowList.append(row)
                maxLen = max(maxLen, len(row))

        return {"VHeader": vHeaderLabels, "Rows": rowList, "maxLen": maxLen}
    
    
    def getWaferStatistics(
        self,
        waferTuples: list[tuple],
        selectSites: list[int],
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
        result_dropped: dict | None = None,
        manual_dropped: dict | None = None,
    ):
        '''
        Generate wafer statistics and SBIN distribution
        
        `waferTuples`: (wafer index, file id, wafer name)
        `selectSites`: list of selected STDF sites
        
        return a dictionary contains:
        `VHeader`: list, vertial header
        `Rows`: 2D list, element = (data, bin_num, isHBIN)
        `maxLen`: maximum column length
        '''
        ## VHeader
        vHeaderLabels = []
        ## Rows
        rowList = []
        ## maxLen
        maxLen = 0
        use_records = (
            dut_exclusion is not None
            or include_superseded
            or result_dropped is not None
            or manual_dropped is not None
        )
        records = self._getDutRecords() if use_records else None
        excl = dut_exclusion or {}

        for waferTuple, site in itertools.product(waferTuples, selectSites):
            waferIndex, fid, _ = waferTuple
            if waferIndex == -1:
                # stacked wafer, only contains fail count info, skip for now...
                # TODO may be we can calculate some data for stacked wafer?
                continue
            
            vHeaderLabels.append("{}#{} / {}".format("" if self.num_files == 1 else f"File{fid} / ",
                                                     waferIndex, 
                                                     "All Sites" if site == -1 else f"Site{site}"))
            if not use_records:
                coordsDict = self.DatabaseFetcher.getWaferCoordsDict(waferIndex, [site], fid)
                counts = self.DatabaseFetcher.getDUTCountOnConditions(-1, site, waferIndex, fid)
            else:
                coordsDict = compute_wafer_coords(
                    records, waferIndex, [site], fid, excl,
                    include_superseded=include_superseded,
                )
                counts = compute_dut_counts_on_conditions(
                    records, -1, site, waferIndex, fid, excl,
                    include_superseded=include_superseded,
                    result_dropped=result_dropped,
                    manual_dropped=manual_dropped,
                )
            totalDies = sum([len(xyDict["x"]) for xyDict in coordsDict.values()])
            row = []
            # add yield and dut counts in the row
            pass_rate = 100*counts[0]/(counts[0]+counts[1]) if (counts[0]+counts[1]) > 0 else np.nan
            row.append((f"Yield: {pass_rate:.2f}%", -1, False))
            row.append((f"Total: {sum(counts)}", -1, False))
            for (n, c) in zip(["Pass", "Failed", "Unknown", "Superseded", "Excluded"], counts):
                row.append((f"{n}: {c}", -1, False))
            # add wafer infos
            for k in ["WAFER_ID", "FABWF_ID", "FRAME_ID", "MASK_ID"]:
                v = self.waferInfoDict[(waferIndex, fid)].get(k, "")
                if v != "":
                    row.append((f"{k}: {v}", -1, False))
            # soft bin only
            for sbin_num in sorted(coordsDict.keys()):
                sbin_cnt = len(coordsDict[sbin_num]["x"])
                if sbin_cnt == 0: 
                    continue
                sbin_name = self.SBIN_dict.get(sbin_num, {}).get("BIN_NAME", "NO NAME")
                item = ("{}\nBin{}: {:.1f}%".format(sbin_name, 
                                                    sbin_num, 
                                                    100*sbin_cnt/totalDies), 
                        sbin_num,
                        False)
                row.append(item)
            rowList.append(row)
            maxLen = max(maxLen, len(row))
        
        return {"VHeader": vHeaderLabels, "Rows": rowList, "maxLen": maxLen}    


    def getTrendChartData(
        self,
        testTuple: tuple,
        head: int,
        selectSites: list[int],
        selectFiles: list[int],
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
        select_temps: list | None = None,
    ) -> dict:
        '''
        Get single-head, multi-site trend chart data of ONE test item

        `testTuple`:  selected test, e.g. (1000, 1, "name")
        `head`: a selected STDF head
        `selectSites`: list of selected STDF sites
        `selectFiles`: list of selected file ids
        `select_temps`: issue #212 — when None (default) the
            legacy shape is returned (`Data`/`TestInfo` keyed by fid);
            when a list of resolved temperatures (from
            `getTemperatureGroups()`) the data SPLIT per temperature:
            `Data`/`TestInfo` keyed by `(fid, temp)`, stats recomputed per
            temperature, and each site dict gains `rankList` (the
            re-ranked sequential 0..N-1 x axis of the panel, keyed by
            DUTIndex so the "All Site" and per-site traces of one DUT
            share their rank) while `dutList` keeps the REAL DUT indices
            for tooltips / pick-mode selection.

        return a dictionary contains:
        `TestInfo`: dict, key: file id (or (fid, temp)), value: infoDict
        `Data`: dict[dict[dict]], e.g.
                Fid0 -> {Site0 -> testDataDict
                         Site1 -> testDataDict
                         ...}
                Fid1 -> {Site0 -> testDataDict
                         Site1 -> testDataDict
                         ...}
                — or, in split mode, (Fid0, 25.0) -> {Site0 -> testDataDict, ...}
        '''
        if select_temps is not None:
            return self._getTrendChartDataSplit(
                testTuple, head, selectSites, selectFiles,
                dut_exclusion, include_superseded, select_temps,
            )
        data = {}
        testInfo = {}
        for fid, site in itertools.product(selectFiles, selectSites):
            sitesDict = data.setdefault(fid, {})
            infoDict: dict = testInfo.setdefault(fid, {})
            # retrieve single site data only
            test_site_fid = (
                self.getTestDataFromHeadSite(
                    testTuple, [head], [site], fid, include_superseded=True
                )
                if include_superseded
                else self.getTestDataFromHeadSite(testTuple, [head], [site], fid)
            )
            test_site_fid = apply_dut_exclusion(test_site_fid, fid, dut_exclusion)
            if len(test_site_fid) == 0:
                # skip this site if no data
                continue
            nestSiteData = sitesDict.setdefault(site, {})
            # store all site related data to be drawn
            nestSiteData["Min"] = test_site_fid.pop("Min")
            nestSiteData["Max"] = test_site_fid.pop("Max")
            nestSiteData["Mean"] = test_site_fid.pop("Mean")
            nestSiteData["Median"] = test_site_fid.pop("Median")
            nestSiteData["SDev"] = test_site_fid.pop("SDev")
            # filter out nan from dataList
            dataOrig = test_site_fid.pop("dataList")
            validMask = ~np.isnan(dataOrig)
            nestSiteData["dataList"] = dataOrig[validMask]
            nestSiteData["dutList"] = test_site_fid.pop("dutList")[validMask]
            nestSiteData["flagList"] = test_site_fid.pop("flagList")[validMask]
            if test_site_fid["SUB_CODE"] == REC.MPR:
                nestSiteData["stateList"] = test_site_fid.pop("stateList")[validMask]
            elif test_site_fid["SUB_CODE"] == REC.PTR:
                # dynamic limit (defaults are filled by the fetcher itself)
                dyL, dyH = self.DatabaseFetcher.getDynamicLimits(test_site_fid["TEST_NUM"],
                                                                 test_site_fid["TEST_NAME"],
                                                                 nestSiteData["dutList"],
                                                                 fid)
                nestSiteData["dyLLimit"] = dyL
                nestSiteData["dyHLimit"] = dyH
            # info that are same for all sites
            # will be stored in testInfo
            infoDict.update(test_site_fid)

        return {"TestInfo": testInfo, "Data": data}

    def _getTrendChartDataSplit(
        self,
        testTuple: tuple,
        head: int,
        selectSites: list[int],
        selectFiles: list[int],
        dut_exclusion: dict | None,
        include_superseded: bool,
        select_temps: list,
    ) -> dict:
        """Issue #30 split path of `getTrendChartData`: one fetch per
        (fid, site) — no new database fetches — then per (fid, temp) a
        keep-mask over the nan-filtered arrays with stats recomputed
        exactly like `apply_dut_exclusion`/`apply_dut_temperature_mask`,
        and the panel-wide re-ranked x (rank keyed by DUTIndex)."""
        data: dict[tuple, dict] = {}
        testInfo: dict[tuple, dict] = {}
        dut_temp_map = self.getDutTemperatureMap()
        for fid in selectFiles:
            temp_map = dut_temp_map.get(fid, {})
            # one fetch per (fid, site), globally excluded
            per_site_base: dict[int, dict] = {}
            for site in selectSites:
                test_site_fid = (
                    self.getTestDataFromHeadSite(
                        testTuple, [head], [site], fid, include_superseded=True
                    )
                    if include_superseded
                    else self.getTestDataFromHeadSite(testTuple, [head], [site], fid)
                )
                test_site_fid = apply_dut_exclusion(test_site_fid, fid, dut_exclusion)
                if len(test_site_fid) == 0:
                    continue
                # nan-filter ONCE per (fid, site): the base dict keeps the
                # per-DUT arrays (incl. dynamic limits) + the info fields
                # (LLimit/HLimit feed the per-mask stats recomputation)
                dataOrig = test_site_fid["dataList"]
                validMask = ~np.isnan(dataOrig)
                base = dict(test_site_fid)
                base["dataList"] = dataOrig[validMask]
                base["dutList"] = test_site_fid["dutList"][validMask]
                base["flagList"] = test_site_fid["flagList"][validMask]
                if test_site_fid["SUB_CODE"] == REC.MPR:
                    base["stateList"] = test_site_fid["stateList"][validMask]
                elif test_site_fid["SUB_CODE"] == REC.PTR:
                    dyL, dyH = self.DatabaseFetcher.getDynamicLimits(
                        test_site_fid["TEST_NUM"], test_site_fid["TEST_NAME"],
                        base["dutList"], fid,
                    )
                    base["dyLLimit"] = dyL
                    base["dyHLimit"] = dyH
                per_site_base[site] = base
                # info that are same for all sites/temps, stored in testInfo
                info_fields = {
                    key: value for key, value in test_site_fid.items()
                    if key not in ("Min", "Max", "Mean", "Median", "SDev",
                                   "dataList", "dutList", "flagList", "stateList")
                }
                for temp in select_temps:
                    testInfo.setdefault((fid, temp), {}).update(info_fields)
            if not per_site_base:
                continue
            for temp in select_temps:
                # per (fid, temp): gather the kept per-site data
                kept: dict[int, dict] = {}
                for site, base in per_site_base.items():
                    dut_list = base["dutList"]
                    keep = np.asarray(
                        [temp_map.get(int(d)) == temp for d in dut_list], dtype=bool
                    )
                    masked = apply_dut_temperature_mask(base, keep)
                    if masked is None:
                        continue
                    kept[site] = masked
                if not kept:
                    continue
                # panel-wide re-ranked x: ranks keyed by REAL DUTIndex so
                # duplicated traces ("All Site" + per-site) share the rank
                all_duts = np.concatenate([masked["dutList"] for masked in kept.values()])
                rank_of_dut = {
                    int(dut): rank for rank, dut in enumerate(np.unique(all_duts))
                }
                sitesDict = data.setdefault((fid, temp), {})
                for site, masked in kept.items():
                    nestSiteData = {
                        "Min": masked["Min"], "Max": masked["Max"],
                        "Mean": masked["Mean"], "Median": masked["Median"],
                        "SDev": masked["SDev"],
                        "dataList": masked["dataList"],
                        "dutList": masked["dutList"],
                        "flagList": masked["flagList"],
                        "rankList": np.asarray(
                            [rank_of_dut[int(d)] for d in masked["dutList"]]
                        ),
                    }
                    if "stateList" in masked:
                        nestSiteData["stateList"] = masked["stateList"]
                    if "dyLLimit" in masked:
                        nestSiteData["dyLLimit"] = masked["dyLLimit"]
                        nestSiteData["dyHLimit"] = masked["dyHLimit"]
                    sitesDict[site] = nestSiteData

        return {"TestInfo": testInfo, "Data": data}


    def getBinChartData(
        self,
        head: int,
        site: int,
        selectFiles: list[int],
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
    ) -> dict:
        '''
        Get single-head, single-site HBIN & SBIN data from selected files
        
        `selectFiles`: list of selected file ids
        
        return a dictionary contains:
        `HS`: (head, site)
        `HBIN`: {fid -> {hbin -> count}}
        `SBIN`: {fid -> {hbin -> count}}
        `HBIN_Ticks`: dict, key: all HBINs in `HBIN`, value: [(i, tick name)]
        `SBIN_Ticks`: dict, key: all SBINs in `SBIN`, value: [(i, tick name)]
        '''
        binData = {"HS": (head, site)}
        use_records = dut_exclusion is not None or include_superseded
        records = self._getDutRecords() if use_records else None
        excl = dut_exclusion or {}
        for isHBIN in [True, False]:
            # convert bin -> [count] 
            # to fid -> {bin -> count}
            orig = (
                self.DatabaseFetcher.getBinStats(head, site, isHBIN=isHBIN)
                if not use_records
                else compute_bin_stats(
                    records, self.num_files, head, site, isHBIN, excl,
                    include_superseded=include_superseded,
                )
            )
            new = {}
            for bin_num, cntList in orig.items():
                for fid in selectFiles:
                    cnt = cntList[fid]
                    if cnt:
                        new.setdefault(fid, {})[bin_num] = cnt
            keyName = "HBIN" if isHBIN else "SBIN"
            binData[keyName] = new
            # create ticks for pyqtgraph BarGraphItem
            # all files share a same tick, only bins appearing in the
            # selected files are listed
            tickDict = {}
            binInfo = self.HBIN_dict if isHBIN else self.SBIN_dict
            allBins = sorted(set(bin_num for stats in new.values() for bin_num in stats))
            for i, bin_num in enumerate(allBins):
                # i is the real coordinate for Bars
                bin_name = binInfo.get(bin_num, {}).get("BIN_NAME", "")
                tick_name = bin_name if bin_name else f"{keyName} {bin_num}"
                tickDict[bin_num] = (i, tick_name)
            binData[keyName+"_Ticks"] = tickDict
        return binData
    
    
    def getWaferMapData(
        self,
        testTuple: tuple,
        selectSites: list[int],
        selectFiles: list[int],
        dut_exclusion: dict | None = None,
        include_superseded: bool = False,
    ) -> dict:
        '''
        Get single-head, multi-site trend chart data of ONE test item
        
        `testTuple`:  selected wafer (wafer index, file id, wafer name)
        `selectSites`: list of selected STDF sites
        `selectFiles`: list of selected file ids, only used by the stacked wafer map
        
        return a dictionary contains:
        `Bounds`: a tuple contains wafer boundaries (`xmax`, `xmin`, `ymax`, `ymin`)
        `ID`: (waferInd, fid), waferInd == -1 means stacked wafer fail counts, otherwise it's wafer map of SBIN
        `Info`: a tuple, (`ratio`, `die_size`, `invertX`, `invertY`, `wafer ID`, `sites`)
        `Data`: a dict, key: sbin, value: {"x" -> x_array, "y" -> y_array}
        `Statistic`: for wafermap, a dict of sbin -> (sbinName, sbinCnt, percent)
        '''
        waferInd, fid, waferID = testTuple
        bounds = self.DatabaseFetcher.getWaferBounds(waferInd, fid)
        
        # bounds should all be int type, 
        # otherwise we cannot creat numpy mesh
        if any(map(lambda i: not isinstance(i, int), bounds)):
            return {}
        statistic = {}
        use_records = dut_exclusion is not None or include_superseded
        records = self._getDutRecords() if use_records else None
        excl = dut_exclusion or {}
        if waferInd == -1:
            # stacked wafer map aggregates the checked files only
            data = (
                self.DatabaseFetcher.getStackedWaferData(selectSites, selectFiles)
                if not use_records
                else compute_stacked_wafer(
                    records, selectSites, selectFiles, excl,
                    include_superseded=include_superseded,
                )
            )
            for count in data.keys():
                # for bypass validation check only
                statistic[count] = count
        else:
            data = (
                self.DatabaseFetcher.getWaferCoordsDict(waferInd, selectSites, fid)
                if not use_records
                else compute_wafer_coords(
                    records, waferInd, selectSites, fid, excl,
                    include_superseded=include_superseded,
                )
            )
            totalDies = sum([len(xyDict["x"]) for xyDict in data.values()])
            # key: sbin, value: {"x", "y"}
            for sbin, xyDict in data.items():
                # get statistic
                sbinName = self.SBIN_dict.get(sbin, {}).get("BIN_NAME", "")
                sbinCnt = len(xyDict["x"])
                percent = 100 * sbinCnt / totalDies
                # legendlabel = f"SBIN {sbin} - {sbinName}\n[{sbinCnt} - {percent:.1f}%]"
                statistic[sbin] = (sbinName, sbinCnt, percent)
        # info
        try:
            wid = self.waferInfoDict[waferInd, fid].get("DIE_WID", "0")
            ht = self.waferInfoDict[waferInd, fid].get("DIE_HT", "0")
            unit = self.waferInfoDict[waferInd, fid].get("WF_UNITS", "")
            ratio = float(wid) / float(ht)
            die_size = f"{wid} {unit} × {ht} {unit}"
            # default positive direction
            invertX = "R" != self.waferInfoDict[waferInd, fid].get("POS_X", "R")
            invertY = "U" != self.waferInfoDict[waferInd, fid].get("POS_Y", "U")            
        except (ValueError, KeyError, ZeroDivisionError):
            ratio = 1
            die_size = ""
            invertX = False
            invertY = False
        
        return {"Bounds": bounds, 
                "ID": (waferInd, fid), 
                "Info": (ratio, die_size, 
                         invertX, invertY, 
                         waferID, selectSites), 
                "Data": data,
                "Statistic": statistic}

