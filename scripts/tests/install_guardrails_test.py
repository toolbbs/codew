"""Isolated installer guardrails. No full install or real system command is run."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import tempfile
from threading import Thread
import unittest

REPO = Path(__file__).resolve().parents[2]


class InstallGuardrails(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="zxy-ops-a-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = self.root / "app"
        self.config = self.root / "config"
        self.source = self.root / "source"
        self.bin = self.root / "bin"
        for p in (self.app, self.config, self.source, self.bin):
            p.mkdir()
        for command in ("bash", "python3", "date", "dirname", "grep", "head", "cut", "mkdir", "rm", "cp", "chmod", "mktemp", "tr", "cat", "sed"):
            actual = shutil.which(command)
            self.assertIsNotNone(actual, "Required existing tool: " + command)
            (self.bin / command).symlink_to(actual)
        self.trace = self.root / "trace"
        self.trace.write_text("", encoding="utf-8")
        self.env = {"PATH": str(self.bin), "HOME": str(self.root), "TMPDIR": str(self.root),
                    "APP_DIR": str(self.app), "CONFIG_DIR": str(self.config),
                    "TRACE": str(self.trace), "LAB": str(self.root),
                    "PYTHONDONTWRITEBYTECODE": "1"}
        self.info("fast")
        self.env_file()
        self.libs = {}
        for name, rel in (("install", "deploy/install.sh"), ("agent", "deploy/agent-install.sh")):
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertEqual(text.count('\nmain "$@"'), 1)
            text = text.rsplit('\nmain "$@"', 1)[0]
            path = self.root / (name + "-library.sh")
            path.write_bytes(text.encode("utf-8"))
            self.libs[name] = path
        cli = (REPO / "scripts/codew").read_text(encoding="utf-8")
        prefix, boundary, _ = cli.partition('\ncase "${1:-}" in')
        self.assertTrue(boundary)
        prefix = prefix.replace('CONFIG_DIR="/etc/codew"', 'CONFIG_DIR="${CONFIG_DIR:?}"', 1)
        prefix = prefix.replace('APP_DIR="/opt/codew"', 'APP_DIR="${APP_DIR:?}"', 1)
        self.libs["cli"] = self.root / "cli-library.sh"
        self.libs["cli"].write_bytes(prefix.encode("utf-8"))

    def info(self, mode):
        (self.config / "panel.info").write_text(
            "INSTALL_DIR=" + str(self.app) + "\nINSTALL_MODE=" + mode +
            "\nPORT=42698\nWEB_BASE_PATH=existingbase\nUSERNAME=synthetic-user\n"
            "PASSWORD=synthetic-password\nAPI_TOKEN=synthetic-shared\n", encoding="utf-8")

    def env_file(self, extra=""):
        (self.app / ".env").write_text(
            "API_PORT=9088\nWEB_PORT=9173\nWEB_BASE_PATH=existingbase\n"
            "CODEW_JWT_SECRET=synthetic-jwt\nCODEW_AGENT_SHARED_SECRET=synthetic-shared\n"
            "CODEW_ADMIN_USERNAME=synthetic-user\nCODEW_ADMIN_PASSWORD=synthetic-password\n"
            "CODEW_DB_PATH=" + str(self.app / "data/codew.json") +
            "\nCODEW_LOCAL_SERVER_IP=127.0.0.1\nCODEW_LOCAL_SERVER_HOST=127.0.0.1\nEXTENSION=keep-me\n" + extra,
            encoding="utf-8")

    def agent_file(self, extra=""):
        database = self.app / "data/codew.json"
        database.parent.mkdir(exist_ok=True)
        if not database.exists():
            database.write_text(json.dumps({"servers": {"srv-synthetic": {
                "id": "srv-synthetic", "agent_token": "synthetic-agent-token"}}}))
        (self.config / "agent.env").write_text(
            "CODEW_PANEL_BASE=http://127.0.0.1:9088\nCODEW_SERVER_ID=srv-synthetic\n"
            "CODEW_AGENT_TOKEN=synthetic-agent-token\nCODEW_APPLY_CONFIG=false\n"
            "CODEW_XRAY_CONFIG=" + str(self.config / "xray/config.json") +
            "\nCODEW_XRAY_TEST_CMD=xray run -test -config {config}\n"
            "CODEW_XRAY_RELOAD_CMD=systemctl restart xray\nCODEW_AGENT_INTERVAL_SECONDS=67\n"
            "EXTRA_AGENT=retained\n" + extra, encoding="utf-8")

    def api_unit(self, directory=None):
        p = self.root / "api.service"
        p.write_text("[Service]\nWorkingDirectory=" + str(directory or self.app) +
                     "\nEnvironmentFile=" + str(self.app / ".env") +
                     "\nExecStart=" + str(self.app / "bin/codew-api-linux-amd64") + "\n",
                     encoding="utf-8")

    def agent_unit(self):
        (self.root / "agent.service").write_text(
            "[Service]\nEnvironmentFile=" + str(self.config / "agent.env") +
            "\nExecStart=/usr/local/bin/codew-agent\n", encoding="utf-8")

    def fast_assets(self):
        for rel in ("bin/codew-api-linux-amd64", "bin/codew-agent-linux-amd64", "frontend/dist/index.html"):
            p = self.source / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"synthetic-asset")
            p.chmod(0o755)

    def render_fast_api_unit(self, directory):
        source = self.libs["install"].read_text(encoding="utf-8")
        marker = "cat > /etc/systemd/system/codew-api.service <<EOF_SERVICE\n"
        self.assertEqual(source.count(marker), 1)
        template = source.split(marker, 1)[1].split("\nEOF_SERVICE", 1)[0]
        # Render the actual heredoc without calling the system-writing function.
        result = self.ok("install", 'api_bin="$APP_DIR/bin/codew-api-linux-amd64";\n'
                         "cat <<EOF_SERVICE\n" + template + "\nEOF_SERVICE",
                         updates={"APP_DIR": str(directory)})
        self.assertEqual(self.trace.read_text(), "")
        return result.stdout

    def render_fast_agent_unit(self, directory):
        source = self.libs["agent"].read_text(encoding="utf-8")
        marker = 'cat > "$AGENT_UNIT_FILE" <<SERVICE\n'
        self.assertEqual(source.count(marker), 1)
        template = source.split(marker, 1)[1].split("\nSERVICE", 1)[0]
        result = self.ok("agent", "cat <<SERVICE\n" + template + "\nSERVICE",
                         updates={"CONFIG_DIR": str(directory)})
        self.assertEqual(self.trace.read_text(), "")
        return result.stdout

    def verify_systemd_unit(self, content, name):
        analyzer = shutil.which("systemd-analyze")
        self.assertIsNotNone(analyzer, "Real systemd-analyze is required for template validation")
        unit = self.root / name
        unit.write_text(content, encoding="utf-8")
        result = subprocess.run([analyzer, "verify", str(unit)], cwd=self.root,
                                env={"PATH": os.defpath, "LANG": "C.UTF-8",
                                     "SYSTEMD_LOG_LEVEL": "info"},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(self.trace.read_text(), "")
        print("systemd verify " + name + ": exit=" + str(result.returncode) +
              "; diagnostics=" + repr(result.stdout + result.stderr))
        return result

    def assert_systemd_valid(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout + result.stderr, "", "Unexpected systemd diagnostics")

    def verify_fast_api_unit(self, directory, quoted_directory=False, quoted_environment=False):
        directory.mkdir(exist_ok=True)
        (directory / ".env").write_text("API_PORT=9088\n", encoding="utf-8")
        binary = directory / "bin/codew-api-linux-amd64"
        binary.parent.mkdir(exist_ok=True)
        binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binary.chmod(0o755)
        content = self.render_fast_api_unit(directory)
        if quoted_directory:
            content = content.replace("WorkingDirectory=" + str(directory) + "\n",
                                      'WorkingDirectory="' + str(directory) + '"\n', 1)
        if quoted_environment:
            path = str(directory / ".env")
            content = content.replace("EnvironmentFile=" + path + "\n",
                                      'EnvironmentFile="' + path + '"\n', 1)
        return self.verify_systemd_unit(content, "zxy-fast-api-validation.service")

    def verify_fast_agent_unit(self, directory, quoted_environment=False):
        directory.mkdir(exist_ok=True)
        (directory / "agent.env").write_text("CODEW_APPLY_CONFIG=false\n", encoding="utf-8")
        binary = directory / "synthetic-agent"
        binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binary.chmod(0o755)
        content = self.render_fast_agent_unit(directory)
        self.assertEqual(content.count("ExecStart=/usr/local/bin/codew-agent\n"), 1)
        # Substitute only the executable to avoid creating a real host Agent binary.
        content = content.replace("ExecStart=/usr/local/bin/codew-agent\n",
                                  'ExecStart="' + str(binary) + '"\n', 1)
        if quoted_environment:
            path = str(directory / "agent.env")
            content = content.replace("EnvironmentFile=" + path + "\n",
                                      'EnvironmentFile="' + path + '"\n', 1)
        return self.verify_systemd_unit(content, "zxy-fast-agent-validation.service")

    def test_fast_api_unit_preserves_absolute_working_directory(self):
        for directory in (self.app, self.root / "app with spaces"):
            with self.subTest(directory=directory.name):
                content = self.render_fast_api_unit(directory)
                values = dict(line.split("=", 1) for line in content.splitlines() if "=" in line)
                self.assertEqual(values["WorkingDirectory"], str(directory))
                self.assertEqual(values["EnvironmentFile"], str(directory / ".env"))
                self.assertEqual(values["ExecStart"],
                                 '"' + str(directory / "bin/codew-api-linux-amd64") + '"')

    def test_fast_api_unit_passes_real_systemd_validation(self):
        for directory in (self.app, self.root / "app with spaces"):
            with self.subTest(directory=directory.name):
                result = self.verify_fast_api_unit(directory)
                self.assert_systemd_valid(result)

    def test_real_systemd_rejects_quoted_working_directory(self):
        result = self.verify_fast_api_unit(self.app, quoted_directory=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WorkingDirectory", result.stderr)

    def test_fast_agent_unit_preserves_absolute_environment_file(self):
        for directory in (self.config, self.root / "config with spaces"):
            with self.subTest(directory=directory.name):
                content = self.render_fast_agent_unit(directory)
                values = dict(line.split("=", 1) for line in content.splitlines() if "=" in line)
                self.assertEqual(values["EnvironmentFile"], str(directory / "agent.env"))
                self.assertEqual(values["ExecStart"], "/usr/local/bin/codew-agent")

    def test_fast_agent_unit_passes_real_systemd_validation(self):
        for directory in (self.config, self.root / "config with spaces"):
            with self.subTest(directory=directory.name):
                self.assert_systemd_valid(self.verify_fast_agent_unit(directory))

    def test_real_systemd_warns_for_quoted_api_environment_file(self):
        result = self.verify_fast_api_unit(self.app, quoted_environment=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("EnvironmentFile= path is not absolute, ignoring:", result.stderr)
        with self.assertRaises(AssertionError):
            self.assert_systemd_valid(result)

    def test_real_systemd_warns_for_quoted_agent_environment_file(self):
        result = self.verify_fast_agent_unit(self.config, quoted_environment=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("EnvironmentFile= path is not absolute, ignoring:", result.stderr)
        with self.assertRaises(AssertionError):
            self.assert_systemd_valid(result)

    def docker_fixture(self):
        payloads = {}
        for name in ("codew-api", "codew-frontend"):
            payloads[name] = [{"Id": "owned-" + name, "Config": {"Labels": {
                "com.docker.compose.service": name,
                "com.docker.compose.project": "synthetic-project",
                "com.docker.compose.project.working_dir": str(self.app),
                "com.docker.compose.project.config_files": str(self.app / "docker-compose.yml")}},
                "Mounts": [{"Type": "bind", "Source": str(self.app / "data"), "Destination": "/app/data"}]}]
            (self.root / (name + ".json")).write_text(json.dumps(payloads[name]))
        setup = r'''
docker() {
  printf 'docker %s\n' "$*" >> "$TRACE"
  case "$1" in
    context) echo default ;;
    ps) printf 'codew-api\ncodew-frontend\nforeign-zxy-panel-business\n' ;;
    inspect) python3 -c 'import pathlib,sys;print(pathlib.Path(sys.argv[1]).read_text())' "$LAB/$2.json" ;;
    compose)
      if [[ "$2" == version ]]; then echo synthetic-compose; return; fi
      python3 - "$LAB/compose-args.json" "$@" <<'PY_ARGS'
import json, os, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({
    "argv": sys.argv[2:],
    "remove_orphans": os.environ.get("COMPOSE_REMOVE_ORPHANS"),
    "profiles": os.environ.get("COMPOSE_PROFILES")}))
PY_ARGS
      ;;
    *) return 99 ;;
  esac
}
'''
        return payloads, setup

    def snapshot(self):
        return {str(p.relative_to(self.root)): (hashlib.sha256(p.read_bytes()).hexdigest(),
                p.stat().st_mtime_ns, p.stat().st_mode)
                for folder in (self.app, self.config) for p in folder.rglob("*") if p.is_file()}

    def shell(self, library, body, updates=None, setup=""):
        env = dict(self.env)
        env.update(updates or {})
        prefix = r'''
systemctl() {
  if [[ "$1" != show ]]; then printf 'systemctl %s\n' "$*" >> "$TRACE"; return; fi
  python3 - "$LAB" "$2" "$4" <<'PY_SHOW'
import json, shlex, sys
from pathlib import Path
root, unit, key = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
overrides = root / 'unit-overrides.json'
custom = json.loads(overrides.read_text()) if overrides.exists() else {}
if unit in custom and key in custom[unit]:
    print(custom[unit][key])
    raise SystemExit()
name = {'codew-api': 'api.service', 'codew-agent': 'agent.service',
        'xray': 'xray-base.service'}.get(unit, 'absent.service')
path = root / name
if key == 'LoadState':
    print('loaded' if path.exists() else 'not-found')
elif key == 'FragmentPath':
    print(str(path) if path.exists() else '')
elif key == 'DropInPaths':
    dropin = root / 'xray-dropin.conf'
    print(str(dropin) if unit == 'xray' and dropin.exists() else '')
elif path.exists():
    source = root / 'xray-dropin.conf' if unit == 'xray' else path
    values = {}
    for line in source.read_text().splitlines():
        if '=' in line:
            field, value = line.split('=', 1)
            values[field] = value
    if key == 'ExecStart':
        parts = shlex.split(values.get('ExecStart', ''))
        print('{ path=' + parts[0] + ' ; argv[]=' + ' '.join(parts) + ' ; ignore_errors=no ; }' if parts else '')
    elif key == 'EnvironmentFiles':
        print(' '.join(shlex.split(values.get('EnvironmentFile', ''))) + ' (ignore_errors=no)')
    else:
        print(' '.join(shlex.split(values.get(key, ''))))
else:
    print('')
PY_SHOW
}
docker() { printf 'docker %s\n' "$*" >> "$TRACE"; return 99; }
curl() { printf 'forbidden-curl\n' >> "$TRACE"; return 99; }
nginx() { printf 'forbidden-nginx\n' >> "$TRACE"; return 99; }
apt-get() { printf 'forbidden-apt\n' >> "$TRACE"; return 99; }
uname() { if [[ "$1" == -m ]]; then echo x86_64; else echo Linux; fi; }
'''
        script = prefix + '\nsource "' + str(self.libs[library]) + '"\n' + r'''
SRC_DIR="$LAB/source"
ROOT_DIR="$LAB/source"
API_UNIT_FILE="$LAB/api.service"
AGENT_UNIT_FILE="$LAB/agent.service"
XRAY_DROPIN="$LAB/xray-dropin.conf"
random_unused_port() { echo 42698; }
public_ip() { echo 127.0.0.1; }
''' + setup + "\n" + body
        result = subprocess.run(["bash", "-euc", script], env=env, capture_output=True, text=True)
        self.assertNotIn("command not found", result.stderr, "Fixture is missing a required existing command")
        self.assertNotIn("forbidden-", self.trace.read_text(), "Unexpected system/network operation")
        return result

    def ok(self, *args, **kwargs):
        result = self.shell(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def bad(self, *args, **kwargs):
        before = self.snapshot()
        result = self.shell(*args, **kwargs)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.snapshot(), before, "Rejected input changed protected files")
        return result

    def test_codew_legacy_directory_refused_without_writes(self):
        marker = self.app / "legacy-data"
        marker.write_text("synthetic legacy data", encoding="utf-8")
        result = self.bad("cli", 'LEGACY_PATHS=("$APP_DIR/legacy-data"); legacy_namespace_preflight')
        self.assertIn("legacy installation detected", result.stderr)
        self.assertEqual(self.trace.read_text(), "")

    def test_codew_dangling_legacy_symlink_is_refused(self):
        marker = self.app / "legacy-link"
        marker.symlink_to(self.app / "absent-target")
        result = self.bad("cli", 'LEGACY_PATHS=("$APP_DIR/legacy-link"); legacy_namespace_preflight')
        self.assertIn("legacy installation detected", result.stderr)
        self.assertEqual(os.readlink(marker), str(self.app / "absent-target"))
        self.assertEqual(self.trace.read_text(), "")

    def test_codew_legacy_services_and_unknown_states_are_refused(self):
        for unit in ("zxy-panel-api", "zxy-agent", "zxy-panel"):
            for state in ("loaded", "masked", ""):
                with self.subTest(unit=unit, state=state):
                    (self.root / "unit-overrides.json").write_text(json.dumps({unit: {"LoadState": state}}))
                    result = self.bad("cli", 'LEGACY_PATHS=("$LAB/absent"); legacy_namespace_preflight')
                    self.assertIn("legacy service detected or state is unknown", result.stderr)
                    self.assertEqual(self.trace.read_text(), "")

    def test_codew_legacy_inspection_failure_is_not_absence(self):
        result = self.bad("cli", 'LEGACY_PATHS=("$LAB/absent"); legacy_namespace_preflight',
                          setup='systemctl() { return 17; }')
        self.assertIn("cannot verify legacy service state", result.stderr)
        self.assertEqual(self.trace.read_text(), "")

    def test_codew_legacy_xray_config_is_not_taken_over(self):
        (self.root / "unit-overrides.json").write_text(json.dumps({"xray": {
            "ExecStart": "{ path=/usr/local/bin/xray ; argv[]=/usr/local/bin/xray run -config /etc/zxy-panel/xray/config.json ; }"}}))
        result = self.bad("cli", 'LEGACY_PATHS=("$LAB/absent"); legacy_namespace_preflight')
        self.assertIn("Xray belongs to a legacy installation", result.stderr)
        self.assertEqual(self.trace.read_text(), "")

    def test_codew_clean_namespace_passes_without_side_effects(self):
        before = self.snapshot()
        self.ok("cli", 'LEGACY_PATHS=("$LAB/absent"); legacy_namespace_preflight')
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.trace.read_text(), "")

    def test_codew_legacy_check_precedes_installer_mutations(self):
        source = (REPO / "deploy/install.sh").read_text(encoding="utf-8").split('main() {', 1)[1]
        self.assertLess(source.index('run_cli_function legacy_namespace_preflight'), source.index('install_base_deps'))
        agent = (REPO / "deploy/agent-install.sh").read_text(encoding="utf-8").split('main() {', 1)[1]
        self.assertLess(agent.index('legacy_namespace_preflight'), agent.index('preflight_agent'))
        uninstall = (REPO / "deploy/uninstall.sh").read_text(encoding="utf-8")
        self.assertLess(uninstall.index('legacy_namespace_preflight'), uninstall.index('systemctl list-unit-files'))

    def test_codew_administrator_disabled_bbr_is_untouched(self):
        marker = self.config / "bbr.disabled"
        marker.write_text("", encoding="utf-8")
        config = self.config / "bbr.conf"
        config.write_text("synthetic retained BBR configuration\n", encoding="utf-8")
        before = self.snapshot()
        setup = r'''
id() { printf '0\n'; }
sysctl() {
  if [[ "$1" == --system ]]; then printf 'forbidden-sysctl\n' >> "$TRACE"; return 99; fi
  case "$2" in
    net.ipv4.tcp_congestion_control) echo cubic ;;
    net.core.default_qdisc) echo fq ;;
    net.ipv4.tcp_available_congestion_control) echo 'cubic bbr' ;;
    *) return 99 ;;
  esac
}
modprobe() { printf 'forbidden-modprobe\n' >> "$TRACE"; return 99; }
export -f id sysctl modprobe
'''
        command = 'CODEW_BBR_AUTO_ENABLE=true CODEW_BBR_DISABLED_MARKER="$CONFIG_DIR/bbr.disabled" CODEW_BBR_CONF="$CONFIG_DIR/bbr.conf" bash ' + shlex.quote(str(REPO / 'scripts/codew-netopt')) + ' --json enable-bbr'
        result = self.ok("install", command, setup=setup)
        self.assertFalse(json.loads(result.stdout)["enabled"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.trace.read_text(), "")

    def check_default_bbr(self, payload, expected, diagnostic="", exit_code=0):
        before = self.snapshot()
        trace = self.trace.read_text()
        result = self.ok("install", 'enable_default_bbr; echo "install continues"',
                         updates={"BBR_TEST_OUTPUT": payload, "BBR_TEST_DIAGNOSTIC": diagnostic,
                                  "BBR_TEST_EXIT": str(exit_code)},
                         setup=r'''
codew-netopt() {
  printf 'codew-netopt %s %s\n' "$CODEW_BBR_AUTO_ENABLE" "$*" >> "$TRACE"
  printf '%s\n' "$BBR_TEST_OUTPUT"
  if [[ -n "$BBR_TEST_DIAGNOSTIC" ]]; then printf '%s\n' "$BBR_TEST_DIAGNOSTIC" >&2; fi
  return "$BBR_TEST_EXIT"
}
''')
        self.assertEqual(result.stdout.splitlines()[-2:], [expected, "install continues"])
        self.assertIn(payload + "\n", result.stdout)
        self.assertEqual(result.stderr, diagnostic + "\n" if diagnostic else "")
        self.assertEqual(self.trace.read_text(), trace + "codew-netopt true --json enable-bbr\n")
        self.assertEqual(self.snapshot(), before)

    def test_codew_default_bbr_reports_enabled_json(self):
        for payload, diagnostic in (
            ('{"supported":true,"enabled":true}', ""),
            ('{"supported": true, "enabled": true}', "synthetic helper diagnostic"),
        ):
            with self.subTest(payload=payload):
                self.check_default_bbr(payload, "BBR network optimization enabled.", diagnostic)

    def test_codew_default_bbr_reports_disabled_or_unsupported_json(self):
        for payload in (
            '{"supported":true,"enabled":false}',
            '{"supported":false,"enabled":false}',
            '{"supported":true,"enabled":false,"message":"BBR remains disabled by the administrator"}',
        ):
            with self.subTest(payload=payload):
                self.check_default_bbr(payload,
                                       "BBR is unsupported or remains disabled; panel installation continues normally.")

    def test_codew_default_bbr_reports_unverified_status(self):
        for payload in (
            '{ "enabled": true', '{}', '[]', '{"enabled":"true"}',
            '{"enabled":1}', '{"enabled":null}', "",
        ):
            with self.subTest(payload=payload):
                self.check_default_bbr(payload, "BBR status could not be verified; panel installation continues normally.")

    def test_codew_default_bbr_reports_helper_failure_despite_enabled_json(self):
        self.check_default_bbr('{"enabled":true}',
                               "BBR enable attempt failed; panel installation continues normally.",
                               diagnostic="synthetic enable failure", exit_code=1)

    def test_codew_default_bbr_skips_when_disabled_or_missing_helper(self):
        before = self.snapshot()
        command = 'enable_default_bbr; echo "install continues"'
        disabled = self.ok("install", command, updates={"CODEW_BBR_AUTO_ENABLE": "false"}, setup=r'''
codew-netopt() { printf 'forbidden-codew-netopt\n' >> "$TRACE"; return 99; }
''')
        self.assertEqual(disabled.stdout.splitlines(),
                         ["BBR auto-enable is disabled by CODEW_BBR_AUTO_ENABLE.", "install continues"])
        missing = self.ok("install", command)
        self.assertEqual(missing.stdout.splitlines(),
                         ["BBR helper is unavailable; skip without affecting panel installation.", "install continues"])
        self.assertEqual(self.trace.read_text(), "")
        self.assertEqual(self.snapshot(), before)

    def test_codew_backup_format_matches_fresh_install_validator(self):
        cli = (REPO / "scripts/codew").read_text(encoding="utf-8")
        installer = (REPO / "deploy/install.sh").read_text(encoding="utf-8")
        self.assertIn("format='codew-config-data-v1'", cli)
        self.assertIn("'codew-config-data-v1', mode, app, config, db", cli)
        self.assertIn("meta.get('format') != 'codew-config-data-v1'", installer)
        self.assertNotIn("zxy-panel-config-data-v1", cli + installer)

    def test_codew_installed_api_address_is_loopback(self):
        self.ok("install", 'INSTALL_MODE=fast; resolve_existing_config; write_env; [[ "$(env_file_value CODEW_API_ADDR)" == 127.0.0.1:9088 ]]')
        self.assertEqual(self.trace.read_text(), "")

    def test_existing_env_beats_script_defaults(self):
        self.ok("install", 'INSTALL_MODE=fast; resolve_existing_config; [[ "$API_PORT" == 9088 && "$WEB_PORT" == 9173 && "$JWT_SECRET" == synthetic-jwt && "$WEB_BASE_PATH" == existingbase ]]')

    def test_real_explicit_input_beats_existing(self):
        self.ok("install", 'preflight_inputs; INSTALL_MODE=fast; resolve_existing_config; [[ "$API_PORT" == 10088 && "$ADMIN_USERNAME" == explicit-user ]]',
                updates={"API_PORT": "10088", "CODEW_ADMIN_USERNAME": "explicit-user"})

    def test_empty_and_invalid_explicit_values_rejected(self):
        for key, value in (("API_PORT", ""), ("WEB_PORT", "0"), ("API_PORT", "65536"),
                           ("PANEL_PORT", "bad"), ("WEB_BASE_PATH", "a/../b"), ("AUTO_AGENT", "yes"),
                           ("APP_DIR", ""), ("CODEW_ADMIN_PASSWORD", "")):
            with self.subTest(key=key, value=value):
                self.bad("install", "preflight_inputs", updates={key: value})

    def test_duplicate_env_rejected_without_mutation(self):
        self.env_file("API_PORT=10088\n")
        self.bad("install", "INSTALL_MODE=fast; resolve_existing_config")

    def test_invalid_existing_port_is_not_defaulted(self):
        self.env_file()
        p = self.app / ".env"
        p.write_text(p.read_text().replace("API_PORT=9088", "API_PORT=broken"))
        self.bad("install", "INSTALL_MODE=fast; resolve_existing_config")

    def test_fast_external_db_pointer_preserved(self):
        p = self.app / ".env"
        p.write_text(p.read_text().replace(str(self.app / "data/codew.json"), str(self.root / "external/panel.json")))
        self.ok("install", 'INSTALL_MODE=fast; resolve_existing_config; [[ "$DB_PATH" == "$LAB/external/panel.json" ]]')
        self.bad("install", "INSTALL_MODE=docker; resolve_existing_config")

    def test_cross_mode_rejected_even_when_fresh(self):
        self.info("docker")
        self.fast_assets()
        for fresh in ("false", "true"):
            with self.subTest(fresh=fresh):
                self.bad("install", "selected_install_mode", updates={"CODEW_INSTALL_MODE": "fast", "FRESH_INSTALL": fresh})

    def test_auto_preserves_existing_docker(self):
        self.info("docker")
        self.fast_assets()
        self.assertEqual(self.ok("install", "selected_install_mode").stdout.strip(), "docker")

    def test_auto_preserves_existing_fast(self):
        self.fast_assets()
        self.assertEqual(self.ok("install", "selected_install_mode").stdout.strip(), "fast")

    def test_invalid_and_missing_fast_assets_rejected(self):
        self.bad("install", "selected_install_mode", updates={"CODEW_INSTALL_MODE": "invalid"})
        self.bad("install", "selected_install_mode", updates={"CODEW_INSTALL_MODE": "fast"})

    def test_new_auto_asset_selection(self):
        (self.config / "panel.info").unlink()
        (self.app / ".env").unlink()
        self.assertEqual(self.ok("install", "selected_install_mode").stdout.strip(), "docker")
        self.fast_assets()
        self.assertEqual(self.ok("install", "selected_install_mode").stdout.strip(), "fast")

    def test_no_identity_inferred_from_unowned_api_unit(self):
        self.info("")
        self.api_unit(self.root / "foreign")
        self.bad("install", "selected_install_mode")

    def test_architecture_rejection_has_no_cleanup(self):
        self.bad("install", "preflight_inputs", setup="uname() { echo aarch64; }")
        self.assertEqual(self.trace.read_text(), "")

    def test_sync_keeps_config_logs_data_backups_and_custom_db(self):
        actual_rsync = shutil.which("rsync")
        self.assertIsNotNone(actual_rsync, "Required existing rsync for the real synchronization branch")
        for mode in ("fast", "docker"):
            for rsync in (True, False):
                with self.subTest(mode=mode, rsync=rsync):
                    link = self.bin / "rsync"
                    if link.exists(): link.unlink()
                    if rsync: link.symlink_to(actual_rsync)
                    for rel in ("logs/activity.log", "data/codew.json", "backups/old.tar.gz", "custom/db.json"):
                        p = self.app / rel
                        p.parent.mkdir(parents=True, exist_ok=True)
                        if not p.exists(): p.write_bytes(b"protected")
                    for rel in (".env", "logs/activity.log", "data/codew.json", "backups/old.tar.gz"):
                        p = self.source / rel
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_bytes(b"must-not-overwrite")
                    before = self.snapshot()
                    (self.source / "VERSION").write_text("synthetic-package")
                    self.ok("install", 'INSTALL_MODE=' + mode + '; DB_PATH="$APP_DIR/custom/db.json"; copy_package_files')
                    current = self.snapshot()
                    for rel, state in before.items(): self.assertEqual(current[rel], state)
                    self.assertEqual((self.app / "VERSION").read_text(), "synthetic-package")
                    (self.app / "VERSION").unlink()

    def fast_permission_dirs(self):
        paths = (".", "frontend", "frontend/dist", "frontend/dist/assets")
        for relative, mode in zip(paths, (0o711, 0o755, 0o751, 0o755)):
            for base, directory_mode in ((self.app, mode), (self.source, 0o700)):
                path = base / relative
                path.mkdir(exist_ok=True)
                path.chmod(directory_mode)
        return paths

    @staticmethod
    def permission_snapshot(base, paths):
        entries = ((relative, (base / relative).lstat()) for relative in paths)
        return {relative: (info.st_mode, info.st_uid, info.st_gid)
                for relative, info in entries}

    def test_upgrade_permissions_preserve_existing_dirs_and_private_files(self):
        paths = self.fast_permission_dirs()
        actual_rsync = shutil.which("rsync")
        self.assertIsNotNone(actual_rsync, "Required existing rsync for legacy upgrade fixture")
        (self.bin / "rsync").symlink_to(actual_rsync)
        private = (".env", "data/codew.json", "backups/pre-upgrade.tar.gz",
                   "logs/upgrade.log", "custom/external.json")
        for relative in private:
            for root, body in ((self.app, b"protected original"), (self.source, b"must not overwrite")):
                file = root / relative
                if file.parent != root:
                    file.parent.mkdir(mode=0o700, exist_ok=True)
                file.write_bytes(body)
                file.chmod(0o600)
        dirs_before = self.permission_snapshot(self.app, paths)
        private_paths = (*private, "data", "backups", "logs", "custom")
        private_attrs = self.permission_snapshot(self.app, private_paths)
        before = self.snapshot()
        (self.source / "frontend/dist/index.html").write_bytes(b"candidate homepage")
        self.ok("install", 'umask 077; INSTALL_MODE=fast; PREVIOUS_MODE=fast; '
                'DB_PATH="$APP_DIR/custom/external.json"; prepare_fast_upgrade_package_permissions; copy_package_files')
        self.assertEqual(self.permission_snapshot(self.app, paths), dirs_before)
        self.assertEqual(self.permission_snapshot(self.app, private_paths), private_attrs)
        self.assertEqual(self.permission_snapshot(self.source, paths), dirs_before)
        current = self.snapshot()
        for relative, metadata in before.items():
            self.assertEqual(current[relative], metadata)
        self.assertEqual((self.app / "frontend/dist/index.html").read_bytes(), b"candidate homepage")
        self.assertEqual(self.trace.read_text(), "")

    def test_upgrade_permissions_reject_missing_or_linked_paths_before_copying_modes(self):
        paths = self.fast_permission_dirs()
        old_layout = self.permission_snapshot(self.app, paths)
        source_parents = self.permission_snapshot(self.source, paths[:-1])
        asset_dir = self.source / paths[-1]
        asset_dir.rmdir()
        foreign = self.root / "foreign"
        foreign.mkdir(mode=0o700)
        command = 'INSTALL_MODE=fast; PREVIOUS_MODE=fast; prepare_fast_upgrade_package_permissions'
        self.assertIn("Cannot preserve existing fast panel directory permissions", self.bad("install", command).stderr)
        self.assertEqual(self.permission_snapshot(self.source, paths[:-1]), source_parents)
        asset_dir.symlink_to(foreign, target_is_directory=True)
        self.assertIn("expected an installer-owned directory, not a link", self.bad("install", command).stderr)
        self.assertEqual(self.permission_snapshot(self.source, paths[:-1]), source_parents)
        self.assertEqual(self.permission_snapshot(self.app, paths), old_layout)
        self.assertEqual(foreign.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.trace.read_text(), "")

    def test_upgrade_permissions_rejects_unsafe_old_mode_without_widening(self):
        paths = self.fast_permission_dirs()
        (self.app / paths[-1]).chmod(0o700)
        source_modes = self.permission_snapshot(self.source, paths)
        installed_modes = self.permission_snapshot(self.app, paths)
        result = self.bad("install", 'INSTALL_MODE=fast; PREVIOUS_MODE=fast; prepare_fast_upgrade_package_permissions')
        self.assertIn("existing mode is outside the standard static panel layout", result.stderr)
        self.assertEqual(self.permission_snapshot(self.source, paths), source_modes)
        self.assertEqual(self.permission_snapshot(self.app, paths), installed_modes)
        self.assertEqual(self.trace.read_text(), "")

    def test_upgrade_permissions_rejects_source_inside_installation(self):
        paths = self.fast_permission_dirs()
        installed_modes = self.permission_snapshot(self.app, paths)
        result = self.bad("install", 'INSTALL_MODE=fast; PREVIOUS_MODE=fast; SRC_DIR="$APP_DIR/frontend"; '
                          'prepare_fast_upgrade_package_permissions')
        self.assertIn("package and installation paths overlap", result.stderr)
        self.assertEqual(self.permission_snapshot(self.app, paths), installed_modes)

    def test_upgrade_permissions_skips_fresh_and_docker_paths(self):
        source = self.permission_snapshot(self.source, (".",))
        for context in ("INSTALL_MODE=fast; PREVIOUS_MODE=;",
                        "INSTALL_MODE=docker; PREVIOUS_MODE=docker;",
                        "INSTALL_MODE=fast; PREVIOUS_MODE=fast; FRESH_INSTALL=true;"):
            with self.subTest(context=context):
                self.ok("install", context + ' prepare_fast_upgrade_package_permissions')
                self.assertEqual(self.permission_snapshot(self.source, (".",)), source)
        self.assertEqual(self.trace.read_text(), "")

    def test_upgrade_permissions_precedes_backup_and_stopping_runtime(self):
        main = self.libs["install"].read_text(encoding="utf-8").split("\nmain() {", 1)[1]
        position = main.index("\n  prepare_fast_upgrade_package_permissions\n")
        self.assertLess(main.index("\n  preflight_host_nginx\n"), position)
        for action in ("installer_backup_existing", "cleanup_old_runtime", "copy_package_files"):
            self.assertLess(position, main.index(f"\n  {action}\n"))

    def check_frontend(self, routes, expected_requests, error=None, doctor_exit=0):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                status, media, body = routes.get(self.path, (404, "text/html", b"<html>Missing</html>"))
                self.send_response(status)
                self.send_header("Content-Type", media)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        before = self.snapshot()
        trace = self.trace.read_text()
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            worker.start()
            try:
                result = self.shell("install", 'post_install_self_check; echo "installer would report success"',
                                    updates={"PANEL_PORT": str(server.server_port), "WEB_BASE_PATH": "fixturebase",
                                             "DOCTOR_EXIT": str(doctor_exit)}, setup=r'''
codew() {
  [[ "$#" -eq 1 && "$1" == doctor ]] || return 99
  printf 'doctor\n' >> "$TRACE"
  return "$DOCTOR_EXIT"
}
run_cli_function() {
  [[ "$#" -eq 1 && "$1" == report_runtime_state ]] || return 99
  printf 'report_runtime_state\n' >> "$TRACE"
}
''')
            finally:
                server.shutdown()
                worker.join()

        self.assertEqual(requests, expected_requests)
        self.assertEqual(self.snapshot(), before)
        if error is None and not doctor_exit:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("installer would report success", result.stdout)
            self.assertEqual(self.trace.read_text(), trace + "doctor\n")
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("installer would report success", result.stdout)
            if error is not None:
                self.assertIn("ERROR: Panel frontend check failed: " + error, result.stderr)
            self.assertEqual(self.trace.read_text(), trace + "doctor\nreport_runtime_state\n")

    @staticmethod
    def frontend_routes(asset_base="/assets/"):
        js, css = asset_base + "main.js", asset_base + "main.css"
        html = f'<html><script src="{js}"></script><link rel="stylesheet" href="{css}"></html>'
        return {"/fixturebase/": (200, "text/html; charset=utf-8", html.encode("utf-8")),
                js: (200, "application/javascript", b"const ready = true;"),
                css: (200, "text/css", b"body { display: block; }")}

    def test_frontend_accepts_root_and_prefixed_assets(self):
        for base in ("/assets/", "/fixturebase/assets/"):
            with self.subTest(base=base):
                routes = self.frontend_routes(base)
                self.check_frontend(routes, list(routes))

    def test_frontend_rejects_homepage_404_despite_healthy_api(self):
        self.check_frontend({}, ["/fixturebase/"], "panel homepage returned HTTP 404")

    def test_frontend_rejects_missing_assets(self):
        for path, label in (("/assets/main.js", "JavaScript"), ("/assets/main.css", "CSS")):
            with self.subTest(path=path):
                routes = self.frontend_routes()
                expected = list(routes)[:list(routes).index(path) + 1]
                del routes[path]
                self.check_frontend(routes, expected, f"{label} asset returned HTTP 404")

    def test_frontend_rejects_html_instead_of_assets(self):
        for path, label, media in (("/assets/main.js", "JavaScript", "application/javascript"),
                                   ("/assets/main.css", "CSS", "text/css")):
            for actual_type, reason in (("text/html", "returned an unexpected content type"),
                                        (media, "is empty or contains HTML")):
                with self.subTest(path=path, media=actual_type):
                    routes = self.frontend_routes()
                    routes[path] = (200, actual_type, b"\xef\xbb\xbf \n<!doctype html><html></html>")
                    expected = list(routes)[:list(routes).index(path) + 1]
                    self.check_frontend(routes, expected, f"{label} asset {reason}")

    def test_frontend_rejects_html_without_bundles(self):
        self.check_frontend({"/fixturebase/": (200, "text/html", b"<html>Another site</html>")},
                            ["/fixturebase/"], "panel homepage does not reference both JavaScript and CSS")

    def test_frontend_does_not_fetch_external_asset_references(self):
        routes = self.frontend_routes()
        status, media, html = routes["/fixturebase/"]
        routes["/fixturebase/"] = (status, media, html.replace(b"/assets/main.js", b"https://ignored.invalid/main.js"))
        self.check_frontend(routes, ["/fixturebase/"], "JavaScript reference is not a local panel asset")

    def test_frontend_preserves_doctor_failure(self):
        self.check_frontend(self.frontend_routes(), [], doctor_exit=1)

    def test_atomic_env_write_keeps_extensions_and_round_trips_quotes(self):
        self.ok("install", 'INSTALL_MODE=fast; resolve_existing_config; ADMIN_PASSWORD="$SPECIAL"; write_env; [[ "$(env_file_value CODEW_ADMIN_PASSWORD)" == "$SPECIAL" ]]',
                updates={"SPECIAL": "synthetic's $literal \\ path"})
        self.assertIn("EXTENSION=keep-me", (self.app / ".env").read_text())
        self.assertEqual((self.app / ".env").stat().st_mode & 0o777, 0o600)

    def test_env_replace_failure_preserves_full_snapshot(self):
        hook = self.root / "fault-hook"
        hook.mkdir()
        (hook / "sitecustomize.py").write_text(
            "import os\n_original=os.replace\n"
            "def _replace(src,dst,*a,**kw):\n"
            "    if str(dst)==os.environ.get('FAIL_TARGET'): raise OSError('synthetic injected failure')\n"
            "    return _original(src,dst,*a,**kw)\nos.replace=_replace\n")
        self.bad("install", "INSTALL_MODE=fast; resolve_existing_config; write_env",
                 updates={"PYTHONPATH": str(hook), "FAIL_TARGET": str(self.app / ".env")})
        self.assertEqual(list(self.app.glob("tmp*")), [])

    def test_unowned_unit_blocks_before_stop(self):
        self.api_unit(self.root / "foreign")
        self.bad("install", "INSTALL_MODE=fast; AUTO_AGENT=false; preflight_runtime_ownership")
        self.assertEqual(self.trace.read_text(), "")

    def test_auto_agent_false_never_stops_existing_agent(self):
        self.api_unit()
        self.agent_file()
        self.agent_unit()
        self.ok("install", "INSTALL_MODE=fast; AUTO_AGENT=false; cleanup_old_runtime")
        self.assertIn("systemctl stop codew-api", self.trace.read_text())
        self.assertNotIn("codew-agent", self.trace.read_text())
        self.assertNotIn("docker", self.trace.read_text())

    def test_owned_docker_only_no_name_substring_cleanup(self):
        self.info("docker")
        payloads = {}
        for name in ("codew-api", "codew-frontend"):
            payloads[name] = [{"Id": "owned-" + name, "Config": {"Labels": {
                "com.docker.compose.service": name,
                "com.docker.compose.project": "synthetic-project",
                "com.docker.compose.project.working_dir": str(self.app),
                "com.docker.compose.project.config_files": str(self.app / "docker-compose.yml")}},
                "Mounts": [{"Type": "bind", "Source": str(self.app / "data"), "Destination": "/app/data"}]}]
            (self.root / (name + ".json")).write_text(json.dumps(payloads[name]))
        setup = r'''
docker() {
  printf 'docker %s\n' "$*" >> "$TRACE"
  case "$1" in
    context) echo default ;;
    ps) printf 'codew-api\ncodew-frontend\nforeign-zxy-panel-business\n' ;;
    inspect) python3 -c 'import pathlib,sys;print(pathlib.Path(sys.argv[1]).read_text())' "$LAB/$2.json" ;;
    stop) [[ "$2" == owned-codew-api && "$3" == owned-codew-frontend ]] ;;
    *) return 99 ;;
  esac
}
'''
        self.ok("install", "INSTALL_MODE=docker; AUTO_AGENT=false; inspect_owned_containers; cleanup_old_runtime", setup=setup)
        trace = self.trace.read_text()
        self.assertNotIn(" rm ", trace)
        self.assertNotIn("foreign-zxy-panel-business", trace)
        labels = payloads["codew-api"][0]["Config"]["Labels"]
        for key in list(labels):
            with self.subTest(missing_label=key):
                altered = json.loads(json.dumps(payloads["codew-api"]))
                del altered[0]["Config"]["Labels"][key]
                (self.root / "codew-api.json").write_text(json.dumps(altered))
                self.trace.write_text("")
                self.bad("install", "inspect_owned_containers", setup=setup)
                self.assertNotIn("docker stop", self.trace.read_text())

    def test_agent_preserves_identity_interval_apply_and_extension(self):
        self.agent_file()
        self.ok("agent", 'INSTALL_XRAY=false; SETUP_XRAY_SERVICE=false; resolve_agent_config; [[ "$SERVER_ID" == srv-synthetic && "$AGENT_TOKEN" == synthetic-agent-token && "$AGENT_INTERVAL" == 67 && "$APPLY_CONFIG" == false ]]; write_agent_env')
        content = (self.config / "agent.env").read_text()
        self.assertIn("EXTRA_AGENT=retained", content)
        self.assertIn("CODEW_AGENT_INTERVAL_SECONDS=67", content)
        self.assertEqual((self.config / "agent.env").stat().st_mode & 0o777, 0o600)

    def test_agent_explicit_interval_beats_valid_old_config(self):
        self.agent_file()
        self.ok("agent", 'resolve_agent_config; [[ "$AGENT_INTERVAL" == 81 && "$APPLY_CONFIG" == false ]]',
                updates={"CODEW_AGENT_INTERVAL_SECONDS": "81", "APPLY_CONFIG": "false"})

    def test_agent_invalid_interval_and_identity_change_rejected(self):
        self.agent_file()
        self.bad("agent", "resolve_agent_config", updates={"CODEW_AGENT_INTERVAL_SECONDS": "0"})
        self.bad("agent", "resolve_agent_config", updates={"SERVER_ID": "srv-other"})

    def test_agent_identity_consistency_uses_exact_id_and_token(self):
        self.agent_file()
        database = self.app / "data/codew.json"
        database.parent.mkdir(exist_ok=True)
        database.write_text(json.dumps({"servers": {"srv-synthetic": {"id": "srv-synthetic", "agent_token": "synthetic-agent-token"}}}))
        self.ok("agent", "resolve_agent_config")
        database.write_text(json.dumps({"servers": {"srv-synthetic": {"id": "srv-other", "agent_token": "synthetic-agent-token"}}}))
        self.bad("agent", "resolve_agent_config")

    def test_foreign_xray_refused_and_status_only_is_allowed(self):
        self.agent_file()
        xray = self.bin / "xray"
        xray.write_text("#!/usr/bin/env bash\nexit 99\n")
        xray.chmod(0o755)
        self.bad("agent", "preflight_agent")
        self.ok("agent", "preflight_agent", updates={"SETUP_XRAY_SERVICE": "false", "APPLY_CONFIG": "false"})
        self.bad("agent", "preflight_agent", updates={"SETUP_XRAY_SERVICE": "false", "APPLY_CONFIG": "false", "CODEW_FORCE_INSTALL_XRAY": "true"})

    def test_legacy_managed_xray_requires_agent_linked_configuration(self):
        self.agent_file()
        self.agent_unit()
        (self.root / "xray-base.service").write_text("[Service]\n")
        xray = self.bin / "xray"
        xray.write_text("#!/usr/bin/env bash\nexit 99\n")
        xray.chmod(0o755)
        dropin = self.root / "xray-dropin.conf"
        dropin.write_text("[Service]\nUser=root\nGroup=root\nExecStart=\nExecStart=" + str(xray) +
                         " run -config " + str(self.config / "xray/config.json") + "\n")
        self.ok("agent", "preflight_agent")
        dropin.write_text(dropin.read_text().replace("xray/config.json", "foreign/config.json"))
        self.bad("agent", "preflight_agent")

    def managed_xray_with_stock_dropin(self):
        self.agent_file()
        self.agent_unit()
        (self.root / "xray-base.service").write_text("[Service]\n")
        binary = self.bin / "xray"
        binary.write_text("#!/usr/bin/env bash\nexit 99\n")
        binary.chmod(0o755)
        panel = self.root / "xray-dropin.conf"
        panel.write_text('[Service]\nUser=root\nGroup=root\nExecStart=\nExecStart="' + str(binary) +
                         '" run -config "' + str(self.config / "xray/config.json") + '"\n')
        stock = self.root / "10-donot_touch_single_conf.conf"
        stock.write_text('# Official single-config default\n[Service]\nExecStart=\nExecStart=' +
                         str(binary) + ' run -config /usr/local/etc/xray/config.json\n')
        overrides = {"xray": {"DropInPaths": str(stock) + " " + str(panel)}}
        (self.root / "unit-overrides.json").write_text(json.dumps(overrides))
        return stock, panel, overrides

    def test_managed_xray_official_single_config_pair_is_owned(self):
        self.managed_xray_with_stock_dropin()
        before = self.snapshot()
        self.ok("agent", "preflight_agent")
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.trace.read_text(), "")

    def test_managed_xray_unknown_dropin_or_wrong_order_is_refused(self):
        stock, panel, overrides = self.managed_xray_with_stock_dropin()
        for paths in (str(stock) + " " + str(panel) + " " + str(self.root / "custom.conf"),
                      str(panel) + " " + str(stock), str(stock), str(panel) + " " + str(panel)):
            with self.subTest(paths=paths):
                overrides["xray"]["DropInPaths"] = paths
                (self.root / "unit-overrides.json").write_text(json.dumps(overrides))
                before = self.snapshot()
                self.bad("agent", "preflight_agent")
                self.assertEqual(before, self.snapshot())
        self.assertEqual(self.trace.read_text(), "")

    def test_managed_xray_stock_full_content_is_validated(self):
        stock, panel, _ = self.managed_xray_with_stock_dropin()
        original = stock.read_text()
        for text in (original + "Environment=UNTRUSTED=1\n", original + "[Unit]\nDescription=foreign\n",
                     original.replace('/usr/local/etc/xray/config.json', '/foreign/config.json'),
                     original.replace(' run -config ', ' run -confdir '),
                     original + "ExecStartPost=/bin/true\n", original.replace('ExecStart=\n', ''),
                     original.replace(str(self.bin / 'xray'), '/foreign/xray'),
                     original + "invalid directive\n"):
            with self.subTest(text=text):
                stock.write_text(text)
                before = self.snapshot()
                self.bad("agent", "preflight_agent")
                self.assertEqual(before, self.snapshot())
        stock.write_text(original)
        panel.write_text(panel.read_text() + 'Environment=UNTRUSTED=1\n')
        self.bad("agent", "preflight_agent")
        self.assertEqual(self.trace.read_text(), "")

    def test_managed_xray_pair_effective_command_and_agent_link_are_required(self):
        _, _, overrides = self.managed_xray_with_stock_dropin()
        for key, value in (("ExecStart", "{ path=/foreign/xray ; argv[]=/foreign/xray run ; }"),
                           ("User", "nobody"), ("Group", "nogroup"), ("LoadState", "masked")):
            with self.subTest(key=key):
                overrides["xray"][key] = value
                (self.root / "unit-overrides.json").write_text(json.dumps(overrides))
                self.bad("agent", "preflight_agent")
                del overrides["xray"][key]
        (self.root / "unit-overrides.json").write_text(json.dumps(overrides))
        env = self.config / "agent.env"
        env.write_text(env.read_text().replace('xray/config.json', 'foreign/config.json'))
        self.bad("agent", "preflight_agent")
        self.assertEqual(self.trace.read_text(), "")

    def test_managed_xray_symlink_dropins_are_refused(self):
        stock, panel, _ = self.managed_xray_with_stock_dropin()
        for path in (stock, panel):
            with self.subTest(path=path.name):
                text = path.read_text()
                target = self.root / (path.name + '.target')
                target.write_text(text)
                path.unlink()
                path.symlink_to(target)
                self.bad("agent", "preflight_agent")
                path.unlink()
                path.write_text(text)
        self.assertEqual(self.trace.read_text(), "")

    def test_cli_declared_docker_is_not_overridden_by_stale_unit(self):
        self.info("docker")
        self.api_unit()
        self.assertEqual(self.ok("cli", "install_mode").stdout.strip(), "docker")
        self.assertEqual(self.trace.read_text(), "")

    def test_cli_unknown_mode_is_not_guessed(self):
        self.info("")
        self.bad("cli", "install_mode")

    def test_no_default_nginx_cleanup_remains(self):
        text = (REPO / "deploy/install.sh").read_text()
        self.assertNotIn("disable_default_nginx_sites", text)
        self.assertNotIn('name=zxy-panel', text)
        self.assertNotIn("docker rm -f", text)

    def test_empty_existing_values_are_not_missing_defaults(self):
        for key in ("API_PORT", "WEB_PORT", "CODEW_DB_PATH", "CODEW_JWT_SECRET",
                    "CODEW_ADMIN_PASSWORD"):
            with self.subTest(key=key):
                self.env_file()
                p = self.app / ".env"
                lines = [key + "=" if line.startswith(key + "=") else line
                         for line in p.read_text().splitlines()]
                p.write_text("\n".join(lines) + "\n")
                self.bad("install", "INSTALL_MODE=fast; resolve_existing_config")
        self.env_file()
        for key in ("CODEW_APPLY_CONFIG", "CODEW_AGENT_INTERVAL_SECONDS", "CODEW_SERVER_ID"):
            with self.subTest(key=key):
                self.agent_file()
                p = self.config / "agent.env"
                p.write_text("\n".join(key + "=" if line.startswith(key + "=") else line
                                       for line in p.read_text().splitlines()) + "\n")
                self.bad("agent", "resolve_agent_config")

    def test_systemd_unquoted_paths_decode_before_rewrite(self):
        path = str(self.root / "external panel/store.json")
        self.env_file()
        p = self.app / ".env"
        p.write_text(p.read_text().replace(str(self.app / "data/codew.json"),
                                          path.replace(" ", "\\ ")))
        self.ok("install", 'INSTALL_MODE=fast; resolve_existing_config; [[ "$DB_PATH" == "$EXPECTED" ]]; write_env; [[ "$(env_file_value CODEW_DB_PATH)" == "$EXPECTED" ]]',
                updates={"EXPECTED": path})
        self.agent_file()
        p = self.config / "agent.env"
        p.write_text(p.read_text().replace(str(self.config / "xray/config.json"),
                                          str(self.config / "xray folder/config.json").replace(" ", "\\ ")))
        self.ok("agent", 'resolve_agent_config; [[ "$XRAY_CONFIG" == "$CONFIG_DIR/xray folder/config.json" ]]; write_agent_env; [[ "$(agent_env_value CODEW_XRAY_CONFIG)" == "$XRAY_CONFIG" ]]',
                updates={"CODEW_DB_PATH": str(self.app / "data/codew.json")})

    def test_docker_unquoted_backslash_is_literal_not_systemd_escape(self):
        self.env_file("EXTENSION_PATH=/srv/panel\\ data/store.json\n")
        self.ok("install", 'INSTALL_MODE=docker; [[ "$(env_file_value EXTENSION_PATH)" == "$EXPECTED" ]]',
                updates={"EXPECTED": "/srv/panel\\ data/store.json"})
        self.env_file("EXTENSION_VALUE=${UNDEFINED_ENVIRONMENT}\n")
        self.ok("install", 'INSTALL_MODE=docker; [[ "$(env_file_value EXTENSION_VALUE)" == "" ]]')

    def test_docker_supported_interpolation_uses_prior_values_and_real_input(self):
        self.env_file("PANEL_HINT=19088\n")
        p = self.app / ".env"
        p.write_text(p.read_text().replace("API_PORT=9088", "API_PORT=${PORT_INPUT:-10088}"))
        self.ok("install", 'INSTALL_MODE=docker; resolve_existing_config; [[ "$API_PORT" == 10088 ]]')
        self.ok("install", 'INSTALL_MODE=docker; resolve_existing_config; [[ "$API_PORT" == 19088 ]]',
                updates={"PORT_INPUT": "19088"})

    def test_explicit_agent_identity_requires_both_fields_before_stop(self):
        for inputs in ({"CODEW_SERVER_ID": "srv-only"}, {"CODEW_AGENT_TOKEN": "synthetic-only"},
                       {"SERVER_ID": "", "AGENT_TOKEN": "synthetic-token"}):
            with self.subTest(inputs=list(inputs)):
                self.bad("install", "AUTO_AGENT=true; INSTALL_MODE=fast; preflight_runtime_ownership", updates=inputs)
                self.assertEqual(self.trace.read_text(), "")

    def test_environment_symlink_rejected_before_any_stop(self):
        real = self.root / "actual.env"
        p = self.app / ".env"
        p.rename(real)
        p.symlink_to(real)
        before = (real.read_bytes(), real.stat().st_mtime_ns)
        self.bad("install", "INSTALL_MODE=fast; resolve_existing_config; cleanup_old_runtime")
        self.assertEqual((real.read_bytes(), real.stat().st_mtime_ns), before)
        self.assertNotIn("systemctl", self.trace.read_text())

    def test_old_agent_missing_database_is_not_silently_accepted(self):
        self.agent_file()
        (self.app / "data/codew.json").unlink()
        self.bad("agent", "resolve_agent_config")

    def test_parent_forwards_resolved_database_to_preflight(self):
        script = self.source / "deploy/agent-install.sh"
        script.parent.mkdir()
        script.write_text('#!/usr/bin/env bash\n[[ "$1" == --preflight && "$CODEW_DB_PATH" == "$LAB/external/panel.json" ]]\n')
        self.ok("install", 'INSTALL_MODE=fast; AUTO_AGENT=true; DB_PATH="$LAB/external/panel.json"; preflight_runtime_ownership')
        self.assertNotIn(" stop ", self.trace.read_text())

    def test_first_agent_aliases_and_generic_priority(self):
        script = self.app / "deploy/agent-install.sh"
        script.parent.mkdir()
        script.write_text('#!/usr/bin/env bash\n[[ "$SERVER_ID" == "$EXPECT_ID" && "$AGENT_TOKEN" == "$EXPECT_TOKEN" && "${PANEL_BASE-${CODEW_PANEL_BASE-}}" == "$EXPECT_BASE" ]]\n')
        aliases = {"CODEW_SERVER_ID": "srv-alias", "CODEW_AGENT_TOKEN": "synthetic-alias",
                   "CODEW_PANEL_BASE": "http://127.0.0.1:19388",
                   "EXPECT_ID": "srv-alias", "EXPECT_TOKEN": "synthetic-alias",
                   "EXPECT_BASE": "http://127.0.0.1:19388"}
        self.ok("install", 'AUTO_AGENT=true; API_PORT=9088; DB_PATH="$APP_DIR/data/codew.json"; install_local_agent',
                updates=aliases)
        self.ok("install", 'AUTO_AGENT=true; API_PORT=9088; DB_PATH="$APP_DIR/data/codew.json"; install_local_agent',
                updates=dict(aliases, SERVER_ID="srv-generic", AGENT_TOKEN="synthetic-generic",
                             PANEL_BASE="http://127.0.0.1:19488", EXPECT_ID="srv-generic",
                             EXPECT_TOKEN="synthetic-generic", EXPECT_BASE="http://127.0.0.1:19488"))

    def test_bundled_xray_install_failure_is_not_success_or_download(self):
        path = self.source / "bin/xray-linux-amd64"
        path.parent.mkdir()
        path.write_bytes(b"synthetic-binary")
        before = self.snapshot()
        result = self.shell("agent", "if install_local_xray_if_available; then exit 0; else exit $?; fi",
                            setup='install() { printf "install-failed\\n" >> "$TRACE"; return 73; }')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.trace.read_text(), "install-failed\n")
        self.assertEqual(self.snapshot(), before)

    def test_vendor_loaded_unit_without_our_file_is_refused(self):
        (self.root / "unit-overrides.json").write_text(json.dumps({
            "codew-api": {"LoadState": "loaded",
                              "FragmentPath": "/usr/lib/systemd/system/codew-api.service"}}))
        self.bad("install", "INSTALL_MODE=fast; AUTO_AGENT=false; preflight_runtime_ownership")
        self.assertEqual(self.trace.read_text(), "")

    def test_effective_unit_overrides_are_not_owned(self):
        self.api_unit()
        for field, value in (("FragmentPath", "/run/systemd/system/codew-api.service"),
                             ("DropInPaths", "/etc/systemd/system/codew-api.service.d/foreign.conf"),
                             ("EnvironmentFiles", "/foreign.env (ignore_errors=no)"),
                             ("WorkingDirectory", "/foreign-app"),
                             ("ExecStart", "{ path=/foreign-api ; argv[]=/foreign-api ; }")):
            with self.subTest(field=field):
                (self.root / "unit-overrides.json").write_text(json.dumps({"codew-api": {field: value}}))
                self.bad("install", "INSTALL_MODE=fast; AUTO_AGENT=false; preflight_runtime_ownership")
                self.assertEqual(self.trace.read_text(), "")

    def test_matching_unit_with_environment_override_is_refused(self):
        self.api_unit()
        p = self.root / "api.service"
        p.write_text(p.read_text() + "Environment=CODEW_DB_PATH=/foreign-data.json\n")
        self.bad("install", "INSTALL_MODE=fast; AUTO_AGENT=false; preflight_runtime_ownership")
        self.assertEqual(self.trace.read_text(), "")

    def test_systemd_inspection_failure_is_not_absence(self):
        self.bad("install", "INSTALL_MODE=fast; AUTO_AGENT=false; preflight_runtime_ownership",
                 setup="systemctl() { return 88; }")
        self.agent_file()
        self.bad("agent", "preflight_agent", setup="systemctl() { return 88; }")

    def test_agent_vendor_unit_is_not_overwritten(self):
        self.agent_file()
        (self.root / "unit-overrides.json").write_text(json.dumps({
            "codew-agent": {"LoadState": "loaded", "FragmentPath": "/usr/lib/systemd/system/codew-agent.service"}}))
        self.bad("agent", "preflight_agent")
        self.assertEqual(self.trace.read_text(), "")

    def test_agent_unit_additional_dropin_is_refused(self):
        self.agent_file()
        self.agent_unit()
        (self.root / "unit-overrides.json").write_text(json.dumps({
            "codew-agent": {"DropInPaths": "/run/systemd/system/codew-agent.service.d/override.conf"}}))
        self.bad("agent", "preflight_agent")
        self.assertEqual(self.trace.read_text(), "")

    def test_compose_execution_is_bound_to_verified_project_file_and_environment(self):
        self.info("docker")
        _, setup = self.docker_fixture()
        self.ok("install", "INSTALL_MODE=docker; inspect_owned_containers; COMPOSE='docker compose'; run_panel_compose up -d",
                setup=setup, updates={"COMPOSE_REMOVE_ORPHANS": "true", "COMPOSE_PROFILES": "foreign-profile"})
        args = json.loads((self.root / "compose-args.json").read_text())
        self.assertEqual(args["argv"], ["compose", "-p", "synthetic-project", "-f",
                         str(self.app / "docker-compose.yml"), "--project-directory", str(self.app),
                         "--env-file", str(self.app / ".env"), "up", "-d"])
        self.assertEqual(args["remove_orphans"], "false")
        self.assertEqual(args["profiles"], "")
        self.ok("cli", "run_panel_compose restart codew-api", setup=setup)
        args = json.loads((self.root / "compose-args.json").read_text())
        self.assertEqual(args["argv"][-2:], ["restart", "codew-api"])
        self.assertEqual(args["argv"][2:4], ["synthetic-project", "-f"])

    def test_conflicting_compose_file_or_project_never_executes_action(self):
        self.info("docker")
        _, setup = self.docker_fixture()
        for key, value in (("COMPOSE_FILE", "/foreign/docker-compose.yml"),
                           ("COMPOSE_PROJECT_NAME", "foreign-project"),
                           ("DOCKER_HOST", "tcp://127.0.0.1:12345"),
                           ("DOCKER_CONTEXT", "foreign-context")):
            with self.subTest(key=key, source="process"):
                for library, body in (("install", "INSTALL_MODE=docker; inspect_owned_containers"),
                                      ("cli", "run_panel_compose restart")):
                    self.trace.write_text("")
                    self.bad(library, body, setup=setup, updates={key: value})
                    self.assertNotIn("compose -p", self.trace.read_text())
                    self.assertNotIn("docker stop", self.trace.read_text())
            with self.subTest(key=key, source="old-env"):
                self.env_file(key + "=" + value + "\n")
                for library, body in (("install", "INSTALL_MODE=docker; inspect_owned_containers"),
                                      ("cli", "run_panel_compose restart")):
                    self.trace.write_text("")
                    self.bad(library, body, setup=setup)
                    self.assertNotIn("compose -p", self.trace.read_text())
                    self.assertNotIn("docker stop", self.trace.read_text())
                self.env_file()

    def test_two_container_projects_must_agree(self):
        self.info("docker")
        payloads, setup = self.docker_fixture()
        payloads["codew-frontend"][0]["Config"]["Labels"]["com.docker.compose.project"] = "foreign-project"
        (self.root / "codew-frontend.json").write_text(json.dumps(payloads["codew-frontend"]))
        self.bad("install", "INSTALL_MODE=docker; inspect_owned_containers", setup=setup)
        self.bad("cli", "run_panel_compose restart", setup=setup)
        self.assertNotIn("compose -p", self.trace.read_text())

    def test_remote_current_context_is_refused(self):
        self.info("docker")
        _, setup = self.docker_fixture()
        setup = 'docker() { if [[ "$1" == context ]]; then echo foreign-context; elif [[ "$1 $2" == "compose version" ]]; then printf "docker compose version\\n" >> "$TRACE"; echo synthetic-compose; else return 99; fi; }'
        self.bad("install", "INSTALL_MODE=docker; inspect_owned_containers", setup=setup)
        self.bad("cli", "run_panel_compose restart", setup=setup)
        self.assertEqual(self.trace.read_text(), "docker compose version\n")


    def test_xray_nonloaded_artifacts_are_preflighted(self):
        for state, artifact in (("masked", False), ("error", False), ("not-found", True)):
            with self.subTest(state=state):
                (self.root / "unit-overrides.json").write_text(json.dumps({"xray": {"LoadState": state}}))
                dropin = self.root / "xray-dropin.conf"
                if artifact:
                    dropin.write_text("[Service]\nExecStart=/foreign/xray\n")
                self.bad("agent", "preflight_agent")
                self.assertEqual(self.trace.read_text(), "")
                if artifact:
                    self.assertEqual(dropin.read_text(), "[Service]\nExecStart=/foreign/xray\n")
                    dropin.unlink()

    def test_agent_port_change_requires_matching_explicit_endpoint(self):
        self.agent_file()
        self.api_unit()
        self.agent_unit()
        script = self.source / "deploy/agent-install.sh"
        script.parent.mkdir()
        script.write_text('[[ "$1" == --preflight ]] || exit 77\nprintf "child-preflight\\n" >> "$TRACE"\n')
        for auto in ("true", "false"):
            for endpoint in (None, "http://127.0.0.1:9088", "http://foreign.invalid:10088"):
                with self.subTest(auto=auto, endpoint=endpoint):
                    inputs = {"API_PORT": "10088", "AUTO_AGENT": auto}
                    if endpoint is not None:
                        inputs["PANEL_BASE"] = endpoint
                    result = self.bad("install", "INSTALL_MODE=fast; resolve_existing_config; preflight_runtime_ownership", updates=inputs)
                    self.assertIn("API port change conflicts with the retained local Agent endpoint", result.stderr)
                    self.assertEqual(self.trace.read_text(), "")

    def test_matching_explicit_endpoint_preserves_identity(self):
        self.agent_file()
        self.api_unit()
        self.agent_unit()
        stub = self.source / "deploy/agent-install.sh"
        stub.parent.mkdir()
        stub.write_text('[[ "$1" == --preflight && "$PANEL_BASE" == http://127.0.0.1:10088 ]]\n')
        result = self.ok("install", "INSTALL_MODE=fast; resolve_existing_config; preflight_runtime_ownership",
                         updates={"API_PORT": "10088", "PANEL_BASE": "http://127.0.0.1:10088"})
        self.assertEqual(result.stderr, "")
        self.ok("agent", 'resolve_agent_config; [[ "$SERVER_ID" == srv-synthetic && "$AGENT_TOKEN" == synthetic-agent-token && "$PANEL_BASE" == http://127.0.0.1:10088 ]]',
                updates={"PANEL_BASE": "http://127.0.0.1:10088"})
        self.assertEqual(self.trace.read_text(), "")

    def test_fresh_retained_agent_identity_is_refused_before_cleanup(self):
        self.agent_file()
        self.api_unit()
        self.agent_unit()
        script = self.source / "deploy/agent-install.sh"
        script.parent.mkdir()
        script.write_text('[[ "$1" == --preflight ]] || exit 77\nprintf "child-preflight\\n" >> "$TRACE"\n')
        for auto in ("true", "false"):
            with self.subTest(auto=auto):
                result = self.bad("install", "INSTALL_MODE=fast; resolve_existing_config; preflight_runtime_ownership",
                                  updates={"FRESH_INSTALL": "true", "AUTO_AGENT": auto})
                self.assertIn("Fresh install cannot retain an existing Agent identity", result.stderr)
                self.assertEqual(self.trace.read_text(), "")

    def test_first_explicit_identity_checks_existing_database(self):
        data = self.app / "data/codew.json"
        data.parent.mkdir()
        data.write_text(json.dumps({"servers": {"srv-synthetic": {
            "id": "srv-synthetic", "agent_token": "synthetic-agent-token"}}}))
        for identity, token in (("wrong-id", "synthetic-agent-token"),
                                ("srv-synthetic", "wrong-token")):
            with self.subTest(identity=identity):
                self.bad("agent", "resolve_agent_config", updates={"SERVER_ID": identity, "AGENT_TOKEN": token})
                self.assertEqual(self.trace.read_text(), "")
        self.ok("agent", 'resolve_agent_config; [[ "$SERVER_ID" == srv-synthetic ]]',
                updates={"SERVER_ID": "srv-synthetic", "AGENT_TOKEN": "synthetic-agent-token"})
        self.bad("install", "INSTALL_MODE=fast; resolve_existing_config; preflight_runtime_ownership",
                 updates={"FRESH_INSTALL": "true", "SERVER_ID": "srv-synthetic", "AGENT_TOKEN": "synthetic-agent-token"})
        self.assertEqual(self.trace.read_text(), "")

    def test_explicit_empty_flags_and_local_values_are_not_defaulted(self):
        for key in ("INSTALL_XRAY", "SETUP_XRAY_SERVICE", "CODEW_FORCE_INSTALL_XRAY", "CODEW_SKIP_XRAY_INSTALL"):
            with self.subTest(key=key):
                self.bad("agent", "preflight_agent", updates={key: ""})
                self.assertEqual(self.trace.read_text(), "")
        for key in ("CODEW_LOCAL_SERVER_IP", "CODEW_LOCAL_SERVER_HOST", "CODEW_LOCAL_SERVER_NAME",
                    "CODEW_LOCAL_SERVER_REGION", "CODEW_LOCAL_SERVER_PROVIDER"):
            with self.subTest(key=key):
                self.bad("install", "preflight_inputs", updates={key: ""})
                self.assertEqual(self.trace.read_text(), "")

    def uninstall_body(self):
        text = (REPO / "scripts/codew").read_text()
        branch = text.split("\n  uninstall)\n", 1)[1].split("\n    ;;", 1)[0]
        return "uninstall_fixture() {\n" + branch + "\n}\nrm() { printf 'remove %s\\n' \"$*\" >> \"$TRACE\"; }\nuninstall_fixture"

    def test_fast_uninstall_never_selects_installed_compose(self):
        before = self.snapshot()
        self.ok("cli", self.uninstall_body(), setup='compose_cmd() { printf "unexpected-compose\\n" >> "$TRACE"; echo "docker compose"; }')
        self.assertNotIn("unexpected-compose", self.trace.read_text())
        self.assertNotIn("docker ", self.trace.read_text())
        self.assertIn("systemctl stop codew-api", self.trace.read_text())
        self.assertEqual(self.snapshot(), before)

    def test_docker_uninstall_checks_ownership_before_cleanup(self):
        self.info("docker")
        _, setup = self.docker_fixture()
        self.bad("cli", self.uninstall_body(), setup=setup, updates={"COMPOSE_FILE": "/foreign/compose.yml"})
        self.assertNotIn("systemctl stop", self.trace.read_text())
        self.assertNotIn("remove ", self.trace.read_text())
        self.trace.write_text("")
        self.ok("cli", self.uninstall_body(), setup=setup)
        trace = self.trace.read_text()
        self.assertNotIn("systemctl stop codew-api", trace)
        self.assertLess(trace.index("config --quiet"), trace.index(" down"))
        self.assertLess(trace.index(" down"), trace.index("systemctl stop codew-agent"))

    def test_unsupported_systemd_paths_reject_before_writes(self):
        for key in ("APP_DIR", "CONFIG_DIR"):
            for value in (str(self.root / "panel-%n"), str(self.root / r"panel\x2ddata"), ""):
                with self.subTest(key=key, value=value):
                    main = self.bad("install", "preflight_inputs", updates={key: value})
                    self.assertIn("Invalid explicit " + key, main.stderr)
                    agent = self.bad("agent", "preflight_agent", updates={key: value})
                    self.assertIn("unsupported " + key + " path", agent.stderr)
                    self.assertEqual(self.trace.read_text(), "")

    def test_status_only_agent_allows_unmanaged_masked_xray(self):
        self.agent_file()
        self.agent_unit()
        artifact = self.root / "xray-dropin.conf"
        artifact.write_text("[Service]\nExecStart=/foreign/xray\n")
        before = self.snapshot()
        original = (artifact.read_bytes(), artifact.stat().st_mtime_ns)
        for state in ("masked", "error", "not-found"):
            with self.subTest(state=state):
                (self.root / "unit-overrides.json").write_text(json.dumps({"xray": {
                    "LoadState": state, "FragmentPath": "/foreign/xray.service",
                    "DropInPaths": str(artifact)}}))
                self.ok("agent", "preflight_agent", updates={
                    "INSTALL_XRAY": "false", "SETUP_XRAY_SERVICE": "false",
                    "APPLY_CONFIG": "false", "CODEW_FORCE_INSTALL_XRAY": "0"})
                self.assertEqual(self.snapshot(), before)
                self.assertEqual((artifact.read_bytes(), artifact.stat().st_mtime_ns), original)
                self.assertEqual(self.trace.read_text(), "")

    def test_parent_empty_force_skip_is_not_transmitted_as_default(self):
        for key in ("CODEW_FORCE_INSTALL_XRAY", "CODEW_SKIP_XRAY_INSTALL"):
            for value in ("", "invalid"):
                with self.subTest(key=key, value=value):
                    result = self.bad("install", "preflight_inputs", updates={key: value})
                    self.assertIn("Invalid explicit " + key, result.stderr)
                    self.assertEqual(self.trace.read_text(), "")

if __name__ == "__main__":
    unittest.main(verbosity=2)
