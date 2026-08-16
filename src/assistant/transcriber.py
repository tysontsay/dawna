"""faster-whisper transcription on the pinned GPU, with hallucination filtering.

Whisper hallucinates stock phrases ("Thank you.", "Thanks for watching!") on
silence or noise. Segments are dropped when the model itself flags them
(no_speech_prob high AND avg_logprob low) or when the whole result is a known
hallucination phrase.
"""

import numpy as np

from . import gpu

# Lowercased, stripped of trailing punctuation.
_KNOWN_HALLUCINATIONS = {
    "thank you",
    "thanks for watching",
    "thank you for watching",
    "you",
    "bye",
    "subscribe",
    "please subscribe to my channel",
}


class Transcriber:
    def __init__(self, cfg: dict):
        self.cfg = cfg["whisper"]
        self.sample_rate = cfg["audio"]["sample_rate"]
        self._model = None

    def load(self) -> None:
        """Load the model onto the GPU. Safe to call more than once."""
        if self._model is not None:
            return
        gpu.add_nvidia_dll_dirs()
        from faster_whisper import WhisperModel  # deferred: heavy import

        # device_index=0 is correct and intentional: gpu.apply_gpu_pinning()
        # has masked CUDA down to just the pinned compute GPU, so it is device 0 here.
        self._model = WhisperModel(
            self.cfg["model"],
            device="cuda",
            device_index=0,
            compute_type=self.cfg["compute_type"],
        )

    def transcribe(self, audio: np.ndarray) -> str:
        min_samples = int(self.cfg["min_audio_seconds"] * self.sample_rate)
        if audio.size < min_samples:
            return ""
        self.load()

        segments, _info = self._model.transcribe(
            audio,
            language=self.cfg["language"] or None,
            beam_size=self.cfg["beam_size"],
            # vad_filter trims silence within the recorded clip before
            # decoding — it does not decide *when* to start/stop recording
            # (the hotkey does that), just what's worth transcribing once
            # we've got a clip.
            vad_filter=True,
            condition_on_previous_text=False,
        )

        kept = []
        for seg in segments:
            if (
                seg.no_speech_prob > self.cfg["no_speech_threshold"]
                and seg.avg_logprob < self.cfg["logprob_threshold"]
            ):
                continue
            kept.append(seg.text.strip())

        text = " ".join(kept).strip()
        if text.lower().strip(".!?, ") in _KNOWN_HALLUCINATIONS:
            return ""
        return text
