#!/usr/bin/env bash
# audit-service-timeouts.sh — read-only audit of the Tiiny Pocket's HTTP service timeouts.
#
# Lists every nginx route (vhost + location) -> backend -> proxy_read_timeout, FLAGS any
# window < 300s (the ones that bite long/slow user requests), and maps listening TCP ports
# to the owning process. Makes NO changes. No AI needed.
#
# Run ON the device (needs root for `nginx -T` + process names):
#     sudo ./audit-service-timeouts.sh
# Or pipe it over the official SSH (as tiiny; sudo asks for the device password):
#     ssh -t -p 3588 tiiny@192.168.1.50 'sudo bash -s' < tools/audit-service-timeouts.sh
#
# Note on meaning: proxy_read_timeout is the max gap between reads FROM the backend. A
# streaming/SSE/chunked response that emits bytes within the window never trips it; a
# request that computes silently longer than the window gets a 504. Routes with no explicit
# directive inherit nginx's built-in default of 60s.
#
# Port -> service cheat sheet (2026-11-22): 8800 tiiny_model_service (inference/media/audio),
# 8004 web-agent (python, public), 1234 llama chat, 5004 llama embeddings, 5005 connectors,
# 5003 kb_service_runner, 5555 upgrade-service, 6666 authd, 8888 account/catch-all,
# 8880 compose-manager, 8777 tiiny-wifi, 18080 traefik (managed gateway), 19090 gateway-controller.

echo "### Tiiny service-timeout audit — $(date -Is 2>/dev/null) on $(hostname)"
echo

is_root() { [ "$(id -u)" = "0" ]; }
nginx_dump() {
  if is_root; then nginx -T 2>/dev/null
  else sudo -n nginx -T 2>/dev/null || nginx -T 2>/dev/null
  fi
}

echo "## Listening TCP ports -> process"
if is_root; then ss -Htlnp 2>/dev/null; else ss -Htln 2>/dev/null; fi \
  | awk '{print $4"\t"$6}' | sort -u
echo

echo "## nginx routes: vhost / location -> backend   [read_timeout]   (<-- SHORT if < 300s)"
nginx_dump | awk '
function flush(   n, t, flag) {
  if (loc != "") {
    t = (to == "" ? "60s(default)" : to)
    n = to; sub(/s$/, "", n); if (to == "") n = 60
    flag = (n+0 < 300) ? "   <-- SHORT" : ""
    printf "%-26s %-34s -> %-26s [%s]%s\n", vhost, loc, (pp==""?"-":pp), t, flag
  }
  loc=""; pp=""; to=""
}
/^[ \t]*server_name[ \t]/      { flush(); line=$0; sub(/;.*/,"",line); sub(/^[ \t]*server_name[ \t]+/,"",line); vhost=line }
/^[ \t]*location[ \t]/         { flush(); loc=$2; if ($3 != "" && $3 != "{") loc=loc" "$3; sub(/[ \t]*{.*/,"",loc) }
/^[ \t]*proxy_pass[ \t]/       { pp=$2; sub(/;.*/,"",pp) }
/^[ \t]*proxy_read_timeout[ \t]/ { to=$2; sub(/;.*/,"",to) }
END { flush() }
'
echo
echo "## Interpretation"
echo "  - 86400s (24h) routes: heavy inference/media/audio — fine, will not cut users off."
echo "  - Any '<-- SHORT' row is a candidate: a backend that stays silent longer than that"
echo "    window returns 504 to the user. Match it to the feature users report timing out."
echo "  - REMOTE users may also hit a cloud-edge timeout (Tiiny cloud / CDN) that is NOT on"
echo "    this device and not shown here — test the same call locally vs. remotely to tell."
