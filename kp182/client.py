"""Serial client for the modded KP182 (verified 2026-12-02: addr 1, 9600 baud, CRC low byte first)."""

from __future__ import annotations

import math
import time

import serial

from . import protocol as p

# Device limits of the KP182 (manual); setpoints beyond them are refused before sending.
LIMITS = {
    "CC": (p.REG_CC_MA, 1000, 20.0, "A"),      # register, scale to device unit, max, unit
    "CV": (p.REG_CV_MV, 1000, 150.0, "V"),
    "CR": (p.REG_CR_OHM, 1, 80000.0, "Ohm"),
    "CW": (p.REG_CW_DECIWATT, 10, 200.0, "W"),
}
MODE_CODES = {name: code for code, name in p.MODES.items()}
MIN_GAP_S = 0.3  # forum: KP184 firmware needs >= 250 ms between requests


class KP182Error(RuntimeError):
    pass


class KP182:
    def __init__(self, port: str, address: int = 1, baud: int = 9600,
                 crc_order: str = p.LOW_FIRST, timeout: float = 0.6, ser=None,
                 accept_echo_ack: bool = False):
        if not 1 <= address <= 250:
            raise ValueError("address must be 1..250 (broadcast 0 gives no reply)")
        self.address = address
        self.crc_order = crc_order
        self.accept_echo_ack = accept_echo_ack  # manual-style full echo as write ack (old FW)
        self.ser = ser if ser is not None else serial.Serial(
            port, baudrate=baud, bytesize=8, parity="N", stopbits=1, timeout=timeout,
            write_timeout=timeout)
        self._last = 0.0

    def close(self) -> None:
        self.ser.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def _transact(self, req: bytes, size: int) -> bytes:
        """Send ``req`` and read exactly ``size`` bytes (returns early once they arrived)."""
        wait = MIN_GAP_S - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        try:
            self.ser.reset_input_buffer()
            self.ser.write(req)
            self.ser.flush()
            return self.ser.read(size)
        finally:
            self._last = time.monotonic()  # pace also after errors/interrupts

    def status(self) -> p.BulkStatus:
        reply = self._transact(p.build_bulk_read(self.address, self.crc_order), 23)
        if not reply:
            raise KP182Error("no reply to bulk read")
        return p.parse_bulk(reply, self.address)

    def read_register(self, register: int) -> int:
        reply = self._transact(p.build_read(self.address, register, self.crc_order), 9)
        if not reply:
            raise KP182Error(f"no reply reading 0x{register:04X}")
        return p.parse_read(reply, self.address)

    def status_ext(self) -> p.BulkStatus:
        """Bulk read 0x0301 incl. battery test end voltage, unit, capacity and energy."""
        reply = self._transact(p.build_bulk_read_ext(self.address, self.crc_order), 37)
        if not reply:
            raise KP182Error("no reply to extended bulk read")
        st = p.parse_bulk(reply, self.address)
        if st.capacity_ah is None:
            raise KP182Error("extended bulk reply without battery data")
        return st

    def write_register(self, register: int, value: int) -> None:
        """Write one 4-byte register; expects the short ack (real KP182), the full echo only if
        ``accept_echo_ack``.

        An ack only means the frame was accepted: e.g. a mode write is acked but ignored while the
        battery test is enabled. Callers that care must read back.
        """
        req = p.build_write(self.address, register, value, self.crc_order)
        reply = self._transact(req, len(req) if self.accept_echo_ack else 8)
        if not p.write_acknowledged(req, reply, allow_echo=self.accept_echo_ack):
            raise KP182Error(f"write 0x{register:04X}={value} not acknowledged: "
                             f"sent {req.hex(' ')} got {reply.hex(' ') or '-'}")

    def set_mode(self, mode: str) -> None:
        mode = mode.upper()
        if mode not in MODE_CODES:
            raise ValueError(f"mode must be one of {sorted(MODE_CODES)}")
        if self.status().load_on:
            raise KP182Error("mode can only be changed while the load is OFF")
        self.write_register(p.REG_MODE, MODE_CODES[mode])
        now = self.status().mode
        if now != mode:
            raise KP182Error(f"mode write acknowledged but mode is still {now} "
                             "(battery/DYNA/OCP test enabled? they force CC)")

    def set_value(self, mode: str, value: float) -> int:
        """Set the setpoint of a mode in user units (A, V, Ohm, W). Returns the raw value sent."""
        mode = mode.upper()
        if mode not in LIMITS:
            raise ValueError(f"mode must be one of {sorted(LIMITS)}")
        register, scale, vmax, unit = LIMITS[mode]
        if not (math.isfinite(value) and 0 <= value <= vmax):
            raise ValueError(f"{mode} setpoint {value} {unit} outside 0..{vmax} {unit}")
        raw = round(value * scale)
        self.write_register(register, raw)
        return raw

    def set_load(self, on: bool) -> None:
        self.write_register(p.REG_LOAD_ON, 1 if on else 0)
