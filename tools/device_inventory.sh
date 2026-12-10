#!/bin/bash
# device_inventory.sh - read-only inventory of a Tiiny Pocket, run on the device over the official SSH.
#
#   scp -P 3588 tools/device_inventory.sh tiiny@192.168.1.50:     (or pipe it:)
#   ssh -p 3588 tiiny@192.168.1.50 'bash -s' < tools/device_inventory.sh
#
# Makes NO changes. Works as a normal user; with docker access (root, or a user in the docker group) it also lists
# the containers and which container owns which port. Serial numbers, UUIDs, MACs and IP addresses are NOT printed
# (addresses are cut to their first two parts), so the output is safe to share.
# What it found on TiinyOS 0.1.60 is written up in docs/DEVICE.md.

set +e
section() { printf '\n===== %s =====\n' "$1"; }
have() { command -v "$1" >/dev/null 2>&1; }
# mask every IPv4 address except 0.0.0.0 and 127.0.0.1
mask_ip() { sed -E '/(^|[^0-9.])(0\.0\.0\.0|127\.0\.0\.1)([^0-9]|$)/!s/([0-9]+\.[0-9]+)\.[0-9]+\.[0-9]+/\1.x.x/g'; }

section "System"
echo "TiinyOS:  $(cat /data/raw_data/upgrade/.current_version 2>/dev/null || echo '? (root only; or GET /upgrade/api/v2/device with your key)')"
. /etc/os-release 2>/dev/null; echo "OS:       $PRETTY_NAME"
echo "kernel:   $(uname -r) $(uname -m)"
echo "model:    $(tr -d '\0' < /proc/device-tree/model 2>/dev/null) / $(tr '\0' ' ' < /proc/device-tree/compatible 2>/dev/null)"
echo "uptime:  $(uptime -p 2>/dev/null)"

section "CPU"
echo "max clock per core (MHz): $(for c in $(ls -d /sys/devices/system/cpu/cpu[0-9]* | sort -V); do
  echo $(( $(cat $c/cpufreq/cpuinfo_max_freq 2>/dev/null || echo 0) / 1000 )); done | paste -sd' ')"
echo "parts (0xd81 = Cortex-A720, 0xd80 = Cortex-A520): $(grep 'CPU part' /proc/cpuinfo | awk '{print $4}' | sort | uniq -c | tr -s ' ' | paste -sd',')"
echo "SVE2: $(grep -qw sve2 /proc/cpuinfo && echo yes || echo no)"

section "Memory and swap"
free -h
grep -i cma /proc/meminfo

section "PCIe devices (vendor:device, driver, link)"
for d in /sys/bus/pci/devices/*; do
  [ -f "$d/vendor" ] || continue
  drv=$(basename "$(readlink -f $d/driver 2>/dev/null)" 2>/dev/null)
  printf '%s  %s:%s  class %s  driver %-12s link %s x%s\n' "$(basename $d)" "$(cat $d/vendor)" "$(cat $d/device)" \
    "$(cat $d/class)" "${drv:--}" "$(cat $d/current_link_speed 2>/dev/null)" "$(cat $d/current_link_width 2>/dev/null)"
done
echo "(1f6b:0c00 = the Houmo NPU, driver xh2a; 14c3:7922 = MediaTek MT7922 Wi-Fi)"

section "USB devices"
for d in /sys/bus/usb/devices/*; do [ -f $d/idVendor ] && echo "$(cat $d/idVendor):$(cat $d/idProduct) $(cat $d/product 2>/dev/null)"; done | sort -u

section "Storage"
lsblk -o NAME,SIZE,TYPE,FSTYPE,PARTLABEL,MOUNTPOINT 2>/dev/null
df -h -x tmpfs -x devtmpfs -x overlay 2>/dev/null
echo "NVMe model: $(cat /sys/class/nvme/nvme0/model 2>/dev/null)  firmware: $(cat /sys/class/nvme/nvme0/firmware_rev 2>/dev/null)"

section "Network interfaces (addresses masked)"
ip -4 -o addr show 2>/dev/null | awk '{print $2, $4}' | mask_ip

section "Bluetooth and audio"
ls /sys/class/bluetooth 2>/dev/null | sed 's/^/controller: /'
for r in /sys/class/rfkill/rfkill*; do echo "rfkill $(cat $r/type) $(cat $r/name): soft=$(cat $r/soft) hard=$(cat $r/hard)"; done
for s in bluetooth bluetooth-autoconnect; do echo "$s.service: $(systemctl is-enabled $s 2>&1) / $(systemctl is-active $s 2>&1)"; done
for c in pipewire wireplumber pactl aplay; do printf '%s: %s\n' $c "$(command -v $c || echo -)"; done
cat /proc/asound/cards 2>/dev/null

section "Listening ports"
ss -Htuln 2>/dev/null | awk '{print $1, $5}' | sort -u -k2 | mask_ip

section "Tiiny processes (host side)"
ps -eo user:10,comm,args --sort=comm 2>/dev/null | grep -E "nginx: master|authd|upgrade-service|tiiny-wifi|discovery_agent|usb_network|bluetooth|tee-|rauc|dockerd|web_agent_watch" \
  | grep -v grep | cut -c1-150 | mask_ip

section "nginx: virtual hosts and routes"
for f in /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*; do
  [ -f "$f" ] || continue
  echo "== $(basename $f)"
  awk '/^\s*#/{next} /server_name /{gsub(/^ +/,""); print "  " $0}
       /location/{loc=$0; sub(/^ */,"",loc); sub(/ *\{.*/,"",loc)}
       /proxy_pass/{pp=$2; sub(/;/,"",pp); print "  " loc " -> " pp}' "$f"
done

section "Containers"
if docker ps >/dev/null 2>&1; then
  docker ps --format '{{.Names}}|{{.Status}}|{{.Ports}}' | column -t -s'|'
  echo
  docker ps -q | xargs docker inspect --format '{{.Name}} network={{.HostConfig.NetworkMode}} privileged={{.HostConfig.Privileged}} restart={{.HostConfig.RestartPolicy.Name}}'
  echo; echo "port -> container (socket inodes; containers without a shell are not listed):"
  for c in $(docker ps --format '{{.Names}}'); do
    docker exec "$c" sh -c 'for f in /proc/[0-9]*/fd/*; do readlink $f; done 2>/dev/null' 2>/dev/null \
      | grep -o 'socket:\[[0-9]*\]' | tr -dc '0-9\n' | sed "s/^/$c /"
  done > /tmp/.tiiny_socks
  python3 - <<'EOF'
own = dict(reversed(l.split()) for l in open("/tmp/.tiiny_socks"))
seen = set()
for f in ("/proc/net/tcp", "/proc/net/tcp6"):
    for l in list(open(f))[1:]:
        x = l.split()
        if x[3] == "0A" and x[9] in own:
            seen.add((int(x[1].split(":")[1], 16), own[x[9]]))
for p, c in sorted(seen):
    print(f"  {p:<6} {c}")
EOF
  rm -f /tmp/.tiiny_socks
  echo; echo "images:"; docker images --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep -v '^<none>' \
    | sed -E 's#^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+(:[0-9]+)?/#<private-registry>/#' | sort
else
  echo "docker needs root or the docker group (sudo usermod -aG docker \$USER, then log in again). Container processes by cgroup:"
  for p in /proc/[0-9]*; do c=$(grep -o "docker-[0-9a-f]\{12\}" $p/cgroup 2>/dev/null | head -1); [ -n "$c" ] && echo "$c $(cat $p/comm)"; done | sort -u
fi

section "Tiiny packages (installed locally, not from Debian)"
apt list --installed 2>/dev/null | grep ',local\]' | cut -d/ -f1 | paste -sd' ' | fold -s -w 110

section "Tiiny systemd units and timers"
systemctl list-unit-files --type=service --no-legend 2>/dev/null | awk '{print $1, $2}' \
  | grep -iE "tiiny|aibox|authd|upgrade|wifi|usb_network|file-bridge|bluetooth-auto|tee|rauc|cix|compose"
systemctl list-timers --all --no-legend 2>/dev/null | awk '{print $(NF-1), $NF}'

section "Thermals"
for z in /sys/class/thermal/thermal_zone*; do echo "$(cat $z/type) $(( $(cat $z/temp 2>/dev/null || echo 0) / 1000 )) C"; done | paste -sd',' | fold -s -w 110
