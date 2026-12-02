"""Kunkin KP184/KP182 Modbus-like protocol helpers (pure functions, no I/O).

Frame layout follows the KP182/KP184 manual (Ver1.0 2017.09). The manual's examples append
the CRC high byte first; EEVblog reports say firmware 2020+ expects standard Modbus order
(low byte first). Both orders are supported via ``crc_order``.
"""

from __future__ import annotations

from dataclasses import dataclass

# 4-byte registers documented in the manual.
REG_LOAD_ON = 0x010E
REG_MODE = 0x0110
REG_CV_MV = 0x0112
REG_CC_MA = 0x0116
REG_CR_OHM = 0x011A
REG_CW_DECIWATT = 0x011E
REG_U_MEAS_MV = 0x0122
REG_I_MEAS_MA = 0x0126
REG_BULK = 0x0300
REG_BULK_EXT = 0x0301

# Further registers from the vendor sheet KP184_Protocol.xls, see docs/PROTOCOL.md (read-verified on the
# author's KP182 2026-12-02 where marked "ok"). name: (register, unit/scale note)
KNOWN_REGISTERS = {
    "model_id": (0x0001, "KP182 = 1820 (ok), KP184 = 1840"),
    "key_sound": (0x0100, "0/1 (ok)"),
    "key_enable": (0x0102, "0/1"),
    "load_recall": (0x0106, "0/1 restore load state at power-up"),
    "over_temp": (0x0108, "0/1"),
    "remote_sense": (0x010A, "0 local / 1 remote (ok)"),
    "load_on": (REG_LOAD_ON, "0/1 (ok)"),
    "mode": (REG_MODE, "0 CV 1 CC 2 CR 3 CW (ok)"),
    "cv_set": (REG_CV_MV, "mV (ok)"),
    "cc_set": (REG_CC_MA, "mA (ok)"),
    "cr_set": (REG_CR_OHM, "Ohm (ok)"),
    "cw_set": (REG_CW_DECIWATT, "0.1 W (ok)"),
    "u_meas": (REG_U_MEAS_MV, "mV (ok)"),
    "i_meas": (REG_I_MEAS_MA, "mA"),
    "onload_level": (0x012A, "mV load-on threshold (ok)"),
    "slew_up": (0x012C, "0.1 A/ms (ok)"),
    "slew_down": (0x012E, "0.1 A/ms (ok)"),
    "batt_enable": (0x0144, "0/1 (ok)"),
    "batt_end_v": (0x0146, "mV (ok)"),
    "batt_capacity": (0x0148, "Ah or Wh per unit (ok, 0)"),
    "batt_unit": (0x014C, "0 Ah / 1 Wh (ok)"),
}

MODES = {0: "CV", 1: "CC", 2: "CR", 3: "CW"}
SETPOINT_SCALE = {"CV": 1000, "CC": 1000, "CR": 1, "CW": 10}
SETPOINT_UNIT = {"CV": "V", "CC": "A", "CR": "Ohm", "CW": "W"}

HIGH_FIRST = "high"
LOW_FIRST = "low"


def crc16(data: bytes) -> int:
    """Modbus CRC16 (init 0xFFFF, poly 0xA001), as given in the manual's C function."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def append_crc(body: bytes, crc_order: str = HIGH_FIRST) -> bytes:
    crc = crc16(body)
    hi, lo = crc >> 8, crc & 0xFF
    if crc_order == HIGH_FIRST:
        return body + bytes((hi, lo))
    if crc_order == LOW_FIRST:
        return body + bytes((lo, hi))
    raise ValueError(f"crc_order must be {HIGH_FIRST!r} or {LOW_FIRST!r}")


def check_crc(frame: bytes) -> str | None:
    """Return the CRC order that validates ``frame``, or None if neither does."""
    if len(frame) < 3:
        return None
    crc = crc16(frame[:-2])
    tail = (frame[-2], frame[-1])
    if tail == (crc >> 8, crc & 0xFF):
        return HIGH_FIRST
    if tail == (crc & 0xFF, crc >> 8):
        return LOW_FIRST
    return None


def build_write(address: int, register: int, value: int, crc_order: str = HIGH_FIRST) -> bytes:
    """Non-standard FC 0x06 write of one 4-byte register (manual format)."""
    _check_address(address)
    if not 0 <= register <= 0xFFFF:
        raise ValueError("register out of range")
    if not 0 <= value <= 0xFFFFFFFF:
        raise ValueError("value out of range")
    body = bytes((address, 0x06)) + register.to_bytes(2, "big") + b"\x00\x01\x04" + value.to_bytes(4, "big")
    return append_crc(body, crc_order)


def build_bulk_read(address: int, crc_order: str = HIGH_FIRST) -> bytes:
    """Special FC 0x03 read of the common register bank at 0x0300."""
    _check_address(address)
    body = bytes((address, 0x03)) + REG_BULK.to_bytes(2, "big") + b"\x00\x00"
    return append_crc(body, crc_order)


def build_read(address: int, register: int, crc_order: str = HIGH_FIRST) -> bytes:
    """FC03 read of one 4-byte register. The count field must be 00 04 (00 02 gets no reply)."""
    _check_address(address)
    body = bytes((address, 0x03)) + register.to_bytes(2, "big") + b"\x00\x04"
    return append_crc(body, crc_order)


def parse_read(frame: bytes, address: int | None = None) -> int:
    """Reply ``addr 03 04 d1 d2 d3 d4 CRC`` -> 32-bit value."""
    if len(frame) != 9 or frame[1] != 0x03 or frame[2] != 0x04:
        raise ValueError(f"unexpected read reply {frame.hex(' ') or '-'}")
    if address is not None and frame[0] != address:
        raise ValueError(f"reply from address {frame[0]}, expected {address}")
    if check_crc(frame) is None:
        raise ValueError("CRC mismatch")
    return int.from_bytes(frame[3:7], "big")


def build_bulk_read_ext(address: int, crc_order: str = HIGH_FIRST) -> bytes:
    """Extended bulk read 0x0301: D1-D18 as 0x0300 plus battery test data."""
    _check_address(address)
    body = bytes((address, 0x03)) + REG_BULK_EXT.to_bytes(2, "big") + b"\x00\x00"
    return append_crc(body, crc_order)


def write_acknowledged(request: bytes, reply: bytes, allow_echo: bool = False) -> bool:
    """True if ``reply`` acknowledges the FC06 write ``request``.

    Manual: the device echoes the request unchanged. The author's KP182 (2026-12-02) instead
    answers with a short standard-Modbus style frame: addr, 0x06, register, low 16 bits of the
    value, CRC (low byte first), e.g. ``01 06 01 16 03 E8 69 4C`` for CC = 1000 mA.
    The full echo is only accepted with ``allow_echo`` because a TX-RX bridge (no device at all)
    produces exactly that echo. The short ack can only confirm the low 16 bits of the value.
    """
    if reply == request:
        return allow_echo
    if len(reply) != 8 or check_crc(reply) is None:
        return False
    value = int.from_bytes(request[7:11], "big")
    return (reply[:4] == request[:4]
            and int.from_bytes(reply[4:6], "big") == value & 0xFFFF)


@dataclass(frozen=True)
class BulkStatus:
    load_on: bool
    mode: str
    voltage_v: float
    current_a: float
    crc_order: str
    raw: bytes
    battery_test: bool = False  # D2 bit2 (verified 2026-12-02 by toggling BATT on the panel)
    setpoint_raw: int = 0       # D9-D11: setpoint of the active mode (mA / mV / Ohm / 0.1 W)
    slew_up_a_ms: float = 0.0   # D12-D13 in 0.1 A/ms (vendor sheet; 200.0 on the author's unit)
    slew_down_a_ms: float = 0.0  # D14-D15
    onload_level_v: float = 0.0  # D16-D18 mV
    remote_sense: bool = False   # D1 bit3
    flags: tuple = ()            # names of further D1/D2 flag bits that are set
    # Only in the extended 0x0301 reply (None otherwise):
    batt_end_v: float | None = None
    batt_unit: str | None = None
    capacity_ah: float | None = None  # from mAs
    energy_wh: float | None = None    # from mWs

    @property
    def setpoint(self) -> float:
        """Setpoint of the active mode in A, V, Ohm or W."""
        return self.setpoint_raw / SETPOINT_SCALE[self.mode]

    @property
    def power_w(self) -> float:
        return self.voltage_v * self.current_a


def parse_bulk(frame: bytes, address: int | None = None) -> BulkStatus:
    """Parse the bulk-read reply: addr, 0x03, count, D1..Dn, CRC.

    Manual: D1 bit0 = on/off, bits1-2 = mode, D3-D5 = voltage mV, D6-D8 = current mA (24 bit BE).
    The manual's count byte is 0x30 (48) but only lists D1-D18; the length is taken from the frame.
    """
    if len(frame) < 3 + 8 + 2:
        raise ValueError(f"frame too short ({len(frame)} bytes)")
    if frame[1] != 0x03:
        raise ValueError(f"unexpected function code 0x{frame[1]:02X}")
    if address is not None and frame[0] != address:
        raise ValueError(f"reply from address {frame[0]}, expected {address}")
    order = check_crc(frame)
    if order is None:
        raise ValueError("CRC mismatch")
    data = frame[3:-2]
    if len(data) not in (18, 32):
        raise ValueError(f"unexpected bulk length {len(data)} (expected 18 or 32 data bytes)")
    d1 = data[0]
    mode_code = (d1 >> 1) & 0x03
    voltage_mv = int.from_bytes(data[2:5], "big")
    current_ma = int.from_bytes(data[5:8], "big")
    return BulkStatus(
        load_on=bool(d1 & 0x01),
        mode=MODES[mode_code],
        voltage_v=voltage_mv / 1000.0,
        current_a=current_ma / 1000.0,
        crc_order=order,
        raw=bytes(frame),
        battery_test=bool(data[1] & 0x04) if len(data) > 1 else False,
        setpoint_raw=int.from_bytes(data[8:11], "big") if len(data) >= 11 else 0,
        slew_up_a_ms=int.from_bytes(data[11:13], "big") / 10 if len(data) >= 13 else 0.0,
        slew_down_a_ms=int.from_bytes(data[13:15], "big") / 10 if len(data) >= 15 else 0.0,
        onload_level_v=int.from_bytes(data[15:18], "big") / 1000 if len(data) >= 18 else 0.0,
        remote_sense=bool(d1 & 0x08),
        flags=_flags(d1, data[1] if len(data) > 1 else 0),
        **(_ext(data) if len(data) >= 32 else {}),
    )


_D1_FLAGS = {0x10: "OT1", 0x20: "OT2", 0x40: "OVP", 0x80: "OPP"}
_D2_FLAGS = {0x01: "AUTOLOAD", 0x02: "SHORT", 0x08: "DYNA", 0x20: "COMP", 0x40: "OCPT"}


def _flags(d1: int, d2: int) -> tuple:
    return tuple(n for b, n in _D1_FLAGS.items() if d1 & b) + tuple(
        n for b, n in _D2_FLAGS.items() if d2 & b)


def _ext(data: bytes) -> dict:
    """0x0301 tail (vendor sheet, confirmed by EEVblog dumps): D19 half current, D20 unit,
    D21 end signal, D22-24 end V mV, D25-28 capacity mAs, D29-32 energy mWs."""
    return dict(
        batt_unit="Wh" if data[19] else "Ah",
        batt_end_v=int.from_bytes(data[21:24], "big") / 1000,
        capacity_ah=int.from_bytes(data[24:28], "big") / 3600 / 1000,
        energy_wh=int.from_bytes(data[28:32], "big") / 3600 / 1000,
    )


def _check_address(address: int) -> None:
    if not 0 <= address <= 250:
        raise ValueError("address must be 0..250 (0 = broadcast)")
