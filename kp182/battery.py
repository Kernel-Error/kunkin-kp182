"""Constant-current battery discharge controlled from the PC.

Two independent cut-offs: the software stops at ``cutoff_v`` and, optionally, the KP182's own
battery test (BATT, end voltage register 0x0146) switches the load off by itself when the
voltage drops below the end voltage - also if the PC or the USB link is gone by then. The device
cut-off is voltage-triggered only: losing the link does NOT switch the load off immediately.

Capacity is integrated on the host (trapezoid between samples; the few seconds before the first
and after the last sample are not counted) and, with BATT, also read from the device counter
(0x0301, mAs/mWs) as the difference between start and end.
"""

from __future__ import annotations

import csv
import math
import signal
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from .client import KP182, KP182Error

REG_BATT_ENABLE = 0x0144
REG_BATT_END_MV = 0x0146
MAX_POWER_W = 200.0
OFF_ATTEMPTS = 5


@dataclass
class Result:
    reason: str
    ok: bool = True
    off_confirmed: bool = False
    seconds: float = 0.0
    ah: float = 0.0
    wh: float = 0.0
    device_ah: float | None = None
    device_wh: float | None = None
    v_start: float = 0.0
    v_end: float | None = None
    samples: int = 0
    errors: int = 0
    rows: list = field(default_factory=list)


def validate(current_a: float, cutoff_v: float, max_v: float, interval: float,
             max_hours: float, confirm_samples: int) -> None:
    for name, val in (("current", current_a), ("cutoff", cutoff_v), ("max_v", max_v),
                      ("interval", interval), ("max_hours", max_hours)):
        if not math.isfinite(val) or val <= 0:
            raise ValueError(f"{name} must be a positive finite number, got {val}")
    if round(current_a * 1000) < 1 or current_a > 20:
        raise ValueError("current must be 0.001..20 A")
    if not cutoff_v < max_v <= 150:
        raise ValueError("need 0 < cutoff < max_v <= 150 V")
    if not isinstance(confirm_samples, int) or confirm_samples < 1:
        raise ValueError("confirm_samples must be an integer >= 1")


def precheck(v_open: float, current_a: float, cutoff_v: float, max_v: float) -> None:
    if v_open > max_v:
        raise ValueError(f"open-circuit voltage {v_open:.3f} V above max {max_v} V – wrong battery?")
    if v_open <= cutoff_v + 0.05:
        raise ValueError(f"open-circuit voltage {v_open:.3f} V already at/below cut-off {cutoff_v} V")
    if v_open * current_a > MAX_POWER_W:
        raise ValueError(f"{v_open:.2f} V x {current_a} A exceeds {MAX_POWER_W} W")


def switch_off(kp: KP182) -> bool:
    """Try hard to get the load OFF and confirm it by readback. Ctrl-C is deferred meanwhile."""
    try:
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:  # not in the main thread
        old = None
    try:
        for _ in range(OFF_ATTEMPTS):
            try:
                kp.set_load(False)
            except (KP182Error, ValueError, OSError):
                pass
            try:
                if not kp.status().load_on:
                    return True
            except (KP182Error, ValueError, OSError):
                pass
        return False
    finally:
        if old is not None:
            signal.signal(signal.SIGINT, old)


def _configure(kp: KP182, current_a: float, cutoff_v: float, use_device_batt: bool) -> None:
    """Set up and verify by readback; an ack alone does not prove a value was applied."""
    end_mv = round(cutoff_v * 1000)
    if use_device_batt:
        kp.write_register(REG_BATT_END_MV, end_mv)
        kp.write_register(REG_BATT_ENABLE, 1)
        if kp.read_register(REG_BATT_END_MV) != end_mv:
            raise KP182Error("device end voltage readback differs")
    else:
        kp.write_register(REG_BATT_ENABLE, 0)
        kp.set_mode("CC")
    raw = kp.set_value("CC", current_a)
    st = kp.status()
    if st.battery_test != use_device_batt:
        raise KP182Error(f"battery test flag is {st.battery_test}, expected {use_device_batt}")
    if st.mode != "CC" or st.setpoint_raw != raw:
        raise KP182Error(f"readback mode {st.mode} setpoint {st.setpoint_raw}, expected CC {raw}")


def discharge(kp: KP182, current_a: float, cutoff_v: float, *, max_v: float = 4.5,
              use_device_batt: bool = True, interval: float = 2.0, max_hours: float = 12.0,
              confirm_samples: int = 3, max_errors: int = 10, csv_path: str | None = None,
              clock: Callable[[], float] = time.monotonic,
              sleep: Callable[[float], None] = time.sleep,
              echo: Callable[[str], None] = print) -> Result:
    validate(current_a, cutoff_v, max_v, interval, max_hours, confirm_samples)
    st = kp.status()
    if st.load_on:
        raise KP182Error("load is ON – switch it off before starting")
    precheck(st.voltage_v, current_a, cutoff_v, max_v)
    res = Result(reason="?", v_start=st.voltage_v)
    dev0: tuple[float, float] | None = None

    out = open(csv_path, "w", newline="") if csv_path else None
    writer = csv.writer(out) if out else None
    if writer:
        writer.writerow(["time_iso", "t_s", "voltage_v", "current_a", "power_w", "ah", "wh",
                         "load_on"])
    try:
        _configure(kp, current_a, cutoff_v, use_device_batt)
        if use_device_batt:
            ext0 = kp.status_ext()
            dev0 = (ext0.capacity_ah, ext0.energy_wh)
        kp.set_load(True)
        t0 = clock()
        deadline = t0 + max_hours * 3600
        last_t = last_i = last_p = None
        below = 0
        first = True
        while True:
            if not first:
                sleep(max(0.0, min(interval, deadline - clock())))
            first = False
            now = clock()
            try:
                st = kp.status()
            except (KP182Error, ValueError, OSError) as exc:
                res.errors += 1
                echo(f"read error {res.errors}: {exc}")
                if res.errors >= max_errors:
                    res.reason, res.ok = "too many read errors", False
                    break
                if now >= deadline:
                    res.reason = f"max duration {max_hours} h"
                    break
                continue
            # stop decisions first, logging afterwards
            stop = None
            if not st.load_on:
                stop = "load switched off by the device (BATT end voltage or protection)"
            else:
                below = below + 1 if st.voltage_v <= cutoff_v else 0
                if below >= confirm_samples:
                    stop = f"software cut-off {cutoff_v} V"
                elif now >= deadline:
                    stop = f"max duration {max_hours} h"
            if stop and st.load_on:
                switch_off(kp)
            if last_t is not None:
                dt = now - last_t
                res.ah += (last_i + st.current_a) / 2 * dt / 3600
                res.wh += (last_p + st.power_w) / 2 * dt / 3600
            last_t, last_i, last_p = now, st.current_a, st.power_w
            res.samples += 1
            res.seconds = now - t0
            res.v_end = st.voltage_v
            row = [datetime.now().isoformat(timespec="seconds"), f"{res.seconds:.1f}",
                   f"{st.voltage_v:.3f}", f"{st.current_a:.3f}", f"{st.power_w:.3f}",
                   f"{res.ah:.5f}", f"{res.wh:.5f}", int(st.load_on)]
            res.rows.append(row)
            if writer:
                writer.writerow(row)
                out.flush()
            echo(f"{res.seconds:8.0f}s {st.voltage_v:6.3f} V {st.current_a:6.3f} A "
                 f"{res.ah:7.4f} Ah {res.wh:7.4f} Wh")
            if stop:
                res.reason = stop
                break
    except KeyboardInterrupt:
        res.reason, res.ok = "interrupted", False
    except Exception as exc:
        res.reason, res.ok = f"error: {exc}", False
        raise
    finally:
        res.off_confirmed = switch_off(kp)
        if out:
            out.close()
    if dev0 is not None:
        try:
            ext = kp.status_ext()
            res.device_ah = ext.capacity_ah - dev0[0]
            res.device_wh = ext.energy_wh - dev0[1]
        except (KP182Error, ValueError, OSError):
            pass
    if not res.off_confirmed:
        res.ok = False
    return res
