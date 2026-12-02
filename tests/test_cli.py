from kp182 import cli, protocol as p


class FakeSerial:
    """Echoes every write (like a TX-RX bridge) and optionally appends a device reply."""

    def __init__(self, reply=b""):
        self.reply = reply
        self.buf = b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def reset_input_buffer(self):
        self.buf = b""

    def write(self, data):
        self.buf += data + self.reply

    def flush(self):
        pass

    def read(self, n):
        out, self.buf = self.buf[:n], self.buf[n:]
        return out


def _bulk(order):
    data = bytearray(18)
    data[0] = 0b011
    data[2:5] = (5000).to_bytes(3, "big")
    data[5:8] = (250).to_bytes(3, "big")
    return p.append_crc(bytes((1, 3, 18)) + bytes(data), order)


def test_loopback_ok(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_open", lambda *a: FakeSerial())
    assert cli.main(["--port", "x", "loopback", "--bauds", "9600"]) == 0
    assert "OK" in capsys.readouterr().out


def test_probe_strips_echo_and_parses(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_open", lambda *a: FakeSerial(_bulk(p.LOW_FIRST)))
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    assert cli.main(["--port", "x", "probe"]) == 0
    out = capsys.readouterr().out
    assert "(echo)" in out
    assert "ON  CC    5.000 V   0.250 A" in out and "set " in out


def test_probe_no_reply(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_open", lambda *a: FakeSerial())
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    assert cli.main(["--port", "x", "probe"]) == 1
    assert "RX -" in capsys.readouterr().out
