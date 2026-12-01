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

## 初学者速查：显卡代码怎么选？

只需要记住一个原则：**试片默认用 `L4`，确定满意要出高清再换 `A100`**。

| 显卡代码 (`--gpu`) | 显卡型号与显存 | 适合场景（MiniMax H3） | 给初学者的建议 |
| :--- | :--- | :--- | :--- |
| **`L4`** | NVIDIA L4（24 GB） | **480p (`832×480`) 试片、T2V / I2V / 单图 R2V** | **🌟 默认首选**（性价比最高，一条 15 秒有声片实测仅耗 ~1.27 CU） |
| **`A100`** | NVIDIA A100（40/80 GB） | **720p / 768p 高清出片**、多参考图 R2V | 提示词调满意后，用来精出高清成片 |
| **`T4`** | NVIDIA T4（16 GB） | 轻量 Python/小模型测试 | 显存不够跑 MiniMax H3，容易爆显存（OOM），**不推荐跑 H3** |
| **`G4`** | NVIDIA Blackwell（96 GB，视订阅区域开放） | 大分辨率 / 高帧数 / 完整权重 | Pro+ / Ultra 进阶玩家 |
| **`H100`** | NVIDIA H100（80 GB） | 旗舰极速批量渲染 | 追求极限速度且 CU 充裕时使用 |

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
