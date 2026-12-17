from __future__ import annotations
import numpy as np
import pyarrow as pa

from collections import deque
from dataclasses import dataclass, replace
from functools import cache
from typing import Any

__info__ = """
Some notes on estimating power spectral density (PSD) using the discrete Fourier Transform (DFT).

Because we are calculating the power spectral density, we should do some
windowing to prevent excessive leakage. basically, multiply each number by some
scaling factor that is ~0 at the edges and ~unity in the middle. we do this b/c
we see a snapshot of the entire data stream and there is considerable spectral
leakage from one bin to the next. because at the left and right, we have only
the tailing or leading bins to look at, we do not get a complete picture of
where they came from. so, instead, we hardly look at those points, where the
information is incomplete and look more at the middle points where we know both
trailing and leading edges. windowing methods accomplish this. see numerical
recipes p553

Note about the normalization for delta t fftw gives us volts per root
sample. We want volts per root hz, so we need to have a conversion factor
that does this. Given Randy's code, it seems this factor should be root
(2*deltaT).

Note from Randy D, found in xcaldaqclient, then MATTER, then the C++ microscope:
Be sure that you are averaging the SQUARED signals (PSD in V2/Hz) and then displaying
the sqrt of that average.  If you, instead, just average the V/sqrt(Hz) signal,
you will be off by an insidiously small gain factor, something like 8%,
depending on the f binning!  This was a hard-won bug removal for me.
"""

# Memoize (`@cache`) these two functions (DFT window and frequency bin values) because we expect
# to use with the same arguments over and over.


@cache
def windowFunction(N: int) -> np.ndarray:
    """windowFunction(N)

    Parameters
    ----------
    N : int
        Length of the data being DFTed

    Returns
    -------
    np.ndarray
        An appropriate window function, normalized.

    When multiplying data by a window function, the amount of power in the signal can be
    changed.  To compensate for this, the mean(window[i]^2) is scaled to 1. Then to
    account for np.fft's normalizations, where power scales as the number of samples,
    we also divide by sqrt(N). Overall, this means dividing by sqrt(sum(window^2))
    """
    window = np.hanning(N)
    window /= np.sqrt((window**2).sum())
    return window


@cache
def FFTFreq(N: int, dt: int | float) -> np.ndarray:
    return np.fft.rfftfreq(N, d=dt)


@dataclass(frozen=True)
class PulseSummary:
    pulse_rms: np.float32
    pulse_avg: np.float32
    pulse_peak: np.float32
    pretrig_mean: np.float32
    triggerTime_ns: np.uint64


@dataclass(frozen=True)
class DastardRecord:
    channelIndex: int
    datatype: type
    nPresamples: int
    nSamples: int
    timebase: float
    voltsPerArb: float
    stateLabel: str
    triggerTime_ns: np.uint64
    frameIndex: np.uint64
    record: np.ndarray

    @property
    def record_baseline_subtracted(self) -> np.ndarray:
        if self.nPresamples <= 0:
            return self.record
        return self.record - self.record[: self.nPresamples - 1].mean()

    @classmethod
    def fromArrow(
        cls,
        meta: dict[str, Any],
        batch: pa.RecordBatch,
        subscribed_channels: set[int] | None = None,
        signed_channels: set[int] | None = None,
    ) -> list[DastardRecord]:
        if batch.num_rows == 0:
            return []

        n_samples = int(meta["samples_per_pulse"])
        n_presamples = int(meta["presamples"])
        timebase = float(meta["timebase_s"])
        volts_per_arb = float(meta["volts_per_arb"])
        state_label = str(meta["state_label"])

        pulse_col: pa.FixedSizeListArray = batch["pulse"]
        if pulse_col.type.list_size != n_samples:
            raise ValueError(f"Arrow list size {pulse_col.type.list_size} != samples_per_pulse {n_samples}")

        ch_nums = batch["channel_number"].to_numpy(zero_copy_only=False)
        if subscribed_channels is not None:
            if len(subscribed_channels) == 0:
                return []
            mask = np.isin(ch_nums, list(subscribed_channels))
            if not np.any(mask):
                return []
            row_indices = np.flatnonzero(mask)
        else:
            row_indices = np.arange(batch.num_rows)

        flat_u16 = pulse_col.flatten().to_numpy(zero_copy_only=False).astype(np.uint16, copy=False)
        pulses_u16 = flat_u16.reshape((batch.num_rows, n_samples))

        subframes = batch["subframecount"].to_numpy(zero_copy_only=False)
        ts_us = batch["timestamp"].cast(pa.timestamp("us")).cast(pa.int64()).to_numpy(zero_copy_only=False)

        signed_set = signed_channels or set()
        records: list[DastardRecord] = []

        for idx in row_indices:
            i = int(idx)
            ch = int(ch_nums[i])

            is_signed = ch in signed_set
            wave = pulses_u16[i].view(np.int16) if is_signed else pulses_u16[i]
            dtype = np.int16 if is_signed else np.uint16

            records.append(
                cls(
                    channelIndex=ch,
                    datatype=dtype,
                    nPresamples=n_presamples,
                    nSamples=n_samples,
                    timebase=timebase,
                    voltsPerArb=volts_per_arb,
                    stateLabel=state_label,
                    triggerTime_ns=np.uint64(max(0, int(ts_us[i])) * 1000),
                    frameIndex=np.uint64(subframes[i]),
                    record=wave,
                )
            )
        return records

    def PSD(self) -> np.ndarray:
        window = windowFunction(self.nSamples)
        fft = np.fft.rfft(window * (self.record - self.record.mean()))
        power = np.abs(fft**2).real
        # mulitply by power by (2Δt) to divide by the bandwidth Δf = 1/(2Δt) and get spectral density
        return power * 2 * self.timebase

    def FFTFreq(self) -> np.ndarray:
        return FFTFreq(self.nSamples, self.timebase)

    def incompatible(self, other: DastardRecord, rtol: float = 1e-2) -> bool:
        """incompatible - Does this DastardRecord have records incompatible with `other`?

        Parameters
        ----------
        other : DastardRecord
            An earlier record for comparison

        rtol : float
            The relative tolerance on sample rates.

        Returns
        -------
        bool
            Whether the `other` is incompatible with this record. Will be True if
            the number of samples or of pretrigger samples are unequal, or if the
            sample time differs by more than relative tolerance `rtol`.

        """
        if (self.nPresamples != other.nPresamples) or (self.nSamples != other.nSamples):
            return True
        return abs(other.timebase / self.timebase - 1) > rtol

    def summarize(self) -> PulseSummary:
        ptmean = self.record[: self.nPresamples].mean()
        pulseavg = self.record[self.nPresamples :].mean() - ptmean
        pulserms = np.mean((self.record[self.nPresamples :] - ptmean) ** 2) ** 0.5
        peak = self.record[self.nPresamples :].max() - ptmean
        return PulseSummary(pulserms, pulseavg, peak, ptmean, self.triggerTime_ns)


def meanDastardRecord(buffer: deque[DastardRecord]) -> DastardRecord:
    """meanDastardRecord - Compute a DastardRecord equal to the mean of the records in `buffer`.

    Parameters
    ----------
    buffer : deque[DastardRecord]
        A history of the last N DastardRecords on this channel.

    Returns
    -------
    DastardRecord
        A synthetic DastardRecord whose pulse payload equals the mean of those of all the
        records in the deque. The mean record will have floating-point values.
    """
    n = len(buffer)
    assert n > 0

    if n == 1:
        return buffer[0]

    raw = np.zeros_like(buffer[0].record, dtype=float)
    for dr in buffer:
        raw += dr.record
    return replace(buffer[-1], record=raw / n)
