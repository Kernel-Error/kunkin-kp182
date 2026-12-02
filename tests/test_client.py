import pytest

from kp182 import cli, client
from kp182 import protocol as p


class FakeKP182:
    """Simulates the device: echoes writes (manual behaviour), answers bulk reads."""

    def __init__(self, ack_writes=True, short_ack=True, mode_locked=False):
        self.ack = ack_writes
        self.short_ack = short_ack
        self.mode_locked = mode_locked
        self.on = False
        self.mode = 1
        self.regs = {}
        self.buf = b""
        self.writes = []

    def _bulk(self):
        data = bytearray(18)
        data[0] = (self.mode << 1) | int(self.on)
        data[2:5] = (12000).to_bytes(3, "big")
        data[5:8] = (500 if self.on else 0).to_bytes(3, "big")
        return p.append_crc(bytes((1, 3, 0x1E)) + bytes(data), p.LOW_FIRST)

    def reset_input_buffer(self):
        self.buf = b""

    def write(self, data):
        assert p.check_crc(data) == p.LOW_FIRST
        if data[1] == 0x03:
            self.buf = self._bulk()
        elif data[1] == 0x06:
            reg = int.from_bytes(data[2:4], "big")
            val = int.from_bytes(data[7:11], "big")
            self.writes.append((reg, val))
            if reg == p.REG_MODE and not self.mode_locked:
                self.mode = val
            elif reg == p.REG_LOAD_ON:
                self.on = bool(val)
            self.regs[reg] = val
            if not self.ack:
                self.buf = b""
            elif self.short_ack:
                self.buf = p.append_crc(data[:4] + (val & 0xFFFF).to_bytes(2, "big"), p.LOW_FIRST)
            else:
                self.buf = data

    def flush(self):
        pass

    def read(self, n):
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def close(self):
        pass


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)


def make(dev=None, **kw):
    return client.KP182("x", ser=dev or FakeKP182(), **kw)


def test_status():
    st = make().status()
    assert (st.load_on, st.mode, st.voltage_v) == (False, "CC", 12.0)


def test_set_mode_and_values():
    dev = FakeKP182()
    kp = make(dev)
    kp.set_mode("cv")
    assert kp.status().mode == "CV"
    assert kp.set_value("CC", 1.5) == 1500
    assert kp.set_value("CV", 12.34) == 12340
    assert kp.set_value("CW", 25.5) == 255
    assert kp.set_value("CR", 100) == 100
    assert (p.REG_CC_MA, 1500) in dev.writes


@pytest.mark.parametrize("mode,value", [("CC", 20.01), ("CV", 151), ("CW", 201), ("CC", -1)])
def test_limits_refused_before_sending(mode, value):
    dev = FakeKP182()
    with pytest.raises(ValueError):
        make(dev).set_value(mode, value)
    assert dev.writes == []


def test_mode_change_refused_while_on():
    dev = FakeKP182()
    dev.on = True
    with pytest.raises(client.KP182Error, match="OFF"):
        make(dev).set_mode("CV")
    assert dev.writes == []


def test_unacknowledged_write_raises():
    with pytest.raises(client.KP182Error, match="not acknowledged"):
        make(FakeKP182(ack_writes=False)).set_load(False)


def test_cli_load_on_needs_yes(monkeypatch):
    dev = FakeKP182()
    monkeypatch.setattr(cli, "_client", lambda a: client.KP182("x", ser=dev))
    assert cli.main(["load", "on"]) == 2
    assert dev.writes == []
    assert cli.main(["load", "on", "--yes"]) == 0
    assert dev.on is True


def test_cli_log_csv(monkeypatch, tmp_path):
    dev = FakeKP182()
    monkeypatch.setattr(cli, "_client", lambda a: client.KP182("x", ser=dev))
    out = tmp_path / "log.csv"
    assert cli.main(["log", "--count", "3", "--interval", "0", "--csv", str(out)]) == 0
    lines = out.read_text().splitlines()
    assert lines[0].startswith("time_iso")
    assert len(lines) == 4


def test_short_ack_accepted():
    dev = FakeKP182(short_ack=True)
    assert make(dev).set_value("CV", 100.0) == 100000  # > 16 bit, ack carries low 16 bits


def test_mode_write_ignored_is_reported():
    with pytest.raises(client.KP182Error, match="still CC"):
        make(FakeKP182(short_ack=True, mode_locked=True)).set_mode("CV")


def test_full_echo_rejected_unless_enabled():
    # a TX-RX bridge echoes every frame: must not count as a device ack
    dev = FakeKP182(short_ack=False)
    with pytest.raises(client.KP182Error, match="not acknowledged"):
        make(dev).set_load(False)
    make(FakeKP182(short_ack=False), accept_echo_ack=True).set_load(False)


def test_reply_from_wrong_address_rejected():
    frame = bytearray(FakeKP182()._bulk())
    frame[0] = 2
    with pytest.raises(ValueError, match="address"):
        p.parse_bulk(p.append_crc(bytes(frame[:-2]), p.LOW_FIRST), address=1)


def test_broadcast_address_refused():
    with pytest.raises(ValueError):
        client.KP182("x", address=0, ser=FakeKP182())


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_nonfinite_setpoint_refused(value):
    dev = FakeKP182()
    with pytest.raises(ValueError):
        make(dev).set_value("CC", value)
    assert dev.writes == []
