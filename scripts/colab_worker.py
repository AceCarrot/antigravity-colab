#!/usr/bin/env python3
"""
Cloud-side worker uploaded to and executed on a Google Colab GPU runtime.

Responsibilities:
1. Verify GPU hardware (guard against silent downgrade to CPU / wrong GPU).
2. Setup ComfyUI + SageAttention/dependencies + Comfy-Org/MiniMax-H3 quantized weights.
3. Launch ComfyUI headless with --lowvram for L4 (24GB) OOM safety.
4. Load official ComfyUI MiniMax H3 template (or custom API workflow JSON),
   patch prompt / resolution / frames / seed / quantized weights / reference image,
   queue execution, wait for completion, export MP4 to /content/h3_outputs/,
   and call /free to release VRAM fragments between jobs.
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

COMFY_DIR = Path("/content/ComfyUI")
COMFY_LOG = Path("/content/h3-comfy.log")
COMFY_URL = "http://127.0.0.1:8188"
OUTPUT_DIR = Path("/content/h3_outputs")
HF_REPO = "Comfy-Org/MiniMax-H3"

# Quantized model registry (L4 24GB safe defaults)
MODEL_FILES = {
    "text_encoder": (
        "split_files/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        COMFY_DIR / "models/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    ),
    "video_vae": (
        "split_files/vae/minimax_h3_video_vae_fp16.safetensors",
        COMFY_DIR / "models/vae/minimax_h3_video_vae_fp16.safetensors",
    ),
    "audio_vae": (
        "split_files/vae/minimax_h3_audio_vae_fp32.safetensors",
        COMFY_DIR / "models/vae/minimax_h3_audio_vae_fp32.safetensors",
    ),
    # FL2VA (T2V & I2V)
    "fl2va_fp8": (
        "split_files/diffusion_models/minimax_h3_fl2va_pruned_fp8_scaled.safetensors",
        COMFY_DIR / "models/diffusion_models/minimax_h3_fl2va_pruned_fp8_scaled.safetensors",
    ),
    "fl2va_int8": (
        "split_files/diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        COMFY_DIR / "models/diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
    ),
    "fl2va_turbo": (
        "split_files/loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
        COMFY_DIR / "models/loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
    ),
    # REF2VA (R2V)
    "ref2va_fp8": (
        "split_files/diffusion_models/minimax_h3_ref2va_pruned_fp8_scaled.safetensors",
        COMFY_DIR / "models/diffusion_models/minimax_h3_ref2va_pruned_fp8_scaled.safetensors",
    ),
    "ref2va_int8": (
        "split_files/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        COMFY_DIR / "models/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
    ),
    "ref2va_turbo": (
        "split_files/loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors",
        COMFY_DIR / "models/loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors",
    ),
}


def log(msg: str) -> None:
    print(f"[h3-worker] {msg}", flush=True)


def run_cmd(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    log(f"Running: {' '.join(cmd)}")
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=check)


def http_json(method: str, path: str, payload: dict | None = None, timeout: int = 30) -> dict:
    url = f"{COMFY_URL}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else {}


def is_comfy_alive() -> bool:
    try:
        http_json("GET", "/system_stats", timeout=3)
        return True
    except Exception:
        return False


def tail_comfy_log(lines: int = 40) -> str:
    if not COMFY_LOG.exists():
        return "(no ComfyUI log found)"
    content = COMFY_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(content[-lines:])


def verify_gpu(expected: str) -> None:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            text=True,
        ).strip()
    except Exception as exc:
        log(f"FATAL: nvidia-smi failed (likely CPU runtime): {exc}")
        sys.exit(2)

    log(f"Detected GPU: {out}")
    if expected and expected.upper() != "ANY" and expected.upper() not in out.upper():
        log(f"FATAL: Expected GPU '{expected}', but got '{out}'. Aborting to avoid wasting CU.")
        sys.exit(2)


def hf_download_file(remote_path: str, local_path: Path) -> None:
    local_path.parent.mkdir(parents=True, exist_ok=True)
    if local_path.exists() and local_path.stat().st_size > 10_000_000:
        log(f"Model already present: {local_path.name}")
        return

    from huggingface_hub import hf_hub_download

    log(f"Downloading {HF_REPO}/{remote_path} ...")
    # Support both split_files/... and root-relative fallback if Comfy-Org reorganizes
    candidates = [remote_path]
    if remote_path.startswith("split_files/"):
        candidates.append(remote_path.removeprefix("split_files/"))

    last_err = None
    for candidate in candidates:
        try:
            downloaded = hf_hub_download(
                repo_id=HF_REPO,
                filename=candidate,
                local_dir=str(local_path.parent),
                local_dir_use_symlinks=False,
            )
            dl_path = Path(downloaded)
            if dl_path.resolve() != local_path.resolve():
                shutil.move(str(dl_path), str(local_path))
            log(f"Ready: {local_path.name} ({local_path.stat().st_size / 1e9:.2f} GB)")
            return
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"Failed to download {remote_path} from {HF_REPO}: {last_err}")


def setup_environment(modes: list[str], quant: str) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    if not COMFY_DIR.exists():
        run_cmd(["git", "clone", "--depth", "1", "https://github.com/comfyanonymous/ComfyUI.git", str(COMFY_DIR)])
    else:
        log("ComfyUI directory already exists, skipping clone.")

    # Install ComfyUI requirements + fast HF download + workflow templates
    run_cmd([sys.executable, "-m", "pip", "install", "-q", "-r", str(COMFY_DIR / "requirements.txt")])
    run_cmd([sys.executable, "-m", "pip", "install", "-q", "huggingface_hub[hf_transfer]", "pillow", "comfyui-workflow-templates"])
    os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"

    # Optional SageAttention for L4 VRAM savings (best-effort)
    try:
        import sageattention  # noqa: F401
        log("sageattention already installed.")
    except ImportError:
        log("Installing sageattention (best-effort)...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "sageattention"], check=False)

    # Download only required weights for requested modes
    keys = ["text_encoder", "video_vae", "audio_vae"]
    need_fl2va = any(m in ("t2v", "i2v") for m in modes)
    need_ref2va = any(m == "r2v" for m in modes)

    suffix = "int8" if quant == "int8" else "fp8"
    if need_fl2va:
        keys.extend([f"fl2va_{suffix}", "fl2va_turbo"])
    if need_ref2va:
        keys.extend([f"ref2va_{suffix}", "ref2va_turbo"])

    for key in keys:
        remote_path, local_path = MODEL_FILES[key]
        hf_download_file(remote_path, local_path)

    # Start ComfyUI headless with --lowvram
    if not is_comfy_alive():
        log("Starting ComfyUI server with --lowvram ...")
        cmd = [
            sys.executable,
            "main.py",
            "--listen",
            "127.0.0.1",
            "--port",
            "8188",
            "--lowvram",
            "--disable-auto-launch",
        ]
        # Enable SageAttention flag if installed
        try:
            import sageattention  # noqa: F401
            cmd.append("--use-sage-attention")
        except ImportError:
            pass

        log_fh = open(COMFY_LOG, "ab")
        subprocess.Popen(
            cmd,
            cwd=str(COMFY_DIR),
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

        deadline = time.time() + 180
        while time.time() < deadline:
            if is_comfy_alive():
                log("ComfyUI server is READY on http://127.0.0.1:8188")
                return
            time.sleep(2)
        log("ERROR: ComfyUI failed to start within 180s. Recent log:\n" + tail_comfy_log())
        sys.exit(1)
    else:
        log("ComfyUI server already running.")


def resize_reference_image(src_path: Path, max_short_side: int = 512) -> str:
    """Resize reference image to keep R2V/I2V VRAM within L4 24GB bounds."""
    from PIL import Image

    input_dir = COMFY_DIR / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    dst_name = f"ref_{int(time.time())}_{src_path.name}"
    dst_path = input_dir / dst_name

    with Image.open(src_path) as img:
        img = img.convert("RGB")
        w, h = img.size
        short = min(w, h)
        if short > max_short_side:
            scale = max_short_side / short
            new_w = max(32, int(round(w * scale / 16) * 16))
            new_h = max(32, int(round(h * scale / 16) * 16))
            img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
            log(f"Resized reference image {w}x{h} -> {new_w}x{new_h} for L4 VRAM safety")
        img.save(dst_path)
    return dst_name


def discover_official_template(mode: str) -> Path | None:
    """Locate bundled ComfyUI official MiniMax H3 workflow template."""
    search_roots = []
    try:
        import comfyui_workflow_templates
        search_roots.append(Path(comfyui_workflow_templates.__file__).parent)
    except ImportError:
        pass
    search_roots.append(COMFY_DIR)

    mode_keywords = {
        "t2v": ["t2v", "text_to_video", "fl2v", "fl2va"],
        "i2v": ["i2v", "image_to_video", "fl2v", "fl2va"],
        "r2v": ["r2v", "ref2v", "ref2va", "reference"],
    }[mode]

    candidates: list[Path] = []
    for root in search_roots:
        for p in root.rglob("*minimax*h3*.json"):
            candidates.append(p)
        for p in root.rglob("*minimax_h3*.json"):
            candidates.append(p)

    # Deduplicate and rank by mode keyword + api format preference
    seen = set()
    unique = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            unique.append(c)

    def score(path: Path) -> int:
        name = path.name.lower()
        s = 0
        if "api" in name:
            s += 10
        for kw in mode_keywords:
            if kw in name:
                s += 5
        return s

    if not unique:
        return None
    unique.sort(key=score, reverse=True)
    return unique[0]


def patch_api_workflow(
    workflow: dict,
    *,
    mode: str,
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    frames: int,
    seed: int,
    quant: str,
    ref_image_name: str | None,
    filename_prefix: str,
) -> dict:
    """Dynamically patch a ComfyUI API-format workflow dict."""
    suffix = "int8" if quant == "int8" else "fp8"
    diff_key = f"ref2va_{suffix}" if mode == "r2v" else f"fl2va_{suffix}"
    lora_key = "ref2va_turbo" if mode == "r2v" else "fl2va_turbo"

    diff_name = MODEL_FILES[diff_key][1].name
    lora_name = MODEL_FILES[lora_key][1].name
    te_name = MODEL_FILES["text_encoder"][1].name
    vvae_name = MODEL_FILES["video_vae"][1].name
    avae_name = MODEL_FILES["audio_vae"][1].name

    positive_patched = False
    for _node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        ctype = str(node.get("class_type", ""))
        inputs = node.get("inputs", {})
        meta_title = str(node.get("_meta", {}).get("title", "")).lower()
        if not isinstance(inputs, dict):
            continue

        # Model loaders
        if "unet_name" in inputs:
            inputs["unet_name"] = diff_name
        if "lora_name" in inputs:
            inputs["lora_name"] = lora_name
        if "clip_name" in inputs and "qwen" in str(inputs["clip_name"]).lower():
            inputs["clip_name"] = te_name
        if "vae_name" in inputs:
            cur = str(inputs["vae_name"]).lower()
            if "audio" in cur:
                inputs["vae_name"] = avae_name
            elif "video" in cur or "minimax" in cur:
                inputs["vae_name"] = vvae_name

        # Prompts (supports both CLIPTextEncode.text and MiniMaxH3*.prompt)
        if "prompt" in inputs and isinstance(inputs["prompt"], str) and "MiniMaxH3" in ctype:
            inputs["prompt"] = prompt
            positive_patched = True
        elif "text" in inputs and isinstance(inputs["text"], str) and (
            "CLIPTextEncode" in ctype or "TextEncode" in ctype or "Prompt" in ctype
        ):
            if "negative" in meta_title:
                if negative_prompt:
                    inputs["text"] = negative_prompt
            elif not positive_patched:
                inputs["text"] = prompt
                positive_patched = True

        # Resolution & frames
        if "width" in inputs and isinstance(inputs["width"], int):
            inputs["width"] = width
        if "height" in inputs and isinstance(inputs["height"], int):
            inputs["height"] = height
        for fkey in ("length", "num_frames", "frames"):
            if fkey in inputs and isinstance(inputs[fkey], int):
                inputs[fkey] = frames

        # Seed
        for skey in ("seed", "noise_seed"):
            if skey in inputs and isinstance(inputs[skey], int):
                inputs[skey] = seed

        # Reference image
        if ref_image_name and ctype == "LoadImage" and "image" in inputs:
            inputs["image"] = ref_image_name

        # Save output prefix
        if "filename_prefix" in inputs and ("Video" in ctype or "Save" in ctype):
            inputs["filename_prefix"] = filename_prefix

    return workflow


def free_comfy_vram() -> None:
    try:
        http_json("POST", "/free", {"unload_models": False, "free_memory": True}, timeout=15)
        log("Cleared ComfyUI VRAM cache via /free.")
    except Exception as exc:
        log(f"Warning: /free call failed: {exc}")


def wait_for_prompt(prompt_id: str, timeout: int = 840) -> dict:
    start = time.time()
    while time.time() - start < timeout:
        hist = http_json("GET", f"/history/{prompt_id}", timeout=15)
        if prompt_id in hist:
            entry = hist[prompt_id]
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise RuntimeError(f"ComfyUI execution error: {json.dumps(status, ensure_ascii=False)}")
            if status.get("completed", False) or entry.get("outputs"):
                return entry
        elapsed = int(time.time() - start)
        if elapsed > 0 and elapsed % 30 == 0:
            log(f"Generating... ({elapsed}s elapsed)")
        time.sleep(5)
    raise TimeoutError(f"ComfyUI prompt {prompt_id} timed out after {timeout}s")


def collect_latest_video(history_entry: dict, target_mp4: Path) -> Path:
    comfy_out = COMFY_DIR / "output"
    candidates: list[Path] = []
    for _nid, out_data in history_entry.get("outputs", {}).items():
        for key in ("videos", "gifs", "images"):
            for item in out_data.get(key, []):
                fname = item.get("filename", "")
                sub = item.get("subfolder", "")
                if fname.endswith((".mp4", ".webm", ".mov")):
                    p = comfy_out / sub / fname
                    if p.exists():
                        candidates.append(p)

    if not candidates:
        # Fallback: pick newest mp4 in ComfyUI/output
        all_mp4 = sorted(comfy_out.rglob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        if all_mp4:
            candidates.append(all_mp4[0])

    if not candidates:
        raise FileNotFoundError("Generation finished but no MP4 output was found in ComfyUI/output")

    src = candidates[0]
    target_mp4.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target_mp4)
    log(f"Exported video: {target_mp4} ({target_mp4.stat().st_size / 1e6:.2f} MB)")
    return target_mp4


def generate_one(args: argparse.Namespace) -> None:
    if not is_comfy_alive():
        log("ERROR: ComfyUI server is not running. Run --action setup first.")
        sys.exit(1)

    workflow_path = Path(args.workflow) if args.workflow else discover_official_template(args.mode)
    if not workflow_path or not workflow_path.exists():
        log(
            "ERROR: Could not find a ComfyUI API workflow JSON for MiniMax H3.\n"
            "Please export an API-format workflow JSON from ComfyUI (Template Library -> Video -> MiniMax H3) "
            "and pass it via --workflow <path>."
        )
        sys.exit(3)

    log(f"Using workflow template: {workflow_path}")
    raw_wf = json.loads(workflow_path.read_text(encoding="utf-8"))

    # Guard against LiteGraph UI JSON (has 'nodes' list instead of API dict)
    if isinstance(raw_wf, dict) and "nodes" in raw_wf and isinstance(raw_wf["nodes"], list):
        log(
            "ERROR: The discovered template is in ComfyUI UI format (contains 'nodes' array), "
            "not API (/prompt) format. Please export API format via ComfyUI 'Save (API Format)' "
            "and place it under workflows/ or pass --workflow."
        )
        sys.exit(3)

    ref_image_name = None
    if args.ref_image:
        ref_src = Path(args.ref_image)
        if not ref_src.exists():
            log(f"ERROR: Reference image not found on Colab: {ref_src}")
            sys.exit(1)
        ref_image_name = resize_reference_image(ref_src, max_short_side=args.max_ref_size)

    prefix = f"h3_{args.name}_{args.mode}"
    patched = patch_api_workflow(
        raw_wf,
        mode=args.mode,
        prompt=args.prompt,
        negative_prompt=args.negative_prompt,
        width=args.width,
        height=args.height,
        frames=args.frames,
        seed=args.seed,
        quant=args.quant,
        ref_image_name=ref_image_name,
        filename_prefix=prefix,
    )

    try:
        res = http_json("POST", "/prompt", {"prompt": patched}, timeout=30)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        log(f"ERROR submitting workflow to ComfyUI: {exc.code} {body}")
        log("Recent ComfyUI log:\n" + tail_comfy_log())
        sys.exit(1)

    prompt_id = res.get("prompt_id")
    if not prompt_id:
        log(f"ERROR: Unexpected /prompt response: {res}")
        sys.exit(1)

    log(f"Queued prompt_id={prompt_id} (mode={args.mode}, {args.width}x{args.height}, {args.frames}f)")
    entry = wait_for_prompt(prompt_id, timeout=args.timeout)
    target_mp4 = OUTPUT_DIR / f"{args.name}.mp4"
    collect_latest_video(entry, target_mp4)
    free_comfy_vram()
    print(f"RESULT_MP4={target_mp4}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Colab-side MiniMax H3 ComfyUI Worker")
    parser.add_argument("--action", required=True, choices=["verify-gpu", "setup", "generate", "list-templates"])
    parser.add_argument("--expected-gpu", default="L4")
    parser.add_argument("--modes", default="t2v", help="Comma-separated modes: t2v,i2v,r2v")
    parser.add_argument("--quant", default="fp8", choices=["fp8", "int8"])
    parser.add_argument("--mode", default="t2v", choices=["t2v", "i2v", "r2v"])
    parser.add_argument("--name", default="clip")
    parser.add_argument("--prompt", default="")
    parser.add_argument("--negative-prompt", default="")
    parser.add_argument("--width", type=int, default=832)
    parser.add_argument("--height", type=int, default=480)
    parser.add_argument("--frames", type=int, default=81)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--ref-image", default="")
    parser.add_argument("--max-ref-size", type=int, default=512)
    parser.add_argument("--workflow", default="")
    parser.add_argument("--timeout", type=int, default=840)
    args = parser.parse_args()

    if args.action == "verify-gpu":
        verify_gpu(args.expected_gpu)
    elif args.action == "setup":
        modes = [m.strip() for m in args.modes.split(",") if m.strip()]
        setup_environment(modes, args.quant)
    elif args.action == "list-templates":
        for m in ("t2v", "i2v", "r2v"):
            print(f"{m}: {discover_official_template(m)}", flush=True)
    elif args.action == "generate":
        generate_one(args)


if __name__ == "__main__":
    main()
