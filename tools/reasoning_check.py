"""What each way of setting thinking / reasoning effort actually does on a Tiiny chat model.

    python tools/reasoning_check.py                                       # Qwen4-35B-A3B Uncensored
    python tools/reasoning_check.py --model Qwen/Qwen4-35B-A3B

Sends the same small puzzle (temperature 0) with: nothing set; `chat_template_kwargs.enable_thinking` false; each
`chat_template_kwargs.reasoning_effort` the model lists, plus invalid ones (none, off, awesome); the OpenAI-style
top-level `reasoning_effort` field (what clients like opencode send); and enable_thinking false + a level. Prints the
HTTP status, how much came back as thinking (`reasoning_content`), the answer tokens and time. If two variants give
exactly the same thinking text, they were treated the same. Needs TIINY_URL / TIINY_KEY. A model the run loads is
unloaded afterwards.
"""
import argparse
import hashlib
import json
import time
import urllib.parse

import api_test as at

PROMPT = ("Four friends sit in a row. Ana is left of Ben. Cy is right of Ben. Dee is at an end, not next to Ana. "
          "Who sits second from the left? End with 'ANSWER: <name>'.")


def variants(levels):
    v = [("nothing set", {})]
    v.append(("enable_thinking=false", {"chat_template_kwargs": {"enable_thinking": False}}))
    v.append(("enable_thinking=true", {"chat_template_kwargs": {"enable_thinking": True}}))
    for lv in list(levels) + ["none", "off", "awesome"]:
        v.append((f"kwargs effort={lv}", {"chat_template_kwargs": {"reasoning_effort": lv}}))
    for lv in ["low", "none", "off"]:
        v.append((f"top-level effort={lv}", {"reasoning_effort": lv}))
    v.append(("enable_thinking=false + effort=xhigh",
              {"chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "xhigh"}}))
    return v


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", default="orcarouter/Qwen4-35B-A3B-Uncensored")
    a = ap.parse_args()
    t = at.Tiiny(*at.device())
    have = t.ok("GET", "/api/v1/models/?including_downloading=false")
    have = have.get("data", have) if isinstance(have, dict) else have
    info = next((m for m in have if m.get("id") == a.model), None)
    if not info:
        raise SystemExit(f"{a.model} isn't downloaded")
    levels = (info.get("thinking") or {}).get("levels") or []
    print(f"TiinyOS {at.os_version(t)} | {a.model} | listed levels: {levels or 'none'} "
          f"(default {(info.get('thinking') or {}).get('default_level')})")
    loaded_here = a.model not in t.running()
    if loaded_here:
        print("loading ..."); t.load(a.model)
    try:
        for name, extra in variants(levels):
            body = {"model": a.model, "messages": [{"role": "user", "content": PROMPT}], "max_tokens": 6000,
                    "temperature": 0, "stream": False, "cache_prompt": False, **extra}
            t0 = time.time()
            code, res = t.call("POST", "/v1/chat/completions", body, timeout=600)
            took = time.time() - t0
            if code != 200:
                print(f"{name:38s} HTTP {code}  {json.dumps(res)[:150]}"); continue
            msg = res["choices"][0]["message"]
            think = msg.get("reasoning_content") or ""
            ans = (msg.get("content") or "").strip().splitlines()[-1:] or [""]
            tag = hashlib.sha1(think.encode()).hexdigest()[:6] if think else "-"
            print(f"{name:38s} HTTP 200  thinking {len(think):6d} chars [{tag}]  answer tokens "
                  f"{res.get('usage', {}).get('completion_tokens', '?'):>5}  {took:5.1f}s  {ans[0][:40]!r}", flush=True)
    finally:
        if loaded_here:
            t.ok("POST", f"/api/v1/models/{urllib.parse.quote(a.model, safe='')}/stop", {}, timeout=180)
            print("unloaded")


if __name__ == "__main__":
    main()
