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
from PyQt5.QtWidgets import QApplication

from deps.SharedSrc import get_png_size, pyqtGraphPlot2Bytes

LONG_TITLE = "42 Some_very_long_test_name_with_a_lot_of_detail_Leakage_Current_VDD_25C"


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _chart_with_title(title: str):
    from deps.ChartWidgets import GraphicViewWithMenu

    chart = GraphicViewWithMenu()
    chart.plotlayout.addLabel(title, row=0, col=0, size="20pt")
    pg.PlotItem(parent=chart.plotlayout, row=1, col=0)
    return chart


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
