# Qt5 imports
from PyQt5 import QtCore

# Non-Qt imports
import json
import pyarrow as pa
import zmq

from .dastardrecord import DastardRecord


class ZMQSubscriber(QtCore.QObject):
    """Code suggested by https://wiki.python.org/moin/PyQt/Writing%20a%20client%20for%20a%20zeromq%20service"""

    pulserecord = QtCore.pyqtSignal(DastardRecord)

    def __init__(self, host: str, port: str | int) -> None:
        super().__init__()

        # Socket to talk to server
        context = zmq.Context()
        self.socket = context.socket(zmq.SUB)

        self.host = host
        self.baseport = port
        # TODO Connect to ipc instead, optionally
        self.address = f"tcp://{self.host}:{self.baseport}"
        self.socket.connect(self.address)
        self.socket.setsockopt(zmq.SUBSCRIBE, b"")
        print(f"Collecting updates from dastard at {self.address}")
        self.subscribed_channels: set[int] = set()

        self.quit_once = False
        self.running = False

    def subscribe(self, channum: int) -> None:
        self.subscribed_channels.add(channum)

    def unsubscribe(self, channum: int) -> None:
        self.subscribed_channels.discard(channum)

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

    def data_monitor_loop(self) -> None:
        if self.quit_once:
            raise ValueError("Cannot run a ZMQSubscriber.data_monitor_loop more than once!")
        self.running = True
        while self.running:
            # Check socket for events, with 100 ms timeout (so this loop and
            # its thread can end quickly when self.running set to False)
            if self.socket.poll(100) == 0:
                continue

            msg = self.socket.recv_multipart()
            try:
                meta, batches = self._parse_message(msg)
            except Exception as exc:
                print(f"Error decoding ZMQ message: {exc}")
                continue

            for batch in batches:
                if len(batch) == 0:
                    continue
                records = DastardRecord.fromArrow(meta, batch, subscribed_channels=self.subscribed_channels)
                for record in records:
                    self.pulserecord.emit(record)

        self.socket.close()
        self.quit_once = True
        print("ZMQListener quit cleanly")
