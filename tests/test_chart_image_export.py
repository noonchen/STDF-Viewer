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
    # same fitting as the on-screen view before it is exported: title
    # within two lines, axis label fitting the plot without
    # truncation, equal per-file plot widths
    getSetting().gen.vert_bar = False
    chart = _histo_chart_multifile(FIT_NAME, 3)
    buf = pyqtGraphPlot2Bytes(chart)
    assert buf is not None
    # the export resizes the chart to the scene content; let the settle
    # chain re-converge at the export size
    for _ in range(5):
        qapp.processEvents()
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
