#!/usr/bin/env python3
"""
Local orchestrator for running MiniMax H3 video generation on Google Colab
via the official `google-colab-cli`.

Safety guardrails built-in:
1. Pre-flight GPU verification (`nvidia-smi`): immediately terminates session if wrong GPU/CPU.
2. L4 (24GB) VRAM guard: defaults to 832x480, 81 frames, fp8 quantized weights + Turbo LoRA,
   auto-resized reference image (short side <= 512px).
3. 1-hour CLI disconnect protection: downloads every MP4 immediately after each job,
   verifies file size > 50KB, and stops batching safely if elapsed > 42 minutes.
4. Bulletproof auto-shutdown: `try ... finally` always runs `colab stop` and double-checks
   `colab sessions` (unless `--keep-alive` is explicitly passed).
"""

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKER_SCRIPT = REPO_ROOT / "scripts" / "colab_worker.py"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "outputs"
SAFE_SESSION_MINUTES = 42  # Avoid ~60 min CLI disconnect issue


def find_colab_bin() -> str:
    found = shutil.which("colab")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "colab"
    if fallback.exists():
        return str(fallback)
    print(
        "[runner] ERROR: `colab` CLI not found. Run `./install.sh` or `uv tool install google-colab-cli`.",
        file=sys.stderr,
    )
    sys.exit(1)


def run_colab(
    args: list[str],
    *,
    input_text: str | None = None,
    capture: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess:
    colab_bin = find_colab_bin()
    cmd = [colab_bin, *args]
    if not capture:
        print(f"[runner] $ {' '.join(cmd)}", flush=True)
    return subprocess.run(
        cmd,
        input=input_text,
        text=True,
        capture_output=capture,
        check=check,
    )


def list_active_session_names() -> list[str]:
    res = run_colab(["sessions"], capture=True, check=False)
    output = (res.stdout or "") + "\n" + (res.stderr or "")
    names: list[str] = []
    for line in output.splitlines():
        m = re.match(r"^\s*\[([^\]]+)\]\s+", line)
        if m:
            name = m.group(1).strip()
            if name and name != "?":
                names.append(name)
    return names


def exec_worker(session: str, worker_args: list[str], timeout: int = 900) -> None:
    """Safely invoke /content/colab_worker.py on Colab via stdin Python snippet with live log streaming."""
    snippet = (
        "import subprocess, sys\n"
        f"cmd = [sys.executable, '-u', '/content/colab_worker.py', *{json.dumps(worker_args)}]\n"
        "p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)\n"
        "assert p.stdout is not None\n"
        "for line in p.stdout:\n"
        "    print(line, end='', flush=True)\n"
        "rc = p.wait()\n"
        "if rc != 0:\n"
        "    raise SystemExit(rc)\n"
    )
    run_colab(
        ["exec", "-s", session, "--timeout", str(timeout)],
        input_text=snippet,
        capture=False,
        check=True,
    )


def cmd_usage(_args: argparse.Namespace) -> None:
    run_colab(["usage"], check=False)


def cmd_status(_args: argparse.Namespace) -> None:
    print("[runner] Checking active Colab sessions...", flush=True)
    run_colab(["sessions"], check=False)


def cmd_stop(args: argparse.Namespace) -> None:
    if args.all:
        names = list_active_session_names()
        if not names:
            print("[runner] No active named sessions found.", flush=True)
        else:
            for name in names:
                print(f"[runner] Stopping session '{name}'...", flush=True)
                run_colab(["stop", "-s", name], check=False)
    elif args.session:
        run_colab(["stop", "-s", args.session], check=False)
    else:
        run_colab(["stop"], check=False)

    print("[runner] Double-checking remaining sessions...", flush=True)
    run_colab(["sessions"], check=False)


def load_tasks(args: argparse.Namespace) -> tuple[str, list[dict]]:
    if args.batch:
        batch_path = Path(args.batch)
        if not batch_path.exists():
            print(f"[runner] ERROR: Batch file not found: {batch_path}", file=sys.stderr)
            sys.exit(1)
        data = json.loads(batch_path.read_text(encoding="utf-8"))
        gpu = args.gpu or data.get("gpu", "L4")
        defaults = {
            "width": data.get("width", 832),
            "height": data.get("height", 480),
            "frames": data.get("frames", 81),
            "negative_prompt": data.get("negative_prompt", ""),
            "workflow": data.get("workflow", ""),
        }
        tasks = []
        for idx, item in enumerate(data.get("tasks", []), start=1):
            t = {**defaults, **item}
            t.setdefault("mode", "t2v")
            t.setdefault("name", f"clip_{idx:02d}")
            t.setdefault("seed", 42 + idx)
            tasks.append(t)
        return gpu, tasks

    if not args.prompt:
        print("[runner] ERROR: Provide either --prompt or --batch <file.json>.", file=sys.stderr)
        sys.exit(1)

    gpu = args.gpu or "L4"
    task = {
        "name": args.name or "clip_01",
        "mode": args.mode,
        "prompt": args.prompt,
        "negative_prompt": args.negative_prompt,
        "width": args.width,
        "height": args.height,
        "frames": args.frames,
        "seed": args.seed,
        "ref_image": args.ref_image or "",
        "workflow": args.workflow or "",
    }
    return gpu, [task]


def cmd_run(args: argparse.Namespace) -> None:
    gpu, tasks = load_tasks(args)
    if not tasks:
        print("[runner] No tasks to run.", file=sys.stderr)
        sys.exit(1)

    if len(tasks) > 6:
        print(
            f"[runner] WARNING: Batch has {len(tasks)} tasks. To avoid Colab CLI ~1h disconnect, "
            "consider splitting into batches of 3-6 clips.",
            flush=True,
        )

    # Validate local reference images and custom workflows before spending any CU
    for t in tasks:
        if t.get("mode") in ("i2v", "r2v") and not t.get("ref_image"):
            print(f"[runner] ERROR: Task '{t['name']}' is mode={t['mode']} but missing ref_image.", file=sys.stderr)
            sys.exit(1)
        if t.get("ref_image") and not Path(t["ref_image"]).is_file():
            print(f"[runner] ERROR: Reference image not found: {t['ref_image']}", file=sys.stderr)
            sys.exit(1)
        if t.get("workflow") and not Path(t["workflow"]).is_file():
            print(f"[runner] ERROR: Workflow JSON not found: {t['workflow']}", file=sys.stderr)
            sys.exit(1)

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    session = args.session or f"h3-{gpu.lower()}-{ts[-6:]}"

    print("[runner] === Step 0: Pre-flight Compute Unit Check ===", flush=True)
    run_colab(["usage"], check=False)

    session_created = False
    start_time = time.time()
    downloaded_files: list[Path] = []

    try:
        if not args.reuse_session:
            print(f"[runner] === Step 1: Provisioning Colab {gpu} session '{session}' ===", flush=True)
            run_colab(["new", "-s", session, "--gpu", gpu], check=True)
            session_created = True
        else:
            print(f"[runner] === Step 1: Reusing existing session '{session}' ===", flush=True)

        print("[runner] === Step 2: Uploading worker & verifying GPU ===", flush=True)
        run_colab(["upload", "-s", session, str(WORKER_SCRIPT), "content/colab_worker.py"], check=True)
        exec_worker(session, ["--action", "verify-gpu", "--expected-gpu", gpu], timeout=120)

        modes = sorted({t["mode"] for t in tasks})
        print(f"[runner] === Step 3: Setting up ComfyUI & quantized weights (modes={modes}) ===", flush=True)
        exec_worker(
            session,
            ["--action", "setup", "--modes", ",".join(modes), "--quant", args.quant],
            timeout=900,
        )

        print(f"[runner] === Step 4: Generating {len(tasks)} video(s) ===", flush=True)
        for idx, t in enumerate(tasks, start=1):
            elapsed_min = (time.time() - start_time) / 60.0
            if elapsed_min >= SAFE_SESSION_MINUTES:
                print(
                    f"[runner] WARNING: Session running for {elapsed_min:.1f} min "
                    f"(>= {SAFE_SESSION_MINUTES} min safety limit). Stopping batch early to avoid CLI disconnect.",
                    flush=True,
                )
                break

            clip_id = f"{ts}_{idx:02d}_{re.sub(r'[^a-zA-Z0-9_-]', '_', t['name'])}"
            remote_ref = ""
            if t.get("ref_image"):
                local_ref = Path(t["ref_image"])
                remote_ref_rel = f"content/h3_ref_{idx}_{local_ref.name}"
                run_colab(["upload", "-s", session, str(local_ref), remote_ref_rel], check=True)
                remote_ref = "/" + remote_ref_rel

            remote_wf = ""
            if t.get("workflow"):
                local_wf = Path(t["workflow"])
                remote_wf_rel = f"content/h3_wf_{idx}_{local_wf.name}"
                run_colab(["upload", "-s", session, str(local_wf), remote_wf_rel], check=True)
                remote_wf = "/" + remote_wf_rel

            gen_args = [
                "--action", "generate",
                "--mode", t["mode"],
                "--name", clip_id,
                "--prompt", t["prompt"],
                "--negative-prompt", t.get("negative_prompt", ""),
                "--width", str(t["width"]),
                "--height", str(t["height"]),
                "--frames", str(t["frames"]),
                "--seed", str(t["seed"]),
                "--quant", args.quant,
                "--max-ref-size", str(args.max_ref_size),
                "--timeout", "840",
            ]
            if remote_ref:
                gen_args.extend(["--ref-image", remote_ref])
            if remote_wf:
                gen_args.extend(["--workflow", remote_wf])

            print(
                f"[runner] [{idx}/{len(tasks)}] Generating '{clip_id}' "
                f"(mode={t['mode']}, {t['width']}x{t['height']}, {t['frames']}f)...",
                flush=True,
            )
            exec_worker(session, gen_args, timeout=900)

            # Immediately download and verify MP4 before moving to next clip
            local_mp4 = out_dir / f"{clip_id}.mp4"
            remote_mp4 = f"content/h3_outputs/{clip_id}.mp4"
            print(f"[runner] Downloading {remote_mp4} -> {local_mp4} ...", flush=True)
            run_colab(["download", "-s", session, remote_mp4, str(local_mp4)], check=True)

            if not local_mp4.exists() or local_mp4.stat().st_size < 50_000:
                raise RuntimeError(f"Downloaded MP4 appears invalid or too small: {local_mp4}")

            downloaded_files.append(local_mp4)
            print(
                f"[runner] Saved OK: {local_mp4} ({local_mp4.stat().st_size / 1e6:.2f} MB)",
                flush=True,
            )

    finally:
        if session_created and not args.keep_alive:
            print(f"[runner] === Step 5: Auto-stopping session '{session}' ===", flush=True)
            run_colab(["stop", "-s", session], check=False)
            print("[runner] Double-checking active sessions...", flush=True)
            run_colab(["sessions"], check=False)
            print("[runner] Post-run Compute Unit check:", flush=True)
            run_colab(["usage"], check=False)
        elif session_created and args.keep_alive:
            print(
                f"[runner] WARNING: --keep-alive is set. Session '{session}' is STILL RUNNING and burning CU!\n"
                f"         Remember to stop it with: python3 scripts/runner.py stop -s {session}",
                flush=True,
            )

    print(f"[runner] Done! Downloaded {len(downloaded_files)} video(s):", flush=True)
    for f in downloaded_files:
        print(f"  - {f}", flush=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="One-click MiniMax H3 runner on Google Colab")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("usage", help="Show Colab compute unit balance and burn rate")
    sub.add_parser("status", help="List all active Colab sessions")

    p_stop = sub.add_parser("stop", help="Stop one or all Colab sessions")
    p_stop.add_argument("-s", "--session", help="Session name to stop")
    p_stop.add_argument("--all", action="store_true", help="Stop all active named sessions")

    p_run = sub.add_parser("run", help="Provision GPU, generate video(s), download locally, auto-stop")
    p_run.add_argument("--gpu", default=None, help="GPU type (default: L4; upgrade to A100 for 720p+)")
    p_run.add_argument("--quant", default="fp8", choices=["fp8", "int8"], help="Model quantization (default: fp8)")
    p_run.add_argument("--mode", default="t2v", choices=["t2v", "i2v", "r2v"], help="Generation mode")
    p_run.add_argument("--prompt", default="", help="Text prompt (single-clip mode)")
    p_run.add_argument("--negative-prompt", default="", help="Optional negative prompt")
    p_run.add_argument("--ref-image", default="", help="Local reference image path (required for i2v/r2v)")
    p_run.add_argument("--max-ref-size", type=int, default=512, help="Max short side for ref image on L4")
    p_run.add_argument("--workflow", default="", help="Optional custom ComfyUI API JSON workflow path")
    p_run.add_argument("--name", default="clip_01", help="Output filename stem (single-clip mode)")
    p_run.add_argument("--width", type=int, default=832, help="Video width (default: 832 for L4 480p)")
    p_run.add_argument("--height", type=int, default=480, help="Video height (default: 480 for L4 480p)")
    p_run.add_argument("--frames", type=int, default=81, help="Frame count (81 ~3.4s, 121 ~5s)")
    p_run.add_argument("--seed", type=int, default=42, help="Random seed")
    p_run.add_argument("--batch", default="", help="Path to JSON batch task file")
    p_run.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR), help="Local output folder")
    p_run.add_argument("-s", "--session", default="", help="Optional explicit session name")
    p_run.add_argument("--reuse-session", action="store_true", help="Reuse an already-running session")
    p_run.add_argument("--keep-alive", action="store_true", help="Do NOT auto-stop session after completion")

    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "usage":
        cmd_usage(args)
    elif args.command == "status":
        cmd_status(args)
    elif args.command == "stop":
        cmd_stop(args)
    elif args.command == "run":
        cmd_run(args)


if __name__ == "__main__":
    main()
