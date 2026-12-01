#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
SKILL_SRC="$REPO_DIR/.agents/skills/minimax-h3-colab"
WITH_FIGHT=0

for arg in "$@"; do
  if [[ "$arg" == "--with-fight-skill" ]]; then
    WITH_FIGHT=1
  fi
done

echo "==> 1. Checking uv & installing google-colab-cli..."
if ! command -v uv >/dev/null 2>&1; then
  echo "ERROR: 'uv' not found. Install it first: https://docs.astral.sh/uv/getting-started/installation/"
  exit 1
fi

uv tool install --upgrade google-colab-cli
uv tool update-shell >/dev/null 2>&1 || true

COLAB_BIN="$(command -v colab || echo "$HOME/.local/bin/colab")"
echo "    Installed: $COLAB_BIN"

echo "==> 2. Linking universal skill for Antigravity, Claude Code & Codex..."
for TARGET_ROOT in \
  "$HOME/.gemini/config/skills" \
  "$HOME/.claude/skills" \
  "$HOME/.codex/skills"; do
  mkdir -p "$TARGET_ROOT"
  ln -sfn "$SKILL_SRC" "$TARGET_ROOT/minimax-h3-colab"
  echo "    Linked: $TARGET_ROOT/minimax-h3-colab"
done

if [[ "$WITH_FIGHT" -eq 1 ]]; then
  FIGHT_DIR="$REPO_DIR/.agents/skills/h3-fight"
  if [[ ! -d "$FIGHT_DIR" ]]; then
    echo "==> Optional: Cloning huangserva/h3-fight..."
    git clone --depth 1 https://github.com/huangserva/h3-fight.git "$FIGHT_DIR"
  fi
fi

chmod +x "$REPO_DIR/scripts/runner.py" "$REPO_DIR/scripts/colab_worker.py" "$REPO_DIR/scripts/dashboard.py" "$REPO_DIR/scripts/cli_entry.py"

echo "==> 2b. Installing global 'h3-colab' wrapper into ~/.local/bin/h3-colab..."
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/h3-colab" <<EOF
#!/usr/bin/env bash
exec python3 "$REPO_DIR/scripts/cli_entry.py" "\$@"
EOF
chmod +x "$HOME/.local/bin/h3-colab"
echo "    Installed: $HOME/.local/bin/h3-colab -> $REPO_DIR"

echo ""
echo "==> 3. One-time Google OAuth2 sign-in (uses YOUR own Google account):"
echo "    Run this command once to authorize Google Colab:"
echo ""
echo "      $COLAB_BIN usage"
echo ""
echo "==> 4. Launch the Control Center Web Dashboard:"
echo ""
echo "      python3 $REPO_DIR/scripts/dashboard.py --port 8765 --open"
echo ""
echo "Done! Any local AI agent (Antigravity / Claude Code / Codex / Cursor) can now drive Colab MiniMax H3."
