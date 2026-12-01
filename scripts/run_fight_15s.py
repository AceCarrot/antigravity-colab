#!/usr/bin/env python3
"""
Two-part 15s MiniMax H3 fight-scene runner (reuses already-warmed Colab L4 session).
Updates outputs/pipeline_state.json in real time so the local Dashboard shows every step & log.
"""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "outputs"
STATE_FILE = OUTPUT_DIR / "pipeline_state.json"
WORKFLOW_LOCAL = REPO_ROOT / "workflows" / "minimax_h3_t2v_i2v_native.json"
PART1_PROMPT = REPO_ROOT / "prompts" / "cyber_qipao_fight_part1.txt"
PART2_PROMPT = REPO_ROOT / "prompts" / "cyber_qipao_fight_part2.txt"
WORKER_LOCAL = REPO_ROOT / "scripts" / "colab_worker.py"
SESSION = "h3-fight-l4"


def colab_bin() -> str:
    return shutil.which("colab") or str(Path.home() / ".local" / "bin" / "colab")


class PipelineTracker:
    def __init__(self) -> None:
        self.state = {
            "title": "赛博旗袍双女武士光剑对决 · MiniMax H3 480p 15s",
            "status": "running",
            "updated_at": time.strftime("%H:%M:%S"),
            "steps": [
                {"id": "boot", "label": "1. 开机与验卡 (NVIDIA L4 24GB)", "status": "done", "detail": f"会话 {SESSION} 已就绪"},
                {"id": "setup", "label": "2. 部署 ComfyUI 与 MiniMax H3 量化权重", "status": "done", "detail": "ComfyUI 0.47 + FP8/NVFP4/Turbo LoRA 已就绪"},
                {"id": "part1", "label": "3. 渲染 Part 1 (832×480 · 7.5s · 地面缠斗至锁剑)", "status": "pending", "detail": "等待开始"},
                {"id": "part2", "label": "4. 渲染 Part 2 (832×480 · 7.5s · 尾帧衔接至缴械)", "status": "pending", "detail": "等待 Part 1 完成"},
                {"id": "merge", "label": "5. 拉回本地并拼接 15s 完整成片", "status": "pending", "detail": "等待两段下载完成"},
            ],
            "logs": [],
        }
        self._save()

    def _save(self) -> None:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        self.state["updated_at"] = time.strftime("%H:%M:%S")
        STATE_FILE.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")

    def log(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        self.state["logs"].append(line)
        self.state["logs"] = self.state["logs"][-80:]
        self._save()

    def set_step(self, step_id: str, status: str, detail: str) -> None:
        for st in self.state["steps"]:
            if st["id"] == step_id:
                st["status"] = status
                st["detail"] = detail
        self._save()


def run_colab(args: list[str], input_text: str | None = None, tracker: PipelineTracker | None = None) -> None:
    cmd = [colab_bin(), *args]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if input_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    if input_text is not None and proc.stdin is not None:
        proc.stdin.write(input_text)
        proc.stdin.close()
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip()
        if line.startswith("LIVE_TELEMETRY=") and tracker:
            try:
                tracker.state["live_telemetry"] = json.loads(line.split("LIVE_TELEMETRY=", 1)[1])
                tracker.state["live_telemetry_ts"] = time.time()
                tracker._save()
            except Exception:
                pass
            continue
        if line and tracker:
            tracker.log(line)
        elif line:
            print(line, flush=True)
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"colab command failed (exit={rc}): {' '.join(args)}")


def exec_remote_generate(
    tracker: PipelineTracker,
    *,
    name: str,
    prompt_text: str,
    seed: int,
    first_frame_remote: str | None = None,
) -> None:
    wf = json.loads(WORKFLOW_LOCAL.read_text(encoding="utf-8"))
    wf["7"]["inputs"]["prompt"] = prompt_text
    wf["7"]["inputs"]["width"] = 832
    wf["7"]["inputs"]["height"] = 480
    wf["7"]["inputs"]["length"] = 181
    wf["9"]["inputs"]["seed"] = seed
    wf["14"]["inputs"]["filename_prefix"] = f"h3_fight/{name}"

    if first_frame_remote:
        wf["20"] = {"class_type": "LoadImage", "inputs": {"image": first_frame_remote}}
        wf["7"]["inputs"]["first_frame"] = ["20", 0]

    local_wf = OUTPUT_DIR / f"_tmp_{name}_wf.json"
    local_wf.write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding="utf-8")
    run_colab(["upload", "-s", SESSION, str(local_wf), f"content/{name}_wf.json"], tracker=tracker)

    code = f"""
import json, shutil, time, urllib.error, urllib.request
from pathlib import Path

COMFY = "http://127.0.0.1:8188"
wf = json.loads(Path("/content/{name}_wf.json").read_text(encoding="utf-8"))

def req(method, path, payload=None, timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {{"Content-Type": "application/json"}} if data else {{}}
    r = urllib.request.Request(COMFY + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read().decode()
        return json.loads(raw) if raw.strip() else {{}}

try:
    res = req("POST", "/prompt", {{"prompt": wf}})
except urllib.error.HTTPError as e:
    print("COMFY_HTTP_ERROR:", e.code, e.read().decode(errors="replace"), flush=True)
    raise SystemExit(1)

pid = res["prompt_id"]
print(f"Queued {name}: prompt_id={{pid}}", flush=True)
t0 = time.time()
entry = None
while time.time() - t0 < 840:
    h = req("GET", f"/history/{{pid}}")
    if pid in h:
        entry = h[pid]
        st = entry.get("status", {{}})
        if st.get("status_str") == "error":
            print("COMFY_EXEC_ERROR:", json.dumps(st, ensure_ascii=False), flush=True)
            raise SystemExit(1)
        if st.get("completed") or entry.get("outputs"):
            break
    elapsed = int(time.time() - t0)
    if elapsed > 0 and elapsed % 10 == 0:
        try:
            import os, subprocess
            tele = {{"gpu": None, "ram": None, "cpu": None, "disk": None, "comfy": {{"alive": True, "queue_running": 1, "queue_pending": 0}}}}
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"],
                text=True, timeout=3
            ).strip().splitlines()[0]
            p = [x.strip() for x in out.split(",")]
            tele["gpu"] = {{"name": p[0], "util_pct": float(p[1]), "vram_used_mb": float(p[2]), "vram_total_mb": float(p[3]), "temp_c": float(p[4])}}
            mem = {{}}
            for ln in open("/proc/meminfo"):
                k, v = ln.split(":", 1)
                mem[k.strip()] = int(v.strip().split()[0])
            tk, ak = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
            uk = max(0, tk - ak)
            tele["ram"] = {{"used_gb": round(uk/1024/1024, 2), "total_gb": round(tk/1024/1024, 2), "pct": round(uk/tk*100, 1) if tk else 0.0}}
            l1, _, _ = os.getloadavg()
            c = os.cpu_count() or 1
            tele["cpu"] = {{"cores": c, "load1": round(l1, 2), "pct": round(min(100.0, l1/c*100), 1)}}
            du = shutil.disk_usage("/content")
            tele["disk"] = {{"used_gb": round(du.used/1e9, 1), "total_gb": round(du.total/1e9, 1), "free_gb": round(du.free/1e9, 1), "pct": round(du.used/du.total*100, 1) if du.total else 0.0}}
            print("LIVE_TELEMETRY=" + json.dumps(tele), flush=True)
        except Exception:
            pass
    if elapsed > 0 and elapsed % 20 == 0:
        print(f"Sampling {name}... {{elapsed}}s elapsed", flush=True)
    time.sleep(5)

if not entry:
    raise SystemExit("Timed out waiting for ComfyUI")

comfy_out = Path("/content/ComfyUI/output")
mp4s = []
for _nid, od in entry.get("outputs", {{}}).items():
    for key in ("videos", "gifs", "images"):
        for item in od.get(key, []):
            fn = item.get("filename", "")
            sub = item.get("subfolder", "")
            if fn.endswith((".mp4", ".webm", ".mov")):
                p = comfy_out / sub / fn
                if p.exists():
                    mp4s.append(p)
if not mp4s:
    mp4s = sorted(comfy_out.rglob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
if not mp4s:
    raise SystemExit("No MP4 found after generation")

dst = Path("/content/h3_outputs/{name}.mp4")
dst.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2(mp4s[0], dst)
print(f"Exported {{dst}} ({{dst.stat().st_size/1e6:.2f}} MB)", flush=True)

# Clear VRAM cache between clips
try:
    req("POST", "/free", {{"unload_models": False, "free_memory": True}})
    print("Cleared VRAM cache via /free", flush=True)
except Exception as e:
    print("Warn /free:", e, flush=True)
"""
    run_colab(["exec", "-s", SESSION, "--timeout", "900"], input_text=code, tracker=tracker)
    local_wf.unlink(missing_ok=True)


def main() -> None:
    tracker = PipelineTracker()
    try:
        # Step 3: Part 1
        tracker.set_step("part1", "in_progress", "正在 L4 上采样 832×480 · 181帧 (约 3~5 分钟)...")
        tracker.log("开始生成 Part 1（地面光剑缠斗至锁剑）...")
        p1_text = PART1_PROMPT.read_text(encoding="utf-8")
        exec_remote_generate(tracker, name="cyber_qipao_part1", prompt_text=p1_text, seed=42)

        local_p1 = OUTPUT_DIR / "cyber_qipao_part1.mp4"
        tracker.log("正在拉回 Part 1 到本地 outputs/ ...")
        run_colab(["download", "-s", SESSION, "content/h3_outputs/cyber_qipao_part1.mp4", str(local_p1)], tracker=tracker)
        tracker.set_step("part1", "done", f"已下载到本地 ({local_p1.stat().st_size / 1e6:.2f} MB)")

        # Extract last frame of Part 1 on remote VM into ComfyUI/input for seamless Part 2
        tracker.set_step("part2", "in_progress", "正在提取 Part 1 尾帧并渲染 Part 2 (7.5s)...")
        tracker.log("在云端提取 Part 1 尾帧作为 Part 2 首帧...")
        extract_code = """
import subprocess
from pathlib import Path
Path("/content/ComfyUI/input").mkdir(parents=True, exist_ok=True)
subprocess.run(
    ["ffmpeg", "-y", "-sseof", "-0.1", "-i", "/content/h3_outputs/cyber_qipao_part1.mp4", "-frames:v", "1", "/content/ComfyUI/input/part1_last_frame.png"],
    check=True,
)
print("Extracted part1_last_frame.png", flush=True)
"""
        run_colab(["exec", "-s", SESSION, "--timeout", "60"], input_text=extract_code, tracker=tracker)

        p2_text = PART2_PROMPT.read_text(encoding="utf-8")
        exec_remote_generate(
            tracker,
            name="cyber_qipao_part2",
            prompt_text=p2_text,
            seed=108,
            first_frame_remote="part1_last_frame.png",
        )

        local_p2 = OUTPUT_DIR / "cyber_qipao_part2.mp4"
        tracker.log("正在拉回 Part 2 到本地 outputs/ ...")
        run_colab(["download", "-s", SESSION, "content/h3_outputs/cyber_qipao_part2.mp4", str(local_p2)], tracker=tracker)
        tracker.set_step("part2", "done", f"已下载到本地 ({local_p2.stat().st_size / 1e6:.2f} MB)")

        # Step 5: Merge locally (or remotely if local ffmpeg missing)
        tracker.set_step("merge", "in_progress", "正在拼接 Part 1 + Part 2 为 15s 完整成片...")
        final_mp4 = OUTPUT_DIR / "cyber_qipao_fight_15s.mp4"
        if shutil.which("ffmpeg"):
            concat_txt = OUTPUT_DIR / "_concat.txt"
            concat_txt.write_text(f"file '{local_p1.resolve()}'\nfile '{local_p2.resolve()}'\n", encoding="utf-8")
            subprocess.run(
                ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(final_mp4)],
                check=True,
            )
            concat_txt.unlink(missing_ok=True)
        else:
            tracker.log("本地未装 ffmpeg，在云端拼接后拉回...")
            merge_code = """
import subprocess
from pathlib import Path
Path("/content/h3_outputs/concat.txt").write_text(
    "file '/content/h3_outputs/cyber_qipao_part1.mp4'\\nfile '/content/h3_outputs/cyber_qipao_part2.mp4'\\n"
)
subprocess.run(
    ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "/content/h3_outputs/concat.txt", "-c", "copy", "/content/h3_outputs/cyber_qipao_fight_15s.mp4"],
    check=True,
)
print("Merged 15s video on Colab", flush=True)
"""
            run_colab(["exec", "-s", SESSION, "--timeout", "120"], input_text=merge_code, tracker=tracker)
            run_colab(["download", "-s", SESSION, "content/h3_outputs/cyber_qipao_fight_15s.mp4", str(final_mp4)], tracker=tracker)

        tracker.set_step("merge", "done", f"完成！{final_mp4.name} ({final_mp4.stat().st_size / 1e6:.2f} MB)")
        tracker.state["status"] = "done"
        tracker.log(f"全部完成！成片已保存至 {final_mp4}（L4 热机保留待命，可在 Dashboard 右上角一键关机）")
    except Exception as exc:
        tracker.state["status"] = "error"
        tracker.log(f"ERROR: {exc}")
        for st in tracker.state["steps"]:
            if st["status"] == "in_progress":
                st["status"] = "error"
                st["detail"] = str(exc)[:120]
        tracker._save()
        sys.exit(1)


if __name__ == "__main__":
    main()
