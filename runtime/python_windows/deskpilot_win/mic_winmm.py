"""Pure-ctypes Windows microphone capture via winmm.dll (zero external dependencies)."""

from __future__ import annotations

import ctypes
import io
import time
import wave
from ctypes import wintypes

from .win32_types import is_windows

WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
CALLBACK_NULL = 0
MMSYSERR_NOERROR = 0
WHDR_DONE = 0x00000001


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_char_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


def encode_wav_pcm16(pcm_bytes: bytes, *, sample_rate: int = 16_000, channels: int = 1) -> bytes:
    """Wrap raw signed 16-bit LE PCM bytes into a standard RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def mic_device_count() -> int:
    if not is_windows():
        return 0
    return int(ctypes.windll.winmm.waveInGetNumDevs())  # type: ignore[attr-defined]


def record_pcm16(seconds: float = 4.0, *, sample_rate: int = 16_000, channels: int = 1) -> bytes:
    """Record mono 16-bit PCM directly from the default Windows microphone via winmm.dll."""
    if not is_windows():
        raise RuntimeError("winmm microphone capture is only available on Windows")
    if seconds <= 0 or seconds > 60:
        raise ValueError("recording duration must be between 0 and 60 seconds")
    if mic_device_count() < 1:
        raise RuntimeError("no Windows recording microphone detected")

    winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
    block_align = channels * 2
    wfx = WAVEFORMATEX(
        wFormatTag=WAVE_FORMAT_PCM,
        nChannels=channels,
        nSamplesPerSec=sample_rate,
        nAvgBytesPerSec=sample_rate * block_align,
        nBlockAlign=block_align,
        wBitsPerSample=16,
        cbSize=0,
    )
    h_wave = wintypes.HANDLE()
    rc = winmm.waveInOpen(ctypes.byref(h_wave), WAVE_MAPPER, ctypes.byref(wfx), 0, 0, CALLBACK_NULL)
    if rc != MMSYSERR_NOERROR:
        raise RuntimeError(f"waveInOpen failed with MMRESULT={rc}")

    buf_len = int(sample_rate * block_align * seconds)
    raw_buf = ctypes.create_string_buffer(buf_len)
    hdr = WAVEHDR(
        lpData=ctypes.cast(raw_buf, ctypes.c_char_p),
        dwBufferLength=buf_len,
        dwBytesRecorded=0,
        dwUser=0,
        dwFlags=0,
        dwLoops=0,
        lpNext=None,
        reserved=0,
    )
    try:
        rc = winmm.waveInPrepareHeader(h_wave, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
        if rc != MMSYSERR_NOERROR:
            raise RuntimeError(f"waveInPrepareHeader failed with MMRESULT={rc}")
        rc = winmm.waveInAddBuffer(h_wave, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
        if rc != MMSYSERR_NOERROR:
            raise RuntimeError(f"waveInAddBuffer failed with MMRESULT={rc}")
        rc = winmm.waveInStart(h_wave)
        if rc != MMSYSERR_NOERROR:
            raise RuntimeError(f"waveInStart failed with MMRESULT={rc}")

        deadline = time.monotonic() + seconds + 0.5
        while not (hdr.dwFlags & WHDR_DONE) and time.monotonic() < deadline:
            time.sleep(0.05)

        winmm.waveInStop(h_wave)
        winmm.waveInReset(h_wave)
        recorded = min(buf_len, int(hdr.dwBytesRecorded))
        return raw_buf.raw[:recorded]
    finally:
        # Always stop & reset before unpreparing/closing so Ctrl+C cannot segfault winmm.
        winmm.waveInStop(h_wave)
        winmm.waveInReset(h_wave)
        winmm.waveInUnprepareHeader(h_wave, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
        winmm.waveInClose(h_wave)


class WinmmMicStream:
    """Continuous ring-buffered winmm microphone stream (zero open/close gaps per chunk).

    Avoids Intel Smart Sound / Windows DSP ramp-up muting that occurs when calling
    waveInOpen/waveInClose every 0.3s.
    """

    def __init__(
        self,
        *,
        chunk_seconds: float = 0.25,
        sample_rate: int = 16_000,
        channels: int = 1,
        num_buffers: int = 4,
    ) -> None:
        if not is_windows():
            raise RuntimeError("winmm microphone capture is only available on Windows")
        if mic_device_count() < 1:
            raise RuntimeError("no Windows recording microphone detected")
        self._chunk_seconds = chunk_seconds
        self._sample_rate = sample_rate
        self._winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
        block_align = channels * 2
        self._buf_len = max(block_align, int(sample_rate * block_align * chunk_seconds))
        self._num_buffers = max(2, num_buffers)
        self._wfx = WAVEFORMATEX(
            wFormatTag=WAVE_FORMAT_PCM,
            nChannels=channels,
            nSamplesPerSec=sample_rate,
            nAvgBytesPerSec=sample_rate * block_align,
            nBlockAlign=block_align,
            wBitsPerSample=16,
            cbSize=0,
        )
        self._h_wave = wintypes.HANDLE()
        self._raw_bufs: list[ctypes.Array[ctypes.c_char]] = []
        self._hdrs: list[WAVEHDR] = []
        self._idx = 0
        self._closed = True

    def start(self) -> None:
        if not self._closed:
            return
        rc = self._winmm.waveInOpen(
            ctypes.byref(self._h_wave),
            WAVE_MAPPER,
            ctypes.byref(self._wfx),
            0,
            0,
            CALLBACK_NULL,
        )
        if rc != MMSYSERR_NOERROR:
            raise RuntimeError(f"waveInOpen failed with MMRESULT={rc}")
        self._raw_bufs = []
        self._hdrs = []
        self._closed = False
        try:
            for _ in range(self._num_buffers):
                raw_buf = ctypes.create_string_buffer(self._buf_len)
                hdr = WAVEHDR(
                    lpData=ctypes.cast(raw_buf, ctypes.c_char_p),
                    dwBufferLength=self._buf_len,
                    dwBytesRecorded=0,
                    dwUser=0,
                    dwFlags=0,
                    dwLoops=0,
                    lpNext=None,
                    reserved=0,
                )
                rc = self._winmm.waveInPrepareHeader(self._h_wave, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                if rc != MMSYSERR_NOERROR:
                    raise RuntimeError(f"waveInPrepareHeader failed with MMRESULT={rc}")
                rc = self._winmm.waveInAddBuffer(self._h_wave, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                if rc != MMSYSERR_NOERROR:
                    self._winmm.waveInUnprepareHeader(self._h_wave, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                    raise RuntimeError(f"waveInAddBuffer failed with MMRESULT={rc}")
                self._raw_bufs.append(raw_buf)
                self._hdrs.append(hdr)
            rc = self._winmm.waveInStart(self._h_wave)
            if rc != MMSYSERR_NOERROR:
                raise RuntimeError(f"waveInStart failed with MMRESULT={rc}")
            self._idx = 0
        except Exception:
            self.close()
            raise

    def read_chunk(self, timeout_s: float = 2.0) -> bytes:
        if self._closed:
            raise RuntimeError("WinmmMicStream is not open")
        idx = self._idx
        hdr = self._hdrs[idx]
        raw_buf = self._raw_bufs[idx]
        deadline = time.monotonic() + max(timeout_s, self._chunk_seconds + 0.5)
        while not (hdr.dwFlags & WHDR_DONE) and time.monotonic() < deadline:
            time.sleep(0.01)
        if not (hdr.dwFlags & WHDR_DONE):
            return b""
        recorded = min(self._buf_len, int(hdr.dwBytesRecorded))
        data = raw_buf.raw[:recorded]
        hdr.dwBytesRecorded = 0
        hdr.dwFlags &= ~WHDR_DONE
        self._winmm.waveInAddBuffer(self._h_wave, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
        self._idx = (idx + 1) % self._num_buffers
        return data

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._winmm.waveInStop(self._h_wave)
            self._winmm.waveInReset(self._h_wave)
            for hdr in self._hdrs:
                try:
                    self._winmm.waveInUnprepareHeader(self._h_wave, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                except Exception:
                    pass
        finally:
            try:
                self._winmm.waveInClose(self._h_wave)
            except Exception:
                pass
            self._hdrs.clear()
            self._raw_bufs.clear()

    def __enter__(self) -> "WinmmMicStream":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
