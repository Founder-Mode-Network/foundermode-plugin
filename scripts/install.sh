#!/usr/bin/env bash
# Cross-harness installer / updater for Founder Mode Agent Plugin.
# Supports Claude Code, Antigravity, Codex, and Cursor via clean symlinks.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
CONFIG_DIR="${HOME}/.foundermode"
CONFIG_FILE="${FOUNDERMODE_CONFIG:-${CONFIG_DIR}/config.json}"

INSTALL_CLAUDE=0
INSTALL_ANTIGRAVITY=0
INSTALL_CODEX=0
INSTALL_CURSOR=0
EXPLICIT_TARGET=0
DRY_RUN=0
UNINSTALL=0
SKIP_DOCTOR=0

usage() {
  cat <<'EOF'
Usage: ./scripts/install.sh [options]

Options:
  --all           Install/update for all supported harnesses
  --claude        Install/update for Claude Code
  --antigravity   Install/update for Antigravity
  --codex         Install/update for Codex
  --cursor        Install/update for Cursor
  --dry-run       Show actions without modifying files
  --uninstall     Remove plugin symlinks created by this installer
  --skip-doctor   Skip running scripts/doctor.py after installation
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --all)
      INSTALL_CLAUDE=1; INSTALL_ANTIGRAVITY=1; INSTALL_CODEX=1; INSTALL_CURSOR=1; EXPLICIT_TARGET=1 ;;
    --claude)
      INSTALL_CLAUDE=1; EXPLICIT_TARGET=1 ;;
    --antigravity)
      INSTALL_ANTIGRAVITY=1; EXPLICIT_TARGET=1 ;;
    --codex)
      INSTALL_CODEX=1; EXPLICIT_TARGET=1 ;;
    --cursor)
      INSTALL_CURSOR=1; EXPLICIT_TARGET=1 ;;
    --dry-run)
      DRY_RUN=1 ;;
    --uninstall)
      UNINSTALL=1 ;;
    --skip-doctor)
      SKIP_DOCTOR=1 ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1 ;;
  esac
  shift
done

# Auto-detect installed harnesses if none explicitly specified
if [[ "${EXPLICIT_TARGET}" -eq 0 ]]; then
  [[ -d "${HOME}/.claude" ]] || command -v claude >/dev/null 2>&1 && INSTALL_CLAUDE=1 || true
  [[ -d "${HOME}/.gemini" ]] || command -v agy >/dev/null 2>&1 && INSTALL_ANTIGRAVITY=1 || true
  [[ -d "${HOME}/.codex" ]] || command -v codex >/dev/null 2>&1 && INSTALL_CODEX=1 || true
  [[ -d "${HOME}/.cursor" ]] && INSTALL_CURSOR=1 || true

  if [[ "${INSTALL_CLAUDE}" -eq 0 && "${INSTALL_ANTIGRAVITY}" -eq 0 && "${INSTALL_CODEX}" -eq 0 && "${INSTALL_CURSOR}" -eq 0 ]]; then
    INSTALL_CLAUDE=1
    INSTALL_ANTIGRAVITY=1
  fi
fi

run_cmd() {
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}

link_path() {
  local src="$1"
  local dst="$2"
  local label="$3"
  if [[ "${UNINSTALL}" -eq 1 ]]; then
    if [[ -L "${dst}" ]]; then
      run_cmd rm -f "${dst}"
      echo "Removed ${label}: ${dst}"
    else
      echo "Skipped ${label}: ${dst} (not a symlink)"
    fi
    return
  fi
  run_cmd mkdir -p "$(dirname "${dst}")"
  if [[ -e "${dst}" && ! -L "${dst}" ]]; then
    echo "WARN: ${dst} exists and is not a symlink; leaving untouched for safety." >&2
    return
  fi
  run_cmd ln -sfn "${src}" "${dst}"
  echo "Linked ${label}: ${dst} -> ${src}"
}

# Ensure executable permissions on plugin scripts
if [[ "${UNINSTALL}" -eq 0 ]]; then
  run_cmd chmod +x \
    "${PLUGIN_ROOT}/scripts/session-context.sh" \
    "${PLUGIN_ROOT}/scripts/milestone-gate.py" \
    "${PLUGIN_ROOT}/scripts/redact-check.py" \
    "${PLUGIN_ROOT}/scripts/doctor.py" \
    "${PLUGIN_ROOT}/scripts/install.sh"
fi

# 1. Antigravity native plugin
if [[ "${INSTALL_ANTIGRAVITY}" -eq 1 ]]; then
  link_path "${PLUGIN_ROOT}" "${HOME}/.gemini/config/plugins/foundermode" "Antigravity plugin"
fi

# 2. Claude Code local plugin + skill/agent fallback
if [[ "${INSTALL_CLAUDE}" -eq 1 ]]; then
  link_path "${PLUGIN_ROOT}" "${HOME}/.claude/plugins/local/foundermode" "Claude Code local plugin"
  if [[ "${UNINSTALL}" -eq 0 ]]; then
    echo "  Tip (Claude Code marketplace auto-updates):"
    echo "    claude plugin marketplace add Founder-Mode-Network/foundermode-plugin"
    echo "    claude plugin install foundermode@foundermode-plugins"
  fi
fi

# 3. Codex skill
if [[ "${INSTALL_CODEX}" -eq 1 ]]; then
  link_path "${PLUGIN_ROOT}/skills/founder-mode-updates" "${HOME}/.codex/skills/founder-mode-updates" "Codex skill"
  if [[ "${UNINSTALL}" -eq 0 ]]; then
    echo "  Tip (Codex MCP): register https://api.foundermode.network/mcp from ${PLUGIN_ROOT}/mcp.json"
  fi
fi

# 4. Cursor skill
if [[ "${INSTALL_CURSOR}" -eq 1 ]]; then
  link_path "${PLUGIN_ROOT}/skills/founder-mode-updates" "${HOME}/.cursor/skills/founder-mode-updates" "Cursor skill"
  if [[ "${UNINSTALL}" -eq 0 ]]; then
    echo "  Tip (Cursor MCP): merge ${PLUGIN_ROOT}/mcp.json into ~/.cursor/mcp.json"
  fi
fi

# 5. Initialize ~/.foundermode/config.json if absent (never overwrite existing config)
if [[ "${UNINSTALL}" -eq 0 ]]; then
  if [[ ! -f "${CONFIG_FILE}" ]]; then
    run_cmd mkdir -p "$(dirname "${CONFIG_FILE}")"
    run_cmd cp "${PLUGIN_ROOT}/config.example.json" "${CONFIG_FILE}"
    echo "Initialized config: ${CONFIG_FILE}"
  else
    echo "Kept existing config: ${CONFIG_FILE}"
  fi
fi

# 6. Run health check
if [[ "${UNINSTALL}" -eq 0 && "${SKIP_DOCTOR}" -eq 0 ]]; then
  echo ""
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] python3 \"${PLUGIN_ROOT}/scripts/doctor.py\" --config \"${CONFIG_FILE}\""
  else
    python3 "${PLUGIN_ROOT}/scripts/doctor.py" --config "${CONFIG_FILE}" || true
  fi
fi
