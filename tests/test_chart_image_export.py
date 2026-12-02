"""Regression tests for the report chart image export (fork issue #25,
upstream noonchen/STDF-Viewer#205).

pyqtgraph's ImageExporter targets the GraphicsView's viewport (its
Exporter.getTargetRect returns the view widget's rect for a scene
target), and the export charts are never sized before the export. A
chart whose content is wider than the view — e.g. the 20pt
``<TEST_NUM> <TEST_NAME>`` title with a long test name — is therefore
silently cropped in the exported PNG, and the image size depends on the
environment instead of the content. The export must cover the scene's
full content rect."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pyqtgraph as pg
import pytest
from PyQt5.QtCore import QEvent, QPointF, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication
from pyqtgraph import LabelItem
from pyqtgraph.GraphicsScene.exportDialog import ExportDialog

from deps.SharedSrc import get_png_size, getSetting, pyqtGraphPlot2Bytes, setSettingDefaultSymbol

LONG_TITLE = "42 Some_very_long_test_name_with_a_lot_of_detail_Leakage_Current_VDD_25C"
# long enough to overflow the 800px view at 20pt, short enough to fit
# one line at the 8pt font floor
FIT_NAME = "Some_very_long_test_name_with_a_lot_of_detail_Leakage_Current"


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _restore_settings():
    settings = getSetting()
    orig_vert = settings.gen.vert_bar
    orig_symbols = dict(settings.gen.file_symbols)
    orig_hbin = dict(settings.color.hbin_colors)
    orig_sbin = dict(settings.color.sbin_colors)
    yield
    settings.gen.vert_bar = orig_vert
    settings.gen.file_symbols = orig_symbols
    settings.color.hbin_colors = orig_hbin
    settings.color.sbin_colors = orig_sbin


def _chart_with_title(title: str):
    from deps.ChartWidgets import GraphicViewWithMenu

    chart = GraphicViewWithMenu()
    chart.plotlayout.addLabel(title, row=0, col=0, size="20pt")
    view = pg.ViewBox()
    pitem = pg.PlotItem(viewBox=view)
    chart.plotlayout.addItem(pitem, row=1, col=0)
    # the app fills view_list in draw(); mirror that so the context-menu
    # export workaround (which requires a non-empty view_list) is exercised
    chart.view_list.append(view)
    return chart


def _histo_chart(test_name: str):
    """A real HistoChart driven through setData(), as genPlot() does."""
    from deps.ChartWidgets import HistoChart

    chart = HistoChart()
    chart.setData({
        "TestInfo": {
            0: {"TEST_NUM": 42, "TEST_NAME": test_name, "LLimit": 0.0,
                "LSpec": 1.0, "HLimit": 10.0, "HSpec": 9.0, "Unit": ""}
        },
        "Data": {
            0: {1: {"dutList": [1, 2, 3, 4, 5],
                    "dataList": [1.0, 2.0, 3.0, 4.0, 5.0],
                    "Min": 1.0, "Max": 5.0, "Mean": 3.0,
                    "Median": 3.0, "SDev": 1.5}}
        },
    })
    return chart


def _histo_chart_multifile(test_name: str, nfiles: int, unit: str = "uA"):
    """A HistoChart with one data set per file, as multi-file selection
    produces (one histogram per file)."""
    from deps.ChartWidgets import HistoChart

    chart = HistoChart()
    info, data = {}, {}
    for fid in range(nfiles):
        info[fid] = {"TEST_NUM": 42, "TEST_NAME": test_name, "LLimit": 0.0,
                     "LSpec": 1.0, "HLimit": 10.0, "HSpec": 9.0, "Unit": unit}
        data[fid] = {1: {"dutList": [1, 2, 3, 4, 5],
                         "dataList": [1.0, 2.0, 3.0, 4.0, 5.0],
                         "Min": 1.0, "Max": 5.0, "Mean": 3.0,
                         "Median": 3.0, "SDev": 1.5}}
    chart.setData({"TestInfo": info, "Data": data})
    return chart


def _title_label(chart):
    # the title is the LabelItem added first to the plot layout
    return next(it for it in chart.plotlayout.items if isinstance(it, LabelItem))


def test_long_title_not_cropped(qapp):
    chart = _chart_with_title(LONG_TITLE)
    content_width = int(chart.sceneObj.sceneRect().width())
    # sanity: the title really overflows the view at this point
    assert content_width > chart.width()

    buf = pyqtGraphPlot2Bytes(chart)
    width, height = get_png_size(buf)
    assert width >= content_width
    assert height > 0


def test_short_title_still_exports(qapp):
    chart = _chart_with_title("42 ShortTest")
    content_width = int(chart.sceneObj.sceneRect().width())

    buf = pyqtGraphPlot2Bytes(chart)
    width, height = get_png_size(buf)
    assert width >= content_width
    assert height > 0


def test_shown_histo_title_fits_view(qapp):
    # on screen the title must not be clipped by the view edge
    chart = _histo_chart(LONG_TITLE)
    chart.show()
    qapp.processEvents()
    assert _title_label(chart).itemRect().width() <= chart.width()


def test_context_menu_export_defaults_to_entire_scene(qapp):
    # right-click "Export..." must default to the whole chart (title +
    # all plots), not a single plot area
    chart = _chart_with_title("42 ShortTest")
    ev = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(10, 10),
                     Qt.MouseButton.RightButton, Qt.MouseButton.RightButton,
                     Qt.NoModifier)
    chart.showContextMenu(ev)
    dialog = ExportDialog(chart.sceneObj)
    dialog.show(chart.sceneObj.contextMenuItem)
    assert dialog.ui.itemTree.currentItem().text(0) == "Entire Scene"


def test_long_title_max_two_lines_multifile(qapp):
    # multi-file selection draws one histogram per file; the shared
    # title must stay within two lines: the font shrinks and the text
    # splits over at most two centered lines, instead of Qt splitting
    # the long unbreakable test name over many lines and squeezing the
    # per-file plots
    getSetting().gen.vert_bar = False
    chart = _histo_chart_multifile(FIT_NAME, 3)
    chart.resize(800, 480)
    chart.show()
    qapp.processEvents()
    title = _title_label(chart)
    block = title.item.document().begin()
    assert block.isValid()
    assert block.layout().lineCount() <= 2
    while block.isValid():
        assert block.blockFormat().alignment() & Qt.AlignHCenter
        block = block.next()
    assert title.itemRect().width() <= chart.width()


def test_title_lines_centered_when_wrapping(qapp):
    # a name that still overflows at the 8pt font floor wraps to
    # several lines; those lines must be centered, not left-aligned
    getSetting().gen.vert_bar = False
    chart = _histo_chart("Some_very_long_test_name_with_a_lot_of_detail" * 4)
    chart.resize(800, 480)
    chart.show()
    qapp.processEvents()
    title = _title_label(chart)
    block = title.item.document().begin()
    assert block.isValid()
    lines = 0
    while block.isValid():
        assert block.blockFormat().alignment() & Qt.AlignHCenter
        block = block.next()
        lines += 1
    assert lines >= 1


def _assert_axis_label_fits(axis, maxLen: float):
    assert axis.labelText
    # no information loss: the full test name stays in the label
    assert "\u2026" not in axis.labelText
    # the longest line fits the plot dimension (no cropping)
    assert axis.label.boundingRect().width() <= maxLen + 1
    # at most two lines, centered
    block = axis.label.document().begin()
    lines = block.layout().lineCount() if block.isValid() else 0
    assert lines <= 2
    while block.isValid():
        assert block.blockFormat().alignment() & Qt.AlignHCenter
        block = block.next()


def test_histo_value_axis_label_fits_plot_horizontal(qapp):
    # horizontal bars: the test name runs along the left axis (rotated
    # 90 deg) and must fit the plot height, not be cropped by the
    # window edge
    getSetting().gen.vert_bar = False
    chart = _histo_chart_multifile(FIT_NAME, 3)
    chart.resize(800, 480)
    chart.show()
    # the plot dimension settles over a few layout/render passes;
    # the label must be re-fitted to the final dimension
    for _ in range(5):
        qapp.processEvents()
    _assert_axis_label_fits(chart.pitem_list[0].getAxis("left"),
                            chart.view_list[0].height())


def test_histo_value_axis_label_fits_plot_vertical(qapp):
    # vertical bars: the test name runs along the bottom axis of the
    # last plot and must fit the plot width
    getSetting().gen.vert_bar = True
    try:
        chart = _histo_chart_multifile(FIT_NAME, 3)
        chart.resize(800, 480)
        chart.show()
        # the plot dimension settles over a few layout/render passes;
        # the label must be re-fitted to the final dimension
        for _ in range(5):
            qapp.processEvents()
        _assert_axis_label_fits(chart.pitem_list[-1].getAxis("bottom"),
                                chart.view_list[-1].width())
    finally:
        getSetting().gen.vert_bar = False


def test_histo_equal_plot_widths_multifile(qapp):
    # multi-file selection: every rendered histogram must have the
    # same width (the first plot's left axis carries the value labels
    # and the test name, so it is wider than the value-less axes of
    # the other plots)
    getSetting().gen.vert_bar = False
    chart = _histo_chart_multifile(FIT_NAME, 3)
    chart.resize(800, 480)
    chart.show()
    # the axis sizes settle over a few layout/render passes
    for _ in range(5):
        qapp.processEvents()
    widths = [v.width() for v in chart.view_list]
    assert max(widths) - min(widths) <= 1


def test_histo_equal_plot_heights_multifile_vertical(qapp):
    # vertical bars: the last plot's bottom axis carries the value
    # labels and the test name, so every histogram must get the same
    # height as well
    getSetting().gen.vert_bar = True
    try:
        chart = _histo_chart_multifile(FIT_NAME, 3)
        chart.resize(800, 480)
        chart.show()
        # the axis sizes settle over a few layout/render passes
        for _ in range(5):
            qapp.processEvents()
        heights = [v.height() for v in chart.view_list]
        assert max(heights) - min(heights) <= 1
    finally:
        getSetting().gen.vert_bar = False


def _trend_chart_multifile(test_name: str, nfiles: int, unit: str = "uA"):
    """A TrendChart with one data set per file, as multi-file selection
    produces (one trend graph per file)."""
    from deps.ChartWidgets import TrendChart

    setSettingDefaultSymbol(nfiles)
    chart = TrendChart()
    info, data = {}, {}
    for fid in range(nfiles):
        info[fid] = {"TEST_NUM": 42, "TEST_NAME": test_name, "LLimit": 0.0,
                     "LSpec": 1.0, "HLimit": 10.0, "HSpec": 9.0, "Unit": unit}
        data[fid] = {1: {"dutList": [1, 2, 3, 4, 5],
                         "dataList": [1.0, 2.0, 3.0, 4.0, 5.0],
                         "Min": 1.0, "Max": 5.0, "Mean": 3.0,
                         "Median": 3.0, "SDev": 1.5}}
    chart.setData({"TestInfo": info, "Data": data})
    return chart


def test_trend_equal_plot_widths_multifile(qapp):
    # multi-file selection: every rendered trend graph must have the
    # same width (the first plot's left axis carries the value labels
    # and the "Test Value" caption, so it is wider than the value-less
    # axes of the other plots)
    chart = _trend_chart_multifile(FIT_NAME, 3)
    chart.resize(800, 480)
    chart.show()
    # the axis sizes settle over a few layout/render passes
    for _ in range(5):
        qapp.processEvents()
    widths = [v.width() for v in chart.view_list]
    assert max(widths) - min(widths) <= 1


def test_export_applies_on_screen_fitting(qapp):
    # a chart that is never shown (report export path) must receive the
    # same fitting as the on-screen view synchronously before it is
    # exported — without pumping processEvents() after the call
    getSetting().gen.vert_bar = False
    chart = _histo_chart_multifile(FIT_NAME, 3)
    buf = pyqtGraphPlot2Bytes(chart)
    assert buf is not None
    assert not chart._refitPending
    title = _title_label(chart)
    block = title.item.document().begin()
    assert block.isValid()
    assert block.layout().lineCount() <= 2
    _assert_axis_label_fits(chart.pitem_list[0].getAxis("left"),
                            chart.view_list[0].height())
    widths = [v.width() for v in chart.view_list]
    assert max(widths) - min(widths) <= 1
    # the image renders the fitted view at 1:1 — not a stale, larger
    # scene rect (Qt keeps the scene rect expanded around the pre-fit
    # content and never shrinks it), which would add blank margins
    width, height = get_png_size(buf)
    assert width > 0 and height > 0
    assert abs(width - chart.width()) <= 1
    assert abs(height - chart.height()) <= 1


def test_export_wide_ticks_measured_before_render(qapp):
    # unshown exports must measure real tick widths (e.g. 12345.7) before
    # ImageExporter runs, otherwise pyqtgraph drops ticks or collides them
    # with the axis label on the first paint pass
    from deps.ChartWidgets import HistoChart, TrendChart

    getSetting().gen.vert_bar = False
    long_name = FIT_NAME + "_VDD_25C_EXTRA_LONG"
    vals = [12345.1, 12345.3, 12345.5, 12345.7, 12345.9]
    payload = {
        "TestInfo": {
            fid: {"TEST_NUM": 42, "TEST_NAME": long_name, "LLimit": 12345.0,
                  "LSpec": 12345.2, "HLimit": 12346.0, "HSpec": 12345.8, "Unit": "uA"}
            for fid in range(3)
        },
        "Data": {
            fid: {1: {"dutList": [1, 2, 3, 4, 5], "dataList": vals,
                      "Min": min(vals), "Max": max(vals), "Mean": 12345.5,
                      "Median": 12345.5, "SDev": 0.3}}
            for fid in range(3)
        },
    }

    hchart = HistoChart()
    hchart.setData(payload)
    hbuf = pyqtGraphPlot2Bytes(hchart)
    assert get_png_size(hbuf) == (800, 480)
    ax0 = hchart.pitem_list[0].getAxis("left")
    assert ax0.textWidth > 40
    assert ax0.width() >= ax0.minimumWidth() - 0.5
    widths = [v.width() for v in hchart.view_list]
    assert max(widths) - min(widths) <= 1

    setSettingDefaultSymbol(3)
    tchart = TrendChart()
    tchart.setData(payload)
    tbuf = pyqtGraphPlot2Bytes(tchart)
    assert get_png_size(tbuf) == (800, 480)
    tax0 = tchart.pitem_list[0].getAxis("left")
    assert tax0.textWidth > 40
    assert tax0.width() >= tax0.minimumWidth() - 0.5
    twidths = [v.width() for v in tchart.view_list]
    assert max(twidths) - min(twidths) <= 1


def test_export_vertical_histo_label_stays_inside_view(qapp):
    # vertical histo export: wrapped bottom axis label must be repositioned
    # inside the 800x480 view (no horizontal overflow past x=800) and all
    # stacked histograms must have equal heights without bloating upper axes
    getSetting().gen.vert_bar = True
    long_name = FIT_NAME + "_VDD_25C_EXTRA_LONG"
    chart = _histo_chart_multifile(long_name, 3)
    buf = pyqtGraphPlot2Bytes(chart)
    w, h = get_png_size(buf)
    assert (w, h) == (800, 480)
    ax_last = chart.pitem_list[-1].getAxis("bottom")
    _assert_axis_label_fits(ax_last, chart.view_list[-1].width())
    sbr = ax_last.label.sceneBoundingRect()
    assert sbr.left() >= 0
    assert sbr.right() <= w + 1
    assert sbr.bottom() <= h + 1
    heights = [v.height() for v in chart.view_list]
    assert max(heights) - min(heights) <= 1
    # upper plots must not be bloated to match the labelled bottom axis
    assert chart.pitem_list[0].getAxis("bottom").height() < ax_last.height() / 2


def test_multifile_equalization_does_not_bloat_sibling_axes(qapp):
    # equalizing per-file ViewBoxes via grid column widths keeps sibling
    # left axes compact/hidden instead of inserting blank gutters
    getSetting().gen.vert_bar = False
    hchart = _histo_chart_multifile(FIT_NAME, 3)
    pyqtGraphPlot2Bytes(hchart)
    h_widths = [v.width() for v in hchart.view_list]
    assert max(h_widths) - min(h_widths) <= 1
    assert hchart.pitem_list[0].getAxis("left").width() > 40
    assert hchart.pitem_list[1].getAxis("left").width() <= 15

    tchart = _trend_chart_multifile(FIT_NAME, 3)
    pyqtGraphPlot2Bytes(tchart)
    t_widths = [v.width() for v in tchart.view_list]
    assert max(t_widths) - min(t_widths) <= 1
    assert not tchart.pitem_list[1].getAxis("left").isVisible()


def test_export_tall_bin_chart_no_blank_bottom_and_equal_widths(qapp):
    # a tall BinChart whose minimumHeight grows past 480 must lay out its
    # full height before export, keep rotated tick labels measured, and
    # equalize per-file plot widths
    from deps.ChartWidgets import BinChartGenerator

    getSetting().gen.vert_bar = False
    n_bins = 25
    colors = {i: "#3366cc" for i in range(1, n_bins + 1)}
    getSetting().color.hbin_colors = colors
    getSetting().color.sbin_colors = colors
    bcg = BinChartGenerator()
    bcg.setBinData({
        "HS": (1, -1),
        "HBIN": {0: {i: 100 - i for i in range(1, n_bins + 1)},
                 1: {i: 80 - i for i in range(1, n_bins + 1)}},
        "SBIN": {0: {i: 100 - i for i in range(1, n_bins + 1)}},
        "HBIN_Ticks": {i: (i - 1, f"BIN_{i}_LONG") for i in range(1, n_bins + 1)},
        "SBIN_Ticks": {i: (i - 1, f"BIN_{i}") for i in range(1, n_bins + 1)},
    })
    gvm = bcg.genGraphicView(True)
    buf = pyqtGraphPlot2Bytes(gvm)
    w, h = get_png_size(buf)
    assert w == 800
    assert h == gvm.minimumHeight() > 600
    assert abs(gvm.centralWidget.height() - h) <= 1
    assert gvm.pitem_list[0].getAxis("left").textWidth > 50
    widths = [v.width() for v in gvm.view_list]
    assert max(widths) - min(widths) <= 1


def test_export_wafer_map_long_title_keeps_legend_visible(qapp):
    # WaferMap with a long wafer ID must wrap the title across all columns
    # instead of stretching the PNG or squeezing the legend column shut
    from deps.ChartWidgets import WaferMap

    getSetting().color.sbin_colors = {1: "#00aa00", 2: "#aa0000"}
    wm = WaferMap()
    wm.setWaferData({
        "ID": (0, 0),
        "Data": {1: {"x": [0, 1, 2], "y": [0, 0, 0]}, 2: {"x": [3], "y": [0]}},
        "Statistic": {1: ("PASS", 3, 75.0), 2: ("FAIL", 1, 25.0)},
        "Info": (1.0, "100x100 um", False, False,
                 "WAFER_LOT_2026_VERY_LONG_WAFER_IDENTIFIER_1234567890_ABCDEF", [-1]),
        "Bounds": (3, 0, 0, 0),
    })
    buf = pyqtGraphPlot2Bytes(wm)
    w, h = get_png_size(buf)
    assert (w, h) == (wm.width(), wm.height())
    assert w <= 800
    assert wm.titleLabel.itemRect().width() <= w
    plot_items = [it for it in wm.plotlayout.items if isinstance(it, pg.PlotItem)]
    assert len(plot_items) == 2
    assert plot_items[1].width() > 100


def test_resize_grow_then_shrink_and_settings_toggle(qapp):
    # growing and shrinking a shown chart must shrink centralWidget back
    # cleanly, and toggling vert_bar globally must not break an existing
    # chart's orientation
    getSetting().gen.vert_bar = False
    chart = _histo_chart_multifile(FIT_NAME, 3)
    chart.resize(800, 480)
    chart.show()
    qapp.processEvents()
    getSetting().gen.vert_bar = True
    chart.resize(1400, 700)
    qapp.processEvents()
    wide = [v.width() for v in chart.view_list]
    assert max(wide) - min(wide) <= 1
    chart.resize(800, 480)
    qapp.processEvents()
    back = [v.width() for v in chart.view_list]
    assert max(back) - min(back) <= 1
    assert abs(chart.centralWidget.width() - 800) <= 1


def test_html_special_chars_and_empty_unit_preserved(qapp):
    # STDF test names containing <, >, & must not be stripped as HTML tags,
    # and empty units must still display the axis label text
    getSetting().gen.vert_bar = False
    raw_name = "VDD_CORE < 1.2V & IDDQ > 10uA"
    hchart = _histo_chart_multifile(raw_name, 1, unit="")
    pyqtGraphPlot2Bytes(hchart)
    assert raw_name in hchart.titleLabel.item.toPlainText()
    assert raw_name in hchart.pitem_list[0].getAxis("left").label.toPlainText()

    tchart = _trend_chart_multifile(raw_name, 1, unit="")
    pyqtGraphPlot2Bytes(tchart)
    assert raw_name in tchart.titleLabel.item.toPlainText()
    assert "Test Value" in tchart.pitem_list[0].getAxis("left").label.toPlainText()
