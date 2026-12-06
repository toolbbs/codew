#!/usr/bin/env bash
set -Eeuo pipefail

export DEBIAN_FRONTEND="${DEBIAN_FRONTEND:-noninteractive}"
export NEEDRESTART_MODE="${NEEDRESTART_MODE:-a}"
export NEEDRESTART_SUSPEND="${NEEDRESTART_SUSPEND:-1}"

APP_NAME="codew"
STABLE_MANIFEST_URL="https://raw.githubusercontent.com/toolbbs/codew/main/version.json"
FRESH_TAG="v0.7.9"
FRESH_PACKAGE="codew-${FRESH_TAG}-stable-engineering.zip"
FRESH_MANIFEST_URL="https://raw.githubusercontent.com/toolbbs/codew/${FRESH_TAG}/releases/${FRESH_TAG}/install.json"
FRESH_DOWNLOAD_URL="https://github.com/toolbbs/codew/releases/download/${FRESH_TAG}/${FRESH_PACKAGE}"
FRESH_LOCK_FILE="/run/codew-fresh-install.lock"
MANIFEST_URL="${CODEW_UPDATE_MANIFEST_URL:-}"
FRESH_ONLY=false
START_TS="$(date +%s)"
APT_UPDATED=false

cleanup() {
  rm -rf "${WORK_DIR}"
}

log() {
  printf '[%s] %s\n' "${APP_NAME}" "$*"
}

die() {
  printf '[%s] ERROR: %s\n' "${APP_NAME}" "$*" >&2
  exit 1
}

select_manifest() {
  if (( $# > 0 )); then
    [[ $# -eq 1 && ( "$1" == --stable || "$1" == --fresh ) ]] || die "用法：bash install.sh --fresh 或 --stable，或设置 CODEW_UPDATE_MANIFEST_URL 后不带参数执行"
    [[ ! -v CODEW_UPDATE_MANIFEST_URL ]] || die "$1 与 CODEW_UPDATE_MANIFEST_URL 不能同时使用"
    if [[ "$1" == --fresh ]]; then
      FRESH_ONLY=true
      MANIFEST_URL="${FRESH_MANIFEST_URL}"
    else
      MANIFEST_URL="${STABLE_MANIFEST_URL}"
    fi
  else
    [[ -n "${MANIFEST_URL}" ]] || die "请使用 --fresh、--stable 或显式设置 CODEW_UPDATE_MANIFEST_URL；不会自动选择清单"
  fi
}

elapsed() {
  local now
  now="$(date +%s)"
  printf '%ss' "$((now - START_TS))"
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    die "请使用 root 用户执行，或通过 sudo 执行安装命令"
  fi
}

detect_os() {
  case "$(uname -m)" in
    x86_64|amd64) ;;
    *) die "Codew 安装包仅支持 Linux amd64" ;;
  esac
  if [ ! -r /etc/os-release ]; then
    die "无法识别系统版本，当前仅优先支持 Ubuntu 22.04 / Debian 12"
  fi
  # shellcheck disable=SC1091
  . /etc/os-release
  OS_ID="${ID:-unknown}"
  OS_VERSION="${VERSION_ID:-unknown}"
  if [[ "${FRESH_ONLY}" == true && "${OS_ID}:${OS_VERSION}" != ubuntu:22.04 ]]; then
    die "--fresh 仅支持 Ubuntu 22.04 LTS amd64"
  fi
  case "${OS_ID}:${OS_VERSION}" in
    ubuntu:22.04|debian:12)
      log "系统检测通过：${PRETTY_NAME:-${OS_ID} ${OS_VERSION}}"
      ;;
    ubuntu:*|debian:*)
      log "检测到 ${PRETTY_NAME:-${OS_ID} ${OS_VERSION}}，将按兼容模式继续"
      ;;
    *)
      die "当前系统为 ${PRETTY_NAME:-${OS_ID} ${OS_VERSION}}，请优先使用 Ubuntu 22.04 / Debian 12"
      ;;
  esac
}

validate_fresh_options() {
  local key
  # The bundled Agent installer accepts both bare and CODEW_ names.
  for key in APP_DIR CONFIG_DIR CODEW_DB_PATH \
    PANEL_BASE CODEW_PANEL_BASE SERVER_ID CODEW_SERVER_ID AGENT_TOKEN CODEW_AGENT_TOKEN \
    XRAY_CONFIG CODEW_XRAY_CONFIG XRAY_TEST_CMD CODEW_XRAY_TEST_CMD \
    XRAY_RELOAD_CMD CODEW_XRAY_RELOAD_CMD; do
    [[ ! -v "$key" ]] || die "--fresh 不接受已有部署路径或运行配置覆盖：$key"
  done
  for key in AUTO_AGENT INSTALL_XRAY SETUP_XRAY_SERVICE APPLY_CONFIG CODEW_APPLY_CONFIG; do
    if [[ -v "$key" && "${!key}" != true ]]; then
      die "--fresh 要求安装 Agent、Xray 并下发配置，不能关闭：$key"
    fi
  done
  case "${CODEW_SKIP_XRAY_INSTALL-0}" in
    0|false) ;;
    *) die "--fresh 不允许跳过 Xray 安装：CODEW_SKIP_XRAY_INSTALL" ;;
  esac
}

require_clean_host() {
  local init unit_entries path listed_unit unit
  local -a paths=(
    /opt/codew /etc/codew /usr/local/bin/codew /usr/local/bin/codew-agent /usr/local/bin/codew-netopt
    /etc/sysctl.d/99-codew-bbr.conf
    /opt/zxy-panel /etc/zxy-panel /usr/local/bin/zxy-panel /usr/local/bin/zxy-agent /usr/local/bin/zxy-netopt
    /etc/nginx /usr/sbin/nginx /usr/local/sbin/nginx /usr/local/bin/nginx
    /etc/xray /usr/local/etc/xray /usr/bin/xray /usr/local/bin/xray
  )
  local -a units=(
    codew-api.service codew-agent.service zxy-panel.service zxy-panel-api.service zxy-agent.service
    nginx.service xray.service
  )

  init="$(ps -p 1 -o comm=)" || die "无法确认系统启动方式"
  [[ "$init" == systemd ]] || die "--fresh 需要 systemd 作为 PID 1"
  for path in "${paths[@]}"; do
    [[ ! -e "$path" && ! -L "$path" ]] || die "--fresh 发现已有安装路径：$path"
  done
  # systemd 249 can return 1 for a filtered query with no matching unit files.
  unit_entries="$(SYSTEMD_COLORS=0 systemctl list-unit-files --type=service --full --no-legend --no-pager)" ||
    die "无法确认已有服务文件"
  while IFS=$' \t' read -r listed_unit _; do
    for unit in "${units[@]}"; do
      if [[ "$listed_unit" == "$unit" ]]; then
        die "--fresh 发现已有服务文件：${listed_unit}，请使用干净主机"
      fi
    done
  done <<< "$unit_entries"
  unit_entries="$(systemctl list-units --all --type=service --plain --no-legend --no-pager "${units[@]}")" || die "无法确认已加载的服务"
  [[ -z "$unit_entries" ]] || die "--fresh 发现已加载的服务，请使用干净主机"
}

lock_fresh_install() {
  local lock_fd saved_umask
  command -v flock >/dev/null 2>&1 || die "--fresh 需要 flock 以防止重复安装"
  if [[ -L "$FRESH_LOCK_FILE" || ( -e "$FRESH_LOCK_FILE" && ( ! -f "$FRESH_LOCK_FILE" || ! -O "$FRESH_LOCK_FILE" ) ) ]]; then
    die "--fresh 安装锁路径不安全，未继续安装"
  fi
  saved_umask="$(umask)"
  umask 077
  # Keep the inode in place; the descriptor holds the lock until the installer exits.
  exec {lock_fd}>>"$FRESH_LOCK_FILE" || die "无法打开 --fresh 安装锁"
  umask "$saved_umask"
  flock -n "$lock_fd" || die "同机已有 --fresh 安装，或无法取得安装锁"
}

apt_update_once() {
  if [ "${APT_UPDATED}" != "true" ]; then
    apt-get update
    APT_UPDATED=true
  fi
}

install_dependencies() {
  local missing=()
  command -v unzip >/dev/null 2>&1 || missing+=(unzip)
  command -v curl >/dev/null 2>&1 || missing+=(curl)
  command -v tar >/dev/null 2>&1 || missing+=(tar)
  command -v gzip >/dev/null 2>&1 || missing+=(gzip)
  command -v python3 >/dev/null 2>&1 || missing+=(python3)
  if [ ! -f /etc/ssl/certs/ca-certificates.crt ]; then
    missing+=(ca-certificates)
  fi

  if [ "${#missing[@]}" -eq 0 ]; then
    log "基础依赖已存在，跳过依赖安装"
    return
  fi

  log "安装缺失依赖：${missing[*]}"
  log "首次安装会更新系统依赖索引，网络较慢时可能需要 1-3 分钟。"
  if command -v apt-get >/dev/null 2>&1; then
    apt_update_once
    DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing[@]}"
    return
  fi
  if command -v dnf >/dev/null 2>&1; then
    dnf install -y "${missing[@]}"
    return
  fi
  if command -v yum >/dev/null 2>&1; then
    yum install -y "${missing[@]}"
    return
  fi
  die "未找到支持的包管理器，请手动安装 unzip curl ca-certificates tar gzip python3"
}

check_manifest() {
  python3 -I - "${MANIFEST_URL}" "$@" <<'PY_MANIFEST'
import json
import re
import sys
from urllib.parse import urlsplit

def https_url(value):
    if not isinstance(value, str) or re.search(r"[\x00-\x20\x7f\\#]", value):
        raise ValueError("invalid URL")
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username is not None:
        raise ValueError("expected HTTPS URL without credentials")
    return url

def unique_fields(fields):
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("duplicate manifest field")
    return result

try:
    https_url(sys.argv[1])
    if len(sys.argv) > 2:
        with open(sys.argv[2], encoding="utf-8") as source:
            manifest = json.load(source, object_pairs_hook=unique_fields)
        version, codename, latest, package, download, digest = (
            manifest[key] for key in ("version", "codename", "latest", "package", "download_url", "sha256")
        )
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,}", version) or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", codename):
            raise ValueError("invalid version or codename")
        if latest != f"{version}-{codename}" or package != f"codew-v{latest}.zip":
            raise ValueError("version does not match the Codew package")
        if not https_url(download).path.endswith(f"/releases/download/v{version}/{package}"):
            raise ValueError("download URL does not match release tag and package")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise ValueError("invalid SHA256")
        print(package, download, digest.lower(), sep="\n")
except (KeyError, OSError, TypeError, ValueError):
    sys.exit(1)
PY_MANIFEST
}

fetch_manifest() {
  local verified
  MANIFEST_FILE="${WORK_DIR}/version.json"
  log "读取 Codew 版本清单"
  curl -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 30 --max-filesize 262144 -o "${MANIFEST_FILE}" -- "${MANIFEST_URL}" \
    || die "无法下载版本清单"
  verified="$(check_manifest "${MANIFEST_FILE}")" || die "版本清单无效：请检查 Codew 包名、版本、下载地址及 SHA256"
  local -a fields
  mapfile -t fields <<< "${verified}"
  PACKAGE_NAME="${fields[0]}"
  DOWNLOAD_URL="${fields[1]}"
  SHA256="${fields[2]}"
  if [[ "${FRESH_ONLY}" == true ]]; then
    [[ "$PACKAGE_NAME" == "$FRESH_PACKAGE" && "$DOWNLOAD_URL" == "$FRESH_DOWNLOAD_URL" ]] ||
      die "新装清单未指向固定的 Codew ${FRESH_TAG} 正式安装包"
  fi
}

download_release() {
  PACKAGE_FILE="${WORK_DIR}/${PACKAGE_NAME}"
  log "下载 Codew 包：${PACKAGE_NAME}"
  curl -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 300 -o "${PACKAGE_FILE}" -- "${DOWNLOAD_URL}" \
    || die "无法下载 Codew 包"

  log "校验 SHA256"
  (cd "${WORK_DIR}" && printf '%s  %s\n' "${SHA256}" "${PACKAGE_NAME}" | sha256sum -c -) \
    || die "SHA256 校验失败，已停止安装"
}

extract_release() {
  local package_root="${PACKAGE_NAME%.zip}"
  python3 -I - "${PACKAGE_FILE}" "${package_root}" <<'PY_ZIP' || die "ZIP 预检失败，未解压或部署"
import re
import stat
import sys
import zipfile

try:
    with zipfile.ZipFile(sys.argv[1]) as archive:
        root = sys.argv[2]
        seen = set()
        files = set()
        for member in archive.infolist():
            path = member.filename.removesuffix("/")
            parts = path.split("/")
            if (member.orig_filename != member.filename or re.search(r"[\x00-\x1f\x7f\\:]", path)
                    or parts[0] != root or any(part in ("", ".", "..") for part in parts)
                    or path in seen):
                raise ValueError("unsafe ZIP path")
            seen.add(path)
            expected_type = stat.S_IFDIR if member.is_dir() else stat.S_IFREG
            if stat.S_IFMT(member.external_attr >> 16) not in (0, expected_type):
                raise ValueError("unsafe ZIP member type")
            if not member.is_dir():
                if len(parts) < 2:
                    raise ValueError("expected package directory")
                files.add(path)
        required = {"deploy/install.sh", "deploy/agent-install.sh", "scripts/codew", "scripts/codew-netopt",
                    "bin/codew-api-linux-amd64", "bin/codew-agent-linux-amd64", "frontend/dist/index.html"}
        if not all(f"{root}/{path}" in files for path in required) or archive.testzip() is not None:
            raise ValueError("incomplete or corrupt Codew package")
except (OSError, RuntimeError, ValueError, zipfile.BadZipFile):
    sys.exit(1)
PY_ZIP
  local extract_dir="${WORK_DIR}/extract"
  mkdir -- "${extract_dir}"
  unzip -q "${PACKAGE_FILE}" -d "${extract_dir}" || die "ZIP 解压失败，未部署"
  RELEASE_DIR="${extract_dir}/${package_root}"
}

run_deploy_install() {
  log "执行部署脚本"
  (cd "${RELEASE_DIR}" && CODEW_UPDATE_MANIFEST_URL="${DEPLOY_MANIFEST_URL}" bash deploy/install.sh)
}

print_finish_info() {
  log "安装完成（$(elapsed)）。运行 codew info 查看面板地址，codew doctor 检查状态。"
}

main() {
  select_manifest "$@"
  require_root
  detect_os
  DEPLOY_MANIFEST_URL="${MANIFEST_URL}"
  if [[ "${FRESH_ONLY}" == true ]]; then
    validate_fresh_options
    require_clean_host
    lock_fresh_install
    # The pinned manifest selects the ZIP, not the installed panel's update channel.
    DEPLOY_MANIFEST_URL="${STABLE_MANIFEST_URL}"
    export CODEW_INSTALL_MODE=fast FRESH_INSTALL=false
    umask 022
  fi
  WORK_DIR="$(mktemp -d)"
  trap cleanup EXIT
  install_dependencies
  check_manifest || die "CODEW_UPDATE_MANIFEST_URL 必须是无凭据的 HTTPS 地址"
  fetch_manifest
  download_release
  extract_release
  if [[ "${FRESH_ONLY}" == true ]]; then
    require_clean_host
  fi
  run_deploy_install
  print_finish_info
}

main "$@"
