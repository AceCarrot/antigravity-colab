# AGENTS.md — Universal Instructions for AI Coding Agents

This repository works out of the box with **Antigravity**, **Claude Code**, **Codex**, **Cursor**, **Gemini CLI**, and any local agent with terminal access (including DeepSeek via Cline/Roo/OpenCode).

## Quick Setup for Any User
1. Run `./install.sh` (installs `google-colab-cli`, links the `minimax-h3-colab` skill for Antigravity/Claude/Codex).
   - Optional: `./install.sh --with-fight-skill` also installs `huangserva/h3-fight` for cinematic action choreography.
2. Ask the user to run `~/.local/bin/colab usage` (or `colab usage`) **once** to sign in with their own Google account via OAuth2.
3. Launch the local Control Center Dashboard:
   ```bash
   python3 scripts/dashboard.py --port 8765 --open
   ```
4. Read `.agents/skills/minimax-h3-colab/SKILL.md` for full operating rules, L4 24GB OOM guardrails, and batch video commands.
