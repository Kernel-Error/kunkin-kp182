# KP182 serial protocol – verified on the author's modded unit

Unit: the author's KP182, boot screen `P182 / 2112 / A000`, board "ELOAD_MAIN 20220222 VER:06", model ID
register = 1820. Link: `/dev/kp182`, 9600 8N1, address 1. Status 2026-12-02.

Sources: the KP182/KP184 user manual (Ver1.0 2017.09) and the vendor protocol sheet
`KP184_Protocol.xls`. The sheet was posted by aristarchus in the EEVblog thread on
2020-07-21 and came from Kunkin via an eBay seller; it is not included here. Download:
https://www.eevblog.com/forum/testgear/serial-to-usb-on-kunkin-kp184-electronic-load/?action=dlattach;attach=1027760
It is mostly Chinese and has KP182 and KP184 menu sheets. Further
sources: EEVblog thread "serial-to-usb-on-kunkin-kp184-electronic-load" (14 pages),
github.com/korjaa/kunkin-kp184 (Apache-2.0), tuxmike/KP184 (MIT), AFract/KP184_Control (GPL-3.0),
cskilbeck/modbus.

## Framing

- CRC16 Modbus (init 0xFFFF, poly 0xA001).
  - **This unit wants the CRC low byte first (standard Modbus)** and replies the same way.
  - The manual prints all examples high byte first; this unit does not answer those
    frames (FW2020+ behaviour, per EEVblog).
- The device sends nothing unsolicited. Keep ≥ 0.3 s between requests (the tool enforces it).

## Read

| Request | Reply | Status |
|---|---|---|
| `01 03 03 00 00 00 CRC` bulk | `01 03 1E` + **18** data bytes + CRC (count byte lies) | verified |
| `01 03 03 01 00 00 CRC` extended bulk | `01 03 1F` + **32** data bytes + CRC | verified |
| `01 03 RR RR 00 04 CRC` single register (count must be 00 04) | `01 03 04 d1 d2 d3 d4 CRC` | verified |

Bulk data bytes (0x0300 = D1–D18, 0x0301 = D1–D32):

| Byte | Meaning | Status |
|---|---|---|
| D1 | bit0 load on, bits1–2 mode (0 CV 1 CC 2 CR 3 CW), bit3 remote sense, bit4/5 over-temp 1/2, bit6 OVP, bit7 OPP | bit0–2 verified, rest vendor sheet |
| D2 | bit0 auto-load at power-up, bit1 SHORT, **bit2 battery test**, bit3 DYNA, bit5 compare, bit6 OCP test | bit2 verified (toggled BATT) |
| D3–D5 | measured voltage mV | verified (11.998 V vs. 12.00 V PSU) |
| D6–D8 | measured current mA | verified (0.500 A vs. 0.501 A PSU) |
| D9–D11 | **setpoint of the active mode** (mA / mV / Ω / 0.1 W) | verified in all 4 modes |
| D12–D13 / D14–D15 | slew up / down, 0.1 A/ms | verified = registers 0x012C/0x012E (2000 = 200.0 A/ms) |
| D16–D18 | load-on threshold mV | matches 0x012A (0) |
| D19 / D20 / D21 | half-current / unit (1 = Wh) / end signal | unit verified (display shows WH) |
| D22–D24 | battery end voltage mV | verified = 0x0146 (3000) |
| D25–D28 / D29–D32 | capacity mAs / energy mWs | 0 so far; units from EEVblog dumps |

## Single registers (4 bytes each), read-verified 2026-12-02

| Reg | Name | Value on the author's unit |
|---|---|---|
| 0x0001 | model ID | 1820 (KP184 reports 1840) – no firmware version |
| 0x0100 | key sound | 1 |
| 0x0102 | key enable | 0 (meaning of 0/1 disputed; tuxmike inverts it) |
| 0x0106 | load recall at power-up | 0 |
| 0x0108 | over-temp flag | 0 |
| 0x010A | remote sense | 0 (local) |
| 0x010E | load on | 0/1 (also written) |
| 0x0110 | mode | 1 = CC (also written) |
| 0x0112 / 0x0116 / 0x011A / 0x011E | CV mV / CC mA / CR Ω / CW 0.1 W setpoints | 120001 / 500 / 500 / 0 |
| 0x0122 / 0x0126 | U / I measured | mV / mA |
| 0x012A | load-on threshold mV | 0 |
| 0x012C / 0x012E | slew up / down 0.1 A/ms | 2000 / 2000 |
| 0x0144 | battery test enable (1 byte) | 0; when enabled reads 0x02040001 – upper bytes are junk (D1/D2-like), use the low byte (korjaa has a similar 'payload cut workaround') |
| 0x0146 | battery end voltage mV | 3000 |
| 0x0148 | battery capacity | 0 |
| 0x014C | battery unit 0 Ah / 1 Wh | 1 |

Not read yet (vendor sheet): 0x0104 series/parallel, 0x010C SHORT, 0x0124 "VA measure",
0x0131 PASS/FAIL out, 0x0132–0x0140 DYNA, 0x014A half current, 0x014E end signal,
0x0180–0x018A compare, 0x0190–0x0196 OCP test.

## Write (FC06, manual long form)

- Request: `01 06 RR RR 00 01 04 v v v v CRC`.
- **Reply on this unit is a short ack** `01 06 RR RR vlo16 CRC` (8 bytes), not the full echo
  from the manual. korjaa/kunkin-kp184 expects the same, so it is newer-firmware behaviour.
- Verified writes: 0x0116 CC setpoint, 0x010E load on/off, 0x0110 mode.
  - Mode writes are acked but **ignored while the battery test is on**, which forces CC.
- FC10 (multi-register) is in the vendor sheet, but nobody has published a working use. Not
  tried.
- Known from others: several battery/compare/DYNA registers reportedly ignore writes
  (tuxmike, interflexo manual p.40).

## Observations

- With PC control active, the KP182 shows the lock annunciator (photo 2026-12-02).
- Burn-in 2026-12-02: RD6006 12 V source, KP182 CC 0.5 A, 120 polls (~2.6 min), 0 errors.
  - KP182 read 11.957 V ±3 mV and 0.500 A; the RD6006 display showed 12.00 V / 0.501 A /
    6.01 W.
  - The ~43 mV gap is most likely lead/contact drop (≈86 mΩ at 0.5 A), since the KP182
    measures at its terminals (inference, not measured separately). Remote sense would
    remove it.
  - A separate multimeter at the KP182 terminals agreed with the KP182 reading to the third
    decimal (author's measurement).
- Battery test (BATT) behaviour 2026-12-02: with BATT enabled and end voltage 3.0 V, the load
  switches itself off within ~1 s once the terminal voltage under load drops below the end
  voltage, as the manual describes. The device's mAs counter kept counting across runs (it is
  only cleared by "Clear" / writing 0x0148).
- Battery test counters 2026-12-02: the device's 0x0301 capacity/energy (mAs/mWs) agreed with the host
  trapezoid integration to 0.07 % (0.5914 vs. 0.5918 Ah over 81 min at 0.44 A).
- The device BATT cut-off switched the load off once at 3.69 V (under load, 10 s sampling).
  Presumably a short dip below the end voltage caused by an intermittent battery contact
  (inference). The device reacts to short dips that a slow host poll does not see.
