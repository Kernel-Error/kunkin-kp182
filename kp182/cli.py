"""CLI for the KP182 serial mod.

Read: loopback (adapter self test), probe (both CRC orders), status, log.
Write (changes the load state): mode, set, load. `load on` needs --yes.
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import datetime

import serial

from . import protocol
from .client import KP182, KP182Error


def _open(port: str, baud: int, timeout: float) -> serial.Serial:
    return serial.Serial(port, baudrate=baud, bytesize=8, parity="N", stopbits=1, timeout=timeout)


def _client(args: argparse.Namespace) -> KP182:
    return KP182(args.port, address=args.address)


def _fmt(st: protocol.BulkStatus) -> str:
    return (f"{'ON ' if st.load_on else 'OFF'} {st.mode} {st.voltage_v:8.3f} V "
            f"{st.current_a:7.3f} A {st.power_w:8.3f} W | set {st.setpoint:g} "
            f"{protocol.SETPOINT_UNIT[st.mode]}{' | BATT' if st.battery_test else ''}")


def cmd_loopback(args: argparse.Namespace) -> int:
    """TX bridged to RX on the adapter: every byte sent must come back."""
    pattern = bytes(range(256))
    ok = True
    for baud in args.bauds:
        with _open(args.port, baud, 1.0) as ser:
            ser.reset_input_buffer()
            ser.write(pattern)
            ser.flush()
            echo = ser.read(len(pattern))
        good = echo == pattern
        ok &= good
        print(f"{baud:>6} baud: sent {len(pattern)} got {len(echo)} -> {'OK' if good else 'FAIL'}")
    return 0 if ok else 1


def cmd_probe(args: argparse.Namespace) -> int:
    """Send the bulk read with both CRC byte orders and report raw replies."""
    found = False
    for baud in args.bauds:
        for order in (protocol.HIGH_FIRST, protocol.LOW_FIRST):
            req = protocol.build_bulk_read(args.address, order)
            with _open(args.port, baud, args.timeout) as ser:
                ser.reset_input_buffer()
                ser.write(req)
                ser.flush()
                reply = ser.read(256)
            echo = reply.startswith(req)
            if echo:  # TX looped back to RX (bridge or half-duplex echo): strip it
                reply = reply[len(req):]
            line = (f"{baud:>6} baud crc={order:<4} TX {req.hex(' ')}{' (echo)' if echo else ''}"
                    f" | RX {reply.hex(' ') or '-'}")
            if reply:
                try:
                    st = protocol.parse_bulk(reply)
                    line += f" | {_fmt(st)}"
                    found = True
                except ValueError as exc:
                    line += f" | parse: {exc}"
            print(line)
            time.sleep(0.3)  # forum: KP184 FW is slow, >=250 ms between polls
    return 0 if found else 1


def cmd_status(args: argparse.Namespace) -> int:
    with _client(args) as kp:
        st = kp.status()
    print(_fmt(st))
    if args.raw:
        print(st.raw.hex(" "))
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    """Read-only dump: extended status + all known single registers."""
    with _client(args) as kp:
        st = kp.status_ext()
        print(_fmt(st))
        print(f"slew up/down {st.slew_up_a_ms:g}/{st.slew_down_a_ms:g} A/ms, load-on level "
              f"{st.onload_level_v:g} V, remote sense {'on' if st.remote_sense else 'off'}, "
              f"flags {','.join(st.flags) or '-'}")
        print(f"battery test {'ON' if st.battery_test else 'off'}: end {st.batt_end_v:g} V, unit "
              f"{st.batt_unit}, capacity {st.capacity_ah:.4f} Ah, energy {st.energy_wh:.4f} Wh")
        if args.registers:
            for name, (reg, note) in protocol.KNOWN_REGISTERS.items():
                try:
                    val = kp.read_register(reg)
                except (KP182Error, ValueError) as exc:
                    val = f"ERR {exc}"
                print(f"  0x{reg:04X} {name:14} {val!s:>10}  {note}")
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    """Poll status, print and optionally write CSV; counts errors (burn-in)."""
    n = errors = 0
    t0 = time.monotonic()
    out = open(args.csv, "w", newline="") if args.csv else None
    writer = csv.writer(out) if out else None
    if writer:
        writer.writerow(["time_iso", "t_s", "load_on", "mode", "voltage_v", "current_a", "power_w"])
    try:
        with _client(args) as kp:
            next_t = time.monotonic()
            while args.count == 0 or n < args.count:
                delay = next_t - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                next_t = max(next_t + args.interval, time.monotonic())
                n += 1
                t = time.monotonic() - t0
                try:
                    st = kp.status()
                except (KP182Error, ValueError, OSError) as exc:
                    errors += 1
                    print(f"{t:8.1f}s ERROR {exc}", file=sys.stderr)
                else:
                    print(f"{t:8.1f}s {_fmt(st)}")
                    if writer:
                        writer.writerow([datetime.now().isoformat(timespec="milliseconds"),
                                         f"{t:.3f}", int(st.load_on), st.mode,
                                         f"{st.voltage_v:.3f}", f"{st.current_a:.3f}",
                                         f"{st.power_w:.3f}"])
                        out.flush()
    except KeyboardInterrupt:
        pass
    finally:
        if out:
            out.close()
    print(f"polls={n} errors={errors}", file=sys.stderr)
    return 0 if errors == 0 else 1


def cmd_battery(args: argparse.Namespace) -> int:
    from . import battery
    if not args.yes:
        print("battery discharge switches the load ON: add --yes", file=sys.stderr)
        return 2
    with _client(args) as kp:
        res = battery.discharge(kp, args.current, args.cutoff, max_v=args.max_v,
                                use_device_batt=not args.no_device_batt,
                                interval=args.interval, max_hours=args.max_hours,
                                csv_path=args.csv)
    print(f"stopped: {res.reason}; load OFF {'confirmed' if res.off_confirmed else 'NOT CONFIRMED'}")
    print(f"duration {res.seconds/3600:.2f} h, {res.samples} samples, {res.errors} read errors")
    v_end = f"{res.v_end:.3f}" if res.v_end is not None else "-"
    print(f"V {res.v_start:.3f} -> {v_end}; host {res.ah:.4f} Ah / {res.wh:.4f} Wh"
          + (f"; device {res.device_ah:.4f} Ah / {res.device_wh:.4f} Wh"
             if res.device_ah is not None else ""))
    return 0 if res.ok else 1


def cmd_mode(args: argparse.Namespace) -> int:
    with _client(args) as kp:
        before = kp.status()
        kp.set_mode(args.mode)
        after = kp.status()
    print(f"mode {before.mode} -> {after.mode}")
    return 0 if after.mode == args.mode.upper() else 1


def cmd_set(args: argparse.Namespace) -> int:
    with _client(args) as kp:
        raw = kp.set_value(args.mode, args.value)
    print(f"{args.mode.upper()} setpoint {args.value} written (raw {raw}), acknowledged")
    return 0


def cmd_load(args: argparse.Namespace) -> int:
    on = args.state == "on"
    if on and not args.yes:
        print("refusing to switch the load ON without --yes", file=sys.stderr)
        return 2
    with _client(args) as kp:
        kp.set_load(on)
        st = kp.status()
    print(_fmt(st))
    return 0 if st.load_on == on else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="kp182")
    p.add_argument("--port", default="/dev/kp182", help="serial device (default /dev/kp182)")
    p.add_argument("--address", type=int, default=1)
    sub = p.add_subparsers(dest="cmd", required=True)

    lb = sub.add_parser("loopback", help="adapter self test with TX-RX bridged")
    lb.add_argument("--bauds", type=int, nargs="+", default=[9600, 115200])
    lb.set_defaults(func=cmd_loopback)

    pr = sub.add_parser("probe", help="read-only bulk read, both CRC orders")
    pr.add_argument("--bauds", type=int, nargs="+", default=[9600])
    pr.add_argument("--timeout", type=float, default=0.5)
    pr.set_defaults(func=cmd_probe)

    st = sub.add_parser("status", help="read on/off, mode, V, I, P")
    st.add_argument("--raw", action="store_true")
    st.set_defaults(func=cmd_status)

    inf = sub.add_parser("info", help="read-only: extended status, battery data, registers")
    inf.add_argument("--registers", action="store_true", help="also read all known registers")
    inf.set_defaults(func=cmd_info)

    lg = sub.add_parser("log", help="poll status (and CSV), count errors")
    lg.add_argument("--interval", type=float, default=0.5)
    lg.add_argument("--count", type=int, default=0, help="0 = until Ctrl-C")
    lg.add_argument("--csv")
    lg.set_defaults(func=cmd_log)

    bt = sub.add_parser("battery", help="WRITE: CC discharge with cut-off, logs capacity")
    bt.add_argument("--current", type=float, required=True, help="A")
    bt.add_argument("--cutoff", type=float, required=True, help="end voltage V")
    bt.add_argument("--max-v", type=float, default=4.5, help="refuse above this OCV")
    bt.add_argument("--interval", type=float, default=2.0)
    bt.add_argument("--max-hours", type=float, default=12.0)
    bt.add_argument("--csv")
    bt.add_argument("--no-device-batt", action="store_true",
                    help="software cut-off only (default also arms the KP182 BATT test)")
    bt.add_argument("--yes", action="store_true")
    bt.set_defaults(func=cmd_battery)

    md = sub.add_parser("mode", help="WRITE: set mode (load must be OFF)")
    md.add_argument("mode", choices=["CC", "CV", "CR", "CW", "cc", "cv", "cr", "cw"])
    md.set_defaults(func=cmd_mode)

    se = sub.add_parser("set", help="WRITE: setpoint in A / V / Ohm / W")
    se.add_argument("mode", choices=["CC", "CV", "CR", "CW", "cc", "cv", "cr", "cw"])
    se.add_argument("value", type=float)
    se.set_defaults(func=cmd_set)

    ld = sub.add_parser("load", help="WRITE: switch the load on/off")
    ld.add_argument("state", choices=["on", "off"])
    ld.add_argument("--yes", action="store_true", help="required for 'on'")
    ld.set_defaults(func=cmd_load)

    args = p.parse_args(argv)
    for name in ("interval", "timeout"):
        val = getattr(args, name, None)
        if val is not None and not (val == val and 0 <= val < float("inf")):
            p.error(f"--{name} must be a finite number >= 0")
    if getattr(args, "count", 0) < 0:
        p.error("--count must be >= 0")
    try:
        return args.func(args)
    except (KP182Error, ValueError, OSError, serial.SerialException) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
