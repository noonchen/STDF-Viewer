"""Offscreen Qt tests for issue #202: the Report Generator dialog must stay
screen-bounded no matter how many STDF files are loaded.

The File/Head/Site page previously added one file checkbox per row, so the
page's minimum height (and thus the dialog's) grew linearly with the file
count until the Previous/Next buttons were pushed off-screen. The fix:
- the whole File/Head/Site selection row lives in a page-level QScrollArea
- file checkboxes are laid out 8 per row (like sites)
- the dialog is capped to the available screen geometry (re-applied on show)
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtWidgets

from deps.ui.stdfViewer_exportUI import Ui_exportUI
from deps.uic_stdExporter import stdfExporter


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


@pytest.fixture()
def exporter(qapp):
    parent = QtWidgets.QWidget()
    parent.data_interface = None
    ex = stdfExporter(parent)
    yield ex
    ex.deleteLater()
    parent.deleteLater()


def _refresh(ex, num_files, sites=32):
    ex.refreshUI(
        completeTestList=[f"test_{i}" for i in range(5)],
        completeWaferList=[],
        heads=[0, 1],
        sites=list(range(sites)),
        num_files=num_files,
    )


class TestSitePageScrollArea:
    def test_selection_row_wrapped_in_scroll_area(self, exporter):
        ui = exporter.exportUI
        assert isinstance(ui.siteScrollArea, QtWidgets.QScrollArea)
        # not widget-resizable: the scroll area must never resize (and
        # squeeze) the contents, it scrolls instead
        assert ui.siteScrollArea.widgetResizable() is False
        # the three group boxes now live inside the scroll contents
        for group in (ui.file_selection, ui.head_selection, ui.site_selection):
            assert group.parent() is ui.siteScrollContents
        # and the scroll area replaces the raw layout in the page
        assert ui.verticalLayout_3.indexOf(ui.siteScrollArea) >= 0

    def test_dialog_minimum_height_does_not_scale_with_file_count(self, exporter):
        _refresh(exporter, num_files=25)
        small = exporter.minimumSizeHint().height()
        _refresh(exporter, num_files=200)
        large = exporter.minimumSizeHint().height()
        # 200 files must not force the dialog to grow 8x taller
        assert large == small
        assert large < 1000


class TestFileCheckboxGrid:
    def test_files_are_laid_out_eight_per_row(self, exporter):
        _refresh(exporter, num_files=200)
        grid = exporter.exportUI.gridLayout_file
        assert grid.count() == 200
        for idx in range(200):
            row, col, _, _ = grid.getItemPosition(idx)
            assert (row, col) == (idx // 8, idx % 8)

    def test_selection_survives_grid_relayout(self, exporter):
        _refresh(exporter, num_files=17)
        # files are checked by default, heads/sites are not
        checkedFiles, checkedHeads, checkedSites = exporter.getSelected_FileHeadSite()
        assert checkedFiles == list(range(17))
        assert checkedHeads == []
        assert checkedSites == []
        exporter.toggleSite(True)
        _, _, checkedSites = exporter.getSelected_FileHeadSite()
        assert checkedSites == [-1] + list(range(32))


class TestScreenBoundedDialog:
    def test_maximum_size_capped_to_available_geometry(self, qapp, exporter):
        avail = qapp.primaryScreen().availableGeometry()
        assert exporter.maximumSize().height() <= avail.height()
        assert exporter.maximumSize().width() <= avail.width()
        # but never capped to something unusable
        assert exporter.maximumSize().height() >= 300
        assert exporter.maximumSize().width() >= 400

    def test_shown_dialog_keeps_navigation_buttons_visible(self, qapp, exporter):
        # 200 files: the site page content (~25 rows) cannot fit, it must
        # scroll inside the page while the buttons stay inside the dialog
        _refresh(exporter, num_files=200)
        exporter.exportUI.stackedWidget.setCurrentIndex(2)
        exporter.resize(exporter.sizeHint().boundedTo(exporter.maximumSize()))
        exporter.show()
        qapp.processEvents()

        assert exporter.height() <= exporter.maximumSize().height()
        for btn in (exporter.exportUI.nextBtn, exporter.exportUI.previousBtn):
            assert btn.isVisibleTo(exporter)
            assert btn.geometry().bottom() <= exporter.height()

        contents = exporter.exportUI.siteScrollContents
        scroll = exporter.exportUI.siteScrollArea
        assert contents.height() > scroll.viewport().height()
        assert scroll.verticalScrollBar().isVisible()


class TestLabelsNeverCompressed:
    """Regression for the squeeze reported after the first fix wave: the
    group boxes were laid out below their natural size (checkbox labels
    clipped to zero width) instead of getting a horizontal scrollbar."""

    def _show_site_page(self, qapp, exporter):
        _refresh(exporter, num_files=17)
        exporter.exportUI.stackedWidget.setCurrentIndex(2)
        exporter.resize(exporter.sizeHint().boundedTo(exporter.maximumSize()))
        exporter.show()
        qapp.processEvents()

    def test_narrow_page_scrolls_instead_of_clipping_labels(self, qapp, exporter):
        self._show_site_page(qapp, exporter)
        scroll = exporter.exportUI.siteScrollArea
        contents = exporter.exportUI.siteScrollContents
        grid = exporter.exportUI.gridLayout_file
        # every checkbox keeps at least its natural (labelled) width
        for idx in range(grid.count()):
            cb = grid.itemAt(idx).widget()
            assert cb.width() >= cb.sizeHint().width() - 2
        # any content bigger than the page must surface as a scrollbar
        if contents.width() > scroll.viewport().width():
            assert scroll.horizontalScrollBar().isVisible()
        if contents.height() > scroll.viewport().height():
            assert scroll.verticalScrollBar().isVisible()

    def test_contents_sized_to_natural_grid_size(self, exporter):
        _refresh(exporter, num_files=17)
        contents = exporter.exportUI.siteScrollContents
        hint = exporter.exportUI.horizontalLayout_HSselection.sizeHint()
        assert contents.width() == hint.width()
        assert contents.height() == hint.height()
        # activate the (hidden) layout so the group boxes get their geometry
        exporter.exportUI.horizontalLayout_HSselection.activate()
        # the file group is at its full natural width (8 columns)
        assert exporter.exportUI.file_selection.width() == \
            exporter.exportUI.file_selection.sizeHint().width()


class TestCleanupStillWorks:
    def test_remove_site_cbs_clears_grids_and_dicts(self, exporter):
        _refresh(exporter, num_files=50)
        exporter.removeSiteCBs()
        assert exporter.exportUI.gridLayout_file.count() == 0
        assert exporter.exportUI.gridLayout_head.count() == 0
        # the site grid keeps the default All/checkAll/cancelAll widgets
        assert exporter.exportUI.gridLayout_site.count() == 3
        assert exporter.file_cb_dict == {}
        assert exporter.head_cb_dict == {}
        assert exporter.site_cb_dict == {}


class TestUiSetupDirectly:
    """The raw Ui_exportUI (e.g. as instantiated by other tests/tools) must
    expose the same scroll-wrapped structure without stdfExporter."""

    @pytest.mark.usefixtures("qapp")
    def test_ui_setup_uses_scroll_area_for_site_page(self):
        holder = QtWidgets.QDialog()
        ui = Ui_exportUI()
        ui.setupUi(holder)
        assert isinstance(ui.siteScrollArea, QtWidgets.QScrollArea)
        assert ui.siteScrollArea.widget() is ui.siteScrollContents
        assert ui.verticalLayout_3.indexOf(ui.siteScrollArea) >= 0
        holder.deleteLater()
