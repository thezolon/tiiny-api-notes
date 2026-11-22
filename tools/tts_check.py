"""Does each text-to-speech model say ALL of your text, in order? Checks the gateway against the model's own port.

    python tools/tts_check.py                          # every TTS model you have downloaded
    python tools/tts_check.py openbmb/VoxCPM2 k2-fsa/OmniVoice
    python tools/tts_check.py --repeat 3               # send each gateway request 3 times (some failures come and go)

For each model it sends one plain sentence, the same with a trailing space, and three sentences, through the gateway
(`POST /v1/audio/speech` on port 80, normal and `"stream": true`) and to the model's own port (Wi-Fi/LAN only; skipped
over USB). Then it loads a speech-to-text model (Parakeet if you have it, else another ASR model) and transcribes
every clip, so you see whether a sentence went missing or came out in the wrong order, not just the HTTP status.
Needs ffmpeg (to turn each clip into 16 kHz audio for the transcriber). A few words off ("there there") is the
transcriber; a missing or moved sentence is the TTS. Listen to the clips when in doubt.

No `voice` is sent (each model's default voice): see docs/API.md. Models it loads are unloaded afterwards. Needs
TIINY_URL / TIINY_KEY. Stops if a model has an update waiting (--allow-outdated to run anyway). Clips and report:
snapshots/tts-check-<time>/ (git-ignored).
"""
import argparse
import difflib
import json
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import api_test as at

HERE = Path(__file__).parent
TEXTS = {
    "one sentence": "Hello there friend how are you.",
    "+ trailing space": "Hello there friend how are you. ",
    "three sentences": "The weather was nice today, so we went for a long walk by the river. "
                       "After lunch we visited the old library. Then we drove home before dark.",
}
# TTS models that need more than text (see docs/VOICES.md), so a plain request fails by design
TTS_NEEDS = {"Qwen/Qwen3-TTS-12Hz-1.7B-Base": "voice cloning only (ref_audio + ref_text)",
             "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign": "a voice description (instruct)"}
ASR_PREFERENCE = ["nvidia/Parakeet-TDT-0.6B-V3", "Qwen/Qwen3-ASR-1.7B", "FunAudioLLM/Fun-ASR-Nano"]


def stop(t, mid):
    t.ok("POST", f"/api/v1/models/{urllib.parse.quote(mid, safe='')}/stop", {}, timeout=180)


def fix_wav(data):
    """Streamed WAVs carry 0xFFFFFFFF sizes in the header; put the real ones in so any decoder reads them."""
    if data[:4] != b"RIFF":
        return None
    i = data.find(b"data", 12)
    if i < 0:
        return None
    return (data[:4] + struct.pack("<I", len(data) - 8) + data[8:i + 4]
            + struct.pack("<I", len(data) - i - 8) + data[i + 8:])


def seconds(wav):
    i = wav.find(b"fmt ")
    rate, bits, ch = struct.unpack("<I", wav[i + 12:i + 16])[0], struct.unpack("<H", wav[i + 22:i + 24])[0], \
        struct.unpack("<H", wav[i + 10:i + 12])[0]
    return (len(wav) - wav.find(b"data") - 8) / (rate * ch * bits / 8)


def words(s):
    return re.findall(r"[a-z']+", s.lower())


def judge(expected, heard):
    """complete / wrong order / how much was said."""
    e, h = words(expected), words(heard)
    if not e:
        return "?"
    found = sum(1 for w in set(e) if w in h) / len(set(e))
    order = difflib.SequenceMatcher(None, e, h).ratio()
    if found >= 0.85 and order >= 0.85:
        return "complete"
    if found >= 0.85:
        return "all words, WRONG ORDER"
    return f"only {found:.0%} of the words"


def speak(t, base, mid, text, stream):
    """Returns (status, wav bytes, or the start of the answer when it isn't WAV audio, seconds taken). `base` None =
    the gateway."""
    body = {"model": mid, "input": text, **({"stream": True} if stream else {})}
    t0 = time.time()
    if base is None:
        try:
            code, res = t.call("POST", "/v1/audio/speech", body, raw=True, timeout=300)
        except OSError:
            return "no answer", None, time.time() - t0
    else:
        req = urllib.request.Request(base + "/v1/audio/speech", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                code, res = r.status, r.read()
        except urllib.error.HTTPError as e:
            code, res = e.code, e.read()
        except OSError:
            return "no answer", None, time.time() - t0
    if code < 300 and isinstance(res, bytes) and fix_wav(res):
        return code, fix_wav(res), time.time() - t0
    return code, (res if isinstance(res, bytes) else json.dumps(res).encode())[:160], time.time() - t0


def to_16k(wav):
    """16 kHz mono WAV for the transcriber: sent at the TTS model's own rate (24-48 kHz) it mishears badly."""
    p = subprocess.run([shutil.which("ffmpeg"), "-v", "quiet", "-i", "pipe:0", "-ac", "1", "-ar", "16000", "-f", "wav",
                        "pipe:1"], input=wav, capture_output=True, timeout=60)
    return p.stdout or None


def transcribe(t, asr, wav):
    wav = to_16k(wav)
    if not wav:
        return None
    body, mp = at.multipart({"model": asr, "language": "en", "response_format": "json"}, {"file": ("a.wav", wav, "audio/wav")})
    try:
        code, res = t.call("POST", "/v1/audio/transcriptions", body, ctype=mp, timeout=180)
    except OSError:
        return None
    return res.get("text", "") if code < 300 and isinstance(res, dict) else None


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not shutil.which("ffmpeg"):
        raise SystemExit("Needs ffmpeg on the PATH (https://ffmpeg.org) to prepare the clips for transcription.")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("models", nargs="*", help="TTS model ids (default: all downloaded)")
    ap.add_argument("--repeat", type=int, default=1, help="send each gateway request this many times")
    ap.add_argument("--allow-outdated", action="store_true")
    a = ap.parse_args()
    t = at.Tiiny(*at.device())
    if t.call("GET", "/api/v1/models/running", timeout=15)[0] == 502:
        raise SystemExit("The Tiiny looks locked after a restart: run `tiiny login` or open the TiinyOS app, then rerun.")
    rows = t.ok("GET", "/api/v1/models/?including_downloading=false")
    have = {m["id"]: m for m in (rows.get("data", rows) if isinstance(rows, dict) else rows) if m.get("status") == "downloaded"}
    tts = a.models or sorted(m for m, i in have.items() if i.get("type") == "Text-to-Speech")
    asr = next((m for m in ASR_PREFERENCE if m in have), None) or next((m for m, i in have.items() if i.get("type") == "ASR"), None)
    if not asr:
        raise SystemExit("No speech-to-text model downloaded; download nvidia/Parakeet-TDT-0.6B-V3 to check the audio.")
    at.require_current(t, tts + [asr], a.allow_outdated)
    out_dir = HERE.parent / "snapshots" / f"tts-check-{time.strftime('%Y%m%d-%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {"when": time.strftime("%Y-%m-%d %H:%M"), "tiiny_os": t.ok("GET", "/api/v1/sys/device_info").get("tiiny_os"),
              "asr": asr, "models": {}}
    clips = []  # (model, route, text name, n, wav path)
    before = set(t.running())
    try:
        for mid in tts:
            if mid in TTS_NEEDS:
                print(f"{mid}: skipped, needs {TTS_NEEDS[mid]}", flush=True)
                continue
            print(f"{mid} (build {have.get(mid, {}).get('version')})", flush=True)
            t.load(mid)
            try:
                try:
                    own = t.direct(mid)
                except at.Skip as e:
                    own = None
                    print(f"  own port: skipped ({e})", flush=True)
                routes = [("gateway", None, False, a.repeat), ("gateway stream", None, True, a.repeat)]
                if own:
                    routes.append(("own port", own, False, 1))
                rows = report["models"][mid] = []
                for route, base, stream, n in routes:
                    for tname, text in TEXTS.items():
                        for k in range(n):
                            code, wav, took = speak(t, base, mid, text, stream)
                            row = {"route": route, "text": tname, "try": k + 1, "http": code, "took_s": round(took, 1)}
                            if wav[:4] == b"RIFF":
                                p = out_dir / f"{mid.replace('/', '__')}__{route.replace(' ', '-')}__{tname.replace(' ', '-').replace('+', 'plus')}__{k + 1}.wav"
                                p.write_bytes(wav)
                                row["audio_s"] = round(seconds(wav), 2)
                                clips.append((row, text, p))
                            else:
                                row["note"] = ("not WAV audio: " if code == 200 else "") + wav.decode("utf-8", "replace")[:120]
                            rows.append(row)
            finally:
                stop(t, mid)
        print(f"\nTranscribing {len(clips)} clips with {asr}", flush=True)
        t.load(asr)
        for row, text, p in clips:
            heard = transcribe(t, asr, p.read_bytes())
            row["heard"] = heard
            row["result"] = judge(text, heard) if heard is not None else "transcription failed"
    finally:
        for mid in set(t.running()) - before:
            stop(t, mid)
        (out_dir / "report.json").write_text(json.dumps(report, indent=1), "utf-8")
    for mid, rows in report["models"].items():
        print(f"\n{mid}")
        for r in rows:
            res = r.get("result") or r.get("note") or ""
            print(f"  {r['route']:15} {r['text']:17} #{r['try']}  HTTP {r['http']}  "
                  f"{(str(r.get('audio_s')) + ' s') if 'audio_s' in r else '':8} {res}"
                  + (f'  heard: "{r["heard"]}"' if r.get("result", "complete") != "complete" and r.get("heard") else ""))
    print(f"\nReport and clips: {out_dir}")


if __name__ == "__main__":
    main()
