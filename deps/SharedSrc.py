#
# SharedSrc.py - STDF Viewer
# 
# Author: noonchen - chennoon233@foxmail.com
# Created Date: November 5th 2022
# -----
# Last Modified: Mon Oct 05 2026
# Modified By: noonchen
# -----
# Copyright (c) 2022 noonchen
# <<licensetext>>
#

import io, os, sys, logging, datetime
import subprocess, platform
import numpy as np
import tomlkit, tomllib
from enum import IntEnum
from random import choice
from functools import lru_cache
from PyQt5 import QtGui, QtCore
from PyQt5.QtWidgets import QWidget, QMessageBox
from PyQt5.QtCore import QObject, QThread, pyqtSignal as Signal
import pyqtgraph as pg
from pyqtgraph.exporters import ImageExporter
from pydantic import BaseModel, Field, field_validator, field_serializer
from rust_stdf_helper import (TestSubCode, datalog_query, dut_summary_query,
                              get_icon_src, simple_probe)


class TrendPlotConfig(BaseModel):
    show_hilim: bool = Field(True, alias="Show Upper Limit (Trend)")
    show_lolim: bool = Field(True, alias="Show Lower Limit (Trend)")
    show_hispec: bool = Field(True, alias="Show High Specification (Trend)")
    show_lospec: bool = Field(True, alias="Show Low Specification (Trend)")
    show_median: bool = Field(True, alias="Show Median Line (Trend)")
    show_mean: bool = Field(True, alias="Show Mean Line (Trend)")


class HistoPlotConfig(BaseModel):
    show_hilim: bool = Field(True, alias="Show Upper Limit (Histo)")
    show_lolim: bool = Field(True, alias="Show Lower Limit (Histo)")
    show_hispec: bool = Field(True, alias="Show High Specification (Histo)")
    show_lospec: bool = Field(True, alias="Show Low Specification (Histo)")
    show_median: bool = Field(True, alias="Show Median Line (Histo)")
    show_mean: bool = Field(True, alias="Show Mean Line (Histo)")
    show_boxp: bool = Field(True, alias="Show Boxplot")
    show_boxpol: bool = Field(True, alias="Show Boxplot Outlier")
    show_histobars: bool = Field(True, alias="Show Histogram Bars")
    show_gaussfit: bool = Field(True, alias="Show Gaussian Fit")
    norm_histobars: bool = Field(False, alias="Normalize Histogram")
    bin_count: int = Field(30, alias="Bin Count")
    sigma_lines: str = Field("3, 6, 9", alias="δ Lines")
    
    def get_sigma_list(self):
        try:
            rst = [abs(int(i)) for i in self.sigma_lines.split(",")]
        except ValueError:
            rst = []
        return rst


class PPQQPlotConfig(BaseModel):
    show_ref: bool = Field(True, alias="Show Reference Line")
    axis_mode: str = Field("X: Original; Y: Theoretical", alias="Axis Mode")


class ColorSettingConfig(BaseModel):
    site_colors: dict[int, str] = Field(
        default_factory=lambda: {
            -1: "#00CC00", 0: "#00B3FF", 1: "#FF9300", 2: "#EC4EFF", 
            3: "#00FFFF", 4: "#AA8D00", 5: "#FFB1FF", 6: "#929292", 7: "#FFFB00"
            }, 
        alias="Site Colors"
        )
    sbin_colors: dict[int, str] = Field(default_factory=dict, alias="Software Bin Colors")
    hbin_colors: dict[int, str] = Field(default_factory=dict, alias="Hardware Bin Colors")

    @field_validator("site_colors", "sbin_colors", "hbin_colors", mode="before")
    @classmethod
    def validate_colors(cls, v: dict):
        new_v = {}
        for i, color in v.items():
            try:
                i_num = int(i)
            except ValueError:
                continue
            
            if not isHexColor(color):
                # ignore invalid color string
                continue
            
            new_v[i_num] = color
        return new_v

    @field_serializer("site_colors", "sbin_colors", "hbin_colors")
    def serialize_colors(self, v: dict[int, str], _info):
        return {str(k): v for k, v in v.items()}


class GeneralConfig(BaseModel):
    language: str = Field("English", alias="Language")
    font: str = Field("JetBrains Mono", alias="Font")
    recent_dir: str = Field("", alias="Recent Folder")
    data_notation: str = Field("G", alias="Data Notation")  # F E G stand for float, Scientific, automatic
    data_precision: int = Field(3, alias="Data Precison")
    check_cpk: bool = Field(False, alias="Search Low Cpk")
    cpk_thrsh: float = Field(1.33, alias="Cpk Warning Threshold")
    sort_tlist: str = Field("Original", alias="Sort TestList")
    id_type: str = Field("Number + Name", alias="Test Item Identifier")
    hide_inf: bool = Field(True, alias="Hide Infinite Value")
    vert_bar: bool = Field(False, alias="Vertical BarGraph")
    file_symbols: dict[int, str] = Field(
        default_factory=lambda: {0: "o"},
        alias="File Symbols (Scatter Points)"
    )
    
    @field_validator("file_symbols", mode="before")
    @classmethod
    def validate_symbols(cls, v: dict):
        new_v = {}
        for i, symbol in v.items():
            try:
                i_num = int(i)
            except ValueError:
                continue
            
            if not isValidSymbol(symbol):
                # ignore unsupported symbol
                continue
            
            new_v[i_num] = symbol
        return new_v
    
    @field_serializer("file_symbols")
    def serialize_file_symbols(self, v: dict[int, str], _info):
        return {str(k): v for k, v in v.items()}


class SettingParams(BaseModel):
    gen: GeneralConfig = Field(default_factory=GeneralConfig, alias="General")
    trend: TrendPlotConfig = Field(default_factory=TrendPlotConfig, alias="Trend Plot")
    histo: HistoPlotConfig = Field(default_factory=HistoPlotConfig, alias="Histo Plot")
    ppqq: PPQQPlotConfig = Field(default_factory=PPQQPlotConfig, alias="PP/QQ Plot")
    color: ColorSettingConfig = Field(default_factory=ColorSettingConfig, alias="Color Setting")

    class Config:
        validate_by_name = True  # allow dumping with field names
        populate_by_name = True
        
    def updateConfig(self, new: "SettingParams"):
        self.gen = new.gen
        self.trend = new.trend
        self.histo = new.histo
        self.ppqq = new.ppqq
        # need to merge instead of replacing
        self.color.site_colors.update(new.color.site_colors)
        self.color.sbin_colors.update(new.color.sbin_colors)
        self.color.hbin_colors.update(new.color.hbin_colors)

    def dumpConfig(self, path: str) -> None:
        # dump with aliases so the TOML matches your original style
        with open(path, "w", encoding="utf-8") as f:
            tomlkit.dump(self.model_dump(by_alias=True), f)

    def getFloatFormat(self) -> str:
        return f"%.{self.gen.data_precision}{self.gen.data_notation}"


# This is the setting that will
# be used across all files
GlobalSetting = SettingParams()


def getSetting() -> SettingParams:
    return GlobalSetting


def setSettingDefaultColor(availableSites: list, SBIN_Info: dict, HBIN_Info: dict):
    """
    Update default color for hbin & sbin, needed
    when loading a new file with different bin number
    """
    global GlobalSetting
    # generate site color if not exist
    for site in availableSites:
        if site not in GlobalSetting.color.site_colors:
            GlobalSetting.color.site_colors[site] = rHEX()
            
    # init bin color by bin info
    for (binColorDict, bin_info) in [(GlobalSetting.color.sbin_colors, SBIN_Info),
                                     (GlobalSetting.color.hbin_colors, HBIN_Info)]:
        for bin_num in bin_info.keys():
            binType = bin_info[bin_num]["BIN_PF"]   # P, F or Unknown
            defaultColor = "#00CC00" if binType == "P" else ("#CC0000" if binType == "F" else "#FE7B00")
            if bin_num not in binColorDict:
                binColorDict[bin_num] = defaultColor


def setSettingDefaultSymbol(num_files: int):
    """
    Update file symbols if multiple files loaded
    """    
    for fid in range(num_files):
        if fid not in GlobalSetting.gen.file_symbols:
            GlobalSetting.gen.file_symbols[fid] = rSymbol()


def updateRecentFolder(filepath: str):
    dirpath = os.path.dirname(filepath)
    GlobalSetting.gen.recent_dir = dirpath


def loadConfigFile():
    global GlobalSetting
    try:
        # use built-in tomllib to read, pydantic doesn't 
        # support tomlkit container class
        with open(sys.CONFIG_PATH, "rb") as f:
            data = tomllib.load(f)
            GlobalSetting = SettingParams.model_validate(data)
    except (FileNotFoundError, TypeError, tomllib.TOMLDecodeError, ValueError):
        # any error occurs in config file reading, simply ignore
        pass
    
    
def dumpConfigFile():
    # the config folder is not necessarily the one the logger created
    os.makedirs(os.path.dirname(sys.CONFIG_PATH), exist_ok=True)
    GlobalSetting.dumpConfig(sys.CONFIG_PATH)


def loadFonts():
    # scan fonts in the bundled and user-added font folders
    fontFolders = sorted(set([
        os.path.join(sys.resourceFolder, "fonts"),
        os.path.join(sys.appDataFolder, "fonts")
        ]))
    for fontFolder in fontFolders:
        if not os.path.isdir(fontFolder):
            continue
        for fn in os.listdir(fontFolder):
            if not fn.endswith(".ttf"): continue
            fontPath = os.path.join(fontFolder, fn)
            fontIdx = QtGui.QFontDatabase.addApplicationFont(fontPath)
            if fontIdx < 0:
                print(f"Font {fn} cannot be loaded to QT")


def getLoadedFontNames() -> list:
    '''
    get top 100 font names from qt font db
    '''
    names = set()
    for i in range(100):
        # get 100 fonts at most
        ffamilies = QtGui.QFontDatabase.applicationFontFamilies(i)
        if ffamilies:
            names.add(ffamilies[0])
        else:
            break
    return sorted(names)


isMac = platform.system() == 'Darwin'


# icon related
iconDict = {}


convert2QIcon = lambda raw: \
    QtGui.QIcon(
        QtGui.QPixmap.fromImage(
            QtGui.QImage.fromData(raw, format = 'SVG')))


def getIcon(name: str) -> QtGui.QIcon:
    global iconDict
    if name not in iconDict:
        iconDict[name] = convert2QIcon(get_icon_src(name))
    return iconDict[name]


WHITE_COLOR = "#FFFFFF"
FAIL_DUT_COLOR = "#CC0000"
OVRD_DUT_COLOR = "#D0D0D0"
UNKN_DUT_COLOR = "#FE7B00"


LOG_NAME = "STDF-Viewer"


FILE_FILTER = '''All Supported Files (*.std* *.std*.gz *.std*.bz2 *.std*.zip);;
                STDF (*.std *.stdf);;
                Compressed STDF (*.std*.gz *.std*.bz2 *.std*.zip);;
                All Files (*.*)'''


SIMPLE_PROBE = simple_probe()
DUT_SUMMARY_QUERY = dut_summary_query()
DATALOG_QUERY = datalog_query()


# check if a test item passed: bit7-6: 00 pass; 10 fail; x1 none, treated as pass; treat negative flag (indicate not tested) as pass
isPass = lambda flag: True if flag < 0 or flag & 0b11000000 == 0 else (False if flag & 0b01000000 == 0 else True)


# simulate a Enum in python
# class Tab(tuple): __getattr__ = tuple.index
# tab = Tab(["Info", "Trend", "Histo", "Bin", "Wafer"])
class tab(IntEnum):
    Info = 0
    Trend = 1
    Histo = 2
    PPQQ = 3
    Bin = 4
    Wafer = 5
    Correlate = 6
    

class REC(IntEnum):
    '''Constants of STDF Test Records, single-sourced from Rust
    (rust_stdf_helper.TestSubCode, i.e. the Test_Info SUB_CODE column).'''
    PTR = int(TestSubCode.PTR)
    FTR = int(TestSubCode.FTR)
    MPR = int(TestSubCode.MPR)
    

record_name_dict = {
    REC.PTR: "PTR",
    REC.FTR: "FTR",
    REC.MPR: "MPR"
}

# unit prefixes
unit_prefix = {15: "f",
              12: "p",
              9: "n",
              6: "u",
              3: "m",
              2: "%",
              0: "",
              -3: "K",
              -6: "M",
              -9: "G",
              -12: "T"}

# MIR field name to Description Dict
mirFieldNames = ["BYTE_ORD", "SETUP_T", "START_T", "FINISH_T", "STAT_NUM", 
                 "MODE_COD", "RTST_COD", "PROT_COD", "BURN_TIM", "CMOD_COD", 
                 "LOT_ID", "PART_TYP", "NODE_NAM", "TSTR_TYP", "JOB_NAM", 
                 "JOB_REV", "SBLOT_ID", "OPER_NAM", "EXEC_TYP", "EXEC_VER", 
                 "TEST_COD", "TST_TEMP", "USER_TXT", "AUX_FILE", "PKG_TYP", 
                 "FAMLY_ID", "DATE_COD", "FACIL_ID", "FLOOR_ID", "PROC_ID", 
                 "OPER_FRQ", "SPEC_NAM", "SPEC_VER", "FLOW_ID", "SETUP_ID", 
                 "DSGN_REV", "ENG_ID", "ROM_COD", "SERL_NUM", "SUPR_NAM", 
                 "DISP_COD", "USR_DESC", "EXC_DESC"]

mirDescriptions = ["Byte Order", "Setup Time", "Start Time", "Finish Time", 
                   "Station Number", "Test Mode Code", "Retest Code", 
                   "Protection Code", "Burn-in Time", "Command Mode Code", 
                   "Lot ID", "Product ID", "Node Name", "Tester Type", 
                   "Job Name", "Job Revision", "Sublot ID", "Operator ID", 
                   "Tester Software Type", "Tester Software Version", 
                   "Step ID", "Test Temperature", "User Text", 
                   "Auxiliary File Name", "Package Type", "Family ID", 
                   "Date Code", "Facility ID", "Floor ID", "Process ID", 
                   "Operation Frequency", "Test Spec Name", "Test Spec Version", 
                   "Flow ID", "Setup ID", "Design Revision", "Engineer Lot ID", 
                   "ROM Code ID", "Serial Number", "Supervisor ID", 
                   "Lot Disposition Code", "Lot Description From User", 
                   "Lot Description From Exec"]

mirDict = dict(zip(mirFieldNames, mirDescriptions))

rHEX = lambda: "#"+"".join([choice('0123456789ABCDEF') for _ in range(6)])


# check if a hex color string
def isHexColor(color: str) -> bool:
    '''Check if a given str is a valid hex color #RRGGBB[AA]'''
    color = color.lower()
    if color.startswith("#") and len(color) in [7, 9]:
        hexNum = list(map(lambda num: f'{num:x}', range(16)))
        for letter in color[1:]:
            if not letter in hexNum:
                return False
        return True
    else:
        return False


symbolName = ['o', 's', 'd', '+', 't', 't1', 't2', 't3', 'p', 'h', 'star', 'x', 'arrow_up', 'arrow_right', 'arrow_down', 'arrow_left', 'crosshair']
symbolChar = ['○', '▢', '◇', '+', '▽', '△', '▷', '◁', '⬠', '⬡', '☆', '⨯', '↑', '→', '↓', '←', '⊕']
symbolChar2Name = dict(zip(symbolChar, symbolName))

rSymbol = lambda: choice(symbolName)

def isValidSymbol(s: str) -> bool:
    '''check if `s` is in pyqtgraph symbol list'''
    return s in symbolName


def getProperFontColor(background: QtGui.QColor) -> QtGui.QColor:
    # https://stackoverflow.com/questions/3942878/how-to-decide-font-color-in-white-or-black-depending-on-background-color
    if (background.red()*0.2126 + 
        background.green()*0.7152 + 
        background.blue()*0.0722) > 140:
        return QtGui.QColor("#000000")
    else:
        return QtGui.QColor("#FFFFFF")


def init_logger(appDataFolder):
    logger = logging.getLogger("STDF-Viewer")
    logger.setLevel(logging.WARNING)
    logFolder = os.path.join(appDataFolder, "logs")
    logPath = os.path.join(logFolder, f"STDF-Viewer-{datetime.date.today()}.log")
    setattr(sys, "LOG_PATH", logFolder)   # save the log location globally
    os.makedirs(os.path.dirname(logPath), exist_ok=True)
    logFD = logging.FileHandler(logPath, mode="a+")
    logFD.setFormatter(logging.Formatter('%(asctime)s : %(name)s : %(levelname)s : %(message)s'))
    logger.addHandler(logFD)
    # keep 5 logs only, delete old logs
    allLogFiles = sorted([os.path.join(logFolder, f) 
                        for f in os.listdir(logFolder) 
                        if f.endswith('.log') and os.path.isfile(os.path.join(logFolder, f))])
    _ = [os.remove(allLogFiles[i]) for i in range(len(allLogFiles)-5)] if len(allLogFiles) > 5 else []


def calc_cpk(L:float, H:float, data:np.ndarray) -> tuple:
    '''return mean, sdev and Cpk of given data series, 
    discarding np.nan values'''
    if data.size == 0 or np.all(np.isnan(data)):
        return np.nan, np.nan, np.nan
    
    sdev = np.nanstd(data)
    mean = np.nanmean(data)
    
    if np.isnan(L) or np.isnan(H) or np.isinf(sdev):
        return mean, sdev, np.nan
    
    T = H - L
    if sdev == 0:
        Cpk = np.inf
    else:
        U = (H + L)/2
        CP = T / (6 * sdev)
        # Ca = (mean - U) / (T/2)
        Cpk = CP - abs(mean - U)/(3 * sdev)
    return mean, sdev, Cpk


def deleteWidget(w2delete):
    '''delete QWidget(s) and release its memory'''
    if isinstance(w2delete, QWidget):
        w2delete.setParent(None)
        w2delete.deleteLater()
    elif isinstance(w2delete, list):
        for w in w2delete:
            deleteWidget(w)


# stdf v4 flag description
dutFlagBitInfo = {}        # description of dut flag
testFlagBitInfo = {}       # description of test flag
returnStateInfo = {}       # description of return state
# wafer direction description
direction_symbol = {}
# this function takes a tr method, and it will be called 
# when STDF-Viewer is initializing
def translate_const_dicts(tr):
    '''retranslate bit info when language changes'''
    global dutFlagBitInfo, testFlagBitInfo, returnStateInfo, direction_symbol
    dutFlagBitInfo = \
        {7: tr("Bit7: Bit reserved"),
            6: tr("Bit6: Bit reserved"),
            5: tr("Bit5: Bit reserved"),
            4: tr("Bit4: No pass/fail indication, ignore Bit3"),
            3: tr("Bit3: DUT failed"),
            2: tr("Bit2: Abnormal end of testing"),
            1: tr("Bit1: Wafer die is retested"),
            0: tr("Bit0: DUT is retested")}
    testFlagBitInfo = \
        {7: tr("Bit7: Test failed"),
            6: tr("Bit6: Test completed with no pass/fail indication"),
            5: tr("Bit5: Test aborted"),
            4: tr("Bit4: Test not executed"),
            3: tr("Bit3: Timeout occurred"),
            2: tr("Bit2: Test result is unreliable"),
            1: tr("Bit1: The test was executed, but no dataloagged value was taken"),
            0: tr("Bit0: Alarm detected during testing")}
    returnStateInfo = \
        {0x0: tr("RTN_STAT0: 0 or low"),
            0x1: tr("RTN_STAT1: 1 or high"),
            0x2: tr("RTN_STAT2: Midband"),
            0x3: tr("RTN_STAT3: Glitch"),
            0x4: tr("RTN_STAT4: Undetermined"),
            0x5: tr("RTN_STAT5: Failed low"),
            0x6: tr("RTN_STAT6: Failed high"),
            0x7: tr("RTN_STAT7: Failed midband"),
            0x8: tr("RTN_STAT8: Failed with a glitch"),
            0x9: tr("RTN_STAT9: Open"),
            0xA: tr("RTN_STAT10: Short")}
    direction_symbol = {"U": tr("Up"), 
                        "D": tr("Down"), 
                        "L": tr("Left"), 
                        "R": tr("Right")}


def dut_flag_parser(flagHexString: str) -> str:
    '''return detailed description of a DUT flag'''
    try:
        flag = int(flagHexString, 16)
        flagString = f"{flag:>08b}"
        infoList = []
        for pos, bit in enumerate(reversed(flagString)):
            if bit == "1":
                infoList.append(dutFlagBitInfo[pos])
        return "\n".join(reversed(infoList))
    
    except ValueError:
        return "Unknown"


def test_flag_parser(flag: int) -> str:
    '''return detailed description of a test flag'''
    # treat negative flag (indicate not tested) as pass
    flag = 0 if flag < 0 else flag
    
    flagString = f"{flag:>08b}"
    infoList = []
    for pos, bit in enumerate(reversed(flagString)):
        if bit == "1":
            infoList.append(testFlagBitInfo[pos])
    return "\n".join(reversed(infoList))


def return_state_parser(RTN_STAT: int) -> str:
    '''convert description of the given return state'''
    if RTN_STAT >= 0 and RTN_STAT <= 0xA:
        return returnStateInfo[RTN_STAT]
    else:
        # invalid range, return empty string
        return ""


def wafer_direction_name(symbol: str) -> str:
    return direction_symbol.get(symbol, symbol)


def joinFileGroup(items: list) -> str:
    # the File Info cells of a file group: one name, or "#1 → a\n#2 → b"
    return "\n".join(items if len(items) < 2
                     else (f"#{i+1} → {e}" for i, e in enumerate(items)))


def hasDisplayValue(value) -> bool:
    """
    True when a value is worth showing: anything but None or a blank string.
    """
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def formatFileGroupValues(values: list, groupSize: int) -> str:
    """Format ``(subfile_index, value)`` entries for one file group.

    Collapse to a single value only when every subfile of the group carries the same
    one; otherwise keep the source index of each value.
    
    Blank string is quoted so empty value stays visible.
    """
    values = sorted((index, value) for index, value in values if value is not None)
    if not values:
        return ""

    def display(value):
        # quote an empty or whitespace-only value
        return f'"{value}"' if isinstance(value, str) and not value.strip() else str(value)

    if ({index for index, _ in values} == set(range(groupSize))
            and len({value for _, value in values}) == 1):
        return display(values[0][1])
    return "\n".join(f"#{index + 1} → {display(value)}" for index, value in values)


def formatFileGroupCompositeValues(valueGroups: list, groupSize: int, formatFunc) -> str:
    """Format a composite value built from parallel per-subfile component fields.

    ``valueGroups`` holds one ``(subfile_index, value)`` list per component field.
    A blank component counts as missing, so an index is composed only when every
    field carries a value for it. ``formatFunc`` combines those components.
    """
    if not valueGroups:
        return ""

    # list of dict, whose key: subfile index, value: component element.
    # dict order = element order = `formatFunc` args order.
    valuesByField = [{index: value for index, value in group if hasDisplayValue(value)}
                     for group in valueGroups]
    # common subfile across all dicts, if certain subfile index is missing in any dict,
    # that subfile is considered missing for that group.
    sharedIndices = set.intersection(*(set(values) for values in valuesByField))
    # format composite value using given function for all subfile indices in `sharedIndices`
    composites = [(index, formatFunc(*(values[index] for values in valuesByField)))
                  for index in sorted(sharedIndices)]
    return formatFileGroupValues(composites, groupSize)


# List of wafer fields that are formatted via a function, each entry is a tuple of:
# 
# (row label, rendered field, component fields, unit field, formatter)
#
# All component fields must exist for the row, otherwise it is skipped.
WAFER_INFO_FIELDS = (
    ("Wafer Size: ", "WAFR_SIZ_UNIT", ("WAFR_SIZ",), "WF_UNITS",
     lambda size, unit: f"{size} {unit}"),
    ("Wafer Die Width Height: ", "DIE_SIZE", ("DIE_WID", "DIE_HT"), "WF_UNITS",
     lambda width, height, unit: f"{width} {unit} × {height} {unit}"),
    ("Wafer Center: ", "CENTER_XY", ("CENTER_X", "CENTER_Y"), None,
     lambda x, y: f"({x}, {y})"),
    ("Wafer Flat Direction: ", "WF_FLAT", ("WF_FLAT",), None,
     wafer_direction_name),
    ("Wafer XY Direction: ", "POS_XY", ("POS_X", "POS_Y"), None,
     lambda x, y: f"({wafer_direction_name(x)}, {wafer_direction_name(y)})"),
)


def buildFileMetaData(file_names: list, file_paths: list, file_sizes: list,
                      dutCntDict: dict, InfoDict: dict,
                      containsWafer: bool = False, waferCount: tuple = (),
                      plainValues: bool = False) -> list:
    '''Rows of the File Info table'''
    # plainValues keeps the values as given, for the entries still loading
    fmt = (lambda p, _: p) if plainValues else \
          (lambda p, f: f"{100*p/(p+f) :.2f}%" if (p+f)!=0 else "?")
    info = dict(InfoDict)
    metaDataList = []
    # some basic os info
    metaDataList.append(["File Name: ", *file_names ])
    metaDataList.append(["Directory Path: ", *(os.path.dirname(p) for p in file_paths) ])
    metaDataList.append(["File Size: ", *file_sizes ])
    # dut summary
    metaDataList.append(["Yield: ", *[fmt(p, f) for (p, f) in zip(dutCntDict["Pass"], dutCntDict["Failed"])] ])
    metaDataList.append(["DUTs Tested: ", *[str(n) for n in dutCntDict["Total"]] ])
    metaDataList.append(["DUTs Passed: ", *[str(n) for n in dutCntDict["Pass"]] ])
    metaDataList.append(["DUTs Failed: ", *[str(n) for n in dutCntDict["Failed"]] ])
    metaDataList.append(["DUTs Superseded: ", *[str(n) for n in dutCntDict["Superseded"]] ])
    metaDataList.append(["DUTs Unknown: ", *[str(n) for n in dutCntDict["Unknown"]] ])
    # MIR Record data
    for fn in mirFieldNames:
        value: tuple = info.pop(fn, ())
        if value == (): 
            # skip non-existed MIR fields
            continue
        metaDataList.append([f"{mirDict[fn]}: ", *value ])
    wafer_fields = {name: info.pop(name, ()) for _, name, *_ in WAFER_INFO_FIELDS}
    if containsWafer:
        metaDataList.append(["Wafers Tested: ", *list(map(str, waferCount)) ])
    # display rendered wafer info even if no WIR detected (containsWafer == False).
    for label, name, *_ in WAFER_INFO_FIELDS:
        if any(map(hasDisplayValue, wafer_fields[name])):
            metaDataList.append([label, *wafer_fields[name] ])
    # append other info: ATR, RDR, SDRs, sort names for better display
    for propertyName in sorted(info.keys()):
        metaDataList.append([f"{propertyName}: ", *info[propertyName] ])

    return metaDataList


@lru_cache(maxsize=None)
def parseTestString(test_name_string: str, isWaferName: bool = False) -> tuple:
    '''
    Parse string from 
        `TestSelection` UI into (test num, pmr index, test name)
        `WaferSelection` UI into (wafer index, file id, wafer name)
    
    Pure string parsing, so the result is memoized: the same items are parsed
    again on every selection change and once per row during a fail-marker run.
    '''
    if isWaferName:
        # split up to 2 elements
        tmpList = test_name_string.split("\t", 1)
        waferIndex = -1
        fid = -1
        wafer_name = tmpList[-1]
        
        if tmpList[0] == "-":
            # stacked wafer, use default value
            pass
        else:
            # other have a pattern "File{}-#{}"
            fileStr, waferindStr = tmpList[0].split("-")
            waferIndex = int(waferindStr.strip("#"))
            fid = int(fileStr.strip("File"))
            
        return (waferIndex, fid, wafer_name)
    
    else:
        # split up to 3 elements
        tmpList = test_name_string.split("\t", 2)
        test_num = int(tmpList[0])
        # set default PMR index to 0
        pmr = 0
        test_name = tmpList[-1]
        
        if len(tmpList) > 2:
            # a possible MPR test, e.g. [test num, #PMR, test name]
            # try to conver to int
            try:
                pmr = int(tmpList[1].strip("#"))
            except ValueError:
                # if failed, means the orignal test name
                # has the pattern of "#%s\t%s"
                test_name = f"{tmpList[1]}\t{test_name}"
                
        return (test_num, pmr, test_name)


def openOrRevealFileInOS(filepath: str, openf = True):
    # https://stackoverflow.com/a/435669
    filepath = os.path.normpath(filepath)
    if not os.path.exists(filepath):
        return

    flags = 0
    if platform.system() == 'Darwin':       # macOS
        args = (
            ('open', filepath) if openf else 
            ('open', '-R', filepath)
            )
        
    elif platform.system() == 'Windows':    # Windows
        args = (
            f'cmd /c start "" "{filepath}"' if openf else 
            f'explorer /select,"{filepath}"'
            )
        flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
        
    else:                                   # linux variants
        args = (
            ('xdg-open', filepath) if openf else 
            ('xdg-open', os.path.dirname(filepath))
            )
        
    subprocess.call(args, creationflags = flags)    # nosec


def get_file_size(p: str) -> str:
    try:
        return "%.2f MB"%(os.stat(p).st_size / 2**20)
    except Exception:
        return "?? MB"


class GeneralWorker(QObject):
    finished = Signal()
    
    def __init__(self, jobFunc, jobArgs: tuple, jobName: str, messageSignal=None):
        super().__init__()
        self.job = jobFunc
        self.jobArgs = jobArgs
        self.name = jobName
        self.msgSignal = messageSignal
        
    def run(self):
        if self.msgSignal:
            self.msgSignal.emit(f"{self.name} started", False, False, False)
        self.job(*self.jobArgs)
        if self.msgSignal:
            self.msgSignal.emit(f"{self.name} done!", False, False, False)
        self.finished.emit()


def runInQThread(jobFunc, args: tuple, jobName: str, messageSignal):
    thread = QThread()
    worker = GeneralWorker(jobFunc, args, jobName, messageSignal)
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.finished.connect(thread.quit)
    worker.finished.connect(worker.deleteLater)
    thread.finished.connect(thread.deleteLater)
    # start
    thread.start()
    # let caller hold reference to prevent
    # being garbage collected
    return (worker, thread)
    

def get_png_size(image: io.BytesIO):
    '''http://coreygoldberg.blogspot.com/2013/01/python-verify-png-file-and-get-image.html '''
    image.seek(0)
    data = image.read(24)
    image.seek(0, 2)    # restore position
    
    if data[:8] == b'\211PNG\r\n\032\n'and (data[12:16] == b'IHDR'):
        # is png
        width = int.from_bytes(data[16:20], byteorder="big")
        height = int.from_bytes(data[20:24], byteorder="big")
        return (width, height)
    else:
        raise TypeError("Input is not a PNG image")


def pyqtGraphPlot2Bytes(chart) -> io.BytesIO:
    if isinstance(chart, pg.GraphicsView):
        scene = chart.sceneObj
        if hasattr(chart, "prepareExport"):
            # the report charts are never shown, so the on-screen
            # fitting (title, axis labels, equal per-file plot sizes)
            # is not applied; run it first so the export matches the
            # on-screen appearance.
            chart.prepareExport()
            # the scene rect can be stale: Qt expands it to contain
            # the central item's children and never shrinks it, so
            # after the fitting the view still shows the pre-fit
            # extent. Re-apply the viewport range to the fitted
            # content size (1:1 export, no blank margins).
            content = scene.itemsBoundingRect()
            chart.resize(int(content.width()), int(content.height()))
            chart.setRange(QtCore.QRectF(0, 0, content.width(),
                                         content.height()),
                           padding=0, disableAutoPixel=False)
        else:
            # pyqtgraph's ImageExporter targets the view's viewport
            # (its Exporter.getTargetRect returns the view widget's
            # rect for a scene target), and the report charts are
            # never sized before the export. Fit the view to the
            # scene's content rect first, otherwise content wider
            # than the view (e.g. a long TEST_NAME title) is cropped
            # from the exported image.
            chart.resize(int(scene.sceneRect().width()),
                         int(scene.sceneRect().height()))
        exp = ImageExporter(scene)
        img: QtGui.QImage = exp.export(toBytes=True)
        # use bytearray to store data
        ba = QtCore.QByteArray()
        buf = QtCore.QBuffer(ba)
        buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        return io.BytesIO(ba.data())
            
    elif isinstance(chart, list) and len(chart) > 0:
        return pyqtGraphPlot2Bytes(chart[0])
    
    return None


def showCompleteMessage(transFunc, outPath: str, title=None, infoText=None, icon=None):
    msgbox = QMessageBox(None)
    if title:
        msgbox.setText(transFunc(title))
    else:
        msgbox.setText(transFunc("Completed"))
    
    if infoText:
        msgbox.setInformativeText(transFunc(infoText))
    else:
        msgbox.setInformativeText(transFunc("File is saved in %s") % outPath)
    
    if icon:
        msgbox.setIcon(icon)
    
    revealBtn = msgbox.addButton(transFunc(" Reveal in folder "), QMessageBox.ButtonRole.ApplyRole)
    openBtn = msgbox.addButton(transFunc("Open..."), QMessageBox.ButtonRole.ActionRole)
    okBtn = msgbox.addButton(transFunc("OK"), QMessageBox.ButtonRole.YesRole)
    msgbox.setDefaultButton(okBtn)
    msgbox.exec_()
    if msgbox.clickedButton() == revealBtn:
        openOrRevealFileInOS(outPath, False)
    elif msgbox.clickedButton() == openBtn:
        openOrRevealFileInOS(outPath, True)


__all__ = ["SettingParams", "tab", "REC", "symbolName", "symbolChar", "symbolChar2Name", 
           
           "getSetting", "updateRecentFolder", 
           "setSettingDefaultColor", "setSettingDefaultSymbol", "loadConfigFile", "dumpConfigFile", 
           
           "WHITE_COLOR", "FAIL_DUT_COLOR", "OVRD_DUT_COLOR", "UNKN_DUT_COLOR", 
           "LOG_NAME", "FILE_FILTER", "SIMPLE_PROBE", "DUT_SUMMARY_QUERY", "DATALOG_QUERY",
           "mirFieldNames", "mirDict", "isMac", 
           
           "parseTestString", "isHexColor", "getProperFontColor", "init_logger", "runInQThread", 
           "loadFonts", "getLoadedFontNames", "rSymbol", "getIcon", "get_png_size", 
           "calc_cpk", "deleteWidget", "isPass", "isValidSymbol", "pyqtGraphPlot2Bytes", 
           "showCompleteMessage", "rHEX", "get_file_size", 
           
           "translate_const_dicts", "dut_flag_parser", "test_flag_parser", "return_state_parser", 
           "wafer_direction_name", "buildFileMetaData", "joinFileGroup",
           "hasDisplayValue", "formatFileGroupValues", "formatFileGroupCompositeValues",
           "WAFER_INFO_FIELDS"
           ]