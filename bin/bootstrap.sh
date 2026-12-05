#!/usr/bin/env bash
# LOCAL_BOT bootstrap. Idempotent: safe to run again.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOME_DIR="$HOME/.local_bot"

echo "LOCAL_BOT bootstrap"
echo "  repo: $REPO"

# 1. python venv
if [ ! -d "$REPO/.venv" ]; then
  echo "→ creating virtualenv"
  python3 -m venv "$REPO/.venv"
fi
# shellcheck disable=SC1091
source "$REPO/.venv/bin/activate"
python3 -m pip install --quiet --upgrade pip
python3 -m pip install --quiet -r "$REPO/requirements.txt"
echo "✅ python: $(python3 --version), deps installed"

# 2. secrets file
mkdir -p "$HOME_DIR"
if [ ! -f "$HOME_DIR/.env" ]; then
  cat > "$HOME_DIR/.env" <<'TEMPLATE'
# LOCAL_BOT secrets. This file is chmod 600 and is never committed.
# Fill in whichever you have; the agent uses what is present.
ANTHROPIC_API_KEY=
OPENAI_API_KEY=
BRAVE_API_KEY=
TEMPLATE
  chmod 600 "$HOME_DIR/.env"
  echo "✅ created $HOME_DIR/.env (add your API key)"
else
  chmod 600 "$HOME_DIR/.env"
  echo "✅ $HOME_DIR/.env already exists"
fi

# 3. the `local_bot` command
LAUNCHER="$HOME/.local/bin/local_bot"
mkdir -p "$(dirname "$LAUNCHER")"
cat > "$LAUNCHER" <<LAUNCH
#!/usr/bin/env bash
source "$REPO/.venv/bin/activate"
exec python3 -m local_bot "\$@"
LAUNCH
chmod +x "$LAUNCHER"
echo "✅ installed launcher at $LAUNCHER"
cat > "$HOME/.local/bin/jarvis" <<JARVIS
#!/usr/bin/env bash
# one command: start the always-on JARVIS daemon and open its window
exec "$LAUNCHER" start "\$@"
JARVIS
chmod +x "$HOME/.local/bin/jarvis"
echo "✅ installed launcher at $HOME/.local/bin/jarvis"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "⚠️  add this to ~/.zshrc:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac

# 4. report what is missing, do not install it silently
echo
echo "optional dependencies:"
for b in git gh ollama brew; do
  if command -v "$b" >/dev/null 2>&1; then
    echo "  ✅ $b"
  else
    echo "  ⬜ $b  (brew install $b)"
  fi
done

echo
echo "next:  cd $REPO && source .venv/bin/activate && python3 -m local_bot doctor"
