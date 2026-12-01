# Antigravity + Google Colab + MiniMax H3 一键出片工具箱

基于 Google 官方 **`google-colab-cli`** 与 **`Comfy-Org/MiniMax-H3`** 量化权重封装的极简工作流：规则固化在本地 Antigravity Skill 与 Python 脚本中，云端保持无状态，专治 **L4 (24GB) 爆显存、1 小时断连丢片、忘关机偷跑 CU** 三大痛点。

> 完整调研与避坑分析见：[docs/architecture-and-research.md](docs/architecture-and-research.md)

---

## 快速开始（一次性 2 分钟配置）

### 1. 一键安装 CLI 与全局 Skill
```bash
./install.sh
```
*(会安装/更新 `google-colab-cli` 并将 `.agents/skills/minimax-h3-colab` 软链到 `~/.gemini/config/skills/`，在任何 Antigravity 工作区都可直接呼出。)*

### 2. 一次性完成 Google 账号 OAuth 授权（唯一手动步骤）
在终端运行：
```bash
~/.local/bin/colab usage
```
按提示在浏览器里登录你的 Google AI Pro 账号，授权成功后凭证会缓存到本地，后续全自动执行。

---

## 日常极简用法

安装并登录完成后，你可以直接对 **Antigravity** 说自然语言，也可以在终端直接跑命令：

### 1. 查余额 / 打开新版控制中心 Dashboard
```bash
# 打开本地高设计感控制中心（开关机、GPU/VRAM/CPU/RAM 探测、任务步骤条、成片预览）
python3 scripts/dashboard.py --port 8765 --open

# 终端快速查余额 / 活跃会话
python3 scripts/runner.py usage
python3 scripts/runner.py status
```

### 2. 一键文生视频（T2V，L4 480p 安全配置）
```bash
python3 scripts/runner.py run \
  --gpu L4 \
  --mode t2v \
  --prompt "Cinematic wide shot of a neon-lit rainy cyberpunk street at night, slow dolly forward, ambient rain sound." \
  --width 832 --height 480 --frames 81
```

### 3. 一键参考图生视频（R2V / I2V）
```bash
python3 scripts/runner.py run \
  --gpu L4 \
  --mode r2v \
  --ref-image ./my_character.png \
  --prompt "The character turns toward the camera and smiles warmly in golden hour sunlight." \
  --width 832 --height 480 --frames 81
```
*(支持 `--mode i2v` 首帧图生视频，或 `--mode r2v` 主体参考图生视频；脚本会自动将参考图短边压缩至 ≤512px 防 L4 爆显存。)*

### 4. 一键批量出片（最省 CU，推荐单批 3–6 条）
```bash
python3 scripts/runner.py run --batch examples/batch_t2v_sample.json
```

### 5. 一键强制关停所有 Colab 会话
```bash
python3 scripts/runner.py stop --all
```

---

## 初学者速查：显卡档位天梯表（由低配到高配）

一句话口诀：**日常试片闭眼选 `L4`，调满意出高清换 `A100` 或 `G4`，千万别用 `T4` 跑 H3。**

| 档位（低→高） | 显卡代码 (`--gpu`) | 显卡 & 显存 | 费率（约 CU/小时） | MiniMax H3 实测/参考导出耗时 & 用量 | 小白怎么选 |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **Lv.1 最低配** | `T4` | NVIDIA T4 · 16GB | ~1.1–1.3 CU/hr（≈\$0.12） | ❌ 显存不足，跑 H3 极易爆显存（OOM） | **不推荐跑 H3**（只适合跑普通 Python） |
| **Lv.2 入门性价比** | **`L4`** | NVIDIA L4 · 24GB | ~1.5–2.5 CU/hr（≈\$0.20） | ✅ **480p (832×480)**：本仓库实测 **7.5 秒单段 ~6.5 分钟**；**15 秒双段成片含开机部署仅 ~1.27 CU（≈\$0.13）** | **🌟 小白默认首选！** 最省额度，480p 试片/批量跑最划算 |
| **Lv.3 中高配高清** | **`A100`** | NVIDIA A100 · 40/80GB | ~5.3–10.6 CU/hr（≈\$0.53–\$1.06） | ✅ **原生 768p (1344×768)** + 多图 R2V：5–10 秒片约 **3–6 分钟**，单条约 **0.5–1.0 CU** | 提示词在 L4 上试满意后，**切它出 768p 高清正片** |
| **Lv.4 超大显存** | **`G4`** | RTX PRO 6000 · 96GB *(Pro+/Ultra)* | ~8.9 CU/hr（≈\$0.89） | ✅ **768p–1080p / 长镜头 / 高精度权重**：5–10 秒片约 **2–4 分钟**，单条约 **0.4–0.8 CU** | **高清性价比黑马**（96GB 绝不爆显存，比 H100 省一半 CU） |
| **Lv.5 顶配旗舰** | **`H100`** | NVIDIA H100 · 80GB *(Pro+/Ultra)* | ~18.0 CU/hr（≈\$1.80） | ✅ **极速出片**：768p 单条约 **1.5–3 分钟**，单条约 **0.6–1.2 CU** | 赶时间且 CU 充裕再用，**忘关机最烧钱** |

> **小提示**：MiniMax H3 原生高清分辨率是 **`768p`（1344×768）** 而非 `720p`；以上单条耗时按热机复用计算，每次重新开机需额外 5–7 分钟冷启动下载模型权重。

### 初学者不会敲命令怎么办？直接对 AI 说这 4 句话就行
装好 `./install.sh` 并完成一次 `colab usage` 登录后，打开 **Antigravity / Claude Code / Codex / WorkBuddy**，直接发自然语言：
1. **打开可视化面板**：“打开 Colab Dashboard”
2. **先用便宜的 L4 试片**：“用 Colab L4 帮我出一段 480p MiniMax H3 视频：<你的画面描述>”
3. **满意后换 A100 出高清**：“换成 A100 帮我重新出一条 720p 高清版”
4. **用完一键关机止损**：“把所有 Colab 机器全关了”（或直接在 Dashboard 右上角点红色「一键全关机」）

---

## 内置避坑护栏一览

| 风险点 | 本项目内置防线 |
| :--- | :--- |
| **分配到 CPU / 错卡白耗额度** | 开机第一步强制 `nvidia-smi` 验卡，不符立刻 `colab stop` |
| **L4 (24GB) OOM 爆显存** | 强制量化权重（FP8/INT8）+ NVFP4 文本编码器 + Turbo LoRA + `--lowvram` + R2V 参考图自动缩边 + 批次间 `/free` 清显存 |
| **CLI 1 小时断连丢片** | 每出完 1 条立刻 `colab download` 拉回本地 `outputs/` 并校验体积；超过 42 分钟自动安全收尾 |
| **忘关机偷跑 CU** | `try ... finally` 无论成功/报错/中断均强制 `colab stop`，并二次核验 `colab sessions` |

---

## 目录结构

```text
.
├── install.sh                                 # 一键安装 CLI + 同步全局 Skill
├── docs/architecture-and-research.md          # 完整调研、横向对比与避坑指南
├── scripts/
│   ├── runner.py                              # 本地一键总控（usage / status / run / stop）
│   └── colab_worker.py                        # 云端 ComfyUI + MiniMax H3 推理引擎
├── examples/batch_t2v_sample.json             # 批量任务示例
├── outputs/                                   # 本地视频下载目录
└── .agents/skills/minimax-h3-colab/SKILL.md   # Antigravity 专属 Skill
```
