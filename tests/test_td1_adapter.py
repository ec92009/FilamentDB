"""Replay TD1 serial fixtures and exercise the CLI without a device or live library."""

from __future__ import annotations

import errno
import os
import pty
import subprocess
import sys
import tty
from pathlib import Path

import pytest

import td1_adapter
from filament_db import load_tsv_records
from td1_adapter import Td1CaptureAdapter, Td1CaptureError, Td1Measurement, Td1Status

FIXTURES = Path(__file__).parent / "fixtures" / "td1"
CLI = Path(__file__).resolve().parents[1] / "filament_db.py"


@pytest.mark.parametrize(
    ("filename", "td", "color"),
    [
        ("valid_csv_reading.txt", 2.70, "#6A696D"),
        ("valid_display_reading.txt", 4.90, "#FF583C"),
        ("valid_transparent_max_td.txt", 100.0, "#D3AA81"),
        ("valid_zero_td.txt", 0.0, "#111111"),
    ],
)
def test_replay_valid_serial_frames(filename, td, color, monkeypatch):
    # One-byte reads exercise framing across chunks, including mid-record.
    monkeypatch.setattr(td1_adapter, "MAX_FRAME_BYTES", 64)
    read = os.read
    monkeypatch.setattr(td1_adapter.os, "read", lambda fd, _size: read(fd, 1))
    result = Td1CaptureAdapter().capture(FIXTURES / filename)
    assert result.measurement == Td1Measurement(td, color)
    assert result.device == FIXTURES / filename


@pytest.mark.parametrize(
    ("filename", "status", "detail"),
    [
        ("unreadable_status_only.txt", Td1Status.UNREADABLE_OUTPUT, "ended"),
        ("unreadable_truncated.txt", Td1Status.UNREADABLE_OUTPUT, "unrecognized"),
        ("invalid_hex_color.txt", Td1Status.INVALID_MEASUREMENT, "six-digit HEX"),
        ("invalid_missing_field_csv.txt", Td1Status.INVALID_MEASUREMENT, "missing HEX"),
        ("invalid_missing_field_display.txt", Td1Status.INVALID_MEASUREMENT, "without its HEX"),
        ("invalid_negative_td.txt", Td1Status.INVALID_MEASUREMENT, "finite range"),
        ("invalid_non_finite_td.txt", Td1Status.INVALID_MEASUREMENT, "finite range"),
        ("invalid_out_of_range_td.txt", Td1Status.INVALID_MEASUREMENT, "finite range"),
    ],
)
def test_replay_invalid_or_unreadable_frames(filename, status, detail):
    with pytest.raises(Td1CaptureError) as raised:
        Td1CaptureAdapter().capture(FIXTURES / filename)
    assert raised.value.status == status
    assert detail in raised.value.user_message


def test_csv_ignores_extra_columns_after_the_reading(tmp_path):
    fixture = tmp_path / "csv.txt"
    fixture.write_bytes(b"td1,1,2,3,3.5,abcdef,extra,metadata\r\n")
    assert Td1CaptureAdapter().capture(fixture).measurement == Td1Measurement(3.5, "#ABCDEF")


def test_garbled_and_oversized_frames_do_not_hide_next_reading(tmp_path, monkeypatch):
    fixture = tmp_path / "serial.txt"
    fixture.write_bytes(b"\xff\n" + b"x" * 80 + b"td1,1,2,3,12,123456\n" + b"td1,1,2,3,5,123456")
    monkeypatch.setattr(td1_adapter, "MAX_FRAME_BYTES", 32)
    assert Td1CaptureAdapter().capture(fixture).measurement == Td1Measurement(5, "#123456")


def test_display_fields_do_not_cross_scan_prompts(tmp_path):
    fixture = tmp_path / "display.txt"
    fixture.write_bytes(
        b"display,4.90,10,20\r\ndisplay,Insert Filament,0,0\r\n"
        b"display,123456,10,40\r\ndisplay,7.20,10,20\r\n"
    )
    assert Td1CaptureAdapter().capture(fixture).measurement == Td1Measurement(7.20, "#123456")


def test_capture_reads_a_character_device_without_physical_hardware():
    master, slave = pty.openpty()
    try:
        tty.setraw(slave)
        os.write(master, (FIXTURES / "valid_csv_reading.txt").read_bytes())
        result = Td1CaptureAdapter().capture(Path(os.ttyname(slave)), timeout=1)
        assert result.measurement == Td1Measurement(2.70, "#6A696D")
    finally:
        os.close(slave)
        os.close(master)


def test_hex_with_embedded_hash_is_invalid(tmp_path):
    fixture = tmp_path / "invalid_color.txt"
    fixture.write_bytes(b"td1,1,2,3,2.7,12#456\n")
    with pytest.raises(Td1CaptureError) as raised:
        Td1CaptureAdapter().capture(fixture)
    assert raised.value.status == Td1Status.INVALID_MEASUREMENT


def test_poll_timeout_reports_unreadable_and_closes_port(tmp_path, monkeypatch):
    fixture = tmp_path / "timeout.txt"
    fixture.touch()
    clock = iter([10.0, 10.0, 10.5, 11.0])
    waits = []
    closed = []
    close = os.close
    monkeypatch.setattr(td1_adapter.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(td1_adapter.select, "select", lambda *args: (waits.append(args[3]) or [], [], []))
    monkeypatch.setattr(td1_adapter.os, "close", lambda fd: (closed.append(fd), close(fd)))

    with pytest.raises(Td1CaptureError) as raised:
        Td1CaptureAdapter().capture(fixture, timeout=1)
    assert raised.value.status == Td1Status.UNREADABLE_OUTPUT
    assert "within 1 seconds" in str(raised.value)
    assert waits == [0.5, 0.5]
    assert len(closed) == 1


@pytest.mark.parametrize(
    ("error_number", "expected"),
    [(errno.ENXIO, Td1Status.NO_DEVICE), (errno.EACCES, Td1Status.UNREADABLE_OUTPUT)],
)
def test_port_open_errors_are_classified(tmp_path, monkeypatch, error_number, expected):
    def failed_open(*_args):
        raise OSError(error_number, "serial port error")

    monkeypatch.setattr(td1_adapter.os, "open", failed_open)
    with pytest.raises(Td1CaptureError) as raised:
        Td1CaptureAdapter().capture(tmp_path / "port")
    assert raised.value.status == expected


def _scan_command(db_path, device, *flags):
    return [
        sys.executable, str(CLI), "--db", str(db_path), "scan",
        "--brand", "Test Maker", "--type", "PLA", "--name", "Test Spool",
        "--device", str(device), *flags,
    ]


@pytest.mark.parametrize(
    ("filename", "status"),
    [
        ("absent.txt", Td1Status.NO_DEVICE),
        ("unreadable_status_only.txt", Td1Status.UNREADABLE_OUTPUT),
        ("invalid_hex_color.txt", Td1Status.INVALID_MEASUREMENT),
    ],
)
def test_cli_scan_failures_leave_library_uncreated(tmp_path, filename, status):
    db_path = tmp_path / "library.tsv"
    outcome = subprocess.run(_scan_command(db_path, FIXTURES / filename), capture_output=True, text=True, timeout=5)
    assert outcome.returncode == 1
    assert f"[{status.value}]" in outcome.stderr
    assert not db_path.exists()
    assert not (tmp_path / "backups").exists()


def test_cli_duplicate_requires_override_and_preserves_existing_bytes(tmp_path):
    db_path = tmp_path / "library.tsv"
    command = _scan_command(db_path, FIXTURES / "valid_csv_reading.txt", "--unavailable", "--notes", "Test note")
    assert subprocess.run(command, capture_output=True, text=True, timeout=5).returncode == 0
    original = db_path.read_bytes()

    duplicate = subprocess.run(command, capture_output=True, text=True, timeout=5)
    assert duplicate.returncode == 1
    assert "[duplicate_measurement]" in duplicate.stderr
    assert "#1" in duplicate.stderr
    assert "--allow-duplicate" in duplicate.stderr
    assert db_path.read_bytes() == original
    assert not (tmp_path / "backups").exists()

    accepted = subprocess.run([*command, "--allow-duplicate"], capture_output=True, text=True, timeout=5)
    assert accepted.returncode == 0, accepted.stderr
    records, _ = load_tsv_records(db_path)
    assert [row["id"] for row in records] == [1, 2]
    assert all(row["available"] is False and row["notes"] == "Test note" and row["source"] == "td1" for row in records)
    assert next((tmp_path / "backups").glob("*.bak.tsv")).read_bytes() == original


def test_parallel_cli_scans_do_not_save_the_same_reading_twice(tmp_path):
    db_path = tmp_path / "library.tsv"
    command = _scan_command(db_path, FIXTURES / "valid_csv_reading.txt")
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as first:
        second = subprocess.run(command, capture_output=True, text=True, timeout=5)
        _, first_error = first.communicate(timeout=5)
    assert sorted([first.returncode, second.returncode]) == [0, 1]
    assert "[duplicate_measurement]" in first_error + second.stderr
    records, _ = load_tsv_records(db_path)
    assert len(records) == 1
