#!/usr/bin/env python3
"""Local review server for leg agility / toe tapping batch results.

Read-only over the batch result folders; writes only the decisions CSV.
Binds to 127.0.0.1 only. Stdlib only.

    review_server.py RESULTS_DIR [RESULTS_DIR ...] --decisions PATH.csv [--port 8777]
        [--previous-decisions OLD.csv] [--groups-by-name] [--extra-flags FLAGS.csv --hand-results DIR]

--previous-decisions shows an earlier review of the same video/task (read
only) next to a re-run, and whether the selected subject changed.
--groups-by-name labels groups from the video name (VNDB_*, PPB_CON*/RBD ->
RBD_CON, otherwise clinic) for a results folder that mixes groups.
--extra-flags adds review flags from a CSV (video_name, task, reason; several
rows per clip allowed).  Finger-tapping / hand-movement results (FT_*/HM_*
folders) are read only from --hand-results folders, and only clips that are
flagged now are shown: flagged by the batch, listed in --extra-flags (e.g.
batch hand differs from a hand-validated export), or failed.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review_ui")
FIELDS = ["video_name", "task", "group", "decision", "note", "reviewed_at",
          "manifest_path", "needs_review_flagged", "review_reasons"]
RADAR_KEYS = ["MeanAmplitude", "MeanSpeed", "Frequency", "CVCycleDuration",
              "AmplitudeDecay", "NumberofPauses", "numberofHesitations",
              "MeanCycleDuration", "VelocityDecay"]
VALID = ("good", "bad", "unsure")
TASK_DIR_RE = re.compile(r"^(LA|TT|FT|HM)_")
HAND_DIR_RE = re.compile(r"^(FT|HM)_")

STATE = {"roots": [], "decisions_path": None, "decisions": {}, "items": {},
         "previous": {}, "groups_by_name": False, "extra_flags": {}, "hand_roots": [],
         "taps": {}, "taps_path": None}
TAP_FIELDS = ["video_name", "task", "group", "tap_count", "tap_times_s", "counted_at"]
LOCK = threading.Lock()


# ---------------------------------------------------------------- scanning
def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def group_for(root, manifest_path):
    rel = os.path.relpath(os.path.dirname(manifest_path), root)
    parts = [p for p in rel.split(os.sep) if p not in ("", ".")]
    for i, p in enumerate(parts):
        if TASK_DIR_RE.match(p):
            if i == 0:
                base = os.path.basename(os.path.abspath(root))
                return "clinic" if base == "batch_process_results" else base
            return parts[i - 1]
    return None


def scan():
    items = {}
    for root in STATE["roots"] + STATE["hand_roots"]:
        hands = root in STATE["hand_roots"]
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if not d.startswith("_before_quality")
                      and bool(HAND_DIR_RE.match(d)) == hands]
            for fn in fns:
                if not fn.endswith("_manifest.json"):
                    continue
                mp = os.path.join(dp, fn)
                group = group_for(root, mp)
                if group is None:
                    continue
                m = load_json(mp)
                if not isinstance(m, dict):
                    continue
                folder = os.path.basename(dp)
                tdir = folder if TASK_DIR_RE.match(folder) else ""
                iid = hashlib.sha1(mp.encode()).hexdigest()[:12]
                vname = os.path.basename(m.get("video") or fn[:-len("_manifest.json")])
                cand = {}
                sel = m.get("selected_candidate")
                for c in m.get("candidates") or []:
                    if isinstance(c, dict) and c.get("candidate_id") == sel:
                        cand = c.get("movement") or {}
                task = m.get("task") or tdir
                extra = STATE["extra_flags"].get((vname, task), [])
                # Hand clips: only those flagged now (by the batch itself, by
                # --extra-flags, or because the analysis failed).
                if HAND_DIR_RE.match(tdir) and not (extra or m.get("needs_review")
                                                    or m.get("status") == "failed"):
                    continue
                prev = previous_for(vname, task, sel) if STATE["previous"] else None
                if prev and prev.get("group"):
                    group = prev["group"]
                elif STATE["groups_by_name"]:
                    group = group_from_name(vname)
                items[iid] = {
                    "id": iid, "group": group, "previous": prev, "video_name": vname,
                    "task": m.get("task") or tdir, "task_dir": tdir,
                    "status": m.get("status") or "unknown",
                    "reason": m.get("reason"),
                    "needs_review": bool(m.get("needs_review")) or bool(extra),
                    "review_reasons": (m.get("review_reasons") or []) + extra,
                    "movement": {k: cand.get(k) for k in
                                 ("movement_score", "amplitude", "periodicity", "selectivity")},
                    "analysis_quality": m.get("analysis_quality") if isinstance(m.get("analysis_quality"), str) else None,
                    "_manifest": mp, "_video": m.get("video"),
                    "_overlay": m.get("selection_overlay"), "_result": m.get("result_json"),
                    "_meta": m.get("video_metadata") or {},
                }
    STATE["items"] = items


def load_extra_flags(path):
    out = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            out.setdefault((r["video_name"], r["task"]), []).append(r["reason"])
    STATE["extra_flags"] = out


def group_from_name(video_name):
    if video_name.startswith("VNDB_"):
        return "VNDB"
    if video_name.startswith(("PPB_CON", "RBD")):
        return "RBD_CON"
    return "clinic"


def load_previous(path):
    out = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            out[(r.get("video_name", ""), r.get("task", ""))] = r
    STATE["previous"] = out


def previous_for(video_name, task, selected):
    r = STATE["previous"].get((video_name, task))
    if not r:
        return None
    old = load_json(r.get("manifest_path") or "") if r.get("manifest_path") else None
    old_sel = old.get("selected_candidate") if isinstance(old, dict) else None
    return {"decision": r.get("decision"), "note": r.get("note") or "",
            "group": r.get("group"),
            "pick_changed": None if old_sel is None else old_sel != selected}


def dkey(group, video, task):
    return (group, video, task)


def public_item(it):
    d = {k: v for k, v in it.items() if not k.startswith("_")}
    dec = STATE["decisions"].get(dkey(it["group"], it["video_name"], it["task"]))
    d["decision"] = dec["decision"] if dec else None
    d["note"] = dec["note"] if dec else ""
    tap = STATE["taps"].get(dkey(it["group"], it["video_name"], it["task"]))
    d["taps"] = [float(t) for t in tap["tap_times_s"].split(";") if t] if tap else []
    d["has_video"] = bool(it["_video"] and os.path.isfile(it["_video"]))
    d["has_overlay"] = bool(it["_overlay"] and os.path.isfile(it["_overlay"]))
    return d


# --------------------------------------------------------------- decisions
def load_decisions():
    p = STATE["decisions_path"]
    out = {}
    if os.path.isfile(p):
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                out[dkey(r.get("group", ""), r.get("video_name", ""), r.get("task", ""))] = r
    STATE["decisions"] = out


def load_taps():
    p = STATE["taps_path"]
    out = {}
    if os.path.isfile(p):
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                out[dkey(r.get("group", ""), r.get("video_name", ""), r.get("task", ""))] = r
    STATE["taps"] = out


def save_taps():
    p = STATE["taps_path"]
    fd, tmp = tempfile.mkstemp(prefix=".taps_", suffix=".tmp", dir=os.path.dirname(p))
    with os.fdopen(fd, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TAP_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in STATE["taps"].values():
            w.writerow(r)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def save_decisions():
    p = STATE["decisions_path"]
    d = os.path.dirname(os.path.abspath(p))
    fd, tmp = tempfile.mkstemp(prefix=".decisions_", suffix=".tmp", dir=d)
    with os.fdopen(fd, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in STATE["decisions"].values():
            w.writerow(r)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


# ------------------------------------------------------------------ detail
def build_detail(it):
    res = load_json(it["_result"]) if it["_result"] and os.path.isfile(it["_result"]) else None
    d = public_item(it)
    d["fps"] = (it["_meta"] or {}).get("fps")
    d["width"] = (it["_meta"] or {}).get("width")
    d["height"] = (it["_meta"] or {}).get("height")
    if not isinstance(res, dict):
        d["result_available"] = False
        return d
    d["result_available"] = True
    lp = res.get("linePlot") or {}
    d["signal"] = {"time": lp.get("time") or [], "data": lp.get("data") or []}

    def ser(k):
        v = res.get(k) or {}
        return {"time": v.get("time") or [], "data": v.get("data") or []}
    d["peaks"] = ser("peaks")
    d["valleys_start"] = ser("valleys_start")
    d["valleys_end"] = ser("valleys_end")
    rt = res.get("radarTable")
    d["radar"] = {k: rt.get(k) for k in RADAR_KEYS if k in rt} if isinstance(rt, dict) else None
    lm = res.get("landMarks") or []
    out = []
    for fr in lm:
        try:
            out.append([[round(float(p[0]), 1), round(float(p[1]), 1)] for p in fr])
        except Exception:
            out.append(None)
    d["landmarks"] = out
    return d


def clean(o):
    """Replace NaN/inf with None so the output is valid JSON."""
    if isinstance(o, float):
        return o if o == o and o not in (float("inf"), float("-inf")) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    return o


# ----------------------------------------------------------------- handler
class Handler(BaseHTTPRequestHandler):
    server_version = "ReviewServer/1.0"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(clean(obj), default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def err(self, code, msg):
        self.send_json({"error": msg}, code)

    def send_file(self, path, ctype, ranged=False):
        try:
            size = os.path.getsize(path)
            f = open(path, "rb")
        except OSError:
            return self.err(404, "file not found")
        with f:
            start, end, code = 0, size - 1, 200
            rng = self.headers.get("Range") if ranged else None
            if rng:
                m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
                if not m or (not m.group(1) and not m.group(2)):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                else:
                    start = max(0, size - int(m.group(2)))
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                code = 206
            length = end - start + 1
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            f.seek(start)
            left = length
            try:
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self.send_file(os.path.join(UI_DIR, "index.html"), "text/html; charset=utf-8")
        if path == "/api/items":
            with LOCK:
                scan()
                items = [public_item(i) for i in STATE["items"].values()]
            return self.send_json({"items": items})
        m = re.match(r"^/api/(item|video|overlay)/([0-9a-f]{12})$", path)
        if not m:
            return self.err(404, "not found")
        kind, iid = m.groups()
        with LOCK:
            it = STATE["items"].get(iid)
            if it is None:
                scan()
                it = STATE["items"].get(iid)
            if it is None:
                return self.err(404, "unknown id")
            if kind == "item":
                detail = build_detail(it)
                return self.send_json(detail)
            if kind == "video":
                p, ct = it["_video"], "video/mp4"
            else:
                p, ct = it["_overlay"], "image/jpeg"
        if not p or not os.path.isfile(p):
            return self.err(404, "file missing")
        return self.send_file(p, ct, ranged=(kind == "video"))

    def do_POST(self):
        path = urlparse(self.path).path
        t = re.match(r"^/api/taps/([0-9a-f]{12})$", path)
        m = re.match(r"^/api/decision/([0-9a-f]{12})$", path)
        if not (m or t):
            return self.err(404, "not found")
        # Require a JSON body: cross-site pages cannot send this content type
        # to localhost without a CORS preflight, which this server never grants.
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self.err(415, "Content-Type must be application/json")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 1 << 20)) or b"{}")
        except Exception:
            return self.err(400, "bad json")
        if t:
            try:
                times = sorted(round(float(x), 3) for x in body.get("times", []))
            except (TypeError, ValueError):
                return self.err(400, "times must be numbers")
            with LOCK:
                it = STATE["items"].get(t.group(1))
                if it is None:
                    return self.err(404, "unknown id")
                key = dkey(it["group"], it["video_name"], it["task"])
                if times:
                    STATE["taps"][key] = {
                        "video_name": it["video_name"], "task": it["task"], "group": it["group"],
                        "tap_count": len(times), "tap_times_s": ";".join(f"{x:.3f}" for x in times),
                        "counted_at": datetime.now().astimezone().isoformat(timespec="seconds")}
                else:
                    STATE["taps"].pop(key, None)
                save_taps()
            return self.send_json({"ok": True, "tap_count": len(times)})
        dec = str(body.get("decision", "")).lower()
        note = str(body.get("note", ""))
        with LOCK:
            it = STATE["items"].get(m.group(1))
            if it is None:
                scan()
                it = STATE["items"].get(m.group(1))
            if it is None:
                return self.err(404, "unknown id")
            key = dkey(it["group"], it["video_name"], it["task"])
            if dec == "":
                prev = STATE["decisions"].get(key)
                dec = prev["decision"] if prev else ""
            if dec not in VALID:
                return self.err(400, "decision must be good/bad/unsure")
            STATE["decisions"][key] = {
                "video_name": it["video_name"], "task": it["task"], "group": it["group"],
                "decision": dec, "note": note,
                "reviewed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "manifest_path": it["_manifest"],
                "needs_review_flagged": "true" if it["needs_review"] else "false",
                "review_reasons": "; ".join(it["review_reasons"]),
            }
            save_decisions()
            return self.send_json({"ok": True, "decision": dec, "note": note})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("results_dirs", nargs="+")
    ap.add_argument("--decisions", required=True)
    ap.add_argument("--port", type=int, default=8777)
    ap.add_argument("--previous-decisions")
    ap.add_argument("--groups-by-name", action="store_true")
    ap.add_argument("--extra-flags")
    ap.add_argument("--hand-results", nargs="*", default=[])
    a = ap.parse_args()
    STATE["groups_by_name"] = a.groups_by_name
    if a.extra_flags:
        load_extra_flags(a.extra_flags)
    if a.previous_decisions:
        if os.path.abspath(a.previous_decisions) == os.path.abspath(a.decisions):
            ap.error("--previous-decisions must differ from --decisions")
        load_previous(a.previous_decisions)
    STATE["roots"] = [os.path.abspath(r) for r in a.results_dirs]
    STATE["hand_roots"] = [os.path.abspath(r) for r in a.hand_results]
    STATE["decisions_path"] = os.path.abspath(a.decisions)
    for r in STATE["roots"] + STATE["hand_roots"]:
        if not os.path.isdir(r):
            ap.error(f"not a directory: {r}")
    load_decisions()
    STATE["taps_path"] = os.path.join(os.path.dirname(STATE["decisions_path"]), "tap_counts.csv")
    load_taps()
    scan()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"Review server: http://127.0.0.1:{a.port}/  ({len(STATE['items'])} items, "
          f"{len(STATE['decisions'])} decisions loaded)  decisions -> {STATE['decisions_path']}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
