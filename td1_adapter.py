"""Read one TD1 measurement from a macOS serial port or a saved byte stream."""

from __future__ import annotations

import errno
import glob
import math
import os
import re
import select
import stat
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


DEFAULT_DEVICE_GLOB = "/dev/cu.usbmodem*"
DEFAULT_TIMEOUT_SECONDS = 15.0
MAX_FRAME_BYTES = 4096
MAX_TD = 100.0
_HEX_COLOR = re.compile(r"#?[0-9a-f]{6}", re.IGNORECASE | re.ASCII)
_STATUS = {"boot", "ready", "ok", "waiting", "status", "info", "fw", "version", "init", "hello"}
_READING = {"td1", "scan", "reading", "result", "measurement", "data", "filament"}
_DISCONNECTED = {errno.ENOENT, errno.ENODEV, errno.ENXIO}


class Td1Status(str, Enum):
    """Capture and save failures used by both frontends."""

    NO_DEVICE = "no_device"
    UNREADABLE_OUTPUT = "unreadable_output"
    INVALID_MEASUREMENT = "invalid_measurement"
    DUPLICATE_MEASUREMENT = "duplicate_measurement"


class Td1CaptureError(Exception):
    """A user-facing TD1 failure with a stable status and recovery advice."""

    def __init__(self, status: Td1Status, message: str, *, device: Path | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.device = device

    @property
    def title(self) -> str:
        return {
            Td1Status.NO_DEVICE: "TD1 not found",
            Td1Status.UNREADABLE_OUTPUT: "Unreadable TD1 output",
            Td1Status.INVALID_MEASUREMENT: "Invalid TD1 measurement",
            Td1Status.DUPLICATE_MEASUREMENT: "Duplicate TD1 measurement",
        }[self.status]

    @property
    def user_message(self) -> str:
        action = {
            Td1Status.NO_DEVICE: "Connect or reconnect the TD1 with a USB data cable and try again.",
            Td1Status.UNREADABLE_OUTPUT: (
                "Check the USB cable and serial port, close any other app using the TD1, "
                "then insert the filament and scan again."
            ),
            Td1Status.INVALID_MEASUREMENT: "Re-seat the filament, check the TD1 calibration, and scan again.",
            Td1Status.DUPLICATE_MEASUREMENT: "Swap or re-seat the filament for a new reading.",
        }[self.status]
        return f"{self}\n\n{action}"


@dataclass(frozen=True)
class Td1Measurement:
    """A finite TD and normalized RGB hex color."""

    td: float
    color: str


@dataclass(frozen=True)
class Td1CaptureResult:
    """The validated reading and its input path."""

    measurement: Td1Measurement
    device: Path


def detect_td1_device() -> Path | None:
    """Return the first matching macOS callout device."""
    candidates = sorted(glob.glob(DEFAULT_DEVICE_GLOB))
    return Path(candidates[0]) if candidates else None


def _number(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


class _StreamParser:
    """Decode complete TD1 CSV frames or paired OLED display fields."""

    def __init__(self, device: Path) -> None:
        self.device = device
        self.td: float | None = None
        self.color: str | None = None
        self.unreadable = False

    def _invalid(self, message: str) -> Td1CaptureError:
        return Td1CaptureError(Td1Status.INVALID_MEASUREMENT, message, device=self.device)

    def _read_td(self, value: str) -> float:
        td = _number(value)
        if td is None:
            raise self._invalid(f"Expected a numeric TD value, received {value[:80]!r}.")
        if not math.isfinite(td) or not 0 <= td <= MAX_TD:
            raise self._invalid(f"TD {value[:80]!r} is outside the finite range 0 to {MAX_TD:g}.")
        return td or 0.0

    def _read_color(self, value: str) -> str:
        if not _HEX_COLOR.fullmatch(value):
            raise self._invalid(f"Expected a six-digit HEX color, received {value[:80]!r}.")
        return "#" + value.lstrip("#").upper()

    def feed_line(self, frame: bytes) -> Td1Measurement | None:
        """Recognize one line without carrying OLED values across scan prompts."""
        frame = frame.strip(b" \t\r")
        if not frame:
            return None
        if len(frame) > MAX_FRAME_BYTES or any((byte < 32 and byte != 9) or byte == 127 for byte in frame):
            self.discard_frame()
            return None
        try:
            line = frame.decode("utf-8").strip()
        except UnicodeDecodeError:
            self.discard_frame()
            return None
        parts = [part.strip() for part in line.split(",")]
        prefix = parts[0].lower()
        if prefix == "display" and len(parts) >= 4:
            return self._read_display(parts[1])
        if prefix in _STATUS:
            self.td = self.color = None
            return None
        if len(parts) >= 5:
            return self._read_csv(parts)

        self.discard_frame()
        return None

    def _read_csv(self, parts: list[str]) -> Td1Measurement | None:
        # The TD1 CSV frame carries four technical fields before TD and HEX.
        td = parts[4]
        color = parts[5] if len(parts) >= 6 else ""
        if parts[0].lower() not in _READING and not all(_number(part) is not None for part in parts[:4]):
            if len(parts) >= 6 and _number(parts[-2]) is not None and _HEX_COLOR.fullmatch(parts[-1]):
                # The previous reader also accepted compatible frames ending in TD and HEX.
                td, color = parts[-2:]
            elif len(parts) < 6 or (_number(td) is None and not _HEX_COLOR.fullmatch(color)):
                self.discard_frame()
                return None
        if not td or not color:
            missing = " and ".join(field for field, value in (("TD", td), ("HEX", color)) if not value)
            raise self._invalid(f"The TD1 reading is missing {missing}.")
        return Td1Measurement(self._read_td(td), self._read_color(color))

    def _read_display(self, value: str) -> Td1Measurement | None:
        if value.upper().startswith("TD:"):
            self.td = self._read_td(value[3:].strip())
        elif value.upper().startswith("HEX:"):
            self.color = self._read_color(value[4:].strip())
        elif value.startswith("#") or _HEX_COLOR.fullmatch(value):
            self.color = self._read_color(value)
        elif _number(value) is not None:
            self.td = self._read_td(value)
        else:
            # Status text such as "Insert Filament" starts a new display sequence.
            self.td = self.color = None
        if self.td is not None and self.color is not None:
            return Td1Measurement(self.td, self.color)
        return None

    def discard_frame(self) -> None:
        """Discard unreadable input and any OLED field it might have separated."""
        self.unreadable = True
        self.td = self.color = None

    def incomplete_error(self, *, fragment: bool, timed_out: bool, timeout: float) -> Td1CaptureError:
        """Classify a partial measurement separately from missing or unreadable frames."""
        if self.td is not None:
            return self._invalid("The TD1 sent a TD value without its HEX color.")
        if self.color is not None:
            return self._invalid("The TD1 sent a HEX color without its TD value.")
        if fragment:
            message = f"The TD1 on {self.device} sent a truncated serial frame."
        elif self.unreadable:
            message = f"The TD1 on {self.device} sent unrecognized or garbled serial output."
        elif timed_out:
            message = f"No TD1 measurement arrived on {self.device} within {timeout:g} seconds."
        else:
            message = f"The TD1 stream on {self.device} ended without a readable measurement."
        return Td1CaptureError(Td1Status.UNREADABLE_OUTPUT, message, device=self.device)


class Td1CaptureAdapter:
    """Find and read a TD1 input with a bounded wait and structured failures."""

    def capture(
        self, device: Path | None = None, timeout: float = DEFAULT_TIMEOUT_SECONDS
    ) -> Td1CaptureResult:
        """Read a serial port or a recorded stream file until a measurement arrives."""
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("TD1 timeout must be a finite number greater than zero.")
        device = detect_td1_device() if device is None else device.expanduser()
        if device is None:
            raise Td1CaptureError(Td1Status.NO_DEVICE, f"No TD1 device matched {DEFAULT_DEVICE_GLOB}.")
        try:
            fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
            try:
                measurement = self._read_stream(fd, device, timeout)
            finally:
                os.close(fd)
        except OSError as exc:
            if exc.errno in _DISCONNECTED or (exc.errno == errno.EIO and not device.exists()):
                raise Td1CaptureError(
                    Td1Status.NO_DEVICE, f"The TD1 at {device} is missing or disconnected.", device=device
                ) from exc
            raise Td1CaptureError(
                Td1Status.UNREADABLE_OUTPUT, f"Could not read {device}: {exc.strerror or exc}.", device=device
            ) from exc
        return Td1CaptureResult(measurement, device)

    def _read_stream(self, fd: int, device: Path, timeout: float) -> Td1Measurement:
        parser = _StreamParser(device)
        is_serial = stat.S_ISCHR(os.fstat(fd).st_mode)
        deadline = time.monotonic() + timeout
        pending = b""
        discard_until_newline = False
        while (remaining := deadline - time.monotonic()) > 0:
            if not select.select([fd], [], [], min(remaining, 0.5))[0]:
                continue
            try:
                chunk = os.read(fd, MAX_FRAME_BYTES)
            except BlockingIOError:
                continue
            if not chunk:
                if is_serial:
                    raise Td1CaptureError(
                        Td1Status.NO_DEVICE, f"The TD1 at {device} disconnected during capture.", device=device
                    )
                # A saved recording can end without its closing newline.
                if pending and (measurement := parser.feed_line(pending)) is not None:
                    return measurement
                raise parser.incomplete_error(fragment=False, timed_out=False, timeout=timeout)

            frames = (pending + chunk).split(b"\n")
            pending = frames.pop()
            for frame in frames:
                if discard_until_newline:
                    discard_until_newline = False
                    continue
                if (measurement := parser.feed_line(frame)) is not None:
                    return measurement
            if len(pending) > MAX_FRAME_BYTES or discard_until_newline:
                pending = b""
                discard_until_newline = True
                parser.discard_frame()
        raise parser.incomplete_error(fragment=bool(pending), timed_out=True, timeout=timeout)


def read_td1_scan(device_path: Path, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> tuple[float, str]:
    """Read one TD1 measurement through the legacy tuple interface."""
    result = Td1CaptureAdapter().capture(device_path, timeout)
    return result.measurement.td, result.measurement.color
