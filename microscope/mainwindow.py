import importlib.resources

# Qt5 imports
import PyQt5.uic
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import QSettings, pyqtSlot
import pyqtgraph as pg

# User code imports
from . import plotwindow
from . import subscriber
from .dialogs import AboutDialog, HelpDialog
from .channel_group import ChannelGroup


def find_resource(filename: str) -> str:
    package_name = "microscope"
    return str(importlib.resources.files(package_name).joinpath(filename))


class MainWindow(QtWidgets.QMainWindow):
    channelSubscribed = QtCore.pyqtSignal(int)
    channelUnsubscribed = QtCore.pyqtSignal(int)
    stopSubscriber = QtCore.pyqtSignal()

    def __init__(self, settings: QSettings, title: str, isTDM: bool, channel_groups: list[ChannelGroup] | None, endpoint: str) -> None:
        self.settings = settings
        self.isTDM = isTDM
        self.channel_groups: list[ChannelGroup] = []
        self.channel_index: dict[int, int] = {}
        self.channel_number: dict[int, int] = {}

        fallback_groups = channel_groups or [ChannelGroup(0, 8)]
        self.set_channel_groups(fallback_groups)

        pg.setConfigOption("background", "w")
        pg.setConfigOption("foreground", "k")
        pg.setConfigOptions(antialias=True)

        parent = None
        QtWidgets.QMainWindow.__init__(self, parent)
        icon = QtGui.QIcon(find_resource("ui/microscope.png"))
        self.setWindowIcon(icon)
        PyQt5.uic.loadUi(find_resource("ui/microscope.ui"), self)
        self.setWindowTitle(title)
        self.title = title
        self.actionAbout.triggered.connect(self.showAbout)
        self.actionPlot_tips.triggered.connect(self.showPlotTips)

        self.statusLabel1 = QtWidgets.QLabel("")
        ss = "QLabel {{ color : black; size : 9}}"
        self.statusLabel1.setStyleSheet(ss)
        sb = self.statusBar()
        if sb is not None:
            sb.addWidget(self.statusLabel1)

        self.subscribedChannels: set[int] = set()
        self.zmqthread = QtCore.QThread()
        self.zmqsubscriber = subscriber.ZMQSubscriber(endpoint)
        self.zmqsubscriber.moveToThread(self.zmqthread)
        self.zmqthread.started.connect(self.zmqsubscriber.data_monitor_loop)
        QtCore.QTimer.singleShot(0, self.zmqthread.start)

        self.channelSubscribed.connect(self.zmqsubscriber.subscribe)
        self.channelUnsubscribed.connect(self.zmqsubscriber.unsubscribe)
        self.stopSubscriber.connect(self.zmqsubscriber.stop)
        self.zmqsubscriber.finished.connect(self.zmqthread.quit)
        self.zmqsubscriber.channelGroupsChanged.connect(self.onChannelGroupsChanged)

        self.plotWindows: dict[tuple[int, int], plotwindow.PlotWindow] = {}
        self.addPlotWindow()
        self.addPlotsButton.clicked.connect(self.addPlotWindow)

    @pyqtSlot()
    def showAbout(self) -> None:
        dialog = AboutDialog(self)
        dialog.show()

    @pyqtSlot()
    def showPlotTips(self) -> None:
        dialog = HelpDialog(self)
        dialog.show()

    @pyqtSlot()
    def addPlotWindow(self) -> None:
        if len(self.plotWindows) >= 4:
            return
        pw = plotwindow.PlotWindow(self, self.channel_groups, isTDM=self.isTDM)
        self.zmqsubscriber.pulserecord.connect(pw.updateReceived)
        pw.updateSubscriptions.connect(self.updateSubscriptions)
        for location in ((0, 0), (0, 1), (1, 0), (1, 1)):
            if location not in self.plotWindows:
                self.plotWindows[location] = pw
                r, c = location
                self.frame.layout().addWidget(pw, r, c)
                pw.closed.connect(self.removePlotWindow)
                if len(self.plotWindows) >= 4:
                    self.addPlotsButton.setDisabled(True)
                return

    @pyqtSlot()
    def removePlotWindow(self) -> None:
        sender = self.sender()
        for location in ((0, 0), (0, 1), (1, 0), (1, 1)):
            if self.plotWindows.get(location, None) == sender:
                del self.plotWindows[location]
                self.addPlotsButton.setEnabled(True)

    @pyqtSlot()
    def updateSubscriptions(self) -> None:
        newSubscriptions: set[int] = set()
        for pw in self.plotWindows.values():
            newSubscriptions.update(pw.idx2trace.keys())

        for chanidx in self.subscribedChannels.difference(newSubscriptions):
            self.channelUnsubscribed.emit(chanidx)
        for chanidx in newSubscriptions.difference(self.subscribedChannels):
            self.channelSubscribed.emit(chanidx)
        self.subscribedChannels = newSubscriptions

    def set_channel_groups(self, cgs: list[ChannelGroup]) -> None:
        self.channel_groups = cgs
        self.channel_index = {}
        self.channel_number = {}
        i = 0
        for cg in cgs:
            for j in range(cg.nChan):
                self.channel_index[j + cg.firstChan] = i
                self.channel_number[i] = j + cg.firstChan
                i += 1

    @pyqtSlot(list)
    def onChannelGroupsChanged(self, raw_groups: list[dict[str, int]]) -> None:
        new_groups = [ChannelGroup(g["Firstchan"], g["Nchan"]) for g in raw_groups]
        if not new_groups or new_groups == self.channel_groups:
            return
        self.set_channel_groups(new_groups)
        for pw in self.plotWindows.values():
            pw.applyChannelGroups(new_groups)  # rebuilds spinners/quick-select & restores valid picks
        self.updateSubscriptions()

    @pyqtSlot()
    def closeEvent(self, a0: QtGui.QCloseEvent | None) -> None:
        """Cleanly close the zmqlistener and block certain signals in the
        trigger config widget."""
        if self.zmqthread.isRunning():
            self.stopSubscriber.emit()
            self.zmqthread.quit()
            self.zmqthread.wait()

        windows = [v for v in self.plotWindows.values() if v is not None]
        for pw in windows:
            pw.close()
        if a0 is not None:
            a0.accept()
