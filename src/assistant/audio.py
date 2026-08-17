"""Microphone capture: start on hotkey press, stop on release.

Records mono float32 at the configured sample rate (16 kHz — what Whisper
expects) using a sounddevice InputStream callback, so no audio is lost while
the main thread is busy elsewhere.
"""

import math
import threading

import numpy as np
import sounddevice as sd

# The mic level the overlay draws is mapped onto a decibel scale between these
# two points rather than used as raw RMS. Why: RMS is a linear amplitude, but
# loudness is perceived roughly logarithmically, so a linear scale spends most
# of its range on volumes you can barely hear and squashes ordinary speech
# into the bottom fifth of the bar. That was the first version's problem — the
# waveform was genuinely animating, it just never moved far enough to read as
# reacting to your voice.
#
# Values are dBFS (decibels relative to full scale, so always negative).
# Tune these if the bars sit pegged or barely lift on your mic.
SILENCE_DBFS = -55.0  # room tone / mic noise floor — bars at rest
LOUD_DBFS = -14.0     # a clearly projected speaking voice — bars maxed out


class Recorder:
    def __init__(self, sample_rate: int = 16000, input_device=None):
        self.sample_rate = sample_rate
        self.input_device = input_device
        self._frames: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
        self._lock = threading.Lock()
        self._level = 0.0  # RMS of the most recent block; see level below

    @property
    def is_recording(self) -> bool:
        return self._stream is not None

    @property
    def level(self) -> float:
        """How loud you are right now, 0..1, for the overlay's waveform.

        Derived from the most recent block's RMS mapped onto the dBFS range
        above. Written on the sounddevice callback thread, read (polled once
        per animation frame, not pushed) by the overlay - a plain float
        attribute is fine here since it only drives an animation, not a
        correctness-critical path.
        """
        return self._level

    def start(self) -> None:
        with self._lock:
            if self._stream is not None:
                return
            self._frames = []
            self._level = 0.0
            self._stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                device=self.input_device,
                callback=self._on_audio,
            )
            self._stream.start()

    def _on_audio(self, indata, frames, time_info, status) -> None:
        self._frames.append(indata.copy())
        # RMS of this block only (not the whole recording so far) - a cheap,
        # fast proxy for "how loud right now," which is all the overlay's
        # waveform needs.
        rms = float(np.sqrt(np.mean(np.square(indata)))) if len(indata) else 0.0
        # log10(0) is -inf, so floor the input well below anything audible.
        dbfs = 20.0 * math.log10(max(rms, 1e-7))
        scaled = (dbfs - SILENCE_DBFS) / (LOUD_DBFS - SILENCE_DBFS)
        self._level = max(0.0, min(1.0, scaled))

    def stop(self) -> np.ndarray:
        """Stop recording and return the captured audio as 1-D float32."""
        with self._lock:
            if self._stream is None:
                return np.zeros(0, dtype=np.float32)
            self._stream.stop()
            self._stream.close()
            self._stream = None
            self._level = 0.0
            if not self._frames:
                return np.zeros(0, dtype=np.float32)
            audio = np.concatenate(self._frames).flatten()
            self._frames = []
            return audio
