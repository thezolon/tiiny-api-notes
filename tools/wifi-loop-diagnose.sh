#!/bin/bash
# wifi-loop-diagnose.sh — Tiiny Pocket wifi-health 2-minute reload-loop diagnostic (READ-ONLY).
#
# Confirms the known wifi-health.sh bug: it hardcodes /sys/class/ieee80211/phy0,
# but every modprobe -r/modprobe cycle makes the kernel assign a NEW wiphy index
# (phy1, phy2, ...). So after the FIRST recovery, phy0 is gone for the rest of the
# boot, the "phy0 missing" check is permanently true, and wifi-health reloads the
# mt7921e radio every 2 minutes forever (index climbs each tick).
#
# This script makes NO changes — no modprobe, no restart, no config edits, no mask.
# Safe to run repeatedly. Run on the affected Tiiny over SSH (sshd on port 3588):
#     ssh -p 3588 <you>@<device-ip>
#     bash wifi-loop-diagnose.sh
# Works as a normal user; a few sections show more as root and degrade gracefully.

set +e
line() { printf '\n===== %s =====\n' "$1"; }
have() { command -v "$1" >/dev/null 2>&1; }

echo "Tiiny wifi-health loop diagnostic  —  $(date '+%F %T')  —  host $(hostname 2>/dev/null)"
echo "firmware: $(cat /data/raw_data/upgrade/.current_version 2>/dev/null || echo '?')   kernel: $(uname -r)   uptime:$(uptime 2>/dev/null | sed 's/.*up/ up/; s/,  *[0-9]* user.*//')"

# ---------------------------------------------------------------------------
line "1. THE SMOKING GUN — wiphy index (phy0 hardcode)"
phys=$(ls -1 /sys/class/ieee80211/ 2>/dev/null | sort -V)
echo "  phy dirs present : $(echo $phys)"
cur=$(basename "$(readlink -f /sys/class/net/wlan0/phy80211 2>/dev/null)" 2>/dev/null)
echo "  wlan0 -> phy     : ${cur:-none}"
echo "  phy0 present     : $([ -d /sys/class/ieee80211/phy0 ] && echo YES || echo NO)"
maxidx=$(echo "$phys" | sed 's/phy//' | sort -n | tail -1)
echo "  highest index    : ${maxidx:-?}"
echo "  (phy0 absent + a higher index present  =>  this unit has reloaded at least"
echo "   once and is now ARMED: the check can never pass again this boot.)"

# ---------------------------------------------------------------------------
line "2. Is it ACTIVELY looping right now?"
# (a) wifi-health.sh logs 'phy0=MISSING' after every reload once armed
reloads=0; miss=0
if [ -f /var/log/wifi-health.log ]; then
  reloads=$(grep -c 'reloading mt7921e' /var/log/wifi-health.log 2>/dev/null)
  miss=$(grep -c 'phy0=MISSING' /var/log/wifi-health.log 2>/dev/null)
  echo "  /var/log/wifi-health.log : reload events=${reloads}  'phy0=MISSING' after reload=${miss}"
  tail -8 /var/log/wifi-health.log 2>/dev/null | sed 's/^/    /'
else
  echo "  no /var/log/wifi-health.log  ->  never recovered, NOT armed (healthy)"
fi
# (b) dmesg shows firmware re-uploaded on a ~120 s metronome
fwup=$(dmesg 2>/dev/null | grep -c 'WM Firmware Version')
echo "  mt7921e firmware (re)uploads in dmesg: ${fwup}   (1 = boot only / healthy; many = looping)"
if [ "${fwup:-0}" -gt 2 ]; then
  echo "    --- timestamps (should be ~2 min apart if looping) ---"
  dmesg 2>/dev/null | grep 'WM Firmware Version' | tail -8 | sed 's/^/    /'
fi
# (c) systemd cadence
echo "  --- wifi-health.service runs this boot (every ~2 min + ~5-6s each = looping) ---"
journalctl -u wifi-health.service -b --no-pager 2>/dev/null | grep -E 'Starting|Finished' | tail -8 | sed 's/^/    /' \
  || echo "    (journalctl needs root for full output)"

# ---------------------------------------------------------------------------
line "3. Rule out the OTHER two causes"
echo "  tiiny-wifi.service restarts (service crash-loop?): $(systemctl show -p NRestarts --value tiiny-wifi.service 2>/dev/null)"
echo "  --- genuine firmware faults the backstop is SUPPOSED to catch ---"
if have dmesg; then
  dmesg 2>/dev/null | grep -iE 'mt7921e.*(fw_assert|driver own failed|firmware own failed|Timeout for initializing firmware)' \
    | tail -8 | sed 's/^/    /'
  dmesg >/dev/null 2>&1 || echo "    (dmesg restricted for non-root — re-run as root)"
fi
echo "  (If section 1 shows the phy index climbing but there are NO fw_assert/driver-own"
echo "   lines here, the loop is SELF-INFLICTED by the phy0 hardcode, not a real fault.)"

# ---------------------------------------------------------------------------
line "4. Current link + resources"
echo "  wlan0 operstate: $(cat /sys/class/net/wlan0/operstate 2>/dev/null || echo 'no wlan0')"
have nmcli && nmcli -t -f DEVICE,STATE,CONNECTION dev status 2>/dev/null | grep -i wlan | sed 's/^/  nmcli: /'
free -m 2>/dev/null | head -2 | sed 's/^/  /'
df -h / /data 2>/dev/null | grep -vE '^Filesystem' | sed 's/^/  /'

# ---------------------------------------------------------------------------
line "VERDICT"
svc=$(systemctl show -p NRestarts --value tiiny-wifi.service 2>/dev/null); svc=${svc:-0}
fw_hits=$(dmesg 2>/dev/null | grep -icE 'mt7921e.*(fw_assert|driver own failed|firmware own failed|Timeout for initializing firmware)'); fw_hits=${fw_hits:-0}
armed=no
[ ! -d /sys/class/ieee80211/phy0 ] && [ "${maxidx:-0}" -gt 0 ] 2>/dev/null && armed=yes
[ "${reloads:-0}" -gt 0 ] && armed=yes
[ "${fwup:-0}" -gt 2 ] && armed=yes

if [ "$armed" = yes ]; then
  echo "  >> CONFIRMED: the wifi-health phy0-hardcode reload loop."
  echo "     highest phy index=${maxidx}  reloads logged=${reloads}  fw re-uploads=${fwup}  real-fault lines=${fw_hits}"
  if [ "${fw_hits:-0}" -eq 0 ]; then
    echo "     Root cause is SELF-INFLICTED (hardcoded phy0), NOT a crashing radio."
  else
    echo "     A real fault fired the FIRST recovery (${fw_hits} fault lines); the phy0"
    echo "     hardcode then turned that one event into a permanent 2-min loop."
  fi
  echo
  echo "     Mitigations (both are device changes — make a backup/undo first):"
  echo "       * SHORT-TERM, removes the loop AND the backstop:"
  echo "           sudo systemctl mask --now wifi-health.timer wifi-health.service"
  echo "         undo: sudo systemctl unmask wifi-health.timer wifi-health.service"
  echo "       * PROPER FIX: patch wifi-health.sh to resolve the phy from"
  echo "         /sys/class/net/wlan0/phy80211 instead of assuming phy0, and rate-limit"
  echo "         recover() (see the bug report's 'Suggested fix')."
  echo "       A reboot also clears it until the next recovery re-arms it."
elif [ "${svc:-0}" -gt 3 ]; then
  echo "  >> tiiny-wifi.service itself has restarted ${svc} times — different problem;"
  echo "     read its journal for the crash reason."
else
  echo "  >> NOT looping / not armed. phy0 intact, no recoveries logged, fw uploads=${fwup}."
  echo "     wifi-health fires every 2 min and does nothing (correct idle behaviour)."
  echo "     NOTE: a single real recovery would arm the phy0 bug — keep this script handy."
fi
echo
echo "Done. This script changed nothing on the device."
