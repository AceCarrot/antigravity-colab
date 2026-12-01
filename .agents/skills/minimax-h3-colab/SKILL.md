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

> **Command resolution**: Prefer the global `h3-colab` command (or `~/.local/bin/h3-colab`, installed automatically by `./install.sh`) so this skill works from **any workspace or new conversation**.

## Supported Colab GPU Codes & Beginner Ladder (Low → High)

When the user asks to start a GPU or does not know which GPU to pick, use these exact `--gpu` codes (ordered strictly from **lowest tier to highest tier**):

| Tier (Low→High) | `--gpu` Code | Hardware & VRAM | Typical Burn Rate | MiniMax H3 Export Time & CU Estimate | Beginner Recommendation |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **Lv.1 Lowest** | `T4` | NVIDIA T4 (16 GB) | ~1.1–1.3 CU/hr | ❌ Insufficient VRAM for H3 (frequent OOM) | Do NOT use for H3 |
| **Lv.2 Budget Best** | `L4` | NVIDIA L4 (24 GB) | ~1.5–2.5 CU/hr | ✅ **480p (`832x480`)**: ~6.5 min per 7.5s clip; ~1.27 CU for 15s full pipeline (incl. setup) | **Default best choice for beginners & drafts** |
| **Lv.3 HD Pro** | `A100` | NVIDIA A100 (40/80 GB) | ~5.3–10.6 CU/hr | ✅ **Native 768p (`1344x768`)** + multi-ref R2V: ~3–6 min per 5–10s clip (~0.5–1.0 CU) | Upgrade here once prompt is finalized |
| **Lv.4 High-VRAM** | `G4` | RTX PRO 6000 (96 GB, Pro+/Ultra) | ~8.9 CU/hr | ✅ **768p–1080p / full weights**: ~2–4 min per 5–10s clip (~0.4–0.8 CU) | Best HD value when Pro+/Ultra is available |
| **Lv.5 Flagship** | `H100` | NVIDIA H100 (80 GB, Pro+/Ultra) | ~18.0 CU/hr | ✅ Fastest **768p**: ~1.5–3 min per clip (~0.6–1.2 CU), high idle burn | Only when speed > cost |

*(Note: MiniMax H3 native HD resolution is **768p / 1344x768**, not 720p.)*

**Beginner guidance rule**: If a new user doesn't specify a GPU, default to `--gpu L4` at `832x480` (`81`–`181` frames), explain in one sentence why L4 was chosen (best CU cost-efficiency), and remind them that shutting down clears `/content` weights (so batching 3–6 clips per boot saves setup time).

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

*(If `h3-colab` is not on `PATH`, invoke `~/.local/bin/h3-colab`.)*

### 1. Open Control Center Web Dashboard (`http://127.0.0.1:8765/`)
```bash
~/.local/bin/h3-colab dashboard --port 8765 --open
```

### 2. Check CU Balance & Active Sessions
```bash
~/.local/bin/h3-colab usage
~/.local/bin/h3-colab status
```

### 3. One-Click Single Video (T2V, L4 480p)
```bash
~/.local/bin/h3-colab run \
  --gpu L4 \
  --mode t2v \
  --prompt "<cinematic prompt>" \
  --width 832 --height 480 --frames 81
```

### 4. One-Click Reference-to-Video / Image-to-Video (R2V / I2V, L4 480p)
```bash
~/.local/bin/h3-colab run \
  --gpu L4 \
  --mode r2v \
  --ref-image "/path/to/reference.png" \
  --prompt "<motion and audio description>" \
  --width 832 --height 480 --frames 81
```

### 5. One-Click Batch Generation (Recommended for CU Efficiency)
```bash
~/.local/bin/h3-colab run --batch /path/to/batch.json
```

### 6. Emergency / One-Click Shutdown All Sessions
```bash
~/.local/bin/h3-colab stop --all
```
