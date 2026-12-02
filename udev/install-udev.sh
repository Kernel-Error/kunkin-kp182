#!/bin/sh
# Install /etc/udev/rules.d/99-kp182.rules for the FT232R adapter at $1 (default /dev/ttyUSB1).
# Run as root. The USB serial is read from udev and only written to /etc.
set -eu
DEV="${1:-/dev/ttyUSB1}"
DIR="$(cd "$(dirname "$0")" && pwd)"
PROPS="$(udevadm info -q property -n "$DEV")" || { echo "cannot query $DEV" >&2; exit 1; }
prop() { printf '%s\n' "$PROPS" | sed -n "s/^$1=//p"; }
VID="$(prop ID_VENDOR_ID)"
PID="$(prop ID_MODEL_ID)"
SERIAL="$(prop ID_SERIAL_SHORT)"
[ "$VID:$PID" = "0403:6001" ] || { echo "$DEV is $VID:$PID, not an FTDI FT232R (0403:6001)" >&2; exit 1; }
case "$SERIAL" in
    ""|*[!A-Za-z0-9]*) echo "unsupported or missing USB serial for $DEV" >&2; exit 1 ;;
esac
TMP="$(mktemp /etc/udev/rules.d/.99-kp182.rules.XXXXXX)"
trap 'rm -f "$TMP"' EXIT
sed "s/@SERIAL@/$SERIAL/" "$DIR/99-kp182.rules.template" > "$TMP"
chmod 0644 "$TMP"
mv "$TMP" /etc/udev/rules.d/99-kp182.rules
trap - EXIT
udevadm control --reload-rules
udevadm trigger --action=add "$DEV"
echo "installed /etc/udev/rules.d/99-kp182.rules for $DEV"
