"""Offscreen Qt tests for issue #202: the Report Generator dialog must stay
screen-bounded no matter how many STDF files are loaded.

The File/Head/Site page previously added one file checkbox per row, so the
page's minimum height (and thus the dialog's) grew linearly with the file
count until the Previous/Next buttons were pushed off-screen. The fix:
- the whole File/Head/Site selection row lives in a page-level QScrollArea
  that scrolls the grids instead of squeezing them
- file checkboxes use the same N-per-row grid as the main window's File
  Selection
- the dialog is capped to the available screen geometry, and showUI() opens
  it fitted to its grids inside that cap
"""

import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtGui, QtWidgets

from deps.ui.stdfViewer_exportUI import Ui_exportUI
from deps.uic_stdExporter import stdfExporter

MAIN_SCRIPT = Path(__file__).resolve().parent.parent / "STDF-Viewer.py"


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
        # 200 files must not force the dialog to grow with the file count
        assert large == small
        assert large < 1000


class TestFileCheckboxGrid:
    def test_files_per_row_match_the_main_window_file_selection(self, exporter):
        # same grid as the main window's File Selection
        # (MyWindow.refreshFileCheckbox, MyWindow.CHECKBOX_PER_ROW); read
        # from the source so the two cannot drift apart unnoticed
        source = MAIN_SCRIPT.read_text(encoding="utf-8")
        per_row = int(re.search(r"^\s*CHECKBOX_PER_ROW\s*=\s*(\d+)",
                                source, re.MULTILINE).group(1))
        assert stdfExporter.FILE_CB_PER_ROW == per_row
        assert per_row > 1
        _refresh(exporter, num_files=200)
        grid = exporter.exportUI.gridLayout_file
        assert grid.count() == 200
        for idx in range(200):
            row, col, _, _ = grid.getItemPosition(idx)
            assert (row, col) == (idx // per_row, idx % per_row)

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


def _open_dialog(monkeypatch, qapp, exporter, num_files=None, sites=2):
    """Go through the real showUI() — the dialog's actual entry point — with
    only its blocking exec_() event loop stubbed out, then land on the
    File/Head/Site page. num_files=None leaves the current file/head/site
    checkboxes untouched."""
    if num_files is not None:
        _refresh(exporter, num_files=num_files, sites=sites)
    loops = []
    monkeypatch.setattr(exporter, "exec_", lambda: loops.append(True))
    exporter.showUI()
    # exec_() was reached: nothing raised on the way
    assert loops == [True]
    exporter.show()
    qapp.processEvents()
    exporter.exportUI.stackedWidget.setCurrentIndex(2)
    qapp.processEvents()


class TestShowUI:
    """showUI() sizes the dialog when the Report Generator is opened. The
    first fix waves resized it there without any test ever running it
    (exec_() blocks), and shipped an AttributeError to the first live run."""

    def test_opens_before_any_file_is_loaded(self, qapp, monkeypatch, exporter):
        _open_dialog(monkeypatch, qapp, exporter)

    def test_opens_large_enough_to_show_every_grid_without_scrolling(
            self, qapp, monkeypatch, exporter):
        # a file count whose grids fit the screen: the dialog must open big
        # enough that nothing needs a scrollbar and no label is clipped
        _open_dialog(monkeypatch, qapp, exporter, num_files=2)
        scroll = exporter.exportUI.siteScrollArea
        contents = exporter.exportUI.siteScrollContents
        assert scroll.viewport().width() >= contents.width()
        assert scroll.viewport().height() >= contents.height()
        assert not scroll.horizontalScrollBar().isVisible()
        assert not scroll.verticalScrollBar().isVisible()
        grid = exporter.exportUI.gridLayout_file
        for idx in range(grid.count()):
            cb = grid.itemAt(idx).widget()
            assert cb.width() >= cb.sizeHint().width()

    def test_never_exceeds_the_screen_cap(self, qapp, monkeypatch, exporter):
        # 200 files cannot fit any screen: the dialog stops at the cap,
        # the page scrolls and the buttons stay reachable
        _open_dialog(monkeypatch, qapp, exporter, num_files=200)
        # Qt still honours the dialog's own layout minimum where that exceeds
        # the cap — on the 800x600 offscreen screen the content page alone
        # needs ~806px; apart from that the dialog must be exactly cap-sized
        cap, floor = exporter.maximumSize(), exporter.minimumSize()
        assert (exporter.width(), exporter.height()) == (max(cap.width(), floor.width()),
                                                         max(cap.height(), floor.height()))
        assert exporter.exportUI.siteScrollArea.verticalScrollBar().isVisible()
        for btn in (exporter.exportUI.nextBtn, exporter.exportUI.previousBtn):
            assert btn.isVisibleTo(exporter)
            assert btn.geometry().bottom() <= exporter.height()
            assert btn.geometry().right() <= exporter.width()
        # and the capped page scrolls, it never squeezes the labels
        grid = exporter.exportUI.gridLayout_file
        for idx in range(grid.count()):
            cb = grid.itemAt(idx).widget()
            assert cb.width() >= cb.sizeHint().width()

    def test_head_and_site_selection_stay_visible_when_the_file_grid_scrolls(
            self, qapp, monkeypatch, exporter):
        # the row used to centre its three groups vertically: with a file
        # grid taller than the page, Head/Site Selection landed below the
        # visible area and had to be scrolled to
        _open_dialog(monkeypatch, qapp, exporter, num_files=200)
        ui = exporter.exportUI
        groups = (ui.file_selection, ui.head_selection, ui.site_selection)
        tops = [group.geometry().top() for group in groups]
        assert max(tops) - min(tops) <= 1
        viewport_h = ui.siteScrollArea.viewport().height()
        assert groups[0].geometry().bottom() > viewport_h      # the file grid does scroll
        for group in groups[1:]:
            assert group.geometry().bottom() <= viewport_h

    def test_reopens_fitted_to_the_current_file_count(self, qapp, monkeypatch, exporter):
        # opened again after more files were loaded: the dialog must fit the
        # new grids (bounded by the screen), not keep its previous size.
        # A cap above the offscreen screen: its 800px are narrower than the
        # dialog's content page, which would mask the fit.
        monkeypatch.setattr(exporter, "applyScreenBounds",
                            lambda: exporter.setMaximumSize(1200, 560))
        _open_dialog(monkeypatch, qapp, exporter, num_files=2)
        small = exporter.width()
        exporter.hide()
        exporter.removeSiteCBs()
        _open_dialog(monkeypatch, qapp, exporter, num_files=40)
        assert small < exporter.width() <= exporter.maximumSize().width()

    @pytest.mark.parametrize("flow", ["first open",
                                      "reopened with more files",
                                      "reopened after a font change"])
    def test_no_group_box_extends_beyond_the_page(self, qapp, monkeypatch, exporter, flow):
        # a page that is not on screen keeps stale layout caches at every
        # nesting level: whatever happened before the open, the page's scroll
        # contents must end up large enough for the three group boxes laid
        # out on it (a font change is what MyWindow.changeLanguage does to
        # every widget while files are loaded)
        if flow != "first open":
            _open_dialog(monkeypatch, qapp, exporter, num_files=2)
            exporter.hide()
            qapp.processEvents()
            exporter.removeSiteCBs()
        if flow == "reopened after a font change":
            _refresh(exporter, num_files=17)
            bigger = QtGui.QFont(exporter.exportUI.file_selection.font())
            bigger.setPointSize(bigger.pointSize() + 6)
            for widget in exporter.findChildren(QtWidgets.QWidget):
                widget.setFont(bigger)
            # the user reopens later: pending layout events are processed
            qapp.processEvents()
            _open_dialog(monkeypatch, qapp, exporter)
        else:
            _open_dialog(monkeypatch, qapp, exporter, num_files=17)

        ui = exporter.exportUI
        contents = ui.siteScrollContents
        assert contents.width() > 600 and contents.height() > 200   # 17 files were loaded
        for group in (ui.file_selection, ui.head_selection, ui.site_selection):
            assert group.geometry().right() < contents.width(), flow
            assert group.geometry().bottom() < contents.height(), flow


class TestLabelsNeverCompressed:
    """Regression for the squeeze reported after the first fix wave: the
    group boxes were laid out below their natural size (checkbox labels
    clipped to zero width) instead of getting a horizontal scrollbar."""

    def _show_site_page(self, qapp, exporter):
        # a dialog narrower than the grids (shrunk by the user, or a small
        # screen): the page must scroll, never squeeze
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

    def test_contents_follow_the_grids_when_files_change_after_a_first_show(
            self, qapp, exporter):
        # regression: once the dialog had been shown, the row layout kept a
        # cached size — reloading with more files left the scroll contents at
        # the old size, and the grids overflowed (were clipped by) the page
        _refresh(exporter, num_files=2)
        exporter.show()
        qapp.processEvents()
        exporter.hide()
        exporter.removeSiteCBs()
        _refresh(exporter, num_files=40)

        ui = exporter.exportUI
        groups = (ui.file_selection, ui.head_selection, ui.site_selection)
        contents = ui.siteScrollContents
        assert contents.height() >= max(group.sizeHint().height() for group in groups)
        assert contents.width() >= sum(group.sizeHint().width() for group in groups)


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
