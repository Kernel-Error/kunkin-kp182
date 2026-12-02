# kp182 – PC control for a serial-modded Kunkin KP182 electronic load

The Kunkin KP182 (150 V / 20 A / 200 W DC electronic load) ships without a PC interface.
Its bigger brother, the KP184, has RS232/RS485 with a Modbus-like protocol. The KP182 board
and firmware turn out to be prepared for it too. With an **isolated** USB-UART adapter on the
right pads, the KP182 speaks the KP184 protocol.

This repo has a small Python tool to read, log and control such a modded KP182 from Linux.
It also has a protocol description verified on a real unit (`docs/PROTOCOL.md`).

> **Warning:** the mod means opening a mains-powered device and voids the warranty. The
> KP182's logic ground has continuity to the **DC input minus** (measured). A non-isolated
> USB-UART adapter would therefore tie the device under test to your PC's ground. Use an
> isolated adapter, and connect only GND, TX and RX. On the tested SH-U09C3 the VCC pin is an
> *output*: wired to the KP182's 3.3 V rail it powered the KP182 controller from USB.
> Everything here is tested on exactly one unit (board `ELOAD_MAIN 20220222 VER:06`, boot
> screen `P182 / 2112 / A000`). Other revisions or firmware may behave differently.

## The mod in short

- RX/TX are taken from the empty footprint **U23** (the ADuM1201 isolator position of the
  KP184), on the side facing the MCU. GND comes from the unpopulated header **JCOM**
  ("GND TX RX 3.3").
- Adapter: DSD TECH SH-U09C3 (FTDI FT232RNL, isolated DC/DC), level jumper on **3V3**.
- Link: 9600 baud 8N1, Modbus address 1 (KP182 menu A.SYST).

## Install

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
```

Optional stable device name `/dev/kp182` (matched by the adapters USB serial; the serial
is only written to `/etc`):

```sh
sudo sh udev/install-udev.sh /dev/ttyUSB1
```

## Usage

```sh
kp182 status                 # on/off, mode, V, I, P, active setpoint, BATT flag
kp182 info --registers       # battery data, slew rates, all known registers (read-only)
kp182 log --interval 1 --csv run.csv          # poll until Ctrl-C, counts errors

# these change the load state
kp182 mode CV                # only while the load is OFF and the battery test is off
kp182 set CC 1.5             # A / V / Ohm / W, KP182 limits are checked before sending
kp182 load on --yes
kp182 load off
kp182 battery --current 0.44 --cutoff 3.0 --csv cell.csv --yes
```

The default port is `/dev/kp182`; use `--port /dev/ttyUSBx` otherwise.

`battery` discharges at constant current. It integrates Ah/Wh on the host and stops at the
cut-off voltage. It also arms the KP182's own battery test with the same end voltage, and
verifies every setting by readback.

- If the PC or USB link goes away, the load keeps running. It still stops on its own once
  the voltage reaches the end voltage. Losing the link does not switch it off immediately.
- The battery test setting stays enabled on the device afterwards.
- `--no-device-batt` disables the device test and relies on the software cut-off only.

## What differs from the manual (on this unit)

- CRC must be sent **low byte first** (standard Modbus). The manual's examples are high
  byte first and get no answer.
- FC06 writes (manual long form) are acknowledged with a **short frame**
  `addr 06 reg value_low16 crc` instead of the documented echo.
- Single-register reads need the count field `00 04`.
- The bulk reply count byte says 0x1E, but 18 data bytes follow.
- Bulk bytes D9–D11 hold the setpoint of the active mode. D2 bit 2 is the battery test flag.
- Register 0x0001 reads **1820** on the KP182 (a KP184 reports 1840).
- Mode writes are acknowledged but ignored while the battery test is enabled.
- 1-byte registers come back with junk in the upper bytes.

Details, frames and the full register table: [`docs/PROTOCOL.md`](docs/PROTOCOL.md).

## Credits

- EEVblog thread "Serial to USB on Kunkin KP184 electronic load". It covers the KP182 U23
  mod hint (interflexo) and the vendor protocol sheet (aristarchus).
- korjaa/kunkin-kp184, tuxmike/KP184, AFract/KP184_Control and cskilbeck/modbus for prior
  protocol work.

## License

MIT, see `LICENSE`.
