# Antigravity + Google Colab + MiniMax H3 调研与技术方案

> 本文档迁移并汇总自原调研对话（`colab`），记录从推文分析、全网横向对比到最终方案 A 落地的全部技术决策与避坑清单。

---

## 一、背景与需求

- **参考来源**：蓝哥AI（`@0xlangeai`）《Google Colab 保姆级教程：从运行代码到生成短片》
- **账号资源**：Google AI Pro（每月自带 **200 CU** 计算单元，90 天滚动过期）
- **阶段目标**：先用 **NVIDIA L4（24GB VRAM）** 跑通 **480p 试片**，覆盖 **文生视频（T2V）** 与 **参考图生视频（I2V / R2V）**
- **使用体验目标**：规则与脚本全部固化在本地 Skill 与当前仓库中，云端保持无状态；日常做到**一句话开机出片、自动逐条拉回本地、任务结束/报错自动关机**。

---

## 二、全网横向对比结论

| 方案路线 | 优点 | 缺点 / 隐藏坑 | 结论 |
| :--- | :--- | :--- | :--- |
| **1. 官方 `google-colab-cli` + 本地封装 Skill & Runner（本仓库采用）** | 直接消耗 200 CU 免费额度；官方维护；可通过脚本固化超时、验卡、逐条拉片与强制关机。 | CLI 长会话约 **1 小时** 存在断连风险，单批不能贪多。 | **首选底座（方案 A）** |
| **2. 社区开源 Skill**（如 `killkli/minimax-h3-colab-skill`、`dseditor/h3-colab-skill`） | 底层同样是 `google-colab-cli`，印证了 `SKILL.md + runner.py` 架构远稳于长提示词临场发挥。 | 偏向 Codex/Claude 习惯，第三方节点与权重版本耦合度高。 | 借鉴其封装架构，自主可控实现 |
| **3. `colab-mcp`（MCP Server）** | 适合交互式写数据分析 Notebook。 | 端口绑定与长耗时任务断连恢复摩擦大。 | 不作为视频批处理主力 |
| **4. MiniMax 官方 API / fal.ai / Modal** | 免运维、无冷启动、支持 768p/2K。 | 按秒收费（768p 约 `$0.06–$0.08/秒`），需额外付费。 | 日常试片用 Colab；未来商业高并发再切 API |

---

## 三、关键避坑点与工程铁律

### 1. 算力与费用坑
- **关网页 ≠ 关机**：必须显式执行 `colab stop`，否则远程 VM 持续扣减 CU。
- **L4 性价比特高**：L4 费率远低于 A100/H100，200 CU 理论上可跑数百条 480p 试片；但**必须开机先验卡**（`nvidia-smi`），防止队列降级到免费 CPU 或错误卡型白下 30GB+ 模型。
- **复用会话、批量出片**：单次冷启动下载模型约需 2–4 分钟，不要“出一片关一次机”；推荐**单次开机连跑 3–6 条（总时长控制在 40 分钟内）**，全部下回本地后统一关机。

### 2. 存储与 1 小时断连坑
- **`/content/` 是临时盘**：关机即清空，且 CLI 会话约 1 小时可能断连。
- **工程铁律**：**每生成完 1 条 MP4 立刻 `colab download` 拉回本地 `outputs/` 并校验文件非空**，绝不等整批跑完再统一拉。
- **不挂载 Google Drive 存权重**：CLI 模式下 `drive.mount` 易卡交互授权且大文件读取限速；Colab 机房从 Hugging Face 直拉速度很快，保持云端无状态最稳。

### 3. L4 (24GB) 防爆显存（OOM）铁律
- **T2V vs R2V 显存差异**：**参考图生视频（R2V / I2V）比文生视频（T2V）更容易爆显存**，因为需要额外驻留参考图 VAE/视觉特征，且视觉 tokens 拼接会显著拉长 Attention 序列长度（显存按 $O(N^2)$ 增长），多参考图时风险更高。
- **L4 必选配置**：
  1. **主模型**：只用 `Comfy-Org/MiniMax-H3` 的量化版本（`fp8_scaled` 或 `int8_convrot`），禁止加载 BF16 原版。
     - T2V / I2V：`minimax_h3_fl2va_pruned_fp8_scaled.safetensors`（或 `int8_convrot`）
     - R2V：`minimax_h3_ref2va_pruned_fp8_scaled.safetensors`（或 `int8_convrot`）
  2. **文本编码器**：`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`（兼容 L4，大幅降低显存占用）。
  3. **双路 VAE**：`minimax_h3_video_vae_fp16.safetensors` + `minimax_h3_audio_vae_fp32.safetensors`。
  4. **Turbo LoRA 加速**：
     - T2V / I2V：`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`
     - R2V：`minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors`
  5. **启动参数与安全分辨率**：ComfyUI 启动强制加 `--lowvram`；L4 试片默认锁死 **832×480（16:9）或 480×832（9:16），81 帧（约 3.4 秒）~ 121 帧（约 5 秒）**；R2V 参考图默认自动缩放至短边 ≤ 512px 且单图起步。
  6. **批次间清显存**：每条视频生成后调用 ComfyUI `/free` 接口（`unload_models=false, free_memory=true`）清理碎片缓存，避免连续出片时 OOM。

### 4. 协议与合规提醒
- MiniMax H3 采用 Community License（详见 Hugging Face `MiniMaxAI/MiniMax-H3/LICENSE`），商业化大规模生产前请确认地区与商业规模条款。
