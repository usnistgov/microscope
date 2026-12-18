# Qt5 imports
from PyQt5 import QtCore
from PyQt5.QtCore import pyqtSignal, pyqtSlot

# Non-Qt imports
import json
import pyarrow as pa
import zmq

from .dastardrecord import DastardRecord


class ZMQSubscriber(QtCore.QObject):
    """Code suggested by https://wiki.python.org/moin/PyQt/Writing%20a%20client%20for%20a%20zeromq%20service"""

    pulserecord = pyqtSignal(DastardRecord)
    channelGroupsChanged = pyqtSignal(list)  # list[dict[str, int]]
    finished = pyqtSignal()

    def __init__(self, zmqEndpoint: str, signed_channels: set[int] | None = None) -> None:
        super().__init__()

        # Socket to talk to server
        context = zmq.Context()
        self.socket = context.socket(zmq.SUB)

        # Connect to the given ZMQ endpoint. If it can't, try tcp://localhost:5505 as a best guess
        try:
            self.connect(zmqEndpoint=zmqEndpoint)
        except zmq.ZMQError:
            self.connect(zmqEndpoint="tcp://localhost:5505")

        self.subscribed_channels: set[int] = set()
        self.signed_channels: set[int] = set(signed_channels or ())

        self._last_channel_groups: list[dict[str, int]] = []
        self.quit_once = False
        self.running = False

    def connect(self, zmqEndpoint: str):
        self.endpoint = zmqEndpoint
        self.socket.connect(self.endpoint)
        self.socket.setsockopt(zmq.SUBSCRIBE, b"")
        print(f"Collecting updates from dastard at {self.endpoint}")

    @pyqtSlot(int)
    def subscribe(self, channum: int) -> None:
        self.subscribed_channels.add(channum)

    @pyqtSlot(int)
    def unsubscribe(self, channum: int) -> None:
        self.subscribed_channels.discard(channum)

    @pyqtSlot(set)
    def set_subscribed_channels(self, channels: set[int]) -> None:
        self.subscribed_channels = set(channels)

    @pyqtSlot(set)
    def set_signed_channels(self, channels: set[int]) -> None:
        self.signed_channels = set(channels)

    @pyqtSlot()
    def stop(self) -> None:
        self.running = False

    @staticmethod
    def _parse_message(parts: list[bytes]) -> tuple[dict, list[pa.RecordBatch]]:
        if len(parts) != 2:
            raise ValueError(f"Expected 2 ZMQ frames, got {len(parts)}")

        frame0, frame1 = parts
        try:
            meta = json.loads(frame0.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"Frame 0 is not UTF-8 ({exc}); "
                f"len0={len(frame0)} hex0={frame0[:24].hex(' ')} | "
                f"len1={len(frame1)} hex1={frame1[:24].hex(' ')}"
            ) from exc
        if not isinstance(meta, dict):
            raise ValueError(f"Frame 0 JSON must be an object, got {type(meta).__name__}")

        if len(frame1) == 0:
            return meta, []

        with pa.ipc.open_stream(pa.BufferReader(frame1)) as reader:
            batches = list(reader)
        return meta, batches

    def _handle_next_message(self) -> None:
        msg = self.socket.recv_multipart()
        meta, batches = self._parse_message(msg)
        groups = meta.get("channel_groups") or []
        if groups != self._last_channel_groups:
            self._last_channel_groups = list(groups)
            self.channelGroupsChanged.emit(self._last_channel_groups)

        if not self.subscribed_channels:
            return

        for batch in batches:
            if batch.num_rows == 0:
                continue
            records = DastardRecord.fromArrow(
                meta,
                batch,
                subscribed_channels=self.subscribed_channels,
                signed_channels=self.signed_channels,
            )
            for record in records:
                self.pulserecord.emit(record)

    @pyqtSlot()
    def data_monitor_loop(self) -> None:
        if self.quit_once:
            raise ValueError("Cannot run a ZMQSubscriber.data_monitor_loop more than once!")
        self.running = True
        try:
            while self.running:
                # Pump queued slot calls (subscribe/unsubscribe/stop) on zmqthread
                QtCore.QCoreApplication.processEvents()
                if not self.running:
                    break
                # Check socket for events, with 100 ms timeout (so this loop and
                # its thread can end quickly when self.running set to False)
                if self.socket.poll(100) == 0:
                    continue

                try:
                    self._handle_next_message()
                except Exception as exc:
                    print(f"Error decoding ZMQ message: {exc}")
                    continue

        finally:
            self.socket.close(linger=0)
            self.quit_once = True
            self.finished.emit()
            print("ZMQSubscriber quit cleanly")
