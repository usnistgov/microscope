#!/usr/bin/env python
"""
demo_pulses.py

Generate pulse-like data to appear as ZMQ packets, in order to develop microscope.
"""

import numpy as np
import zmq

import random
import sys
import time
import message_definition

chanmin, chanmax = 1, 25
samples, presamples = 1000, 200

port = "5502"
if len(sys.argv) > 1:
    port = sys.argv[1]
    int(port)

context = zmq.Context()
socket = context.socket(zmq.PUB)
socket.bind(f"tcp://*:{port}")

rng = np.random.default_rng()
t = np.arange(1 - presamples, samples - presamples + 1, dtype=float)
pulse = (np.exp(-t / 200.0) - np.exp(-t / 40)) + 0
pulse[t < 0] = 0
messagedata = {ch: np.asarray(pulse * (ch + 20) * 1000 + 1000 * ch, dtype=np.uint16) for ch in range(chanmin, chanmax + 1)}
pulseRecord = {
    ch: message_definition.DastardPulse(ch - chanmin, presamples, 2.5e-6, 1.0 / 65535) for ch in range(chanmin, chanmax + 1)
}

while True:
    channel = random.randrange(chanmin, chanmax + 1)
    thisdata = np.asarray(messagedata[channel] + rng.integers(-500, 500, size=samples), dtype=np.uint16)
    header = pulseRecord[channel].packheader(thisdata)
    print(f"chan {channel:3d} message length {len(thisdata)}")
    socket.send(header, zmq.SNDMORE)
    socket.send(thisdata.data[:])
    time.sleep(0.1)
