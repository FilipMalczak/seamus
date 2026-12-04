#!/usr/bin/env bash
# seamus-toolchains — reconcile sandbox version-manager toolchains and emit the
# capability catalog consumed by the Seamus system prompt.
#
# Usage:
#   seamus-toolchains ensure [--java V] [--python V] [--node V] [--no-install]
#   seamus-toolchains verify [--java V] [--python V] [--node V]
#   seamus-toolchains describe [--json] [--catalog PATH]
#   seamus-toolchains --help
#
# "ensure" selects the requested versions as each manager's default/current.
# Versions already installed are selected in place; missing versions are
# installed first unless --no-install is given, in which case a missing version
# is a hard error.
# "verify" only probes the resulting commands; it never installs or sources a
# manager.
# "describe" prints the tool catalog with probed versions and usage synopses.
set -euo pipefail

export SDKMAN_DIR="${SDKMAN_DIR:-/opt/sdkman}"
export PYENV_ROOT="${PYENV_ROOT:-/opt/pyenv}"
export NVM_DIR="${NVM_DIR:-/opt/nvm}"
export NVM_SYMLINK_CURRENT=true

DEFAULT_CATALOG="${SEAMUS_TOOL_CATALOG:-/etc/seamus-tool-catalog.json}"

log() { printf 'seamus-toolchains: %s\n' "$*" >&2; }

usage() {
  sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'
}

MODE=""
JAVA_VERSION=""
PYTHON_VERSION=""
NODE_VERSION=""
ALLOW_INSTALL=1
AS_JSON=0
CATALOG="$DEFAULT_CATALOG"

while [ "$#" -gt 0 ]; do
  case "$1" in
    ensure|verify|describe) MODE="$1"; shift ;;
    --java|--python|--node|--catalog)
      if [ "$#" -lt 2 ]; then
        log "$1 requires a value"
        exit 2
      fi
      case "$1" in
        --java) JAVA_VERSION="$2" ;;
        --python) PYTHON_VERSION="$2" ;;
        --node) NODE_VERSION="$2" ;;
        --catalog) CATALOG="$2" ;;
      esac
      shift 2
      ;;
    --no-install) ALLOW_INSTALL=0; shift ;;
    --json) AS_JSON=1; shift ;;
    -h|--help|help) usage; exit 0 ;;
    *) log "unknown argument: $1"; exit 2 ;;
  esac
done

if [ -z "$MODE" ]; then
  usage >&2
  exit 2
fi

# ---------------------------------------------------------------------------
# Presence predicates
#
# Presence is directory-based: `java -version` reports 21.0.13.1 while the
# SDKMAN identifier is 21.0.13.1+2-tem, so string matching never succeeds.
# ---------------------------------------------------------------------------

has_java()   { [ -n "$JAVA_VERSION" ]   && [ -d "$SDKMAN_DIR/candidates/java/$JAVA_VERSION" ]; }
has_python() { [ -n "$PYTHON_VERSION" ] && [ -d "$PYENV_ROOT/versions/$PYTHON_VERSION" ]; }
has_node()   { [ -n "$NODE_VERSION" ]   && [ -d "$NVM_DIR/versions/node/v$NODE_VERSION" ]; }

# The resolved commands are probed separately from the directories: a manager can hold the
# requested version while `PATH` still resolves a different one, which `verify` must catch.
python_matches() {
  [ "$(python3 -V 2>/dev/null | awk '{print $2}')" = "$PYTHON_VERSION" ]
}

node_matches() {
  [ "$(node --version 2>/dev/null | sed 's/^v//')" = "$NODE_VERSION" ]
}

# ---------------------------------------------------------------------------
# Default selection
# ---------------------------------------------------------------------------

set_java_default() {
  [ -f "$SDKMAN_DIR/bin/sdkman-init.sh" ] || { log "sdkman is not installed"; return 1; }
  set +u
  # shellcheck disable=SC1091
  source "$SDKMAN_DIR/bin/sdkman-init.sh" || { set -u; return 1; }
  sdk default java "$JAVA_VERSION" >/dev/null 2>&1
  set -u
}

set_python_default() {
  [ -x "$PYENV_ROOT/bin/pyenv" ] || { log "pyenv is not installed"; return 1; }
  "$PYENV_ROOT/bin/pyenv" global "$PYTHON_VERSION" >/dev/null
  "$PYENV_ROOT/bin/pyenv" rehash >/dev/null 2>&1 || true
}

set_node_default() {
  [ -f "$NVM_DIR/nvm.sh" ] || { log "nvm is not installed"; return 1; }
  set +u
  # shellcheck disable=SC1091
  source "$NVM_DIR/nvm.sh" --no-use || { set -u; return 1; }
  nvm alias default "$NODE_VERSION" >/dev/null 2>&1
  nvm use default >/dev/null 2>&1
  set -u
}

# ---------------------------------------------------------------------------
# Installation (skipped entirely under --no-install)
# ---------------------------------------------------------------------------

install_java() {
  [ -f "$SDKMAN_DIR/bin/sdkman-init.sh" ] || { log "sdkman is not installed"; return 1; }
  log "installing java $JAVA_VERSION via sdkman"
  set +u
  # shellcheck disable=SC1091
  source "$SDKMAN_DIR/bin/sdkman-init.sh" || { set -u; return 1; }
  if ! sdk install java "$JAVA_VERSION" </dev/null >/dev/null 2>&1; then
    set -u
    return 1
  fi
  set -u
}

install_python() {
  command -v uv >/dev/null 2>&1 || { log "uv is not available to install python"; return 1; }
  log "installing python $PYTHON_VERSION via uv (prebuilt)"
  local tmp src
  tmp="$(mktemp -d)"
  if ! UV_PYTHON_INSTALL_DIR="$tmp" uv python install --no-bin "$PYTHON_VERSION" >/dev/null 2>&1; then
    rm -rf "$tmp"
    return 1
  fi
  src="$(find "$tmp" -maxdepth 1 -type d -name "cpython-$PYTHON_VERSION-linux-*" -print -quit)"
  if [ -z "$src" ]; then
    log "uv produced no cpython-$PYTHON_VERSION tree"
    rm -rf "$tmp"
    return 1
  fi
  mkdir -p "$PYENV_ROOT/versions"
  rm -rf "${PYENV_ROOT:?}/versions/$PYTHON_VERSION"
  mv "$src" "$PYENV_ROOT/versions/$PYTHON_VERSION"
  rm -rf "$tmp"
  "$PYENV_ROOT/bin/pyenv" rehash >/dev/null 2>&1 || true
}

install_node() {
  [ -f "$NVM_DIR/nvm.sh" ] || { log "nvm is not installed"; return 1; }
  log "installing node $NODE_VERSION via nvm"
  set +u
  # shellcheck disable=SC1091
  source "$NVM_DIR/nvm.sh" --no-use || { set -u; return 1; }
  if ! nvm install "$NODE_VERSION" >/dev/null 2>&1; then
    set -u
    return 1
  fi
  set -u
}

# ---------------------------------------------------------------------------
# ensure
# ---------------------------------------------------------------------------

fail=0

ensure_tool() {
  # $1 label, $2 presence predicate, $3 installer, $4 default setter
  local label="$1" present="$2" installer="$3" setter="$4"
  if ! "$present"; then
    if [ "$ALLOW_INSTALL" = "0" ]; then
      log "$label version not installed and --no-install was requested"
      return 1
    fi
    if ! "$installer"; then
      log "$label installation failed"
      return 1
    fi
  fi
  if ! "$setter"; then
    log "$label default selection failed"
    return 1
  fi
  return 0
}

if [ "$MODE" = "ensure" ]; then
  if [ -n "$JAVA_VERSION" ] && ! ensure_tool java has_java install_java set_java_default; then
    fail=1
  fi
  if [ -n "$PYTHON_VERSION" ] && ! ensure_tool python has_python install_python set_python_default; then
    fail=1
  fi
  if [ -n "$NODE_VERSION" ] && ! ensure_tool node has_node install_node set_node_default; then
    fail=1
  fi
fi

# ---------------------------------------------------------------------------
# describe
# ---------------------------------------------------------------------------

first_line() {
  # $1 = max length, remaining args = command and its arguments
  local limit="$1"
  shift
  local out
  out="$(timeout 5 "$@" 2>&1 </dev/null || true)"
  printf '%s' "$out" | head -n 1 | tr -d '\r' | cut -c1-"$limit"
}

manager_versions_json() {
  local sdkman="" pyenv="" nvm=""
  if [ -f "$SDKMAN_DIR/var/version" ]; then
    sdkman="$(head -n 1 "$SDKMAN_DIR/var/version" 2>/dev/null || true)"
  fi
  if [ -x "$PYENV_ROOT/bin/pyenv" ]; then
    pyenv="$("$PYENV_ROOT/bin/pyenv" --version 2>/dev/null | awk '{print $2}' || true)"
  fi
  if [ -f "$NVM_DIR/nvm.sh" ]; then
    # Read the declared version rather than sourcing nvm.sh: describe never runs managers.
    nvm="$(grep -m1 '^NVM_VERSION=' "$NVM_DIR/nvm.sh" 2>/dev/null \
      | cut -d= -f2- | tr -d "\"' " | sed 's/^v//' || true)"
  fi
  jq -cn --arg sdkman "$sdkman" --arg pyenv "$pyenv" --arg nvm "$nvm" \
    '{} +
     (if $sdkman != "" then {sdkman: $sdkman} else {} end) +
     (if $pyenv != "" then {pyenv: $pyenv} else {} end) +
     (if $nvm != "" then {nvm: $nvm} else {} end)'
}

describe_tools_json() {
  command -v jq >/dev/null 2>&1 || { log "jq is required for describe"; return 1; }
  [ -r "$CATALOG" ] || { log "tool catalog not found: $CATALOG"; return 1; }

  local records
  records="$(mktemp)"

  local name manager version_args help_args version usage missing
  while IFS=$'\t' read -r name manager version_args help_args; do
    [ -n "$name" ] || continue
    version=""
    usage=""
    missing=false
    if command -v "$name" >/dev/null 2>&1; then
      # shellcheck disable=SC2086  # splitting the catalog-provided argument list is intended
      version="$(first_line 120 "$name" $version_args)"
      # shellcheck disable=SC2086
      usage="$(first_line 200 "$name" $help_args)"
    else
      missing=true
    fi
    jq -cn --arg name "$name" --arg manager "$manager" \
      --arg version "$version" --arg usage "$usage" --arg missing "$missing" \
      '{name: $name,
        manager: $manager,
        version: (if $version == "" then null else $version end),
        usage: (if $usage == "" then null else $usage end),
        missing: ($missing == "true")}' >>"$records"
  done < <(jq -r '.tools[] | [.name, .manager, (.version_args | join(" ")), (.help_args | join(" "))] | @tsv' "$CATALOG")

  local payload
  payload="$(jq -s -c --argjson managers "$(manager_versions_json)" '{managers: $managers, tools: .}' "$records")"
  rm -f "$records"
  printf '%s' "$payload"
}

if [ "$MODE" = "describe" ]; then
  payload="$(describe_tools_json)" || exit 1
  if [ "$AS_JSON" = "1" ]; then
    printf '%s\n' "$payload"
  else
    printf '%s\n' "$payload" | jq -r '.managers | to_entries[] | "manager \(.key): \(.value)"'
    printf '%s\n' "$payload" | jq -r '.tools[] | "\(.name) [\(.manager)]: \(.version // "unavailable")"'
  fi
  exit 0
fi

# ---------------------------------------------------------------------------
# verify (also the post-ensure probe)
# ---------------------------------------------------------------------------

probe() {
  # Print the first line of a command's output, or a placeholder when it is not installed.
  local label="$1"
  shift
  if ! command -v "$1" >/dev/null 2>&1; then
    printf '%s: unavailable\n' "$label"
    return 0
  fi
  printf '%s: %s\n' "$label" "$("$@" 2>&1 | head -n 1 || true)"
}

if [ -n "$JAVA_VERSION" ]; then
  probe java java -version
  if ! has_java; then fail=1; fi
fi

if [ -n "$NODE_VERSION" ]; then
  probe node node --version
  if ! node_matches; then fail=1; fi
fi

if [ -n "$PYTHON_VERSION" ]; then
  probe python3 python3 -V
  if ! python_matches; then fail=1; fi
fi

exit "$fail"
