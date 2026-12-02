import pytest

from kp182 import protocol as p

# Example frames printed in the KP182/KP184 manual (CRC appended high byte first).
MANUAL_FRAMES = {
    "set_cc_2000ma": ("01 06 01 16 00 01 04 00 00 07 D0 0C 9D", p.REG_CC_MA, 2000),
    "set_cv_20v": ("01 06 01 12 00 01 04 00 00 4E 20 2B AB", p.REG_CV_MV, 20000),
    "set_mode_cc": ("01 06 01 10 00 01 04 00 00 00 01 4A DF", p.REG_MODE, 1),
    "load_on": ("01 06 01 0E 00 01 04 00 00 00 01 CA 5F", p.REG_LOAD_ON, 1),
}


@pytest.mark.parametrize("name", MANUAL_FRAMES)
def test_build_write_matches_manual(name):
    hexframe, reg, value = MANUAL_FRAMES[name]
    assert p.build_write(1, reg, value) == bytes.fromhex(hexframe)


def test_bulk_read_matches_manual():
    assert p.build_bulk_read(1) == bytes.fromhex("01 03 03 00 00 00 8E 45")


def test_low_first_swaps_crc_bytes():
    hi = p.build_bulk_read(1, p.HIGH_FIRST)
    lo = p.build_bulk_read(1, p.LOW_FIRST)
    assert hi[:-2] == lo[:-2]
    assert hi[-2:] == lo[-2:][::-1]
    assert p.check_crc(hi) == p.HIGH_FIRST
    assert p.check_crc(lo) == p.LOW_FIRST


def test_check_crc_rejects_corruption():
    frame = bytearray(p.build_bulk_read(1))
    frame[3] ^= 0xFF
    assert p.check_crc(bytes(frame)) is None


def test_invalid_args():
    with pytest.raises(ValueError):
        p.build_bulk_read(251)
    with pytest.raises(ValueError):
        p.build_write(1, 0x10000, 0)
    with pytest.raises(ValueError):
        p.append_crc(b"\x01", "middle")


def _bulk_reply(d1, mv, ma, order, n=18):
    data = bytearray(n)
    data[0] = d1
    data[2:5] = mv.to_bytes(3, "big")
    data[5:8] = ma.to_bytes(3, "big")
    body = bytes((1, 0x03, n)) + bytes(data)
    return p.append_crc(body, order)


@pytest.mark.parametrize("order", [p.HIGH_FIRST, p.LOW_FIRST])
def test_parse_bulk(order):
    # load on (bit0), mode CC (code 1 in bits 1-2), 12.345 V, 1.5 A
    st = p.parse_bulk(_bulk_reply(0b011, 12345, 1500, order))
    assert st.load_on is True
    assert st.mode == "CC"
    assert st.voltage_v == pytest.approx(12.345)
    assert st.current_a == pytest.approx(1.5)
    assert st.power_w == pytest.approx(18.5175)
    assert st.crc_order == order


def test_parse_bulk_errors():
    with pytest.raises(ValueError, match="short"):
        p.parse_bulk(b"\x01\x03\x00")
    bad = bytearray(_bulk_reply(0, 0, 0, p.HIGH_FIRST))
    bad[-1] ^= 0x01
    with pytest.raises(ValueError, match="CRC"):
        p.parse_bulk(bytes(bad))
    wrong_fc = bytearray(_bulk_reply(0, 0, 0, p.HIGH_FIRST))
    wrong_fc[1] = 0x06
    with pytest.raises(ValueError, match="function code"):
        p.parse_bulk(bytes(p.append_crc(bytes(wrong_fc[:-2]))))


# First real reply from the author's modded KP182 (2026-12-02, addr 1, 9600 baud, load OFF, CC,
# no input). Count byte says 0x1E but only 18 data bytes follow; CRC is low byte first.
REAL_KP182_REPLY = bytes.fromhex(
    "01 03 1e 02 04 00 00 00 00 00 00 00 01 f4 07 d0 07 d0 00 00 00 e9 dd"
)


def test_parse_real_kp182_reply():
    st = p.parse_bulk(REAL_KP182_REPLY)
    assert st.crc_order == p.LOW_FIRST
    assert st.load_on is False
    assert st.mode == "CC"
    assert st.voltage_v == 0.0
    assert st.current_a == 0.0


# Real short acks from the author's KP182 (2026-12-02) to manual-format FC06 writes.
@pytest.mark.parametrize("reg,value,ack", [
    (p.REG_CC_MA, 1000, "01 06 01 16 03 e8 69 4c"),
    (p.REG_CC_MA, 500, "01 06 01 16 01 f4 69 e5"),
    (p.REG_MODE, 0, "01 06 01 10 00 00 89 f3"),
    (p.REG_MODE, 1, "01 06 01 10 00 01 48 33"),
])
def test_real_short_acks(reg, value, ack):
    req = p.build_write(1, reg, value, p.LOW_FIRST)
    assert p.write_acknowledged(req, bytes.fromhex(ack))
    assert p.write_acknowledged(req, req, allow_echo=True)  # manual-style echo only on request
    assert not p.write_acknowledged(req, req)


def test_ack_rejects_wrong_value_and_garbage():
    req = p.build_write(1, p.REG_CC_MA, 1000, p.LOW_FIRST)
    assert not p.write_acknowledged(req, bytes.fromhex("01 06 01 16 01 f4 69 e5"))
    assert not p.write_acknowledged(req, b"")
    bad = bytearray.fromhex("01 06 01 16 03 e8 69 4c")
    bad[-1] ^= 1
    assert not p.write_acknowledged(req, bytes(bad))


# Real bulk replies 2026-12-02 after switching modes (BATT off); D9-D11 = active-mode setpoint.
@pytest.mark.parametrize("frame,mode,setpoint,batt", [
    ("01 03 1e 00 00 00 00 00 00 00 00 01 d4 c1 07 d0 07 d0 00 00 00 3a df", "CV", 120.001, False),
    ("01 03 1e 04 00 00 00 00 00 00 00 00 01 f4 07 d0 07 d0 00 00 00 4b 95", "CR", 500, False),
    ("01 03 1e 06 00 00 00 00 00 00 00 00 00 00 07 d0 07 d0 00 00 00 e9 0a", "CW", 0.0, False),
    ("01 03 1e 02 00 00 00 00 00 00 00 00 01 f4 07 d0 07 d0 00 00 00 ab 1c", "CC", 0.5, False),
    ("01 03 1e 02 04 00 00 00 00 00 00 00 01 f4 07 d0 07 d0 00 00 00 e9 dd", "CC", 0.5, True),
])
def test_real_mode_frames(frame, mode, setpoint, batt):
    st = p.parse_bulk(bytes.fromhex(frame))
    assert st.mode == mode
    assert st.setpoint == pytest.approx(setpoint)
    assert st.battery_test is batt


def test_build_read_matches_device_format():
    assert p.build_read(1, 0x0001, p.LOW_FIRST)[:6] == bytes.fromhex("01 03 00 01 00 04")


@pytest.mark.parametrize("reply,value", [
    ("01 03 04 00 00 07 1c f9 ca", 1820),     # model id KP182
    ("01 03 04 00 01 d4 c1 35 63", 120001),   # CV setpoint mV
    ("01 03 04 00 00 0b b8 fd 71", 3000),     # battery end voltage mV
])
def test_parse_read_real(reply, value):
    assert p.parse_read(bytes.fromhex(reply)) == value


def test_parse_read_rejects():
    with pytest.raises(ValueError):
        p.parse_read(bytes.fromhex("01 03 04 00 00 07 1c f9 cb"))
    with pytest.raises(ValueError):
        p.parse_read(b"")


REAL_0301 = bytes.fromhex(
    "01 03 1f 02 00 00 2e de 00 00 00 00 01 f4 07 d0 07 d0 00 00 00 00 01 00 00 0b b8"
    " 00 00 00 00 00 00 00 00 be 67")


def test_parse_real_0301():
    st = p.parse_bulk(REAL_0301)
    assert st.voltage_v == pytest.approx(11.998)
    assert (st.slew_up_a_ms, st.slew_down_a_ms, st.onload_level_v) == (200.0, 200.0, 0.0)
    assert (st.batt_unit, st.batt_end_v, st.capacity_ah, st.energy_wh) == ("Wh", 3.0, 0.0, 0.0)
    assert st.flags == ()


def test_parse_eevblog_0301_capacity():
    # PaWill68, EEVblog p125 (KP184): 640000 mAs / 2273224 mWs
    f = bytes.fromhex("01 03 1F 03 05 00 0D C1 00 07 D0 00 07 D0 00 FA 00 FA 00 07 D0 00 00 00"
                      " 00 0A F0 00 09 C4 00 00 22 A3 C8")
    st = p.parse_bulk(p.append_crc(f, p.LOW_FIRST))
    assert st.capacity_ah == pytest.approx(640000 / 3.6e6)
    assert st.energy_wh == pytest.approx(0x0022A3C8 / 3.6e6)
    assert st.battery_test and "AUTOLOAD" in st.flags
