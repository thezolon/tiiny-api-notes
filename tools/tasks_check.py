"""Where the Tiiny lists requests in progress (what `tiiny tasks ls` shows), and that /api/v1/tasks doesn't exist.

    python tools/tasks_check.py                                 # route check only, nothing loaded
    python tools/tasks_check.py --model Qwen/Qwen3.5-9B-Turbo   # also watch occupants[] during a chat request

1. GETs the task routes people try (/api/v1/tasks, /api/v2/tasks, /v1/tasks, ...) and prints the status of each:
   on TiinyOS 0.1.60 they all answer 404. The update service's job list (/upgrade/api/v2/jobs) is shown too: it
   holds OTA update jobs, not model requests.
2. With --model: loads that chat model if needed, sends one chat request in the background and polls
   GET /api/v1/npu/status every 0.3 s, printing `occupants` whenever it changes. A model the run loaded is
   unloaded afterwards. Needs TIINY_URL / TIINY_KEY.
"""
import argparse
import json
import threading
import time
import urllib.parse

import api_test as at

ROUTES = ["/api/v1/tasks", "/api/v1/tasks/", "/api/tasks", "/tasks", "/v1/tasks", "/api/v2/tasks",
          "/api/v2/models/tasks", "/v2/tasks", "/services/model/api/v1/tasks", "/services/model/api/v2/tasks",
          "/upgrade/api/v2/tasks", "/upgrade/api/v2/jobs", "/upgrade/api/v2/jobs/current"]


def route_check(t):
    print("route check (GET):")
    for p in ROUTES:
        code, res = t.call("GET", p, timeout=15)
        note = ""
        if code == 200 and p.endswith("/jobs"):
            items = (res.get("data") or {}).get("items") or []
            note = f"  {len(items)} update job(s)" + (
                f", latest {items[0].get('type')} {items[0].get('from_version')} -> {items[0].get('target_version')}"
                f" {items[0].get('state')}" if items else "")
        elif code == 200 and p.endswith("/current"):
            note = "  " + ("no update running" if not res.get("data") else json.dumps(res["data"])[:120])
        print(f"  {code}  {p}{note}")


def watch(t, model, max_tokens):
    loaded_here = not t.running().get(model, {}).get("status") in ("running", "ready")
    if loaded_here:
        print(f"loading {model} ...")
        print(f"  loaded in {t.load(model):.0f} s")
    result = {}

    def request():
        body = {"model": model, "messages": [{"role": "user", "content": "Write a short story about a lighthouse."}],
                "max_tokens": max_tokens, "stream": False}
        result["code"], _ = t.call("POST", "/v1/chat/completions", body, timeout=600)

    try:
        print(f"occupants before: {t.ok('GET', '/api/v1/npu/status').get('occupants')}")
        th = threading.Thread(target=request)
        t0 = time.time()
        th.start()
        last = None
        while th.is_alive():
            occ = t.ok("GET", "/api/v1/npu/status").get("occupants")
            if occ != last:
                print(f"  {time.time() - t0:5.1f} s  occupants: {json.dumps(occ)}")
                last = occ
            time.sleep(0.3)
        th.join()
        print(f"  {time.time() - t0:5.1f} s  request finished (HTTP {result.get('code')})")
        print(f"occupants after: {t.ok('GET', '/api/v1/npu/status').get('occupants')}")
    finally:
        if loaded_here:
            t.ok("POST", f"/api/v1/models/{urllib.parse.quote(model, safe='')}/stop", {}, timeout=180)
            print(f"unloaded {model}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", help="chat model to send one request to while watching /api/v1/npu/status occupants")
    ap.add_argument("--max-tokens", type=int, default=300)
    ap.add_argument("--allow-outdated", action="store_true", help="run even if the model has an update waiting")
    a = ap.parse_args()
    t = at.Tiiny(*at.device())
    print(f"TiinyOS {at.os_version(t)}")
    route_check(t)
    if a.model:
        at.require_current(t, [a.model], a.allow_outdated)
        watch(t, a.model, a.max_tokens)


if __name__ == "__main__":
    main()
