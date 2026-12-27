#!/usr/bin/env bash
# Cross-harness installer / updater for Founder Mode Agent Plugin.
# Supports Claude Code, Antigravity, Codex, and Cursor via clean symlinks,
# and optionally installs the prebuilt native `foundermode-gate` binary
# (falling back transparently to zero-dep Python 3 stdlib scripts).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
CONFIG_DIR="${HOME}/.foundermode"
CONFIG_FILE="${FOUNDERMODE_CONFIG:-${CONFIG_DIR}/config.json}"
GATE_BIN="${PLUGIN_ROOT}/bin/foundermode-gate"
RELEASE_REPO="${FOUNDERMODE_RELEASE_REPO:-Founder-Mode-Network/foundermode-plugin}"

INSTALL_CLAUDE=0
INSTALL_ANTIGRAVITY=0
INSTALL_CODEX=0
INSTALL_CURSOR=0
EXPLICIT_TARGET=0
DRY_RUN=0
UNINSTALL=0
SKIP_DOCTOR=0
NO_BINARY=0
BUILD_NATIVE=0

usage() {
  cat <<'EOF'
Usage: ./scripts/install.sh [options]

Options:
  --all           Install/update for all supported harnesses
  --claude        Install/update for Claude Code
  --antigravity   Install/update for Antigravity
  --codex         Install/update for Codex
  --cursor        Install/update for Cursor
  --no-binary     Skip downloading/installing the native foundermode-gate binary (use Python fallback)
  --build-native  Build foundermode-gate from local Rust source if cargo is installed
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
    --no-binary)
      NO_BINARY=1 ;;
    --build-native)
      BUILD_NATIVE=1 ;;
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

detect_platform() {
  local os arch
  os="$(uname -s)"
  arch="$(uname -m)"
  case "${os}:${arch}" in
    Darwin:arm64) echo "darwin-arm64" ;;
    Darwin:x86_64) echo "darwin-x86_64" ;;
    Linux:x86_64) echo "linux-x86_64" ;;
    Linux:aarch64|Linux:arm64) echo "linux-arm64" ;;
    *) echo "" ;;
  esac
}

sha256_file() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print tolower($1)}'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print tolower($1)}'
  else
    return 1
  fi
}

plugin_version() {
  python3 -S -c 'import json, sys; print(json.load(open(sys.argv[1]))["version"])' "${PLUGIN_ROOT}/plugin.json" 2>/dev/null || echo "0.2.0"
}

install_native_gate() {
  local platform ver asset base_url tmp_dir staged expected actual existing_ver
  platform="$(detect_platform)"
  if [[ -z "${platform}" ]]; then
    echo "Native gate: unsupported host $(uname -sm); using zero-dep Python fallback."
    return 0
  fi

  cleanup_broken_gate() {
    if [[ -e "${GATE_BIN}" || -L "${GATE_BIN}" ]]; then
      if ! "${GATE_BIN}" --version >/dev/null 2>&1; then
        rm -f "${GATE_BIN}"
      fi
    fi
  }

  if [[ "${BUILD_NATIVE}" -eq 1 ]]; then
    if ! command -v cargo >/dev/null 2>&1; then
      cleanup_broken_gate
      echo "WARN: --build-native requested but cargo not found; using zero-dep Python fallback." >&2
      return 0
    fi
    if [[ "${DRY_RUN}" -eq 1 ]]; then
      echo "[dry-run] cargo build --release --locked --manifest-path \"${PLUGIN_ROOT}/native/foundermode-gate/Cargo.toml\""
      echo "[dry-run] atomic stage & install -> \"${GATE_BIN}\""
      return 0
    fi
    if cargo build --release --locked --manifest-path "${PLUGIN_ROOT}/native/foundermode-gate/Cargo.toml"; then
      mkdir -p "$(dirname "${GATE_BIN}")"
      staged="$(mktemp "${GATE_BIN}.tmp.XXXXXX")"
      cp "${PLUGIN_ROOT}/native/foundermode-gate/target/release/foundermode-gate" "${staged}"
      chmod 0755 "${staged}"
      if "${staged}" --version >/dev/null 2>&1; then
        mv -f "${staged}" "${GATE_BIN}"
        echo "Built native gate: ${GATE_BIN} ($("${GATE_BIN}" --version))"
      else
        rm -f "${staged}"
        cleanup_broken_gate
        echo "WARN: built native gate failed smoke check; using Python fallback." >&2
      fi
    else
      cleanup_broken_gate
      echo "WARN: cargo build --release --locked failed; using zero-dep Python fallback." >&2
    fi
    return 0
  fi

  ver="$(plugin_version)"
  asset="foundermode-gate-${platform}"
  base_url="https://github.com/${RELEASE_REPO}/releases/download/v${ver}"

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] download ${base_url}/${asset} + SHA256SUMS.txt -> ${GATE_BIN} (fail-open to Python fallback)"
    return 0
  fi

  if [[ -x "${GATE_BIN}" ]]; then
    existing_ver="$("${GATE_BIN}" --version 2>/dev/null || true)"
    if [[ "${existing_ver}" == "foundermode-gate ${ver}" ]]; then
      echo "Kept native gate: ${GATE_BIN} (v${ver})"
      return 0
    fi
  fi

  if ! command -v curl >/dev/null 2>&1; then
    cleanup_broken_gate
    echo "Native gate: curl not found; using zero-dep Python fallback."
    return 0
  fi

  tmp_dir="$(mktemp -d "${TMPDIR:-/tmp}/foundermode-gate.XXXXXX")"
  staged=""
  trap 'rm -rf "${tmp_dir}" ${staged:+"${staged}"}' RETURN

  if ! curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --connect-timeout 3 --max-time 15 \
      "${base_url}/SHA256SUMS.txt" -o "${tmp_dir}/SHA256SUMS.txt" 2>/dev/null; then
    cleanup_broken_gate
    echo "Native gate: prebuilt release v${ver} not available offline/yet; using zero-dep Python fallback."
    return 0
  fi

  expected="$(awk -v f="${asset}" '$2 == f || $2 == ("*" f) {print tolower($1); exit}' "${tmp_dir}/SHA256SUMS.txt")"
  if [[ -z "${expected}" ]]; then
    cleanup_broken_gate
    echo "Native gate: no checksum entry for ${asset}; using zero-dep Python fallback."
    return 0
  fi

  if ! curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --connect-timeout 3 --max-time 30 \
      "${base_url}/${asset}" -o "${tmp_dir}/${asset}" 2>/dev/null; then
    cleanup_broken_gate
    echo "Native gate: download failed; using zero-dep Python fallback."
    return 0
  fi

  actual="$(sha256_file "${tmp_dir}/${asset}" || true)"
  if [[ -z "${actual}" || "${actual}" != "${expected}" ]]; then
    cleanup_broken_gate
    echo "WARN: Native gate SHA-256 mismatch (expected ${expected}, got ${actual}); refusing binary and using Python fallback." >&2
    return 0
  fi

  mkdir -p "$(dirname "${GATE_BIN}")"
  staged="$(mktemp "${GATE_BIN}.tmp.XXXXXX")"
  cp "${tmp_dir}/${asset}" "${staged}"
  chmod 0755 "${staged}"
  if ! "${staged}" --version >/dev/null 2>&1; then
    cleanup_broken_gate
    echo "WARN: Downloaded native gate failed smoke check; using Python fallback." >&2
    return 0
  fi

  mv -f "${staged}" "${GATE_BIN}"
  staged=""
  echo "Installed native gate: ${GATE_BIN} ($("${GATE_BIN}" --version))"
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

  if [[ "${NO_BINARY}" -eq 0 ]]; then
    install_native_gate
  fi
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
