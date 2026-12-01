---
name: minimax-h3-colab
description: >-
  Run MiniMax H3 text-to-video (T2V), image-to-video (I2V), and reference-to-video (R2V)
  workflows on Google Colab GPUs (L4 / A100) via the official google-colab-cli, and manage
  the local Control Center web dashboard. Use when the user asks to generate videos with
  MiniMax H3 on Colab, open the Colab dashboard, check CU usage/balance, inspect running
  Colab sessions, or shut down Colab instances.
---

# MiniMax H3 on Google Colab (Cross-Agent Skill)

This skill orchestrates headless **MiniMax H3** video generation on **Google Colab** using the official `google-colab-cli`, local scripts (`scripts/runner.py`, `scripts/dashboard.py`), and a glassmorphism local Control Center Dashboard.

> **Path resolution**: Run commands from the `antigravity-colab` repository root (or use the installed `h3-colab` command if installed via `./install.sh` / `uv tool install`).

## Hard Safety Rules (NEVER VIOLATE)

1. **Always verify GPU before downloading weights**: Never download 20GB+ weights on a downgraded CPU or wrong GPU. `runner.py` enforces this automatically via `nvidia-smi`.
2. **Smart shutdown policy**:
   - Closing a browser tab does NOT stop Colab billing.
   - During an active multi-clip creation/iteration session, keep the warmed L4 VM alive (`--keep-alive` or reuse session) to avoid re-downloading 30GB weights (5–8 min cold start), and remind the user to click **"一键全关机"** in the Dashboard or ask you to stop it once done.
   - For one-shot unattended runs, `runner.py run` auto-stops inside `finally` and double-checks `colab sessions`.
3. **Download every MP4 immediately**: Colab `/content/` is ephemeral and CLI sessions can disconnect around 60 minutes. Keep batches to **3–6 clips** (under 42 minutes) and pull each MP4 locally to `outputs/` immediately after generation.
4. **L4 (24GB) OOM Guardrails**:
   - **R2V / I2V is more prone to OOM than T2V** (reference image latent + longer attention sequence).
   - On L4, keep default **480p (`832x480` or `480x832`)**, **81–181 frames**, **`--quant fp8`** (or `int8`), `--lowvram`, `VAEDecodeTiled`, and auto-resized reference images (`--max-ref-size 512`).
   - Only switch to `--gpu A100` when the user explicitly requests 720p/768p or higher quality.
5. **Authentication & Privacy**:
   - Each user signs in with **their own Google account** via `colab usage` (OAuth2 token is stored in the local OS keyring, never inside the repo).
   - `colab` requires network access and writes state to `~/.config/colab-cli/`. If running in a sandboxed agent environment, request network/host permission when needed.

---

## Standard Commands

### 1. Open Control Center Web Dashboard (`http://127.0.0.1:8765/`)
```bash
python3 scripts/dashboard.py --port 8765 --open
# or if installed as CLI:
h3-colab dashboard --port 8765 --open
```

### 2. Check CU Balance & Active Sessions
```bash
python3 scripts/runner.py usage
python3 scripts/runner.py status
```

### 3. One-Click Single Video (T2V, L4 480p)
```bash
python3 scripts/runner.py run \
  --gpu L4 \
  --mode t2v \
  --prompt "<cinematic prompt>" \
  --width 832 --height 480 --frames 81
```

### 4. One-Click Reference-to-Video / Image-to-Video (R2V / I2V, L4 480p)
```bash
python3 scripts/runner.py run \
  --gpu L4 \
  --mode r2v \
  --ref-image "/path/to/reference.png" \
  --prompt "<motion and audio description>" \
  --width 832 --height 480 --frames 81
```

### 5. One-Click Batch Generation (Recommended for CU Efficiency)
```bash
python3 scripts/runner.py run --batch examples/batch_t2v_sample.json
```

### 6. Emergency / One-Click Shutdown All Sessions
```bash
python3 scripts/runner.py stop --all
```
