"""How fast and how well a chat model does different kinds of tasks, at each thinking setting.

    python tools/task_bench.py --model orcarouter/Qwen4-35B-A3B-Uncensored
    python tools/task_bench.py --model Qwen/Qwen4-35B-A3B --model orcarouter/Qwen4-35B-A3B-Uncensored   # compare
    python tools/task_bench.py --model X --thinking off,high --tasks math,tools

Tasks, each with an answer the script can check:
  math       a multi-step word problem (answer: a number)
  logic      a small deduction puzzle (answer: a name)
  json       extract fields from a text into strict JSON (parsed and compared)
  tools      call the right tool with the right arguments (OpenAI tools)
  code       write a Python function; the script checks it exists and has the right signature (it never runs it)
  vision     read the invoice number from tools/assets/ocr-test.png (image models only)
  summary    summarise a ~4K-token report in 3 bullet points (checks key facts are kept)
  writing    write ~800 tokens of prose (for sustained writing speed)
Thinking settings: off (`enable_thinking: false`), or a reasoning level the model lists (e.g. low, high, xhigh), sent
as `chat_template_kwargs.reasoning_effort`; `default` sends nothing. Models without levels get off/default.

Reports per task: correct, total time, prompt / answer tokens, thinking characters, reading (prefill) and writing
(decode) tokens/s from llama.cpp's own timings. Needs TIINY_URL / TIINY_KEY. A model the run loads is unloaded
afterwards; one already loaded stays. Stops if a model has an update waiting (--allow-outdated to run anyway).
Report: snapshots/task-bench-<time>/report.json (git-ignored).
"""
import argparse
import ast
import json
import re
import time
import urllib.parse
from pathlib import Path

import api_test as at

HERE = Path(__file__).parent

REPORT_TEXT = " ".join(
    f"Section {i}. The regional transit authority reviewed route {i % 17 + 1}, noting average delays of "
    f"{(i * 7) % 13 + 2} minutes and ridership changes of {(i * 3) % 9 - 4} percent compared with last year."
    for i in range(160))
KEY_FACTS = ("The board approved a budget of 48 million dollars for 2027, chose electric buses from Northwind Motors, "
             "and set the new fare at 2.75 dollars starting in March.")


def tasks(vision_ok):
    t = {
        "math": {
            "prompt": "A shop sells pens in boxes of 12 for $9 and singly for $1. Mia needs 40 pens and wants to pay "
                      "the least. How much does she pay in dollars? End with 'ANSWER: <number>'.",
            "check": lambda a: re.search(r"ANSWER:\s*\$?\s*31(\.0+)?\b", a) is not None,  # 3 boxes (36) + 4 singles
            "max_tokens": 200},
        "logic": {
            "prompt": "Ann, Ben and Cal each own one pet: a cat, a dog or a fish. Ann doesn't own the dog. Ben owns "
                      "the fish. Who owns the dog? End with 'ANSWER: <name>'.",
            "check": lambda a: re.search(r"ANSWER:\s*\**\s*Cal\b", a) is not None,
            "max_tokens": 150},
        "json": {
            "prompt": "Extract the order as JSON with keys name (string), items (integer), total (number), express "
                      "(boolean). Reply with the JSON only.\n\nOrder note: Express delivery please. Customer Dana Ruiz "
                      "bought 3 items, total 57.40.",
            "check": lambda a: _json_ok(a, {"name": "Dana Ruiz", "items": 3, "total": 57.4, "express": True}),
            "max_tokens": 120},
        "tools": {
            "prompt": "What's the weather in Lisbon in celsius?",
            "tools": [{"type": "function", "function": {
                "name": "get_weather", "description": "Current weather for a city",
                "parameters": {"type": "object", "required": ["city", "unit"], "properties": {
                    "city": {"type": "string"}, "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]}}}}}],
            "check": "tool", "max_tokens": 200},
        "code": {
            "prompt": "Write a Python function `merge_intervals(intervals: list[tuple[int, int]]) -> "
                      "list[tuple[int, int]]` that merges overlapping intervals. Reply with one code block only.",
            "check": _code_ok, "max_tokens": 600},
        "summary": {
            "prompt": "Summarise this report in exactly 3 bullet points. Keep the budget, the bus maker and the new "
                      f"fare.\n\n{REPORT_TEXT}\n\n{KEY_FACTS}",
            "check": lambda a: all(k in a for k in ("48", "Northwind", "2.75")),
            "max_tokens": 300},
        "writing": {
            "prompt": "Write an 800-word short story about a lighthouse keeper and a storm. No title.",
            "check": lambda a: len(a.split()) > 300, "max_tokens": 1100},
    }
    if vision_ok:
        t["vision"] = {"prompt": "What is the invoice number in this image? Reply with the number only.",
                       "image": True, "check": lambda a: "4821" in a, "max_tokens": 60}
    return t


def _json_ok(a, want):
    m = re.search(r"\{.*\}", a, re.S)
    try:
        got = json.loads(m.group(0)) if m else None
    except ValueError:
        return False
    return isinstance(got, dict) and all(
        (abs(float(got.get(k, -1)) - v) < 1e-6 if isinstance(v, float) else got.get(k) == v) for k, v in want.items())


def _code_ok(a):
    m = re.search(r"```(?:python)?\n(.*?)```", a, re.S)
    try:
        tree = ast.parse(m.group(1) if m else a)
    except SyntaxError:
        return False
    return any(isinstance(n, ast.FunctionDef) and n.name == "merge_intervals" and len(n.args.args) == 1
               for n in ast.walk(tree))


def test_png():
    """The invoice picture api_test.py uses (invoice number 4821)."""
    p = at.ASSETS / "ocr-test.png"
    return at.data_uri(p, "image/png") if p.exists() else None


def run_one(t, model, task, setting):
    content = task["prompt"]
    if task.get("image"):
        img = test_png()
        if not img:
            return {"skipped": "no test image"}
        content = [{"type": "image_url", "image_url": {"url": img}}, {"type": "text", "text": task["prompt"]}]
    body = {"model": model, "messages": [{"role": "user", "content": content}], "max_tokens": task["max_tokens"],
            "temperature": 0, "stream": False, "cache_prompt": False}
    if setting == "off":
        body["chat_template_kwargs"] = {"enable_thinking": False}
    elif setting != "default":
        body["chat_template_kwargs"] = {"enable_thinking": True, "reasoning_effort": setting}
        body["max_tokens"] = task["max_tokens"] + 8000  # room to think
    if task.get("tools"):
        body["tools"] = task["tools"]
    t0 = time.time()
    code, res = t.call("POST", "/v1/chat/completions", body, timeout=1800)
    took = time.time() - t0
    if code != 200:
        return {"http": code, "error": json.dumps(res)[:200], "took_s": round(took, 1)}
    msg = res["choices"][0]["message"]
    answer = msg.get("content") or ""
    if task["check"] == "tool":
        calls = msg.get("tool_calls") or []
        fn = calls[0]["function"] if calls else {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        ok = fn.get("name") == "get_weather" and str(args.get("city", "")).lower() == "lisbon" and args.get("unit") == "celsius"
    else:
        ok = bool(task["check"](answer))
    u, tm = res.get("usage", {}), res.get("timings", {})
    return {"correct": ok, "took_s": round(took, 1), "prompt_tokens": u.get("prompt_tokens"),
            "answer_tokens": u.get("completion_tokens"), "thinking_chars": len(msg.get("reasoning_content") or ""),
            "read_tok_s": round(tm.get("prompt_per_second", 0), 1) or None,
            "write_tok_s": round(tm.get("predicted_per_second", 0), 1) or None,
            "finish": res["choices"][0].get("finish_reason")}


def model_info(t, mid):
    have = t.ok("GET", "/api/v1/models/?including_downloading=false")
    have = have.get("data", have) if isinstance(have, dict) else have
    return next((m for m in have if m.get("id") == mid), None)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", action="append", required=True, help="model id (repeatable)")
    ap.add_argument("--thinking", help="comma list: off, default, or levels (default: off + every level the model lists)")
    ap.add_argument("--tasks", help="comma list of tasks (default: all)")
    ap.add_argument("--allow-outdated", action="store_true")
    a = ap.parse_args()
    t = at.Tiiny(*at.device())
    at.require_current(t, a.model, a.allow_outdated)
    out = HERE.parent / "snapshots" / time.strftime("task-bench-%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    report = {"when": time.strftime("%Y-%m-%d %H:%M"), "tiiny_os": at.os_version(t), "models": {}}
    print(f"TiinyOS {report['tiiny_os']}")
    for mid in a.model:
        info = model_info(t, mid)
        if not info:
            print(f"{mid}: not downloaded, skipped"); continue
        th = info.get("thinking") or {}
        settings = a.thinking.split(",") if a.thinking else (["off"] + (th.get("levels") or ["default"]) if th.get("supported") else ["default"])
        vision = "Image" in (info.get("input") or "") or "Image" in (info.get("type") or "")
        loaded_here = mid not in t.running()
        if loaded_here:
            print(f"loading {mid} ..."); t.load(mid)
        res = {}
        try:
            for name, task in tasks(vision).items():
                if a.tasks and name not in a.tasks.split(","):
                    continue
                for s in settings:
                    r = run_one(t, mid, task, s)
                    res.setdefault(name, {})[s] = r
                    mark = "ok  " if r.get("correct") else ("skip" if r.get("skipped") else "FAIL")
                    print(f"{mid.split('/')[-1][:28]:28s} {name:8s} {s:7s} {mark} {r.get('took_s', '-'):>6}s "
                          f"in {r.get('prompt_tokens', '-'):>5} out {r.get('answer_tokens', '-'):>5} "
                          f"think {r.get('thinking_chars', 0):>6}ch  read {r.get('read_tok_s') or '-':>6} "
                          f"write {r.get('write_tok_s') or '-':>5} tok/s {r.get('error', '')}", flush=True)
        finally:
            if loaded_here:
                t.ok("POST", f"/api/v1/models/{urllib.parse.quote(mid, safe='')}/stop", {}, timeout=180)
        report["models"][mid] = {"version": info.get("version"), "settings": settings, "results": res}
    (out / "report.json").write_text(json.dumps(report, indent=1))
    print(f"Report: {out / 'report.json'}")


if __name__ == "__main__":
    main()
