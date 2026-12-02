import pytest

from kp182 import battery, client
from kp182 import protocol as p


class FakeBattery:
    """KP182 + Li-ion cell: voltage drops linearly with drawn charge; short write acks."""

    def __init__(self, v_full=4.2, v_empty=3.0, capacity_ah=0.01, device_cutoff=True):
        self.v_full, self.v_empty, self.cap = v_full, v_empty, capacity_ah
        self.device_cutoff = device_cutoff
        self.used_ah = 0.0
        self.on = False
        self.mode = 1
        self.batt = False
        self.end_mv = 0
        self.cc_ma = 500
        self.buf = b""
        self.dt = 0.0

    def voltage(self):
        v = self.v_full - (self.v_full - self.v_empty) * self.used_ah / self.cap
        return v - (0.05 if self.on else 0.0)

    def advance(self, seconds):
        if self.on:
            self.used_ah += self.cc_ma / 1000 * seconds / 3600
            if self.batt and self.device_cutoff and self.voltage() * 1000 <= self.end_mv:
                self.on = False

    def _bulk(self, ext):
        n = 32 if ext else 18
        data = bytearray(n)
        data[0] = (self.mode << 1) | int(self.on)
        data[1] = 0x04 if self.batt else 0
        mv = round(self.voltage() * 1000)
        ma = self.cc_ma if self.on else 0
        data[2:5] = mv.to_bytes(3, "big")
        data[5:8] = ma.to_bytes(3, "big")
        data[8:11] = self.cc_ma.to_bytes(3, "big")  # active-mode setpoint (CC)
        if ext:
            data[24:28] = round(self.used_ah * 3.6e6).to_bytes(4, "big")
        return p.append_crc(bytes((1, 3, 0x1F if ext else 0x1E)) + bytes(data), p.LOW_FIRST)

    def reset_input_buffer(self):
        self.buf = b""

    def write(self, f):
        if f[1] == 0x03:
            reg = int.from_bytes(f[2:4], "big")
            if reg in (0x0300, 0x0301):
                self.buf = self._bulk(reg == 0x0301)
            else:
                val = {battery.REG_BATT_END_MV: self.end_mv}.get(reg, 0)
                self.buf = p.append_crc(bytes((1, 3, 4)) + val.to_bytes(4, "big"), p.LOW_FIRST)
            return
        if getattr(self, "fail_writes", 0) > 0:
            self.fail_writes -= 1
            self.buf = b""
            return
        reg = int.from_bytes(f[2:4], "big")
        val = int.from_bytes(f[7:11], "big")
        if reg == p.REG_LOAD_ON:
            self.on = bool(val)
        elif reg == p.REG_MODE and not self.batt:
            self.mode = val
        elif reg == p.REG_CC_MA:
            self.cc_ma = val
        elif reg == battery.REG_BATT_ENABLE and not getattr(self, "ignore_batt", False):
            self.batt = bool(val)
            if self.batt:
                self.mode = 1
        elif reg == battery.REG_BATT_END_MV:
            self.end_mv = val
        self.buf = p.append_crc(f[:4] + (val & 0xFFFF).to_bytes(2, "big"), p.LOW_FIRST)

    def flush(self):
        pass

    def read(self, n):
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def close(self):
        pass


def run(dev, **kw):
    clock = {"t": 0.0}

    def sleep(s):
        clock["t"] += s
        dev.advance(s)

    kp = client.KP182("x", ser=dev)
    kw.setdefault("interval", 10)
    return battery.discharge(kp, kw.pop("current_a", 0.5), kw.pop("cutoff_v", 3.0),
                             clock=lambda: clock["t"], sleep=sleep, echo=lambda s: None, **kw)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(client.time, "sleep", lambda s: None)


def test_device_cutoff_and_capacity():
    dev = FakeBattery()
    res = run(dev, interval=1)  # host loses at most half of the last interval
    assert "device" in res.reason
    assert dev.on is False
    assert res.ah == pytest.approx(dev.used_ah, rel=0.05)
    assert res.device_ah == pytest.approx(dev.used_ah, rel=0.01)
    assert dev.end_mv == 3000 and dev.batt


def test_software_cutoff_without_device_batt():
    dev = FakeBattery(device_cutoff=False)
    res = run(dev, use_device_batt=False)
    assert res.reason.startswith("software cut-off")
    assert dev.on is False and not dev.batt


def test_max_duration_stops_and_switches_off():
    dev = FakeBattery(capacity_ah=100)
    res = run(dev, max_hours=0.01)
    assert res.reason.startswith("max duration")
    assert dev.on is False


@pytest.mark.parametrize("v_full,msg", [(4.8, "above max"), (3.02, "below cut-off")])
def test_precheck_refuses(v_full, msg):
    dev = FakeBattery(v_full=v_full)
    with pytest.raises(ValueError, match=msg):
        run(dev)
    assert dev.on is False


def test_csv_written(tmp_path):
    out = tmp_path / "d.csv"
    run(FakeBattery(), csv_path=str(out))
    lines = out.read_text().splitlines()
    assert lines[0].startswith("time_iso") and len(lines) > 3


def test_ignored_batt_config_aborts_with_load_off():
    dev = FakeBattery()
    dev.ignore_batt = True
    with pytest.raises(client.KP182Error, match="battery test flag"):
        run(dev)
    assert dev.on is False


def test_no_device_batt_disables_batt():
    dev = FakeBattery(device_cutoff=False)
    dev.batt = True
    run(dev, use_device_batt=False)
    assert dev.batt is False


def test_interrupt_switches_off():
    dev = FakeBattery(capacity_ah=100)
    calls = {"n": 0}

    def sleep(s):
        calls["n"] += 1
        dev.advance(s)
        if calls["n"] == 3:
            raise KeyboardInterrupt

    kp = client.KP182("x", ser=dev)
    res = battery.discharge(kp, 0.5, 3.0, interval=10, sleep=sleep, echo=lambda s: None)
    assert res.reason == "interrupted" and not res.ok
    assert res.off_confirmed and dev.on is False


def test_switch_off_retries_after_failed_write():
    dev = FakeBattery()
    dev.on = True
    dev.fail_writes = 2
    assert battery.switch_off(client.KP182("x", ser=dev)) is True
    assert dev.on is False


@pytest.mark.parametrize("kw", [dict(current_a=float("nan")), dict(current_a=0.0),
                                dict(cutoff_v=5.0), dict(interval=-1)])
def test_invalid_parameters_refused(kw):
    dev = FakeBattery()
    with pytest.raises(ValueError):
        run(dev, **kw)
    assert dev.on is False


def test_power_limit_precheck():
    with pytest.raises(ValueError, match="200"):
        battery.precheck(50.0, 5.0, 3.0, 60.0)
