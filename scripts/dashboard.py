#!/usr/bin/env python3
"""
Antigravity Colab Control Center (Local Web Dashboard v2)
Glassmorphism control center inspired by macOS / Colab-Tools aesthetics.
Zero third-party web framework dependencies (Python stdlib only).

Features:
- Prominent GPU model badge + GPU selector (T4 / L4 / G4 / A100 / H100) with safe switch (stops old VM first)
- Real-time Colab session status, Compute Unit balance, burn rate, and runway estimate
- Non-blocking live hardware telemetry (GPU util, VRAM, temp, System RAM, CPU, Disk):
  automatically reads live telemetry pushed by active render pipelines (zero kernel contention!)
  and supports on-demand probing when idle
- Idle Auto-Shutdown guard (default 10 min when queue/pipeline is idle; toggleable in UI)
- Clear pipeline step tracker, live log stream, environment health check & local MP4 player
"""

import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "outputs"
PIPELINE_STATE_FILE = OUTPUT_DIR / "pipeline_state.json"
PIPELINE_HISTORY_FILE = OUTPUT_DIR / "pipeline_history.json"
CU_LEDGER_FILE = OUTPUT_DIR / "cu_ledger.json"
USD_PER_CU = 0.10

_CACHE_LOCK = threading.Lock()
_TELEMETRY_CACHE: dict = {"updated_at": 0.0, "data": None}
_CONTROL_CACHE: dict = {"updated_at": 0.0, "data": None}
_AUTO_STOP_STATE: dict = {
    "enabled": True,
    "timeout_sec": 600,  # 10 minutes idle auto-shutdown
    "idle_since": None,
    "last_action": "",
}


def find_colab_bin() -> str:
    found = shutil.which("colab")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "colab"
    return str(fallback)


def run_colab(args: list[str], input_text: str | None = None, timeout: int = 20) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            [find_colab_bin(), *args],
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return -1, "", "Command timed out"
    except Exception as exc:
        return -1, "", str(exc)


def parse_usage(text: str) -> dict:
    bal = re.search(r"Current balance:\s*([0-9.]+)", text)
    rate = re.search(r"Usage rate:\s*([0-9.]+)", text)
    active = re.search(r"Active assignments:\s*(\d+)", text)
    balance = float(bal.group(1)) if bal else None
    burn_rate = float(rate.group(1)) if rate else 0.0
    runway_hours = round(balance / burn_rate, 1) if (balance is not None and burn_rate > 0) else None
    return {
        "balance": balance,
        "burn_rate": burn_rate,
        "active_assignments": int(active.group(1)) if active else 0,
        "runway_hours": runway_hours,
        "raw": text.strip(),
    }


def parse_sessions(text: str) -> list[dict]:
    sessions = []
    for line in text.splitlines():
        m = re.match(
            r"^\s*\[([^\]]+)\]\s+(\S+)\s*\|\s*Hardware:\s*([^|]+)\|\s*Shape:\s*([^|]+)\|\s*Variant:\s*(\S+)",
            line,
        )
        if m:
            sessions.append(
                {
                    "name": m.group(1).strip(),
                    "endpoint": m.group(2).strip(),
                    "hardware": m.group(3).strip(),
                    "shape": m.group(4).strip(),
                    "variant": m.group(5).strip(),
                }
            )
    return sessions


def _load_ledger() -> dict:
    if CU_LEDGER_FILE.exists():
        try:
            data = json.loads(CU_LEDGER_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("active", None)
                data.setdefault("history", [])
                return data
        except Exception:
            pass
    return {"active": None, "history": []}


def _save_ledger(ledger: dict) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CU_LEDGER_FILE.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")


def update_cu_ledger(control: dict) -> dict:
    """Automatically track per-boot CU consumption for both current and historical sessions."""
    balance = control.get("usage", {}).get("balance")
    sessions = control.get("sessions", [])
    online = control.get("online", False)
    now_ts = time.time()
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")

    with _CACHE_LOCK:
        ledger = _load_ledger()
        active = ledger.get("active")
        changed = False

        if online and sessions:
            s0 = sessions[0]
            sname = s0.get("name", "session")
            hw = s0.get("hardware", "GPU")

            # Close previous active session if a different session is now running
            if active and active.get("session") != sname:
                end_bal = balance if balance is not None else active.get("current_balance", active.get("start_balance"))
                spent = round(max(0.0, (active.get("start_balance") or 0.0) - (end_bal or 0.0)), 3)
                active["ended_at"] = now_str
                active["end_balance"] = end_bal
                active["spent_cu"] = spent
                active["est_usd"] = round(spent * USD_PER_CU, 3)
                active["duration_min"] = round(max(0.1, (now_ts - active.get("started_ts", now_ts)) / 60.0), 1)
                ledger["history"].insert(0, active)
                ledger["history"] = ledger["history"][:50]
                active = None
                changed = True

            if not active and balance is not None:
                active = {
                    "session": sname,
                    "hardware": hw,
                    "started_at": now_str,
                    "started_ts": now_ts,
                    "start_balance": balance,
                    "current_balance": balance,
                    "spent_cu": 0.0,
                    "est_usd": 0.0,
                    "duration_min": 0.0,
                }
                ledger["active"] = active
                changed = True
            elif active and balance is not None:
                spent = round(max(0.0, (active.get("start_balance") or balance) - balance), 3)
                active["current_balance"] = balance
                active["spent_cu"] = spent
                active["est_usd"] = round(spent * USD_PER_CU, 3)
                active["duration_min"] = round(max(0.0, (now_ts - active.get("started_ts", now_ts)) / 60.0), 1)
                active["hardware"] = hw
                ledger["active"] = active
                changed = True
        else:
            # Machine is offline: finalize any previously open boot record
            if active:
                end_bal = balance if balance is not None else active.get("current_balance", active.get("start_balance"))
                spent = round(max(0.0, (active.get("start_balance") or 0.0) - (end_bal or 0.0)), 3)
                active["ended_at"] = now_str
                active["end_balance"] = end_bal
                active["spent_cu"] = spent
                active["est_usd"] = round(spent * USD_PER_CU, 3)
                active["duration_min"] = round(max(0.1, (now_ts - active.get("started_ts", now_ts)) / 60.0), 1)
                ledger["history"].insert(0, active)
                ledger["history"] = ledger["history"][:50]
                ledger["active"] = None
                changed = True

        if changed:
            _save_ledger(ledger)

        hist_total_cu = round(sum(float(x.get("spent_cu") or 0.0) for x in ledger["history"]), 3)
        cur_cu = float(ledger["active"].get("spent_cu") or 0.0) if ledger.get("active") else 0.0
        total_cu = round(hist_total_cu + cur_cu, 3)
        return {
            "active": ledger.get("active"),
            "history": ledger.get("history", []),
            "total_cu": total_cu,
            "total_usd": round(total_cu * USD_PER_CU, 2),
        }


def get_control_plane(force: bool = False) -> dict:
    now = time.time()
    with _CACHE_LOCK:
        if not force and _CONTROL_CACHE["data"] and now - _CONTROL_CACHE["updated_at"] < 8:
            return _CONTROL_CACHE["data"]

    _rc_u, out_u, err_u = run_colab(["usage"], timeout=15)
    _rc_s, out_s, err_s = run_colab(["sessions"], timeout=15)
    data = {
        "usage": parse_usage(out_u + "\n" + err_u),
        "sessions": parse_sessions(out_s + "\n" + err_s),
        "online": False,
        "checked_at": time.strftime("%H:%M:%S"),
    }
    data["online"] = len(data["sessions"]) > 0 or data["usage"]["active_assignments"] > 0

    with _CACHE_LOCK:
        _CONTROL_CACHE["data"] = data
        _CONTROL_CACHE["updated_at"] = now
    return data


def probe_hardware_telemetry(session_name: str) -> dict:
    probe_code = r"""
import json, os, shutil, subprocess, urllib.request
res = {"gpu": None, "ram": None, "cpu": None, "disk": None, "comfy": {"alive": False, "queue_running": 0, "queue_pending": 0}}
try:
    out = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw", "--format=csv,noheader,nounits"],
        text=True, timeout=5
    ).strip().splitlines()[0]
    parts = [p.strip() for p in out.split(",")]
    res["gpu"] = {
        "name": parts[0],
        "util_pct": float(parts[1]),
        "vram_used_mb": float(parts[2]),
        "vram_total_mb": float(parts[3]),
        "temp_c": float(parts[4]),
        "power_w": float(parts[5]) if parts[5] not in ("N/A", "[N/A]") else None,
    }
except Exception as e:
    res["gpu_error"] = str(e)

try:
    meminfo = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            meminfo[k.strip()] = int(v.strip().split()[0])
    total_kb = meminfo.get("MemTotal", 0)
    avail_kb = meminfo.get("MemAvailable", 0)
    used_kb = max(0, total_kb - avail_kb)
    res["ram"] = {
        "used_gb": round(used_kb / 1024 / 1024, 2),
        "total_gb": round(total_kb / 1024 / 1024, 2),
        "pct": round(used_kb / total_kb * 100, 1) if total_kb else 0.0,
    }
except Exception:
    pass

try:
    load1, _, _ = os.getloadavg()
    cpus = os.cpu_count() or 1
    res["cpu"] = {
        "cores": cpus,
        "load1": round(load1, 2),
        "pct": round(min(100.0, load1 / cpus * 100), 1),
    }
except Exception:
    pass

try:
    du = shutil.disk_usage("/content")
    res["disk"] = {
        "used_gb": round(du.used / 1e9, 1),
        "total_gb": round(du.total / 1e9, 1),
        "free_gb": round(du.free / 1e9, 1),
        "pct": round(du.used / du.total * 100, 1) if du.total else 0.0,
    }
except Exception:
    pass

try:
    q = json.loads(urllib.request.urlopen("http://127.0.0.1:8188/queue", timeout=2).read())
    res["comfy"] = {
        "alive": True,
        "queue_running": len(q.get("queue_running", [])),
        "queue_pending": len(q.get("queue_pending", [])),
    }
except Exception:
    pass

print("TELEMETRY_JSON=" + json.dumps(res))
"""
    _rc, out, err = run_colab(["exec", "-s", session_name, "--timeout", "15"], input_text=probe_code, timeout=20)
    for line in out.splitlines():
        if line.startswith("TELEMETRY_JSON="):
            try:
                return json.loads(line.split("TELEMETRY_JSON=", 1)[1])
            except Exception:
                pass
    return {"busy_or_error": (err or out or "Probe unavailable (VM may be busy rendering)").strip()[:200]}


def get_pipeline_history() -> list[dict]:
    if PIPELINE_HISTORY_FILE.exists():
        try:
            data = json.loads(PIPELINE_HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def archive_current_pipeline() -> bool:
    """Move finished/errored current pipeline into pipeline_history.json and reset active panel."""
    if not PIPELINE_STATE_FILE.exists():
        return False
    try:
        cur = json.loads(PIPELINE_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return False
    if cur.get("status") not in ("done", "error"):
        return False

    hist = get_pipeline_history()
    cur_record = {
        "id": f"job_{int(time.time())}",
        "title": cur.get("title", "未命名任务"),
        "status": cur.get("status", "done"),
        "finished_at": cur.get("updated_at") or time.strftime("%H:%M:%S"),
        "archived_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "steps": cur.get("steps", []),
        "logs": (cur.get("logs") or [])[-25:],
    }
    hist.insert(0, cur_record)
    hist = hist[:30]
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    PIPELINE_HISTORY_FILE.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    PIPELINE_STATE_FILE.unlink(missing_ok=True)
    return True


def get_pipeline_state() -> dict:
    if PIPELINE_STATE_FILE.exists():
        try:
            return json.loads(PIPELINE_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "title": "当前无进行中的任务",
        "status": "idle",
        "updated_at": "",
        "steps": [],
        "logs": [],
    }


def list_local_videos() -> list[dict]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    vids = []
    for p in sorted(OUTPUT_DIR.glob("*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True):
        st = p.stat()
        vids.append(
            {
                "name": p.name,
                "size_mb": round(st.st_size / 1e6, 2),
                "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                "url": "/videos/" + urllib.parse.quote(p.name),
            }
        )
    return vids


def get_env_health() -> dict:
    colab_path = find_colab_bin()
    return {
        "colab_ok": Path(colab_path).exists() or shutil.which("colab") is not None,
        "ffmpeg_ok": shutil.which("ffmpeg") is not None,
    }


def idle_guard_loop() -> None:
    """Background guard: shuts down Colab sessions after timeout_sec of confirmed idle time."""
    while True:
        time.sleep(10)
        try:
            with _CACHE_LOCK:
                enabled = _AUTO_STOP_STATE["enabled"]
                timeout_sec = _AUTO_STOP_STATE["timeout_sec"]

            if not enabled:
                with _CACHE_LOCK:
                    _AUTO_STOP_STATE["idle_since"] = None
                continue

            control = get_control_plane(force=False)
            if not control["online"]:
                with _CACHE_LOCK:
                    _AUTO_STOP_STATE["idle_since"] = None
                continue

            pipe = get_pipeline_state()
            is_busy = pipe.get("status") == "running"
            with _CACHE_LOCK:
                tele = _TELEMETRY_CACHE.get("data") or {}
            comfy = tele.get("comfy") or {}
            if comfy.get("queue_running", 0) > 0 or comfy.get("queue_pending", 0) > 0:
                is_busy = True

            if is_busy:
                with _CACHE_LOCK:
                    _AUTO_STOP_STATE["idle_since"] = None
                continue

            now = time.time()
            should_stop = False
            with _CACHE_LOCK:
                if _AUTO_STOP_STATE["idle_since"] is None:
                    _AUTO_STOP_STATE["idle_since"] = now
                elif now - _AUTO_STOP_STATE["idle_since"] >= timeout_sec:
                    should_stop = True

            if should_stop:
                for s in control["sessions"]:
                    if s["name"] != "?":
                        run_colab(["stop", "-s", s["name"]], timeout=30)
                get_control_plane(force=True)
                with _CACHE_LOCK:
                    _AUTO_STOP_STATE["idle_since"] = None
                    _AUTO_STOP_STATE["last_action"] = f"闲置超时，已于 {time.strftime('%H:%M:%S')} 自动关机止损"
        except Exception:
            pass


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Antigravity × Colab Control Center</title>
<style>
  :root {
    --bg: #06080e;
    --card: rgba(16, 20, 32, 0.76);
    --card-border: rgba(255, 255, 255, 0.085);
    --text: #f3f6fc;
    --muted: #8b95ad;
    --accent: #38bdf8;
    --accent2: #a855f7;
    --green: #22c55e;
    --amber: #f59e0b;
    --red: #ef4444;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", sans-serif;
    background: radial-gradient(circle at 10% 8%, rgba(56,189,248,0.16), transparent 36%),
                radial-gradient(circle at 90% 12%, rgba(168,85,247,0.16), transparent 38%),
                var(--bg);
    color: var(--text);
    min-height: 100vh;
    padding: 22px;
  }
  .container { max-width: 1260px; margin: 0 auto; display: flex; flex-direction: column; gap: 18px; }
  .glass {
    background: var(--card);
    backdrop-filter: blur(22px);
    -webkit-backdrop-filter: blur(22px);
    border: 1px solid var(--card-border);
    border-radius: 18px;
    padding: 20px 22px;
    box-shadow: 0 12px 42px rgba(0,0,0,0.38);
  }
  .topbar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 14px; }
  .brand { display: flex; align-items: center; gap: 14px; }
  .logo {
    width: 44px; height: 44px; border-radius: 13px;
    background: linear-gradient(135deg, #38bdf8, #a855f7);
    display: grid; place-items: center; font-weight: 800; font-size: 18px; color: #fff;
    box-shadow: 0 0 26px rgba(56,189,248,0.38);
  }
  .title h1 { font-size: 18px; font-weight: 700; letter-spacing: -0.02em; display: flex; align-items: center; gap: 10px; }
  .title p { font-size: 12px; color: var(--muted); margin-top: 3px; }
  .gpu-hero-badge {
    font-size: 11.5px; font-weight: 700; padding: 3px 10px; border-radius: 999px;
    background: linear-gradient(135deg, rgba(56,189,248,0.22), rgba(168,85,247,0.22));
    border: 1px solid rgba(56,189,248,0.4); color: #e0f2fe;
  }
  .status-pill {
    display: inline-flex; align-items: center; gap: 8px; padding: 6px 13px;
    border-radius: 999px; font-size: 12px; font-weight: 600;
    background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.1);
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
  .dot.online { background: var(--green); box-shadow: 0 0 10px var(--green); animation: pulse 1.8s infinite; }
  @keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.4; } }

  .actions { display: flex; gap: 9px; flex-wrap: wrap; align-items: center; }
  select {
    background: rgba(255,255,255,0.08); color: var(--text); border: 1px solid rgba(255,255,255,0.16);
    border-radius: 10px; padding: 8px 12px; font-size: 12.5px; font-weight: 600; outline: none; cursor: pointer;
  }
  select option { background: #111827; color: #f8fafc; }
  button {
    cursor: pointer; border: none; border-radius: 10px; padding: 8.5px 14px;
    font-size: 12.5px; font-weight: 600; color: #fff; transition: all 0.18s;
    display: inline-flex; align-items: center; gap: 6px;
  }
  .btn-ghost { background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.12); }
  .btn-ghost:hover { background: rgba(255,255,255,0.14); }
  .btn-primary { background: linear-gradient(135deg, #0ea5e9, #6366f1); }
  .btn-primary:hover { filter: brightness(1.12); transform: translateY(-1px); }
  .btn-danger { background: linear-gradient(135deg, #ef4444, #b91c1c); }
  .btn-danger:hover { filter: brightness(1.12); transform: translateY(-1px); }

  .subbar {
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
    padding: 11px 18px; border-radius: 14px; font-size: 12px;
    background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06);
  }
  .env-pills { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .pill-ok { padding: 3px 9px; border-radius: 999px; background: rgba(34,197,94,0.14); color: #86efac; font-weight: 600; }
  .pill-warn { padding: 3px 9px; border-radius: 999px; background: rgba(245,158,11,0.16); color: #fde68a; font-weight: 600; }

  .grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; }
  .grid-5 { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; }
  .grid-2 { display: grid; grid-template-columns: 1.2fr 1fr; gap: 16px; }
  @media (max-width: 1080px) { .grid-5 { grid-template-columns: repeat(2, 1fr); } }
  @media (max-width: 960px) { .grid-4 { grid-template-columns: repeat(2, 1fr); } .grid-2 { grid-template-columns: 1fr; } }

  .tier-card {
    cursor: pointer; border-radius: 14px; padding: 13px 14px;
    background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.075);
    transition: all 0.18s; display: flex; flex-direction: column; gap: 5px;
  }
  .tier-card:hover { background: rgba(255,255,255,0.06); transform: translateY(-2px); }
  .tier-card.selected {
    border-color: rgba(56,189,248,0.75);
    background: linear-gradient(155deg, rgba(56,189,248,0.14), rgba(168,85,247,0.1));
    box-shadow: 0 0 22px rgba(56,189,248,0.18);
  }
  .tier-card.not-rec { opacity: 0.72; }
  .tier-top { display: flex; justify-content: space-between; align-items: center; font-size: 11px; color: var(--muted); }
  .tier-name { font-size: 15px; font-weight: 700; display: flex; align-items: center; gap: 6px; }
  .tier-rate { font-size: 11.5px; color: #7dd3fc; font-weight: 600; }
  .tier-desc { font-size: 11.5px; color: var(--muted); line-height: 1.45; }
  .tier-tag { font-size: 10.5px; padding: 2px 7px; border-radius: 999px; font-weight: 700; }
  .tier-tag.rec { background: rgba(34,197,94,0.18); color: #86efac; }
  .tier-tag.warn { background: rgba(239,68,68,0.18); color: #fca5a5; }
  .tier-tag.hd { background: rgba(168,85,247,0.22); color: #d8b4fe; }

  .metric-label { font-size: 12px; color: var(--muted); display: flex; justify-content: space-between; align-items: center; }
  .metric-value { font-size: 25px; font-weight: 700; margin: 10px 0 4px; letter-spacing: -0.02em; }
  .metric-sub { font-size: 12px; color: var(--muted); }
  .bar-track { height: 7px; border-radius: 999px; background: rgba(255,255,255,0.08); overflow: hidden; margin-top: 12px; }
  .bar-fill { height: 100%; border-radius: 999px; width: 0%; transition: width 0.5s ease; background: linear-gradient(90deg, var(--accent), var(--accent2)); }
  .bar-fill.warn { background: linear-gradient(90deg, #f59e0b, #ef4444); }

  .section-title { font-size: 14px; font-weight: 700; margin-bottom: 14px; display: flex; justify-content: space-between; align-items: center; }
  .badge { font-size: 11px; padding: 3px 9px; border-radius: 999px; background: rgba(56,189,248,0.14); color: var(--accent); font-weight: 600; }

  .steps { display: flex; flex-direction: column; gap: 10px; }
  .step-item {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 11px 14px; border-radius: 12px;
    background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06);
  }
  .step-item.in_progress { border-color: rgba(56,189,248,0.45); background: rgba(56,189,248,0.08); }
  .step-item.done { border-color: rgba(34,197,94,0.3); }
  .step-item.error { border-color: rgba(239,68,68,0.45); background: rgba(239,68,68,0.08); }
  .step-left { display: flex; align-items: center; gap: 10px; }
  .step-icon { width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center; font-size: 12px; font-weight: 700; background: rgba(255,255,255,0.08); }
  .step-item.done .step-icon { background: rgba(34,197,94,0.2); color: var(--green); }
  .step-item.in_progress .step-icon { background: rgba(56,189,248,0.22); color: var(--accent); }
  .step-item.error .step-icon { background: rgba(239,68,68,0.22); color: var(--red); }
  .step-name { font-size: 13px; font-weight: 600; }
  .step-detail { font-size: 12px; color: var(--muted); }

  .log-box {
    margin-top: 14px; background: rgba(0,0,0,0.42); border: 1px solid rgba(255,255,255,0.06);
    border-radius: 12px; padding: 12px; font-family: "SF Mono", ui-monospace, monospace;
    font-size: 11.5px; color: #cbd5e1; max-height: 175px; overflow-y: auto; line-height: 1.55;
    white-space: pre-wrap;
  }

  .video-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 14px; }
  .video-card { background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07); border-radius: 14px; overflow: hidden; }
  .video-card video { width: 100%; display: block; background: #000; max-height: 175px; }
  .video-meta { padding: 10px 12px; font-size: 12px; }
  .video-meta .vname { font-weight: 600; word-break: break-all; }
  .video-meta .vsub { color: var(--muted); margin-top: 3px; font-size: 11px; }
  details.drawer {
    margin-top: 14px; border-radius: 12px; background: rgba(255,255,255,0.025);
    border: 1px solid rgba(255,255,255,0.07); padding: 10px 14px;
  }
  details.drawer summary {
    cursor: pointer; list-style: none; font-size: 12.5px; font-weight: 600; color: var(--muted);
    display: flex; justify-content: space-between; align-items: center;
  }
  details.drawer summary::-webkit-details-marker { display: none; }
  details.drawer[open] summary { color: var(--text); margin-bottom: 10px; }
  .hist-item {
    border-radius: 10px; background: rgba(0,0,0,0.28); border: 1px solid rgba(255,255,255,0.06);
    padding: 9px 12px; margin-bottom: 8px;
  }
  .hist-item summary { font-size: 12.5px; color: var(--text); }
  .toast {
    position: fixed; bottom: 20px; right: 20px; padding: 11px 16px; border-radius: 12px;
    background: rgba(15,23,42,0.95); border: 1px solid rgba(56,189,248,0.45);
    font-size: 13px; display: none; z-index: 99; box-shadow: 0 10px 30px rgba(0,0,0,0.5);
  }
</style>
</head>
<body>
<div class="container">
  <!-- Top Bar -->
  <div class="glass topbar">
    <div class="brand">
      <div class="logo">H3</div>
      <div class="title">
        <h1>
          Antigravity × Colab Control Center
          <span class="gpu-hero-badge" id="gpuHeroBadge">未开机</span>
        </h1>
        <p id="subtitle">MiniMax H3 云端算力、零阻塞硬件遥测与防烧钱自动关机中心</p>
      </div>
    </div>
    <div class="actions">
      <div class="status-pill"><span class="dot" id="statusDot"></span><span id="statusText">检测中...</span></div>
      <select id="gpuSelect" title="按算力由低到高选择 Colab 显卡型号">
        <option value="T4">Lv.1 T4 · 16GB (~1.2 CU/h · 不推荐跑 H3)</option>
        <option value="L4" selected>Lv.2 L4 · 24GB (~2.0 CU/h · 480p 推荐默认)</option>
        <option value="A100">Lv.3 A100 · 40/80GB (~6–10 CU/h · 768p 高清)</option>
        <option value="G4">Lv.4 G4 · 96GB (~8.9 CU/h · 高清大显存)</option>
        <option value="H100">Lv.5 H100 · 80GB (~18 CU/h · 顶配极速)</option>
      </select>
      <button class="btn-primary" onclick="startOrSwitchGpu()">＋ 开机 / 切卡</button>
      <button class="btn-ghost" onclick="probeTelemetry()">⚡ 探测 GPU/RAM</button>
      <button class="btn-danger" onclick="stopAll()">⏻ 一键全关机</button>
    </div>
  </div>

  <!-- Sub-bar: Health & Auto-Shutdown Guard -->
  <div class="subbar">
    <div class="env-pills" id="envPills">
      <span class="pill-ok">检测环境中...</span>
    </div>
    <div class="env-pills">
      <span id="autoStopLabel" style="color:var(--muted);">⏱ 闲置自动关机：检测中...</span>
      <button class="btn-ghost" style="padding:4px 10px;font-size:11.5px;" id="btnToggleAutoStop" onclick="toggleAutoStop()">切换自动关机</button>
      <button class="btn-ghost" style="padding:4px 10px;font-size:11.5px;" onclick="refreshAll(true)">↻ 立即刷新</button>
      <button class="btn-ghost" style="padding:4px 10px;font-size:11.5px;color:#fca5a5;border-color:rgba(239,68,68,0.35);" onclick="shutdownDashboard()">✕ 退出面板 (释放端口)</button>
    </div>
  </div>

  <!-- Row 0.5: Beginner GPU Tier Ladder (Low -> High) -->
  <div class="glass">
    <div class="section-title" style="margin-bottom:10px;">
      <span>🎯 显卡档位天梯图（由低配到高配 · 点击卡片即可选卡）</span>
      <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:6px;cursor:pointer;">
        <input type="checkbox" id="chkFallback" checked />
        缺货 (412) 时自动降级到 L4
      </label>
    </div>
    <div class="grid-5" id="gpuTierGrid">
      <div class="tier-card not-rec" data-gpu="T4" onclick="selectGpuTier('T4')">
        <div class="tier-top"><span>Lv.1 最低配</span><span class="tier-tag warn">不推荐 H3</span></div>
        <div class="tier-name">T4 · 16GB</div>
        <div class="tier-rate">~1.2 CU/小时 (≈$0.12)</div>
        <div class="tier-desc">显存不足，跑 MiniMax H3 极易爆显存；仅适合轻量脚本。</div>
      </div>
      <div class="tier-card selected" data-gpu="L4" onclick="selectGpuTier('L4')">
        <div class="tier-top"><span>Lv.2 性价比首选</span><span class="tier-tag rec">小白默认</span></div>
        <div class="tier-name">L4 · 24GB</div>
        <div class="tier-rate">~2.0 CU/小时 (≈$0.20)</div>
        <div class="tier-desc">480p 稳跑！实测 15s 成片含冷启动仅 ~1.27 CU，最省额度。</div>
      </div>
      <div class="tier-card" data-gpu="A100" onclick="selectGpuTier('A100')">
        <div class="tier-top"><span>Lv.3 中高配</span><span class="tier-tag hd">768p 高清</span></div>
        <div class="tier-name">A100 · 40/80GB</div>
        <div class="tier-rate">~6–10 CU/小时 (≈$0.8)</div>
        <div class="tier-desc">支持原生 768p 与多参考图 R2V，5–10s 约 3–6 分钟 (~0.5–1 CU)。</div>
      </div>
      <div class="tier-card" data-gpu="G4" onclick="selectGpuTier('G4')">
        <div class="tier-top"><span>Lv.4 超大显存</span><span class="tier-tag hd">Pro+/Ultra</span></div>
        <div class="tier-name">G4 · 96GB</div>
        <div class="tier-rate">~8.9 CU/小时 (≈$0.89)</div>
        <div class="tier-desc">Blackwell 96GB 绝不爆显存，768p 约 2–4 分钟，高清性价比高。</div>
      </div>
      <div class="tier-card" data-gpu="H100" onclick="selectGpuTier('H100')">
        <div class="tier-top"><span>Lv.5 顶配旗舰</span><span class="tier-tag warn">高消耗</span></div>
        <div class="tier-name">H100 · 80GB</div>
        <div class="tier-rate">~18 CU/小时 (≈$1.80)</div>
        <div class="tier-desc">出片最快 (1.5–3 分钟/条)，但最烧 CU，用完务必立刻关机。</div>
      </div>
    </div>
  </div>

  <!-- Row 1: Account & Hardware Telemetry -->
  <div class="grid-4">
    <div class="glass">
      <div class="metric-label"><span>Compute Units 余额</span><span class="badge" id="burnRate">-- CU/hr</span></div>
      <div class="metric-value" id="cuBalance">--</div>
      <div class="metric-sub" id="cuRunway">预计可用：--</div>
      <div class="metric-sub" id="cuSessionCost" style="margin-top:4px;color:#7dd3fc;">本次开机已耗：0.00 CU · 累计：0.00 CU</div>
      <div class="bar-track"><div class="bar-fill" id="cuBar"></div></div>
    </div>

    <div class="glass">
      <div class="metric-label"><span>GPU 与显存 (VRAM)</span><span class="badge" id="gpuTemp">--°C</span></div>
      <div class="metric-value" id="gpuVram">--</div>
      <div class="metric-sub" id="gpuModel">未开机</div>
      <div class="bar-track"><div class="bar-fill" id="vramBar"></div></div>
    </div>

    <div class="glass">
      <div class="metric-label"><span>云端系统内存 (RAM)</span><span class="badge" id="ramPct">--%</span></div>
      <div class="metric-value" id="ramVal">--</div>
      <div class="metric-sub" id="comfyStatus">ComfyUI：--</div>
      <div class="bar-track"><div class="bar-fill" id="ramBar"></div></div>
    </div>

    <div class="glass">
      <div class="metric-label"><span>CPU & /content 磁盘</span><span class="badge" id="cpuPct">--%</span></div>
      <div class="metric-value" id="diskVal">--</div>
      <div class="metric-sub" id="cpuSub">CPU：--</div>
      <div class="bar-track"><div class="bar-fill" id="diskBar"></div></div>
    </div>
  </div>

  <!-- Row 2: Pipeline Steps + Sessions & Videos -->
  <div class="grid-2">
    <div class="glass">
      <div class="section-title">
        <span id="pipeTitle">当前无进行中的任务</span>
        <div style="display:flex;gap:8px;align-items:center;">
          <button class="btn-ghost" id="btnArchivePipe" style="display:none;padding:4px 10px;font-size:11.5px;" onclick="archivePipeline()">✓ 归档收起</button>
          <span class="badge" id="pipeUpdated">--</span>
        </div>
      </div>
      <div class="steps" id="stepsList"></div>
      <div class="log-box" id="logBox" style="display:none;"></div>
      <details class="drawer" id="historyDrawer">
        <summary>
          <span>📁 历史任务抽屉（点击展开查看过往记录）</span>
          <span class="badge" id="historyCount">0 条</span>
        </summary>
        <div id="historyList" style="font-size:12px;color:var(--muted);">暂无历史任务</div>
      </details>
      <details class="drawer" id="ledgerDrawer">
        <summary>
          <span>💰 每次开机 CU 消耗账单（当前 & 过往）</span>
          <span class="badge" id="ledgerTotalBadge">累计 0.00 CU</span>
        </summary>
        <div id="ledgerList" style="font-size:12px;color:var(--muted);">暂无开机消耗记录</div>
      </details>
    </div>

    <div class="glass">
      <div class="section-title">
        <span>活跃 Colab 实例 & 本地成片</span>
        <span class="badge" id="sessionCount">0 台运行中</span>
      </div>
      <div id="sessionsBox" style="margin-bottom:16px;font-size:13px;color:var(--muted);">暂无活跃会话</div>
      <div class="section-title" style="margin-top:8px;"><span>本地 outputs/ 成片预览</span><span class="badge" id="videoCount">0 条</span></div>
      <div class="video-grid" id="videoGrid"></div>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
let _autoStopEnabled = true;
let _lastVideoSig = '';
let _lastHistorySig = '';

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(window._t);
  window._t = setTimeout(() => el.style.display = 'none', 3600);
}

function setBar(id, pct) {
  const el = document.getElementById(id);
  const v = Math.max(0, Math.min(100, pct || 0));
  el.style.width = v + '%';
  el.classList.toggle('warn', v >= 85);
}

function fmtMMSS(sec) {
  const s = Math.max(0, Math.floor(sec));
  const m = String(Math.floor(s / 60)).padStart(2, '0');
  const r = String(s % 60).padStart(2, '0');
  return `${m}:${r}`;
}

async function refreshAll(force=false) {
  try {
    const r = await fetch('/api/overview' + (force ? '?force=1' : ''));
    const d = await r.json();
    const u = d.control.usage;
    const online = d.control.online;
    const activeHw = d.control.sessions.map(s => s.hardware).join(' + ');

    document.getElementById('statusDot').className = 'dot' + (online ? ' online' : '');
    document.getElementById('statusText').textContent = online
      ? `在线 · ${d.control.sessions.map(s=>s.name).join(', ') || '1 台活跃'}`
      : '已关机（零消耗）';
    document.getElementById('gpuHeroBadge').textContent = online
      ? `当前显卡：${activeHw || 'GPU'}`
      : '未开机 · 0.00 CU/hr';

    // Env health
    const env = d.env || {};
    document.getElementById('envPills').innerHTML = `
      <span class="${env.colab_ok ? 'pill-ok' : 'pill-warn'}">colab CLI ${env.colab_ok ? '✓' : '✗'}</span>
      <span class="${env.ffmpeg_ok ? 'pill-ok' : 'pill-warn'}">ffmpeg ${env.ffmpeg_ok ? '✓' : '未安装'}</span>
      <span style="color:var(--muted);">已存成片 ${d.videos.length} 条</span>
    `;

    // Auto-stop guard status
    const ag = d.auto_stop || {};
    _autoStopEnabled = !!ag.enabled;
    document.getElementById('btnToggleAutoStop').textContent = _autoStopEnabled ? '关闭自动关机' : '开启自动关机';
    if (!ag.enabled) {
      document.getElementById('autoStopLabel').textContent = '⏱ 闲置自动关机：已关闭（请手动记得关机）';
    } else if (!online) {
      document.getElementById('autoStopLabel').textContent = ag.last_action
        ? `⏱ ${ag.last_action}`
        : `⏱ 闲置自动关机：已开启（开机闲置满 ${Math.round((ag.timeout_sec||600)/60)} 分钟自动停卡）`;
    } else if (ag.remaining_sec != null) {
      document.getElementById('autoStopLabel').textContent = `⏱ 闲置倒计时：${fmtMMSS(ag.remaining_sec)} 后自动关机`;
    } else {
      document.getElementById('autoStopLabel').textContent = '⏱ 正在渲染/忙碌中（自动关机暂停，绝不误关）';
    }

    // CU card + Current/Historical Session Cost Ledger
    const ledger = d.ledger || { active: null, history: [], total_cu: 0, total_usd: 0 };
    document.getElementById('cuBalance').textContent = u.balance != null ? `${u.balance.toFixed(2)} CU` : '--';
    document.getElementById('burnRate').textContent = `${(u.burn_rate || 0).toFixed(2)} CU/hr`;
    document.getElementById('cuRunway').textContent = u.runway_hours != null
      ? `按当前速率约可用 ${u.runway_hours} 小时`
      : '当前零消耗（未计费）';
    if (ledger.active) {
      const a = ledger.active;
      document.getElementById('cuSessionCost').textContent =
        `本次开机已耗：${Number(a.spent_cu||0).toFixed(2)} CU (≈$${Number(a.est_usd||0).toFixed(2)}) · ${a.duration_min} 分钟`;
    } else {
      document.getElementById('cuSessionCost').textContent =
        `历史累计消耗：${Number(ledger.total_cu||0).toFixed(2)} CU (≈$${Number(ledger.total_usd||0).toFixed(2)})`;
    }
    setBar('cuBar', u.balance != null ? Math.min(100, u.balance / 200 * 100) : 0);

    // Ledger Drawer
    document.getElementById('ledgerTotalBadge').textContent =
      `累计 ${Number(ledger.total_cu||0).toFixed(2)} CU (≈$${Number(ledger.total_usd||0).toFixed(2)})`;
    const ll = document.getElementById('ledgerList');
    const rows = [];
    if (ledger.active) {
      const a = ledger.active;
      rows.push(`
        <div class="step-item in_progress" style="margin-bottom:8px;">
          <div>
            <div class="step-name">🟢 进行中 · ${a.session} (${a.hardware})</div>
            <div class="step-detail">${a.started_at} 起 · ${a.start_balance} → ${a.current_balance} CU · ${a.duration_min} 分钟</div>
          </div>
          <span class="badge">${Number(a.spent_cu||0).toFixed(2)} CU (≈$${Number(a.est_usd||0).toFixed(2)})</span>
        </div>`);
    }
    for (const h of (ledger.history || [])) {
      rows.push(`
        <div class="step-item" style="margin-bottom:8px;">
          <div>
            <div class="step-name">${h.session} · ${h.hardware}</div>
            <div class="step-detail">${h.started_at} → ${h.ended_at || ''} (${h.duration_min} 分钟) · ${h.start_balance} → ${h.end_balance} CU</div>
          </div>
          <span class="badge">${Number(h.spent_cu||0).toFixed(2)} CU (≈$${Number(h.est_usd||0).toFixed(2)})</span>
        </div>`);
    }
    ll.innerHTML = rows.length ? rows.join('') : '<div style="padding:6px 2px;color:var(--muted);">暂无开机消耗记录</div>';

    // Sessions
    document.getElementById('sessionCount').textContent = `${d.control.sessions.length} 台运行中`;
    const sb = document.getElementById('sessionsBox');
    if (d.control.sessions.length === 0) {
      sb.innerHTML = '<div style="padding:10px 12px;border-radius:10px;background:rgba(255,255,255,0.03);">当前没有运行中的 Colab 主机（不会扣减 CU）。在顶部选好卡型点「＋ 开机 / 切卡」即可启动。</div>';
    } else {
      sb.innerHTML = d.control.sessions.map(s => `
        <div class="step-item done" style="margin-bottom:8px;">
          <div>
            <div class="step-name">${s.name} · ${s.hardware}</div>
            <div class="step-detail">${s.endpoint} · ${s.shape} · ${s.variant}</div>
          </div>
          <button class="btn-danger" style="padding:5px 10px;font-size:12px;" onclick="stopOne('${s.name}')">关机</button>
        </div>
      `).join('');
    }

    // Pipeline (clean idle state; show archive button when finished)
    const pipe = d.pipeline;
    const isIdle = !pipe || pipe.status === 'idle' || !(pipe.steps && pipe.steps.length);
    document.getElementById('pipeTitle').textContent = isIdle ? '当前无进行中的任务' : (pipe.title || '任务流水线进度');
    document.getElementById('pipeUpdated').textContent = isIdle ? '待命中' : (pipe.updated_at || d.control.checked_at);
    document.getElementById('btnArchivePipe').style.display = (pipe && (pipe.status === 'done' || pipe.status === 'error')) ? 'inline-flex' : 'none';

    const iconMap = { done: '✓', in_progress: '●', error: '!', pending: '·' };
    if (isIdle) {
      document.getElementById('stepsList').innerHTML = `
        <div style="padding:18px 14px;border-radius:12px;background:rgba(255,255,255,0.025);border:1px dashed rgba(255,255,255,0.1);color:var(--muted);font-size:13px;line-height:1.6;">
          ✨ 当前面板已清空待命。<br/>你可以直接在 <b>Antigravity / Claude Code / Codex</b> 下发新视频指令，或先在右上角选卡开机；所有过往任务已收纳在下方抽屉中。
        </div>`;
      document.getElementById('logBox').style.display = 'none';
    } else {
      document.getElementById('stepsList').innerHTML = (pipe.steps || []).map(st => `
        <div class="step-item ${st.status}">
          <div class="step-left">
            <div class="step-icon">${iconMap[st.status] || '·'}</div>
            <div>
              <div class="step-name">${st.label}</div>
              <div class="step-detail">${st.detail || ''}</div>
            </div>
          </div>
          <span class="badge">${st.status}</span>
        </div>
      `).join('');
      const logBox = document.getElementById('logBox');
      logBox.style.display = 'block';
      logBox.textContent = (pipe.logs && pipe.logs.length)
        ? pipe.logs.slice(-30).join('\n')
        : '等待任务日志...';
    }

    // History Drawer (diff-rendered so open state never collapses on poll)
    const hist = d.history || [];
    document.getElementById('historyCount').textContent = `${hist.length} 条`;
    const histSig = hist.map(h => `${h.id}|${h.archived_at}`).join(';');
    if (histSig !== _lastHistorySig) {
      _lastHistorySig = histSig;
      const hl = document.getElementById('historyList');
      if (hist.length === 0) {
        hl.innerHTML = '<div style="padding:6px 2px;color:var(--muted);">暂无已归档的历史任务</div>';
      } else {
        hl.innerHTML = hist.map(h => `
          <details class="hist-item">
            <summary>
              <span>${h.status === 'done' ? '✓' : '!'} ${h.title}</span>
              <span style="font-size:11px;color:var(--muted);">${h.archived_at || h.finished_at || ''}</span>
            </summary>
            <div style="margin-top:8px;display:flex;flex-direction:column;gap:5px;">
              ${(h.steps || []).map(s => `<div style="font-size:11.5px;color:var(--muted);">${iconMap[s.status]||'·'} <b style="color:var(--text);">${s.label}</b> — ${s.detail||''}</div>`).join('')}
            </div>
          </details>
        `).join('');
      }
    }

    // Videos (only re-render DOM when video list actually changes, so active playback is never interrupted!)
    document.getElementById('videoCount').textContent = `${d.videos.length} 条`;
    const videoSig = d.videos.map(v => `${v.name}|${v.size_mb}|${v.mtime}`).join(';');
    if (videoSig !== _lastVideoSig) {
      _lastVideoSig = videoSig;
      const vg = document.getElementById('videoGrid');
      if (d.videos.length === 0) {
        vg.innerHTML = '<div style="color:var(--muted);font-size:12px;">outputs/ 目录暂无视频，出片完成后会自动出现在这里并可直接播放。</div>';
      } else {
        vg.innerHTML = d.videos.map(v => `
          <div class="video-card">
            <video controls playsinline preload="metadata" src="${v.url}"></video>
            <div class="video-meta">
              <div class="vname">${v.name}</div>
              <div class="vsub">${v.size_mb} MB · ${v.mtime}</div>
            </div>
          </div>
        `).join('');
      }
    }

    renderTelemetry(d.telemetry);
  } catch (e) {
    console.error(e);
  }
}

function renderTelemetry(t) {
  if (!t || t.offline) {
    document.getElementById('gpuVram').textContent = '已关机';
    document.getElementById('gpuModel').textContent = '开机后自动或手动探测 GPU / 显存';
    document.getElementById('gpuTemp').textContent = '--°C';
    setBar('vramBar', 0);
    document.getElementById('ramVal').textContent = '--';
    document.getElementById('ramPct').textContent = '--%';
    document.getElementById('comfyStatus').textContent = 'ComfyUI：未运行';
    setBar('ramBar', 0);
    document.getElementById('diskVal').textContent = '--';
    document.getElementById('cpuSub').textContent = 'CPU：--';
    document.getElementById('cpuPct').textContent = '--%';
    setBar('diskBar', 0);
    return;
  }
  if (t.busy_or_error) {
    document.getElementById('gpuModel').textContent = '等待下一帧遥测推送...';
    return;
  }
  if (t.gpu) {
    const usedG = (t.gpu.vram_used_mb / 1024).toFixed(1);
    const totG = (t.gpu.vram_total_mb / 1024).toFixed(1);
    const vpct = t.gpu.vram_total_mb ? (t.gpu.vram_used_mb / t.gpu.vram_total_mb * 100) : 0;
    document.getElementById('gpuVram').textContent = `${usedG} / ${totG} GB`;
    document.getElementById('gpuModel').textContent = `${t.gpu.name} · GPU 利用率 ${t.gpu.util_pct.toFixed(0)}%`;
    document.getElementById('gpuTemp').textContent = `${t.gpu.temp_c.toFixed(0)}°C`;
    setBar('vramBar', vpct);
  }
  if (t.ram) {
    document.getElementById('ramVal').textContent = `${t.ram.used_gb} / ${t.ram.total_gb} GB`;
    document.getElementById('ramPct').textContent = `${t.ram.pct}%`;
    setBar('ramBar', t.ram.pct);
  }
  if (t.comfy) {
    document.getElementById('comfyStatus').textContent = t.comfy.alive
      ? `ComfyUI：运行中（渲染中 ${t.comfy.queue_running} / 排队 ${t.comfy.queue_pending}）`
      : 'ComfyUI：未启动';
  }
  if (t.disk) {
    document.getElementById('diskVal').textContent = `剩 ${t.disk.free_gb} GB`;
    setBar('diskBar', t.disk.pct);
  }
  if (t.cpu) {
    document.getElementById('cpuPct').textContent = `CPU ${t.cpu.pct}%`;
    document.getElementById('cpuSub').textContent = `${t.cpu.cores} 核 · 1m 负载 ${t.cpu.load1}`;
  }
}

async function probeTelemetry() {
  toast('正在向云端发送轻量探针读取 GPU / RAM / CPU...');
  const r = await fetch('/api/telemetry', { method: 'POST' });
  const d = await r.json();
  renderTelemetry(d);
  toast(d.gpu ? `探测成功：${d.gpu.name}` : (d.offline ? '当前未开机' : '已使用最近遥测快照'));
}

function selectGpuTier(gpu) {
  document.getElementById('gpuSelect').value = gpu;
  document.querySelectorAll('.tier-card').forEach(el => {
    el.classList.toggle('selected', el.dataset.gpu === gpu);
  });
  toast(`已选中 ${gpu}（点击顶部「＋ 开机 / 切卡」即可启动）`);
}

document.addEventListener('change', (e) => {
  if (e.target && e.target.id === 'gpuSelect') {
    const gpu = e.target.value;
    document.querySelectorAll('.tier-card').forEach(el => {
      el.classList.toggle('selected', el.dataset.gpu === gpu);
    });
  }
});

async function startOrSwitchGpu() {
  const gpu = document.getElementById('gpuSelect').value;
  const fallback = document.getElementById('chkFallback') && document.getElementById('chkFallback').checked ? '1' : '0';
  if (!confirm(`确定启动 / 切换到 Colab ${gpu} 实例？（若已有旧机器运行，将先自动关闭旧机防止双倍扣费）`)) return;
  toast(`正在申请 Colab ${gpu} 主机（约 30~90 秒）...`);
  const r = await fetch(`/api/start?gpu=${encodeURIComponent(gpu)}&replace=1&fallback=${fallback}`, { method: 'POST' });
  const d = await r.json();
  if (d.ok) {
    toast(d.fallback_used ? `原卡缺货，已自动降级并开启 ${d.gpu}：${d.session}` : `开机成功：${d.session} (${d.gpu})`);
  } else {
    alert(`开机未成功：${d.friendly_error || d.error}`);
  }
  refreshAll(true);
}

async function toggleAutoStop() {
  const next = _autoStopEnabled ? 0 : 1;
  await fetch('/api/autostop?enabled=' + next, { method: 'POST' });
  toast(next ? '已开启闲置 10 分钟自动关机' : '已关闭闲置自动关机');
  refreshAll(false);
}

async function archivePipeline() {
  await fetch('/api/pipeline/archive', { method: 'POST' });
  toast('已将当前已完成任务收纳至历史抽屉');
  refreshAll(false);
}

async function stopOne(name) {
  if (!confirm(`确定关闭会话 ${name}？（/content 临时盘里的权重会清空，下次开机需重拉 5~7 分钟）`)) return;
  toast(`正在关闭 ${name}...`);
  await fetch('/api/stop?session=' + encodeURIComponent(name), { method: 'POST' });
  toast(`已关闭 ${name}`);
  refreshAll(true);
}

async function stopAll() {
  if (!confirm('确定一键关闭所有 Colab 会话？关机后 /content 临时盘权重会被清空。')) return;
  toast('正在关闭所有活跃会话...');
  await fetch('/api/stop?all=1', { method: 'POST' });
  toast('已执行全关机并核验');
  refreshAll(true);
}

async function shutdownDashboard() {
  if (!confirm('确定退出本地 Dashboard 并释放 8765 端口？（注：仅关闭本机网页服务，不会自动关停云端 Colab 主机）')) return;
  try { await fetch('/api/shutdown-dashboard', { method: 'POST' }); } catch (e) {}
  document.body.innerHTML = `
    <div style="min-height:100vh;display:grid;place-items:center;text-align:center;padding:24px;">
      <div class="glass" style="max-width:440px;">
        <h2 style="font-size:18px;margin-bottom:10px;">✓ 本地 Dashboard 已安全退出</h2>
        <p style="font-size:13px;color:var(--muted);line-height:1.6;">本地 8765 端口已释放，你可以直接关闭这个浏览器标签页。<br/>下次需要时，在任意 Agent 对话里说「打开 Colab Dashboard」即可再次启动。</p>
      </div>
    </div>`;
}

refreshAll(true);
setInterval(() => refreshAll(false), 5000);
</script>
</body>
</html>
"""


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def _send_json(self, obj: dict, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/":
            raw = HTML_PAGE.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/overview":
            force = qs.get("force", ["0"])[0] == "1"
            control = get_control_plane(force=force)
            pipe = get_pipeline_state()

            # Prefer fresh live_telemetry streamed from active render pipeline (zero kernel contention!)
            live_tele = pipe.get("live_telemetry")
            live_ts = pipe.get("live_telemetry_ts", 0)
            if not control["online"]:
                tele = {"offline": True}
            elif live_tele and (time.time() - live_ts < 45):
                tele = live_tele
            else:
                with _CACHE_LOCK:
                    tele = _TELEMETRY_CACHE["data"]

            with _CACHE_LOCK:
                ag_enabled = _AUTO_STOP_STATE["enabled"]
                ag_timeout = _AUTO_STOP_STATE["timeout_sec"]
                ag_idle_since = _AUTO_STOP_STATE["idle_since"]
                ag_last = _AUTO_STOP_STATE["last_action"]

            remaining = None
            if ag_enabled and control["online"] and ag_idle_since is not None:
                remaining = max(0.0, ag_timeout - (time.time() - ag_idle_since))

            ledger = update_cu_ledger(control)
            self._send_json(
                {
                    "control": control,
                    "telemetry": tele,
                    "pipeline": pipe,
                    "history": get_pipeline_history(),
                    "ledger": ledger,
                    "videos": list_local_videos(),
                    "env": get_env_health(),
                    "auto_stop": {
                        "enabled": ag_enabled,
                        "timeout_sec": ag_timeout,
                        "remaining_sec": remaining,
                        "last_action": ag_last,
                    },
                }
            )
            return

        if path.startswith("/videos/"):
            fname = urllib.parse.unquote(path.removeprefix("/videos/"))
            fpath = (OUTPUT_DIR / fname).resolve()
            if not str(fpath).startswith(str(OUTPUT_DIR.resolve())) or not fpath.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            ctype, _ = mimetypes.guess_type(str(fpath))
            file_size = fpath.stat().st_size
            range_header = self.headers.get("Range")
            if range_header and range_header.startswith("bytes="):
                spec = range_header.removeprefix("bytes=").split(",")[0].strip()
                start_s, end_s = spec.split("-", 1)
                start = int(start_s) if start_s else 0
                end = int(end_s) if end_s else file_size - 1
                end = min(end, file_size - 1)
                if start > end or start >= file_size:
                    self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    return
                length = end - start + 1
                with open(fpath, "rb") as f:
                    f.seek(start)
                    chunk = f.read(length)
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", ctype or "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                try:
                    self.wfile.write(chunk)
                except BrokenPipeError:
                    pass
                return

            data = fpath.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype or "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(file_size))
            self.end_headers()
            try:
                self.wfile.write(data)
            except BrokenPipeError:
                pass
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/telemetry":
            control = get_control_plane(force=True)
            if not control["sessions"]:
                self._send_json({"offline": True})
                return
            pipe = get_pipeline_state()
            if pipe.get("status") == "running" and pipe.get("live_telemetry"):
                self._send_json(pipe["live_telemetry"])
                return
            sname = control["sessions"][0]["name"]
            tele = probe_hardware_telemetry(sname)
            with _CACHE_LOCK:
                _TELEMETRY_CACHE["data"] = tele
                _TELEMETRY_CACHE["updated_at"] = time.time()
            self._send_json(tele)
            return

        if path == "/api/autostop":
            enabled = qs.get("enabled", ["1"])[0] == "1"
            with _CACHE_LOCK:
                _AUTO_STOP_STATE["enabled"] = enabled
                _AUTO_STOP_STATE["idle_since"] = None
            self._send_json({"ok": True, "enabled": enabled})
            return

        if path == "/api/shutdown-dashboard":
            self._send_json({"ok": True})
            def _bye() -> None:
                time.sleep(0.3)
                os._exit(0)
            threading.Thread(target=_bye, daemon=True).start()
            return

        if path == "/api/pipeline/archive":
            archived = archive_current_pipeline()
            self._send_json({"ok": True, "archived": archived})
            return

        if path == "/api/start":
            # Auto-archive finished/errored previous pipeline when starting a fresh VM
            archive_current_pipeline()
            gpu = qs.get("gpu", ["L4"])[0].upper()
            replace = qs.get("replace", ["1"])[0] == "1"
            fallback = qs.get("fallback", ["1"])[0] == "1"
            if replace:
                control = get_control_plane(force=True)
                for s in control["sessions"]:
                    if s["name"] != "?":
                        run_colab(["stop", "-s", s["name"]], timeout=30)

            def _try_alloc(target_gpu: str) -> tuple[bool, str, str]:
                sname = f"h3-{target_gpu.lower()}-{time.strftime('%H%M%S')}"
                rc, out, err = run_colab(["new", "-s", sname, "--gpu", target_gpu], timeout=120)
                return rc == 0, sname, (err or out).strip()

            ok, sname, msg = _try_alloc(gpu)
            used_gpu = gpu
            fallback_used = False
            friendly = ""

            if not ok:
                low = msg.lower()
                if ("precondition failed" in low or "412" in low or "capacity" in low) and fallback and gpu != "L4":
                    ok2, sname2, msg2 = _try_alloc("L4")
                    if ok2:
                        ok, sname, used_gpu, fallback_used = True, sname2, "L4", True
                    else:
                        msg = f"{gpu} 缺货且自动降级 L4 也失败：{msg2}"
                if not ok:
                    if "429" in low or "too many requests" in low:
                        friendly = "触发 Google 限流 (HTTP 429)：请等待 15 分钟冷静期后再试，切勿连续狂点。"
                    elif "rejected accelerator" in low or "400" in low or "entitlement" in low:
                        friendly = f"当前账号套餐无权使用 {gpu} (HTTP 400)：请改选 Lv.2 L4 或升级 Colab 订阅。"
                    elif "precondition failed" in low or "412" in low or "capacity" in low:
                        friendly = f"{gpu} 当前机房缺货或活跃会话数已满 (HTTP 412)：请核查是否有未关机器，或改选 L4 / 稍后重试。"
                    elif "timed out" in low:
                        # Double-check server sessions to avoid duplicate billing on slow allocation
                        check = get_control_plane(force=True)
                        if check["sessions"]:
                            ok = True
                            sname = check["sessions"][0]["name"]
                            used_gpu = check["sessions"][0]["hardware"]
                        else:
                            friendly = "分配超时 (120s)：已自动核账确认未开出双机，请稍后重试。"
                    else:
                        friendly = msg

            get_control_plane(force=True)
            with _CACHE_LOCK:
                _AUTO_STOP_STATE["idle_since"] = None
            self._send_json(
                {
                    "ok": ok,
                    "session": sname,
                    "gpu": used_gpu,
                    "fallback_used": fallback_used,
                    "error": msg,
                    "friendly_error": friendly,
                }
            )
            return

        if path == "/api/stop":
            if qs.get("all", ["0"])[0] == "1":
                control = get_control_plane(force=True)
                for s in control["sessions"]:
                    if s["name"] != "?":
                        run_colab(["stop", "-s", s["name"]], timeout=30)
                get_control_plane(force=True)
                self._send_json({"ok": True})
                return
            sname = qs.get("session", [""])[0]
            if sname:
                run_colab(["stop", "-s", sname], timeout=30)
                get_control_plane(force=True)
            self._send_json({"ok": True})
            return

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity Colab Control Center")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=idle_guard_loop, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    url = f"http://{args.host}:{args.port}/"
    print(f"[dashboard] Serving {url} (Ctrl-C to stop)", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
