#
# ChartWidgets.py - STDF Viewer
# 
# Author: noonchen - chennoon233@foxmail.com
# Created Date: November 25th 2022
# -----
# Last Modified: Thu Oct 08 2026
# Modified By: noonchen
# -----
# Copyright (c) 2022 noonchen
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# 
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
# 
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#



from PyQt5 import QtWidgets, QtGui
from PyQt5.QtWidgets import QMenu, QAction
from PyQt5.QtCore import Qt, QTimer, QPoint, QPointF, QRectF, QLineF
import numpy as np
import pyqtgraph as pg
import pyqtgraph.functions as fn
from pyqtgraph.icons import getGraphIcon
from pyqtgraph.Point import Point
from pyqtgraph.graphicsItems.ScatterPlotItem import drawSymbol
import deps.SharedSrc as ss

pg.setConfigOptions(foreground='k', background='w', antialias=False)


def prepareHistoData(dutList: np.ndarray, 
                     dataList: np.ndarray, 
                     rectBaseLevel: int):
    '''
    returns hist, bin left edges, bin width, [(rect, duts)], tipData
    '''
    settings = ss.getSetting()
    ffmt = settings.getFloatFormat()
    binCount = settings.histo.bin_count
    normalize = settings.histo.norm_histobars
    horizontalBar = not settings.gen.vert_bar
    
    # cast to float64 so bin width stays > float32 ULP, avoid ValueError from np.histogram()
    dataList = np.asarray(dataList, dtype=np.float64)
    hist, edges = np.histogram(dataList, bins=binCount)
    bin_width = edges[1]-edges[0]
    # get left edges
    edges = edges[:hist.size]
    # np.histogram is left-close-right-open, except the last bin
    # np.digitize should be right=False, use left edges to force close the rightmost bin
    bin_ind = np.digitize(dataList, edges, right=False)
    
    # get tip data for hovering display before normalization
    tipData = [("[{}, {})".format(ffmt % e, 
                                  ffmt % (e + bin_width)), h) 
               for (h, e) in zip(hist, edges)]
    # use normalized hist if enabled
    if normalize and hist.max() != 0:
        hist = hist / hist.max()
    # bin index -> dut index list
    bin_dut_dict = {}
    for ind, dut in zip(bin_ind, dutList):
        # bin_ind start from 1
        bin_dut_dict.setdefault(ind-1, []).append(dut)
    # list of (rect, duts) for data picking
    rectDutList = []
    for ind, (h, e) in enumerate(zip(hist, edges)):
        if h == 0:
            continue
        duts = bin_dut_dict[ind]
        
        if horizontalBar:
            left    = rectBaseLevel
            top     = e
            width   = h
            height  = bin_width
        else:
            left    = e
            top     = rectBaseLevel     # Qt top + height = bottom
            width   = bin_width
            height  = h
        
        rectDutList.append( (QRectF(left, top, width, height), 
                             duts) )
    return hist, edges, bin_width, rectDutList, tipData


def prepareBinRectList(binCenter: np.ndarray, 
                       binCnt: np.ndarray, 
                       binWidth: float, 
                       isHBIN: bool, 
                       binNumList: np.ndarray,
                       horizontalBar: bool = True):
    '''
    return [(rect, (isHBIN, bin_num))]
    '''
    rectList = []
    
    for center, cnt, bin_num in zip(binCenter, binCnt, binNumList):
        if cnt == 0:
            continue
        edge = center - binWidth/2
        
        if horizontalBar:
            left    = 0
            top     = edge
            width   = cnt
            height  = binWidth
        else:
            left    = edge
            top     = 0
            width   = binWidth
            height  = cnt

        rectList.append( (QRectF(left, top, width, height), 
                          (isHBIN, bin_num, cnt)) )
    return rectList


def getAxisRange(minList, maxList, padding = 0.15):
    a_min = np.nanmin(minList)
    a_max = np.nanmax(maxList)
    if a_min == a_max:
        a_min -= 1
        a_max += 1
    else:
        pad = padding * (a_max - a_min)
        a_min -= pad
        a_max += pad
    return (a_min, a_max)


class ClickableText(pg.LabelItem):
    def __init__(self, text, **kwargs):
        super().__init__(text, **kwargs)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.firstText = text
        self.secondText = ""
        self.current_text = text
        
    def setText(self, text, **args):
        text = str(text).replace('\n', '<br>')
        return super().setText(text, **args)

    def setSecondText(self, text: str):
        if isinstance(text, str) and text:
            self.secondText = text
    
    def mousePressEvent(self, event):
        if not self.secondText:
            event.ignore()
            return
            
        # Toggle text on click
        if self.current_text == self.firstText:
            self.current_text = self.secondText
        else:
            self.current_text = self.firstText
        
        self.setText(self.current_text)
        event.accept()


class PlotMenu(QMenu):
    def __init__(self):
        QMenu.__init__(self)
        # actions
        self.restoreMode = QAction("Restore View", self)
        self.scaleMode = QAction("Scale Mode", self)
        self.panMode = QAction("Pan Mode", self)
        self.pickMode = QAction("Data Pick Mode", self)
        self.clearSelection = QAction("Clear Selections", self)
        self.showDutData = QAction("Show Selected DUT Data", self)
        # set left mouse button mode to checkable
        self.scaleMode.setCheckable(True)
        self.panMode.setCheckable(True)
        self.pickMode.setCheckable(True)
        # set scale mode as default
        self.scaleMode.setChecked(True)
        self.addActions([self.restoreMode,
                         self.scaleMode,
                         self.panMode,
                         self.pickMode,
                         self.clearSelection,
                         self.showDutData])
        
    def connectRestore(self, restoreMethod):
        self.restoreMode.triggered.connect(restoreMethod)
        
    def connectScale(self, scaleMethod):
        self.scaleMode.triggered.connect(scaleMethod)
        
    def connectPan(self, panMethod):
        self.panMode.triggered.connect(panMethod)
        
    def connectPick(self, pickMethod):
        self.pickMode.triggered.connect(pickMethod)
        
    def connectClearSelection(self, clearSelectionMethod):
        self.clearSelection.triggered.connect(clearSelectionMethod)
    
    def connectShowDut(self, showDutMethod):
        self.showDutData.triggered.connect(showDutMethod)
        
    def uncheckOthers(self, currentName: str):
        for n, act in [("scale", self.scaleMode), ("pan", self.panMode), ("pick", self.pickMode)]:
            if n != currentName:
                act.setChecked(False)


class GraphicViewWithMenu(pg.GraphicsView):
    def __init__(self, minWidth=800, minHeight=400):
        super().__init__()
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.MinimumExpanding, 
                           QtWidgets.QSizePolicy.Policy.MinimumExpanding)
        self.setMinimumWidth(minWidth)
        self.setMinimumHeight(minHeight)
        self.plotlayout = pg.GraphicsLayout()
        self.setCentralWidget(self.plotlayout)
        self.menu = PlotMenu()
        # storing all viewboxes for changing 
        # options
        self.view_list = []
        self.connectActions()
        self.showDutSignal = None
        
    def setShowDutSignal(self, signal):
        self.showDutSignal = signal
    
    def mousePressEvent(self, ev: QtGui.QMouseEvent):
        if ev.button() == Qt.MouseButton.RightButton:
            ev.accept()
            self.showContextMenu(ev)
            return
        return super().mousePressEvent(ev)

    def showContextMenu(self, ev):
        # add export... from scene()
        export = self.sceneObj.contextMenu[0]
        if export not in self.menu.actions() and len(self.view_list) > 0:
            # export dialog is usually triggered from a viewbox
            # but in our case, menu is shown in GraphicView,
            # we don't have a MouseClickEvent that contains a viewbox
            # As a workaround, manually assign the central widget to
            # `contextMenuItem`: the export dialog resolves it to
            # "Entire Scene" (the whole chart incl. the title) instead
            # of a single plot area
            setattr(self.sceneObj, "contextMenuItem", self.centralWidget)
            self.menu.addSeparator()
            self.menu.addAction(export)
        self.menu.popup(ev.screenPos().toPoint())
        
    def connectActions(self):
        self.menu.connectRestore(self.onRestoreMode)
        self.menu.connectPan(self.onPanMode)
        self.menu.connectScale(self.onScaleMode)
        self.menu.connectPick(self.onPickMode)
        self.menu.connectClearSelection(self.onClearSel)
        self.menu.connectShowDut(self.onShowDut)
    
    def onRestoreMode(self):
        for view in self.view_list:
            view.enableAutoRange()
    
    def onScaleMode(self):
        self.menu.uncheckOthers("scale")
        # if action is checked twice, 
        # it will appear as unchecked...
        self.menu.scaleMode.setChecked(True)
        for view in self.view_list:
            view.setLeftButtonAction('rect')
            view.enableWheelScale = True
            view.enablePickMode = False

    def onPanMode(self):
        self.menu.uncheckOthers("pan")
        self.menu.panMode.setChecked(True)
        for view in self.view_list:
            view.setLeftButtonAction('pan')
            view.enableWheelScale = False

    def onPickMode(self):
        self.menu.uncheckOthers("pick")
        self.menu.pickMode.setChecked(True)
        for view in self.view_list:
            view.setLeftButtonAction('rect')
            view.enablePickMode = True

    def onClearSel(self):
        for view in self.view_list:
            view.clearSelections()
    
    def onShowDut(self):
        selectedData = []
        for view in self.view_list:
            selectedData.extend(view.getSelectedDataForDutTable())
        # send data to main UI
        if self.showDutSignal:
            self.showDutSignal.emit(selectedData)


class StdfViewrViewBox(pg.ViewBox):
    def __init__(self, *args, **kargs):
        super().__init__(*args, **kargs)
        self.setMenuEnabled(False)
        # scale mode is enabled by default
        # wheel scale should be enabled as well
        self.enableWheelScale = True
        self.state['mouseMode'] = pg.ViewBox.RectMode
        self.enablePickMode = False
        # file id is for showing dut data only
        self.fileID = 0
        # showing text info of selection or highlights, default hidden
        self.selectionInfo = ClickableText("", size="10pt", color="#000000", justify="left")
        self.selectionInfo.setParentItem(self)
        self.selectionInfo.anchor(itemPos=(0, 1), parentPos=(0, 1), offset=(10, -10))
    
    def setFileID(self, fid: int):
        self.fileID = fid
    
    def wheelEvent(self, ev, axis=None):
        if self.enableWheelScale:
            super().wheelEvent(ev, axis)
        else:
            ev.ignore()
    
    def mouseDragEvent(self, ev, axis=None):
        # view box handle left button only, middlebutton?
        if ev.button() not in [Qt.MouseButton.LeftButton, 
                               Qt.MouseButton.MiddleButton]:
            return
        
        ev.accept()
        pos = ev.pos()
        
        if self.state['mouseMode'] == pg.ViewBox.RectMode and axis is None:
            pixelBox = QRectF(Point(ev.buttonDownPos(ev.button())), Point(pos))
            coordBox = self.childGroup.mapRectFromParent(pixelBox)
            # Zoom mode or Pick mode
            if ev.isFinish():
                self.rbScaleBox.hide()
                if self.enablePickMode:
                    # select objects in the scale box
                    self.selectItemsWithin(coordBox)
                else:
                    # zoom in rect selection
                    self.showAxRect(coordBox)
                    self.axHistoryPointer += 1
                    self.axHistory = self.axHistory[:self.axHistoryPointer] + [coordBox]
            else:
                ## update shape of scale box
                self.updateScaleBox(coordBox)
                if self.enablePickMode:
                    # highlight shapes that are contained by scale box
                    self.highlightitemsWithin(coordBox)
        else:
            # Pan mode
            lastPos = ev.lastPos()
            dif = pos - lastPos
            dif = dif * -1
            ## Ignore axes if mouse is disabled
            mouseEnabled = np.array(self.state['mouseEnabled'], dtype=np.float64)
            mask = mouseEnabled.copy()
            if axis is not None:
                mask[1-axis] = 0.0

            tr = self.childGroup.transform()
            tr = fn.invertQTransform(tr)
            tr = tr.map(dif*mask) - tr.map(Point(0,0))

            x = tr.x() if mask[0] == 1 else None
            y = tr.y() if mask[1] == 1 else None
            
            self._resetTarget()
            if x is not None or y is not None:
                self.translateBy(x=x, y=y)
            self.sigRangeChangedManually.emit(self.state['mouseEnabled'])
            
    def updateScaleBox(self, coordBox):
        self.rbScaleBox.setPos(coordBox.topLeft())
        tr = QtGui.QTransform.fromScale(coordBox.width(), coordBox.height())
        self.rbScaleBox.setTransform(tr)
        self.rbScaleBox.show()    
    
    def selectItemsWithin(self, coordBox: QRectF):
        print("`selectItemsWithin` should be overrided", coordBox)
    
    def highlightitemsWithin(self, coordBox: QRectF):
        print("`highlightitemsWithin` should be overrided", coordBox)
        
    def clearSelections(self):
        print("`clearSelections` should be overrided")
    
    def getSelectedDataForDutTable(self) -> list:
        print("`getSelectedDataForDutTable` should be overrided")
        return []


class TrendViewBox(StdfViewrViewBox):
    '''
    All items that added to viewbox will have a same parent: `self.childGroup`
    Items that will affect auto range will be added into `self.addedItems`
    '''
    def __init__(self, *args, **kargs):
        super().__init__(*args, **kargs)
        # add scatter item for displaying 
        # highlighted and selected point in pick mode
        self.hlpoints = pg.ScatterPlotItem(brush="#111111", size=10, name="_highlight")
        self.slpoints = pg.ScatterPlotItem(brush="#CC0000", size=10, name="_selection")
        # set z value for them stay at the top
        self.hlpoints.setZValue(1000)
        self.slpoints.setZValue(999)
        self.addItem(self.hlpoints)
        self.addItem(self.slpoints)
    
    def _getSelectedPoints(self, coordBox: QRectF) -> set:
        pointSet = set()
        for item in self.addedItems:
            if isinstance(item, pg.PlotDataItem):
                # trend plot is a PlotDataItem
                scatter = item.scatter
            elif isinstance(item, pg.ScatterPlotItem):
                # wafer map is a ScatterPlotItem
                scatter = item
            else:
                continue
            
            if (scatter.isVisible() and scatter.name() not in ["_selection", 
                                                               "_highlight"]):
                xData, yData = scatter.getData()
                # get mask from xy selection range
                xl, xr = (coordBox.x(), coordBox.x() + coordBox.width())
                yd, yu = (coordBox.y(), coordBox.y() + coordBox.height())
                mask = np.full(xData.size, True)
                mask &= xData > xl
                mask &= xData < xr
                mask &= yData > yd
                mask &= yData < yu
                # add points to set
                for x, y in zip(xData[mask], yData[mask]):
                    pointSet.add( (x, y) )
        return pointSet
    
    def selectItemsWithin(self, coordBox: QRectF):
        # clear highlight points when drag event is finished
        self.hlpoints.clear()
        pointSet = self._getSelectedPoints(coordBox)
        self.slpoints.addPoints(pos=pointSet)
        # get all selected points, rm dups before calculating statistics
        slx, sly = self.slpoints.getData()
        _, uniqueIdx = np.unique(slx, return_index = True)
        # cache friendly sort
        uniqueY = sly[np.sort(uniqueIdx)]
        # calc stats
        mean = np.mean(uniqueY)
        median = np.median(uniqueY)
        stddev = np.std(uniqueY)
        
        ffmt = ss.getSetting().getFloatFormat()
        self.selectionInfo.setText("Points selected: {}\n\
                                   Average: {}\n\
                                   Median: {}\n\
                                   St. Dev.: {}".format(
            len(uniqueY), ffmt % mean, ffmt % median, ffmt % stddev))
    
    def highlightitemsWithin(self, coordBox: QRectF):
        pointSet = self._getSelectedPoints(coordBox)
        # remove previous and add new points
        self.hlpoints.clear()
        self.hlpoints.addPoints(pos=pointSet)
        
    def clearSelections(self):
        self.slpoints.clear()
        self.selectionInfo.setText("")
    
    def getSelectedDataForDutTable(self):
        dataSet = set()
        dutIndexArray, _ = self.slpoints.getData()
        # remove duplicates
        # array is float type, must convert to int
        # otherwise will cause crash in `TestDataTable`
        _ = [dataSet.add((self.fileID, int(i))) for i in dutIndexArray]
        return list(dataSet)


class RectItem(pg.GraphicsObject):
    '''
    For showing highlight bars in histo/bin chart
    '''
    def __init__(self, **opts):
        super().__init__(None)
        self.opts = dict(
            name=None,
            pen=None,
            brush=None,
        )
        self._rects = []
        self.picture = QtGui.QPicture()
        self._generate_picture()
        self.setOpts(**opts)

    def setOpts(self, **opts):
        self.opts.update(opts)

    def name(self):
        return self.opts["name"]
    
    def addRects(self, rects: list):
        for r in rects:
            if r not in self._rects:
                self._rects.append(r)
        self._generate_picture()
        self.informViewBoundsChanged()
    
    def getRects(self):
        return self._rects
    
    def clear(self):
        self.picture = QtGui.QPicture()
        self._rects = []
        self._generate_picture()
        self.informViewBoundsChanged()
    
    def _generate_picture(self):
        if self.opts["pen"] is None:
            pen = pg.mkPen(None)
        else:
            pen = pg.mkPen(self.opts["pen"])
        
        if self.opts["brush"] is None:
            brush = pg.mkBrush(None)
        else:
            brush = pg.mkBrush(self.opts["brush"])
            
        painter = QtGui.QPainter(self.picture)
        painter.setPen(pen)
        painter.setBrush(brush)
        for rectTup in self._rects:
            painter.drawRect(rectTup[0])
        painter.end()

    def paint(self, painter, option, widget=None):
        painter.drawPicture(0, 0, self.picture)

    def boundingRect(self):
        return QRectF(self.picture.boundingRect())


class SVBarViewBox(StdfViewrViewBox):
    def __init__(self, *args, **kargs):
        super().__init__(*args, **kargs)
        self.hlbars = RectItem(pen="#111111",
                               brush="#111111",
                               name="_highlight")
        self.slbars = RectItem(pen={"color": "#CC0000", 
                                    "width": 5},
                               brush=None,
                               name="_selection")
        self.hlbars.setZValue(1000)
        self.slbars.setZValue(999)
        self.addItem(self.hlbars)
        self.addItem(self.slbars)
        
    def _getSelectedRects(self, coordBox: QRectF) -> list:
        '''
        returns [(QRectF, duts)]
        '''
        rects = []
        for item in self.addedItems:
            if not isinstance(item, SVBarGraphItem):
                continue
            
            if item.isVisible() and item.name() not in ["_selection", 
                                                        "_highlight"]:
                for rectTup in item.getRectDutList():
                    if coordBox.intersects(rectTup[0]):
                        rects.append(rectTup)
        return rects
    
    def selectItemsWithin(self, coordBox: QRectF):
        self.hlbars.clear()
        newRects = self._getSelectedRects(coordBox)
        self.slbars.addRects(newRects)
        
        # get all selected bars for displaying info
        slr = self.slbars.getRects()
        if not slr:
            self.selectionInfo.setText("")
            return
        self.showSelectedBarInfo(slr)
        
    def showSelectedBarInfo(self, slr: list):
        dutIndexArray = set()
        _ = [dutIndexArray.update(l) for (_, l) in slr]
        dutIndexArray = np.sort(list(dutIndexArray))
        # # instead of shows array directly, split it into 
        # # consecutive number groups
        # splitAt = np.where(np.diff(dutIndexArray) != 1)[0] + 1
        # ngroup = np.split(dutIndexArray, splitAt)
        # groupStr = ",".join(f"{g[0]}-{g[-1]}" if len(g) > 1 else f"{g[0]}" for g in ngroup)
        
        self.selectionInfo.setText("Bars selected: {}\n\
                                   DUT count: {}".format(
                                       len(slr), 
                                       dutIndexArray.size))
    
    def highlightitemsWithin(self, coordBox: QRectF):
        newRects = self._getSelectedRects(coordBox)
        self.hlbars.clear()
        self.hlbars.addRects(newRects)
    
    def clearSelections(self):
        self.slbars.clear()
        self.selectionInfo.setText("")
    
    def getSelectedDataForDutTable(self) -> list:
        dataSet = set()
        for _, duts in self.slbars.getRects():
            _ = [dataSet.add( (self.fileID, dut) ) for dut in duts]
        return list(dataSet)


class BinViewBox(SVBarViewBox):
    def showSelectedBarInfo(self, slr: list):
        total = 0
        for _, (_, _, cnt) in self.slbars.getRects():
            total += cnt
        self.selectionInfo.setText("Bars selected: {}\n\
                                   DUT count: {}".format(len(slr), total))
    
    def getSelectedDataForDutTable(self) -> list:
        '''
        For BinChart, return [(fid, isHBIN, bins)]
        '''
        tmp = {}
        for _, (isHBIN, bin_num, _) in self.slbars.getRects():
            tmp.setdefault( (self.fileID, isHBIN), []).append(bin_num)
        return [(fid, isHBIN, bins) 
                for (fid, isHBIN), bins 
                in tmp.items()]


class WaferViewBox(TrendViewBox):
    '''
    WaferViewBox and TrendViewBox are both draw in scatter plot
    only difference is the data type of selections
    '''
    def __init__(self, *args, **kargs):
        super().__init__(*args, **kargs)
        # remove scatter items in super() init
        self.removeItem(self.hlpoints)
        self.removeItem(self.slpoints)
        # add scatter item for displaying 
        # highlighted and selected point in pick mode
        self.hlpoints = pg.ScatterPlotItem(symbol="h", 
                                           pen=None, 
                                           size=0.95, 
                                           pxMode=False, 
                                           brush="#111111", 
                                           name="_highlight")
        self.slpoints = pg.ScatterPlotItem(symbol="h", 
                                           pen=None, 
                                           size=0.95, 
                                           pxMode=False, 
                                           brush="#CC0000",
                                           name="_selection")
        # set z value for them stay at the top
        self.hlpoints.setZValue(1000)
        self.slpoints.setZValue(999)
        self.addItem(self.hlpoints)
        self.addItem(self.slpoints)
        # file id and waferIndex is 
        # for showing dut data
        self.waferInd = -1
        
    def setWaferIndex(self, ind: int):
        self.waferInd = ind
        
    def getSelectedDataForDutTable(self):
        # (waferInd, fid, (x, y))
        dataSet = set()
        xData, yData = self.slpoints.getData()
        # remove duplicates
        _ = [dataSet.add((self.waferInd, 
                          self.fileID, 
                          (int(x), int(y)))) 
             for x, y 
             in zip(xData, yData)]
        return list(dataSet)


class HistoLineGroup(QtWidgets.QGraphicsItemGroup):
    '''
    Draw finite lines that are perpendicular to axis for histogram, such as mean, median and sigma lines.
    '''
    def __init__(self, base: float, length: float, isVertical = True):
        '''
        base:           x/y of the starting point
        length:         Length of finite lines
        isVertical:     If True, `base` is on y axis.
        '''
        super().__init__(parent = None)
        self._base = base
        self._length = length
        self._isVertical = isVertical
        self._textItems = []
        
    def addLine(self, pos: float, pen: QtGui.QPen, label: str, labelAnchor = (1, 1)):
        if self._isVertical:
            # pos is on x axis
            x1, y1, x2, y2 = pos, self._base, pos, self._base + self._length
        else:
            # pos is on y axis
            x1, y1, x2, y2 = self._base, pos, self._base + self._length, pos
            
        lineItem = QtWidgets.QGraphicsLineItem(QLineF(x1, y1, x2, y2))
        lineItem.setPen(pen)
        self.addToGroup(lineItem)
                
        # add label texts
        textItem = pg.TextItem(text=label, color=pen.color(), anchor=labelAnchor)
        textItem.setPos(QPointF(x2, y2))
        textItem.setParentItem(self)
        self._textItems.append(textItem)


class TrendChart(GraphicViewWithMenu):
    def __init__(self):
        super().__init__(800, 400)
        self.meanPen = pg.mkPen({"color": "orange", "width": 1})
        self.medianPen = pg.mkPen({"color": "k", "width": 1})
        self.lolimitPen = pg.mkPen({"color": "#0000ff", "width": 3.5})
        self.hilimitPen = pg.mkPen({"color": "#ff0000", "width": 3.5})
        self.lospecPen = pg.mkPen({"color": "#000080", "width": 3.5})
        self.hispecPen = pg.mkPen({"color": "#8b0000", "width": 3.5})
        self.testInfo = {}
        self.testData = {}
        self.test_num = -9999
        self.test_name = ""
        self.y_min = np.nan
        self.y_max = np.nan
        self.validData = False
        self.fileNames = []
        self.titleLabel = None
        self.pitem_list = []
        self._eqState = None
        self._eqStable = 0
        self._eqActive = False
        
    def setFileNames(self, names: list):
        self.fileNames = names
    
    def addFileLabel(self, parent, fid: int):
        file_text = ClickableText(f"File {fid}", size="15pt", color="#000000", justify="right")
        file_text.setSecondText(self.fileNames[fid] if fid < len(self.fileNames) else "")
        file_text.setParentItem(parent)
        file_text.anchor(itemPos=(1, 1), parentPos=(1, 1), offset=(-10, -10))
        
    def _fitTitle(self):
        # the title label reserves its full text width as the layout's
        # minimum width, so a long test name overflows the view and gets
        # clipped. Shrink the font (down to a floor) and split the text
        # over at most two centered lines: Qt would otherwise split long
        # unbreakable words over many lines, and the tall block
        # squeezes the plots.
        # (getattr: resizeEvent fires from setCentralWidget during
        # __init__, before titleLabel is assigned)
        label = getattr(self, "titleLabel", None)
        if label is None:
            return
        available = self.width() - 20
        if available <= 0:
            return
        text = label.text
        pt = 20
        label.setText(text, size=f"{pt}pt")
        label.item.setTextWidth(available)
        while pt > 8 and self._textLineCount(label.item) > 2:
            pt -= 1
            label.setText(text, size=f"{pt}pt")
            label.item.setTextWidth(available)
        self._centerTextLines(label.item)
        label.updateMin()
        # the view sized the layout to the title's (unwrapped) minimum
        # width; now that the title fits, re-apply the viewport size so
        # the layout shrinks back and the title cell is inside the view
        if self.centralWidget is not None and self.centralWidget.width() > self.width():
            self.setRange(self.range, padding=0, disableAutoPixel=False)

    @staticmethod
    def _textLineCount(textItem: QtWidgets.QGraphicsTextItem):
        block = textItem.document().begin()
        return block.layout().lineCount() if block.isValid() else 0

    @staticmethod
    def _centerTextLines(textItem: QtWidgets.QGraphicsTextItem):
        # center each (wrapped) line within the text block, so a short
        # last line does not read as left-aligned
        block = textItem.document().begin()
        while block.isValid():
            fmt = block.blockFormat()
            fmt.setAlignment(Qt.AlignHCenter)
            QtGui.QTextCursor(block).setBlockFormat(fmt)
            block = block.next()

    def _fitAxisLabels(self):
        # trend charts carry no long axis label to fit; only equalize
        # the per-file plot sizes (HistoChart overrides this to also
        # fit the test-name label on the value axis)
        if not (getattr(self, "view_list", None) and getattr(self, "pitem_list", None)):
            return
        self._settleAxis(self.pitem_list[0].getAxis("left"))

    def _settleAxis(self, axis):
        # the reference axis (carrying the values and/or label) is
        # larger than its siblings on the other plots, so the per-file
        # plots would not line up; pin the siblings to its (fixed)
        # size. The geometry only reaches its final values after a few
        # layout/render passes (the tick texts are measured during
        # drawing, and the views settle one after another), so re-run
        # until it is stable for a couple of consecutive passes.
        if not (getattr(self, "view_list", None) and getattr(self, "pitem_list", None)
                and len(self.pitem_list) > 1):
            return
        horizontal = axis.orientation in ("bottom", "top")
        size = axis.height() if horizontal else axis.width()
        # register the twins so the reference axis keeps propagating
        # its size to them after the settle chain stops (e.g. during
        # the export render)
        if isinstance(axis, AxisItemCenterLabel):
            axis.setTwinAxes([pitem.getAxis(axis.orientation)
                              for pitem in self.pitem_list
                              if pitem.getAxis(axis.orientation) is not axis])
        changed = False
        for pitem in self.pitem_list:
            other = pitem.getAxis(axis.orientation)
            if other is axis:
                continue
            cur = other.height() if horizontal else other.width()
            if abs(cur - size) > 0.5:
                if horizontal:
                    other.setHeight(size)
                else:
                    other.setWidth(size)
                changed = True
        state = ((round(size, 1),)
                 + tuple(round(v.width(), 1) for v in self.view_list)
                 + tuple(round(v.height(), 1) for v in self.view_list))
        prev = self._eqState
        self._eqState = state
        if changed or prev != state:
            self._eqStable = 0
        else:
            self._eqStable += 1
        # stop only once the geometry stayed unchanged for a couple of
        # consecutive passes
        if changed or self._eqStable < 3:
            self._eqActive = True
            self.plotlayout.update()
            QTimer.singleShot(0, self._settleStep)

    def _settleStep(self):
        # re-entry point of the settle chain (self-dispatched, so the
        # subclass fit is picked up)
        self._fitAxisLabels()

    def prepareExport(self):
        # apply the on-screen fitting (title, axis labels, equal
        # per-file plot sizes) to a chart that was never shown, so an
        # export of it matches the on-screen appearance
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        if self.width() <= 0:
            self.resize(800, 400)
        # let the layout size the views, then run the fit; the settle
        # chain needs a few event-loop passes (the axis tick texts are
        # measured during drawing)
        app.processEvents()
        self._fitTitle()
        self._fitAxisLabels()
        for i in range(30):
            app.processEvents()
            if i >= 2 and (self._eqStable >= 3 or not self._eqActive):
                break

    def showEvent(self, ev):
        super().showEvent(ev)
        self._fitTitle()
        self._fitAxisLabels()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fitTitle()
        self._fitAxisLabels()
        
    def setData(self, dataDict: dict):
        '''
        Store info and data, calculate y axis limits for plotting
        '''
        self.testInfo: dict = dataDict["TestInfo"]
        # testData  key: fid, 
        #           value: a dict with site number as key and value: testDataDict of this site
        self.testData: dict = dataDict["Data"]
        # get display limit of y axis, should be 
        # the max|min of (lim, spec, data)
        y_min_list = []
        y_max_list = []
        for fid in self.testData.keys():
            i_file = self.testInfo[fid]
            d_file = self.testData[fid]
            if len(i_file) == 0:
                # this file doesn't contain
                # current test, 
                continue
            self.test_num = i_file["TEST_NUM"]
            self.test_name = i_file["TEST_NAME"]
            y_min_list.extend([i_file["LLimit"], i_file["LSpec"]])
            y_max_list.extend([i_file["HLimit"], i_file["HSpec"]])
            for d_site in d_file.values():
                # dynamic limits
                if "dyLLimit" in d_site and len(d_site["dyLLimit"]) > 0:
                    y_min_list.append(min(d_site["dyLLimit"]))
                if "dyHLimit" in d_site and len(d_site["dyHLimit"]) > 0:
                    y_max_list.append(max(d_site["dyHLimit"]))
                y_min_list.append(d_site["Min"])
                y_max_list.append(d_site["Max"])
                # at least one site data should be valid
                self.validData |= (~np.isnan(d_site["Min"]) and 
                                   ~np.isnan(d_site["Max"]))
        # validData means the valid data exists, 
        # set the flag to True and put it in top GUI
        if not self.validData:
            return
        # add 15% padding to y lim range
        self.y_min, self.y_max = getAxisRange(y_min_list, y_max_list)
        # call draw() if valid
        self.draw()
        
    def draw(self):
        settings = ss.getSetting()
        # only files that carry the test and have data get a plot, so the
        # remaining plots stay adjacent when files are filtered out by the
        # file selection
        plottedFids = [fid for fid in sorted(self.testInfo.keys())
                       if len(self.testData.get(fid, {})) > 0 and len(self.testInfo[fid]) > 0]
        # add title
        self.titleLabel = self.plotlayout.addLabel(f"{self.test_num} {self.test_name}", row=0, col=0, 
                                 rowspan=1, colspan=max(len(plottedFids), 1),
                                 size="20pt")
        # create same number of viewboxes as file counts
        for col, fid in enumerate(plottedFids):
            isFirstPlot = len(self.view_list) == 0
            view = TrendViewBox()
            view.setFileID(fid)
            # plotitem setup; the first plot's left axis propagates
            # its size to the value-less left axes of the other plots
            # (equal graph widths)
            axisItems = {"left": AxisItemCenterLabel("left")} if isFirstPlot else None
            pitem = pg.PlotItem(viewBox=view, axisItems=axisItems)
            pitem.addLegend((0, 1), labelTextSize="12pt")
            # iterate site data and draw in a same plot item
            # if mean and median is enabled, draw them as well
            sitesData = self.testData[fid]
            infoDict = self.testInfo[fid]
            if len(sitesData) == 0 or len(infoDict) == 0:
                # skip this file if: 
                #  - test is not in this file (empty sitesData)
                #  - no data found in selected sites (test value is empty array)
                # to ensure the following operation is on valid data
                continue
            x_min_list = []
            x_max_list = []
            for site, data_per_site in sitesData.items():
                x = data_per_site["dutList"]
                y = data_per_site["dataList"]
                if len(x) == 0 or len(y) == 0:
                    # skip this site that contains 
                    # no data
                    continue
                x_min_list.append(np.nanmin(x))
                x_max_list.append(np.nanmax(x))
                dyL = data_per_site.get("dyLLimit", np.array([]))
                dyH = data_per_site.get("dyHLimit", np.array([]))
                fsymbol = settings.gen.file_symbols[fid]
                siteColor = settings.color.site_colors[site]
                # test value
                site_info = "All Site" if site == -1 else f"Site {site}"
                pdi = pg.PlotDataItem(x=x, y=y, pen=None, 
                                      symbol=fsymbol, symbolPen="k", 
                                      symbolSize=8, symbolBrush=siteColor, 
                                      name=f"{site_info}")
                pdi.scatter.opts.update(hoverable=True, 
                                        tip=f"{site_info}\nDUTIndex: {{x:.0f}}\nValue: {{y:.3g}}".format,
                                        hoverSymbol="+",
                                        hoverSize=12,
                                        hoverPen=pg.mkPen("#ff0000", width=1))
                pitem.addItem(pdi)
                # mean
                mean = data_per_site["Mean"]
                if settings.trend.show_mean and ~np.isnan(mean) and ~np.isinf(mean):
                    pitem.addLine(y=mean, pen=self.meanPen, name=f"Mean_site{site}", label="x̅ = {value:0.3f}",
                                  labelOpts={"position":0.9, "color": self.meanPen.color(), "movable": True})
                # median
                median = data_per_site["Median"]
                if settings.trend.show_median and ~np.isnan(median) and ~np.isinf(median):
                    pitem.addLine(y=median, pen=self.medianPen, name=f"Median_site{site}", label="x̃ = {value:0.3f}",
                                  labelOpts={"position":0.7, "color": self.medianPen.color(), "movable": True})
                # dynamic limits
                for (dylims, name, pen, enabled) in [(dyL, f"Dynamic LLimit {site}", self.lolimitPen, settings.trend.show_lolim), 
                                                    (dyH, f"Dynamic HLimit {site}", self.hilimitPen, settings.trend.show_hilim)]:
                    if enabled and len(dylims) > 0:
                        pitem.addItem(pg.PlotDataItem(x=x, y=dylims, pen=pen, name=name, color=pen.color()))
            # add test limits and specs
            self.addLimitsToPlot(infoDict, pitem)
            # labels and file id
            unit = infoDict["Unit"]
            if isFirstPlot:
                pitem.getAxis("left").setLabel(f"Test Value" + f" ({unit})" if unit else "")
            pitem.getAxis("bottom").setLabel(f"DUTIndex")
            if len(plottedFids) > 1:
                # only add if there are multiple files
                self.addFileLabel(view, fid)
            pitem.setClipToView(True)
            # set range and limits
            x_min, x_max = getAxisRange(x_min_list, x_max_list, 0.02)
            # view.setAutoPan()
            view.setRange(xRange=(x_min, x_max), 
                          yRange=(self.y_min, self.y_max),
                          padding=0.0)
            view.setLimits(xMin=x_min, xMax=x_max,      # avoid blank area
                           yMin=self.y_min, yMax=self.y_max,
                           minXRange=2)                 # avoid zoom too deep
            # add to layout
            self.plotlayout.addItem(pitem, row=1, col=col, rowspan=1, colspan=1)
            # link current viewbox to previous; 2nd+ plots keep a
            # value-less, label-less left axis so its width can be
            # pinned to the first plot's axis (equal graph widths)
            if not isFirstPlot:
                pitem.getAxis("left").setStyle(showValues=False)
                view.setYLink(self.view_list[0])
            # append view and plot for counting plots
            self.view_list.append(view)
            self.pitem_list.append(pitem)
            
    def addLimitsToPlot(self, infoDict: dict, pitem: pg.PlotItem, vertical: bool = False):
        settings = ss.getSetting()
        for (key, name, pen, enabled) in [("LLimit", "Low Limit", self.lolimitPen, settings.trend.show_lolim), 
                                            ("HLimit", "High Limit", self.hilimitPen, settings.trend.show_hilim), 
                                            ("LSpec", "Low Spec", self.lospecPen, settings.trend.show_lospec), 
                                            ("HSpec", "High Spec", self.hispecPen, settings.trend.show_hispec)]:
            lim = infoDict[key]
            pos = 0.8 if key.endswith("Spec") else 0.2
            anchors = [(0.5, 0), (0.5, 0)] if key.startswith("L") else [(0.5, 1), (0.5, 1)]
            if enabled and ~np.isnan(lim) and ~np.isinf(lim):
                arg = dict(x=lim) if vertical else dict(y=lim)
                labelOpts = dict(position=pos, color=pen.color(), 
                                 movable=True, anchors=anchors, rotateAxis=(1, 0))
                pitem.addLine(**arg, pen=pen, name=name, label=f"{name} = {{value:0.2f}}", labelOpts=labelOpts)


class SVBarGraphItem(pg.BarGraphItem):
    '''
    STDF Viewer customize BarGraphItem
    '''
    def __init__(self, **opts):
        super().__init__(**opts)
        self.rectDutList = []
        self.opts['tip'] = None
        self._toolTipCleared = True
        
    def setRectDutList(self, rdl: list):
        self.rectDutList = rdl
        
    def getRectDutList(self):
        return self.rectDutList
    
    def setHoverTipFunction(self, tipFunc):
        # tipFunc(arg1, arg2):
        # arg1: str, bar description
        # arg2: int, bar height/count
        #
        # the value of args are get from `tipData`
        self.opts['tip'] = tipFunc
    
    def setTipData(self, tipData: list):
        # a list of (description, height/count) 
        # using same order of bar data (x0, y0, etc.)
        self.tipData = tipData
    
    def hoverEvent(self, ev):
        hoveredRectIdx = []
        if not ev.exit:
            # found which rects contain the hover position,
            # and store their indexes
            for idx, rect in enumerate(self._rectarray.instances()):
                if rect.contains(ev.pos()):
                    hoveredRectIdx.append(idx)
        
        # Show information about hovered points in a tool tip
        vb = self.getViewBox()
        if vb is not None and self.opts['tip'] is not None and len(self.tipData) > 0:
            numHovered = len(hoveredRectIdx)
            if numHovered > 0:
                cutoff = 3
                tip = [self.opts['tip'](*self.tipData[idx])
                        for idx in hoveredRectIdx[:cutoff]]
                if numHovered > cutoff:
                    tip.append('({} others...)'.format(numHovered - cutoff))
                vb.setToolTip('\n\n'.join(tip))
                self._toolTipCleared = False
            elif not self._toolTipCleared:
                vb.setToolTip("")
                self._toolTipCleared = True


class HistoChart(TrendChart):
    def __init__(self):
        super().__init__()
        self.sigmaPen = pg.mkPen(cosmetic=True, width=3, color=(100, 100, 100))
        self.sigmaPen.setStyle(Qt.PenStyle.DashDotLine)
        self.gaussPen = pg.mkPen(cosmetic=True, width=4.5, color=(255, 0, 0))
        self.gaussPen.setStyle(Qt.PenStyle.DashLine)
        
    def draw(self):
        settings = ss.getSetting()
        isVertical = settings.gen.vert_bar

        # only files that carry the test and have data get a plot, so the
        # remaining plots stay adjacent when files are filtered out by the
        # file selection
        plottedFids = [fid for fid in sorted(self.testInfo.keys())
                       if len(self.testData.get(fid, {})) > 0 and len(self.testInfo[fid]) > 0]
        # add title
        self.titleLabel = self.plotlayout.addLabel(f"{self.test_num} {self.test_name}", row=0, col=0, 
                                 rowspan=1, colspan=1 if isVertical else max(len(plottedFids), 1),
                                 size="20pt")
        # create same number of viewboxes as file counts
        for index, fid in enumerate(plottedFids):
            isFirstPlot = len(self.view_list) == 0
            view = SVBarViewBox()
            view.setFileID(fid)
            # plotitem setup; the value axis keeps its (wrapped) label
            # lines centered across pyqtgraph's label rebuilds
            valueAxis = "bottom" if isVertical else "left"
            pitem = pg.PlotItem(viewBox=view,
                                axisItems={valueAxis: AxisItemCenterLabel(valueAxis)})
            pitem.addLegend((0, 1), labelTextSize="12pt")
            # iterate site data and draw in a same plot item
            # if mean and median is enabled, draw them as well
            sitesData = self.testData[fid]
            infoDict = self.testInfo[fid]
            if len(sitesData) == 0 or len(infoDict) == 0:
                # skip this file if: 
                #  - test is not in this file (empty sitesData)
                #  - no data found in selected sites (test value is empty array)
                # to ensure the following operation is on valid data
                continue
            bar_base = 0
            # track bin_width of all sites
            bin_width_list = []
            # xaxis tick labels
            ticks = []
            for site, data_per_site in sitesData.items():
                x = data_per_site["dutList"]
                y = data_per_site["dataList"]
                if len(x) == 0 or len(y) == 0:
                    # skip this site that contains 
                    # no data
                    continue
                siteColor = settings.color.site_colors[site]
                # calculate bin edges and histo counts                
                (hist, 
                 edges, 
                 bin_width, 
                 rectDutList, 
                 tipData) = prepareHistoData(x, y, bar_base)
                bin_width_list.append(bin_width)
                site_info = "All Site" if site == -1 else f"Site {site}"
                # show bars if enabled
                if settings.histo.show_histobars:
                    if isVertical:
                        barArg = dict(y0=bar_base, x0=edges, height=hist, width=bin_width)
                    else:
                        barArg = dict(x0=bar_base, y0=edges, width=hist, height=bin_width)
                    item = SVBarGraphItem(**barArg, brush=siteColor, name=site_info)
                    item.setRectDutList(rectDutList)
                    item.setTipData(tipData)
                    item.setHoverTipFunction("Range: {}\nDUT Count: {}".format)
                    pitem.addItem(item)
                # set the bar base of histogram of next site
                inc = 1.2 * hist.max()
                ticks.append((bar_base + 0.5 * inc, site_info))
                # add lines
                lines = HistoLineGroup(bar_base, inc, isVertical)
                mean = data_per_site["Mean"]
                median = data_per_site["Median"]
                stddev = data_per_site["SDev"]
                # use different anchor to avoid text overlap
                if isVertical:
                    meanAnc, medianAnc = ((1, 0), (0, 0)) if mean < median else ((0, 0), (1, 0))
                    negSigAnc, posSigAnc = (1, 0), (0, 0)
                else:
                    meanAnc, medianAnc = ((1, 0), (1, 1)) if mean < median else ((1, 1), (1, 0))
                    negSigAnc, posSigAnc = (1, 0), (1, 1)
                # mean
                if settings.histo.show_mean and ~np.isnan(mean) and ~np.isinf(mean):
                    lines.addLine(mean, self.meanPen, f"x̅ = {settings.getFloatFormat()}" % mean, meanAnc)
                # median
                if settings.histo.show_median and ~np.isnan(median) and ~np.isinf(median):
                    lines.addLine(median, self.medianPen, f"x̃ = {settings.getFloatFormat()}" % median, medianAnc)
                if stddev != 0 and ~np.isnan(stddev) and ~np.isinf(stddev):
                    # gaussian fit
                    if settings.histo.show_gaussfit:
                        gauss_x = np.linspace(mean - stddev * 10, mean + stddev * 10, 1000)
                        gauss_y = max(hist) * np.exp( -0.5 * (gauss_x - mean)**2 / stddev**2 )
                        if not isVertical:
                            gauss_x, gauss_y = gauss_y, gauss_x
                        pitem.plot(x=gauss_x, y=gauss_y, pen=self.gaussPen)
                    # sigma lines
                    sigmaList = settings.histo.get_sigma_list()
                    if len(sigmaList) > 0:
                        for n in sigmaList:
                            if n == 0: continue
                            lines.addLine(mean-n*stddev, self.sigmaPen, f"-{'' if n == 1 else n}σ", negSigAnc)
                            lines.addLine(mean+n*stddev, self.sigmaPen, f"{''  if n == 1 else n}σ", posSigAnc)
                view.addItem(lines)
                # update bar base for other sites
                bar_base += inc
            # add test limits and specs
            self.addLimitsToPlot(infoDict, pitem, isVertical)
            
            if len(plottedFids) > 1:
                # only add if there are multiple files
                self.addFileLabel(view, fid)
            # set min range to avoid zoom too much
            minZoomRange = 4 * min(bin_width_list)
            if isVertical:
                layoutArg = dict(row=index + 1, col=0, rowspan=1, colspan=1)
                rangeArg = dict(yRange=(0, bar_base), xRange=(self.y_min, self.y_max))
                limitArg = dict(yMin=0, yMax=bar_base,
                                xMin=self.y_min, xMax=self.y_max,
                                minXRange=minZoomRange, maxYRange=bar_base)
                tickAxis = "left"
                linkAttr = "setXLink"
            else:
                layoutArg = dict(row=1, col=index, rowspan=1, colspan=1)
                rangeArg = dict(xRange=(0, bar_base), yRange=(self.y_min, self.y_max))
                limitArg = dict(xMin=0, xMax=bar_base,
                                yMin=self.y_min, yMax=self.y_max,
                                minYRange=minZoomRange, maxXRange=bar_base)
                tickAxis = "bottom"
                valueAxis = "left"
                linkAttr = "setYLink"
            
            view.setRange(**rangeArg, padding=0.0)
            view.setLimits(**limitArg)
            # add to layout
            self.plotlayout.addItem(pitem, **layoutArg)
            # link current viewbox to previous, 
            # show axis but hide value 2nd+ plots
            # labels and file id
            unit = infoDict["Unit"]
            pitem.getAxis(tickAxis).setTicks([ticks])
            if isFirstPlot and not isVertical:
                # horizontal mode, add axis label to first plot
                pitem.getAxis(valueAxis).setLabel(self.test_name + f" ({unit})" if unit else "")
            else:
                pitem.getAxis(valueAxis).setStyle(showValues=False)
            if not isFirstPlot:
                view.__getattribute__(linkAttr)(self.view_list[0])
            # append view for counting plots
            self.view_list.append(view)
            self.pitem_list.append(pitem)
        
        # vertical mode, show axis of last plot, loop ends
        if isVertical:
            pitem.getAxis(valueAxis).setStyle(showValues=True)
            pitem.getAxis(valueAxis).setLabel(self.test_name + f" ({unit})" if unit else "")

    def _fitAxisLabels(self):
        # the value axis label carries the test name; rotated 90 deg on
        # the left axis (horizontal bars) it runs along the plot
        # height, on the bottom axis (vertical bars) along the plot
        # width. Shrink the font (down to a floor) and split the text
        # over at most two lines so the label is not cropped by the
        # window edge, without losing any information
        # (getattr: resizeEvent fires from setCentralWidget during
        # __init__, before the lists are assigned)
        if not getattr(self, "view_list", None) or not getattr(self, "pitem_list", None):
            return
        isVertical = ss.getSetting().gen.vert_bar
        if isVertical:
            axis = self.pitem_list[-1].getAxis("bottom")
            maxLen = self.view_list[-1].width()
        else:
            axis = self.pitem_list[0].getAxis("left")
            maxLen = self.view_list[0].height()
        self._fitAxisLabel(axis, maxLen)
        self._settleAxis(axis)

    @staticmethod
    def _fitAxisLabel(axis, maxLen):
        label = axis.label
        if label is None or not axis.labelText or maxLen <= 0:
            return
        # restart from the default font size (a larger plot may fit
        # the label again)
        axis.labelStyle.pop("font-size", None)
        axis.setLabel(axis.labelText, **axis.labelStyle)
        # wrap at the plot dimension so no line is cropped, then shrink
        # the font (down to a floor) until the label needs at most two
        # lines
        label.setTextWidth(maxLen)
        pt = label.font().pointSize()
        if pt <= 0:
            pt = 9
        while pt > 6 and TrendChart._textLineCount(label) > 2:
            pt -= 1
            axis.setLabel(axis.labelText, **{**axis.labelStyle, "font-size": f"{pt}pt"})
            label.setTextWidth(maxLen)
        # center the lines on the axis (the last line is usually shorter)
        TrendChart._centerTextLines(label)


class AxisItemCenterLabel(pg.AxisItem):
    """AxisItem whose wrapped label lines stay centered (pyqtgraph
    rebuilds the label HTML on every range change, which resets the
    block alignment), and whose size is propagated to its twin axes so
    a row/column of plots stays aligned even when this axis resizes
    after the layout has settled (the tick texts are measured during
    drawing, including during the export render)."""

    def __init__(self, *args, **kwargs):
        # must exist before super().__init__: the base constructor
        # already triggers a size update
        self._twin_axes = []
        super().__init__(*args, **kwargs)

    def setTwinAxes(self, axes):
        self._twin_axes = list(axes)

    def _updateLabel(self):
        super()._updateLabel()
        if self.labelText:
            TrendChart._centerTextLines(self.label)

    def _updateWidth(self):
        super()._updateWidth()
        self._syncTwinSize()

    def _updateHeight(self):
        super()._updateHeight()
        self._syncTwinSize()

    def _syncTwinSize(self):
        horizontal = self.orientation in ("bottom", "top")
        size = self.height() if horizontal else self.width()
        for other in self._twin_axes:
            cur = other.height() if horizontal else other.width()
            if abs(cur - size) > 0.5:
                if horizontal:
                    other.setHeight(size)
                else:
                    other.setWidth(size)


class AxisItemRotText(pg.AxisItem):
    def setTicksAngle(self, angleInDeg: float):
        '''
        left/right axis: angle is between x- and text, e.g. 0 deg means perpendicular to y axis
        top/bottom axis: angle is between x+ and text, e.g. 0 deg means parallel to x axis
        '''
        self._angle = angleInDeg % 90
        self.sinA = np.fabs(np.sin(np.deg2rad(self._angle)))
        self.cosA = np.fabs(np.cos(np.deg2rad(self._angle)))
        # prevent label being hidden, 
        # first tick text may hidden if set too small
        self.setStyle(hideOverlappingLabels=100)
    
    def drawPicture(self, p: QtGui.QPainter, axisSpec, tickSpecs, textSpecs: list[tuple[QRectF, int, str]]):
        p.setRenderHint(p.RenderHint.Antialiasing, False)
        p.setRenderHint(p.RenderHint.TextAntialiasing, True)

        ## draw long line along axis
        pen, p1, p2 = axisSpec
        p.setPen(pen)
        p.drawLine(p1, p2)

        ## draw ticks
        for pen, p1, p2 in tickSpecs:
            p.setPen(pen)
            p.drawLine(p1, p2)

        # Draw all text
        if self.style['tickFont'] is not None:
            p.setFont(self.style['tickFont'])
        p.setPen(self.textPen())
        
        # optimized from https://github.com/pyqtgraph/pyqtgraph/issues/322#issuecomment-503541303
        max_width = 0
        max_height = 0
        
        # STDF Viewer will only rotate texts in left and bottom axis
        if self.orientation == 'bottom':
            # rect left align to tick position
            _ = [rect.setLeft(rect.left() + rect.width() / 2) for (rect, _, _) in textSpecs]

        for rect, flags, text in textSpecs:
            p.save()  # save the painter state

            if self.orientation == 'left':
                # center of right side
                rotOrigin = QPointF(rect.right(), rect.center().y())
            elif self.orientation == 'bottom':
                rotOrigin = rect.topLeft()
                # unset default align center and apply align left
                flags = (flags & ~Qt.AlignmentFlag.AlignHCenter) | Qt.AlignmentFlag.AlignLeft
            else:
                rotOrigin = rect.center()
            
            p.translate(rotOrigin)   # move coordinate system to center of text rect
            p.rotate(self._angle)  # rotate text
            p.translate(-rotOrigin)  # revert coordinate system

            new_w = np.ceil(self.cosA * rect.width() + self.sinA * rect.height())
            new_h = np.ceil(self.sinA * rect.width() + self.cosA * rect.height())

            p.drawText(rect, flags, text)
            p.restore()  # restore the painter state
            max_width = max(new_w, max_width)
            max_height = max(new_h, max_height)

        #  Adjust the width or height
        if self.orientation in ['left', 'right']:
            self.textWidth = max_width
            # not sure why ticks will be hidden if enabled,
            # but it doesn't matter, original width will always
            # larger than rotated, visually: more spaces.
            # self._updateWidth()
        else:
            self.textHeight = max_height * 1.8
            self._updateHeight()


class BinChartGenerator:
    def __init__(self):
        self.validData = False
        self.binData = {}
        self.titleSuffix = ""
        
        settings = ss.getSetting()
        self.isVertical = settings.gen.vert_bar
        self.hbinColor = settings.color.hbin_colors
        self.sbinColor = settings.color.sbin_colors
        
    def setBinData(self, binData: dict):
        if not all([k in binData for k in ["HS", 
                                           "HBIN", "SBIN", 
                                           "HBIN_Ticks", "SBIN_Ticks"]]):
            return
        
        # set validData to False when the selected files contain no bin data at all
        self.validData = bool(any(binData["HBIN"].values()) or any(binData["SBIN"].values()))
        self.binData = binData
        head, site = binData["HS"]
        self.titleSuffix = f" - Head {head} - " + (f"All Site" if site == -1 else f"Site {site}")
        
    def getWindowsHeightResizeRatio(vb: pg.ViewBox, axis: AxisItemRotText) -> float:
        # get pixel height of tick label
        labelHeight = QtGui.QFontMetricsF(axis.font()).height()
        # get pixel spacing between ticks
        pixPos = list(map(
            lambda y: vb.mapViewToDevice(QPointF(0, y)).y(), 
            [-1, 0]))
        tickHeight = abs(pixPos[1] - pixPos[0])
        # theta is the angle between y+/x+ and label text
        if axis.orientation in ['left', 'right']:
            # _angle is between x- and label text
            theta = np.deg2rad(90 - axis._angle)
        else:
            # _angle is between x+ and label text
            theta = np.deg2rad(axis._angle)
        # get minmum tick height that won't cause overlap
        # x2 for extra padding
        minTickHeight = 2 * labelHeight / np.sin(theta)
        if minTickHeight > tickHeight and tickHeight != 0 and np.isfinite(minTickHeight):
            # overlap occurred
            return minTickHeight / tickHeight
        else:
            return 1.0
    
    def genGraphicView(self, isHBIN: bool):
        gvm = GraphicViewWithMenu(800, 300)
        
        binType = "HBIN" if isHBIN else "SBIN"
        hsbin = self.binData[binType]
        binTicks = self.binData[binType+"_Ticks"]
        num_files = len(hsbin)
        if isHBIN:
            binColorDict = self.hbinColor
            binTypeName = "Hardware Bin"
        else:
            binColorDict = self.sbinColor
            binTypeName = "Software Bin"
        # add title
        gvm.plotlayout.addLabel(f"{binTypeName}{self.titleSuffix}", 
                                row=0, col=0, 
                                rowspan=1, 
                                colspan=1 if self.isVertical else max(num_files, 1), 
                                size="20pt")
        if num_files == 0:
            return gvm
        
        # vertical mode: one row per file, tick axis on the bottom
        # horizontal mode: one column per file, tick axis on the left
        tickAxis = "bottom" if self.isVertical else "left"
        valueAxis = "left" if self.isVertical else "bottom"
        # iterate thru all files
        for index, fid in enumerate(sorted(hsbin.keys())):
            isFirstPlot = len(gvm.view_list) == 0
            isLastPlot = index == num_files - 1
            view_bin = BinViewBox()
            view_bin.setFileID(fid)
            # in horizontal mode, invert y axis to put Bin0 at top
            view_bin.invertY(not self.isVertical)
            binStats = hsbin[fid]
            # get data for barGraph
            numList = sorted(binTicks.keys())
            cntList = np.array([binStats.get(n, 0) for n in numList])
            colorList = [binColorDict[n] for n in numList]
            # draw bars, use `ind` instead of `bin_num`
            tickInd = np.arange(len(numList))
            binWidth = 0.8
            rectList = prepareBinRectList(tickInd, cntList,
                                          binWidth, isHBIN, 
                                          numList, not self.isVertical)
            # show name (tick), bin number and count in hover tip
            ticks = [[binTicks[n] for n in numList]]
            tipData = [(f"{name[1]}\nBin: {n}", cnt) 
                        for (name, n, cnt) 
                        in zip(ticks[0], numList, cntList)]
            cnt_max = max(cntList) * 1.15
            ind_max = len(numList)
            if self.isVertical:
                barArg = dict(y0=0, x=tickInd, height=cntList, width=binWidth)
                layoutArg = dict(row=index + 1, col=0, rowspan=1, colspan=1)
                rangeArg = dict(yRange=(0, cnt_max), xRange=(-1, ind_max))
                limitArg = dict(yMin=0, yMax=cnt_max, 
                                xMin=-1, xMax=ind_max, 
                                minXRange=min(4, ind_max+1), minYRange=min(3, cnt_max))
                linkAttr = "setXLink"
            else:
                barArg = dict(x0=0, y=tickInd, width=cntList, height=binWidth)
                layoutArg = dict(row=1, col=index, rowspan=1, colspan=1)
                rangeArg = dict(xRange=(0, cnt_max), yRange=(-1, ind_max))
                limitArg = dict(xMin=0, xMax=cnt_max, 
                                yMin=-1, yMax=ind_max, 
                                minYRange=min(4, ind_max+1), minXRange=min(3, cnt_max))
                linkAttr = "setYLink"
            bar = SVBarGraphItem(**barArg, brushes=colorList)
            bar.setRectDutList(rectList)
            bar.setTipData(tipData)
            bar.setHoverTipFunction("Name: {}\nDUT Count: {}".format)
            pitem = pg.PlotItem(viewBox=view_bin, axisItems={tickAxis: AxisItemRotText(tickAxis)})
            pitem.addItem(bar)
            # set ticks
            pitem.getAxis(tickAxis).setTicksAngle(30)
            pitem.getAxis(tickAxis).setTicks(ticks)
            pitem.getAxis(valueAxis).setLabel(f"{binType} Count" 
                                                if num_files == 1 
                                                else f"{binType} Count in File {fid}")
            # set visible range
            view_bin.setRange(**rangeArg, padding=0.0)
            view_bin.setLimits(**limitArg)
            # add them to the same row
            gvm.plotlayout.addItem(pitem, **layoutArg)
            if isFirstPlot and not self.isVertical:
                pitem.getAxis(tickAxis).show()
            else:
                pitem.getAxis(tickAxis).hide()
            if not isFirstPlot:
                view_bin.__getattribute__(linkAttr)(gvm.view_list[0])
            # this list is for storing all
            # view boxes from HBIN/SBIN plot
            gvm.view_list.append(view_bin)
            if isLastPlot:
                if self.isVertical:
                    # vertical mode, show axis of last plot
                    pitem.getAxis(tickAxis).show()
                else:
                    # horizontal mode, axis tick might be overlapping
                    # resize plot if necessary.
                    # any viewbox and axis can be used as arg, because y linked
                    ratio = BinChartGenerator.getWindowsHeightResizeRatio(
                        gvm.view_list[0],
                        pitem.getAxis(tickAxis))
                    if ratio > 1.0:
                        gvm.setMinimumHeight(int(ratio * gvm.minimumHeight()))
        return gvm


class WaferBlock(pg.ItemSample):
    '''
    Used for changing square sizes in legends
    '''
    def paint(self, p, *args):
        opts = self.item.opts

        visible = self.item.isVisible()
        if not visible:
            icon = getGraphIcon("invisibleEye")
            p.drawPixmap(QPoint(1, 1), icon.pixmap(18, 18))
            return

        symbol = opts.get('symbol', None)
        if symbol is not None:
            p.translate(10, 15)
            drawSymbol(p, symbol, 20, fn.mkPen(opts['pen']),
                       fn.mkBrush(opts['brush']))
    

class WaferMap(GraphicViewWithMenu):
    def __init__(self):
        super().__init__(600, 500)
        self.validData = False
        
    def setWaferData(self, waferData: dict):
        if len(waferData) == 0 or len(waferData["Statistic"]) == 0:
            return
        
        settings = ss.getSetting()
        self.validData = True
        waferInd, fid = waferData["ID"]
        waferView = WaferViewBox()
        waferView.setWaferIndex(waferInd)
        waferView.setFileID(fid)
        pitem = pg.PlotItem(viewBox=waferView)
        # put legend in another view
        view_legend = pg.ViewBox()
        pitem_legend = pg.PlotItem(viewBox=view_legend, enableMenu=False)
        pitem_legend.getAxis("left").hide()
        pitem_legend.getAxis("bottom").hide()
        legend = pitem_legend.addLegend(offset=(10, 10), 
                                        verSpacing=5, 
                                        labelTextSize="15pt")
        xyData = waferData["Data"]
        stackColorMap = pg.ColorMap(pos=None, color=["#00EE00", "#EEEE00", "#EE0000"])
        sortedKeys = sorted(xyData.keys())
        
        for num in sortedKeys:
            xyDict = xyData[num]
            # for stack map, num = fail counts
            # for wafer map, num = sbin number
            if waferInd == -1:
                color = stackColorMap.mapToQColor(num/sortedKeys[-1])
                tipFunc = f"XY: ({{x:.0f}}, {{y:.0f}})\nFail Count: {num}".format
                legendString = f"Fail Count: {num}"
            else:
                color = settings.color.sbin_colors[num]
                (sbinName, sbinCnt, percent) = waferData["Statistic"][num]
                tipFunc = f"XY: ({{x:.0f}}, {{y:.0f}})\nSBIN {num}\nBin Name: {sbinName}".format
                legendString = f"SBIN {num} - {sbinName}\n[{sbinCnt} - {percent:.1f}%]"
            
            spi = pg.ScatterPlotItem(
                symbol="s",
                pen=None,
                size=0.95,
                pxMode=False,
                hoverable=True,
                hoverPen=pg.mkPen('r', width=4),
                hoverSize=1,
                tip=tipFunc,
                name=legendString)
            spi.addPoints(x=xyDict["x"], y=xyDict["y"], brush=color)
            pitem.addItem(spi)
            legend.addItem(WaferBlock(spi), spi.name())
        
        (ratio, die_size, invertX, invertY, waferID, sites) = waferData["Info"]
        x_max, x_min, y_max, y_min = waferData["Bounds"]
        waferView.setLimits(xMin=x_min-50, xMax=x_max+50, 
                            yMin=y_min-50, yMax=y_max+50, 
                            maxXRange=(x_max-x_min+100), 
                            maxYRange=(y_max-y_min+100),
                            minXRange=2, minYRange=2)
        waferView.setRange(xRange=(x_min-5, x_max+5), 
                            yRange=(y_min-5, y_max+5),
                            disableAutoRange=False)
        waferView.setAspectLocked(lock=True, ratio=ratio)
        
        if invertX:
            waferView.invertX(True)
        if invertY:
            waferView.invertY(True)
        view_legend.autoRange()
        # title
        site_info = "All Site" if -1 in sites else f"Site {','.join(map(str, sites))}"
        self.plotlayout.addLabel(f"{waferID} - {site_info}", row=0, col=0, 
                                 rowspan=1, colspan=2, size="20pt")
        # die size
        if die_size:
            dieSizeText = pg.LabelItem(die_size, size="12pt", color="#000000", anchor=(0, 0))
            dieSizeText.setParentItem(pitem)
            dieSizeText.anchor(itemPos=(0, 0), parentPos=(0, 0), offset=(30, 30))
            
        # add map and axis
        self.plotlayout.addItem(pitem, row=1, col=0, rowspan=1, colspan=2)
        # add legend
        self.plotlayout.addItem(pitem_legend, row=1, col=2, rowspan=1, colspan=1)
        self.view_list.append(waferView)


__all__ = ["TrendChart", 
           "HistoChart", 
           "BinChartGenerator",
           "WaferMap"
           ]