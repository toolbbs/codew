"""Exercise the root installer without touching packages, services, or the network."""

import fcntl
import hashlib
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

REPO = Path(__file__).resolve().parents[2]
STABLE = "https://raw.githubusercontent.com/toolbbs/codew/main/version.json"
CUSTOM = "https://manifest.invalid/version.json?channel=test&v=1"
SHORT_ENTRY = "https://raw.githubusercontent.com/toolbbs/codew/main/install.sh"
RELEASE = "codew-v0.7.9-test-fixture"
DOWNLOAD = f"https://releases.invalid/releases/download/v0.7.9/{RELEASE}.zip?test=1"
FRESH_MANIFEST = "https://raw.githubusercontent.com/toolbbs/codew/v0.7.9/releases/v0.7.9/install.json"
FRESH_RELEASE = "codew-v0.7.9-stable-engineering"
FRESH_DOWNLOAD = f"https://github.com/toolbbs/codew/releases/download/v0.7.9/{FRESH_RELEASE}.zip"
FRESH_SHA256 = "7b8b9eac11cf1616d7688cb4f930ecc5f0d4710edc2b0a02d713e835f7922268"
FRESH_PREFLIGHT = "id uname ps systemctl systemctl"
FRESH_RECHECK = "ps systemctl systemctl"
DEPLOY = b"synthetic deploy marker; never executed\n"
ASSETS = (
    "deploy/install.sh", "deploy/agent-install.sh", "scripts/codew", "scripts/codew-netopt",
    "bin/codew-api-linux-amd64", "bin/codew-agent-linux-amd64", "frontend/dist/index.html",
)

SHIM = r'''
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import zipfile

name = Path(sys.argv[0]).name
args = sys.argv[1:]
env = os.environ
scratch = Path(env["TMPDIR"]).resolve()
with open(env["TRACE"], "a", encoding="utf-8") as trace:
    trace.write(json.dumps([name, *args]) + "\n")

if name == "id":
    assert args == ["-u"]
    print(env.get("HOST_UID", "0"))
elif name == "uname":
    assert args == ["-m"]
    print(env.get("HOST_ARCH", "x86_64"))
elif name == "ps":
    assert args == ["-p", "1", "-o", "comm="]
    print(env.get("HOST_INIT", "systemd"))
elif name == "systemctl":
    units = ["codew-api.service", "codew-agent.service", "zxy-panel.service",
             "zxy-panel-api.service", "zxy-agent.service", "nginx.service", "xray.service"]
    if env.get("FAILED_SYSTEMCTL") == args[0]:
        print("Failed to list systemd services", file=sys.stderr)
        sys.exit(1)
    if args[0] == "list-unit-files":
        entries = env.get("INSTALLED_UNITS", "ssh.service enabled enabled")
        if (Path(env["HOST_ROOT"]) / "late-unit").is_file():
            entries += "\ncodew-api.service enabled enabled"
        if args == ["list-unit-files", "--no-legend", "--no-pager", *units]:
            # Match systemd 249: an empty filtered result has exit status 1.
            matched = [row for row in entries.splitlines() if row.split() and row.split()[0] in units]
            if not matched:
                sys.exit(1)
            print("\n".join(matched))
        else:
            assert args == ["list-unit-files", "--type=service", "--full", "--no-legend", "--no-pager"]
            assert env["SYSTEMD_COLORS"] == "0"
            print(entries)
    else:
        assert args == ["list-units", "--all", "--type=service", "--plain", "--no-legend", "--no-pager", *units]
        print(env.get("LOADED_UNITS", ""))
elif name == "curl":
    assert args[args.index("--proto") + 1] == "=https"
    assert args[args.index("--proto-redir") + 1] == "=https"
    output = Path(args[args.index("-o") + 1]).resolve()
    assert output.is_relative_to(scratch)
    url = args[-1]
    if url == env["SHORT_ENTRY"]:
        kind, source = "entry", None
    elif output.name == "version.json":
        assert url == env["EXPECTED_MANIFEST"] and args[-2] == "--"
        assert args[args.index("--max-filesize") + 1] == "262144"
        kind, source = "manifest", env["TEST_MANIFEST"]
    else:
        assert url == env["EXPECTED_DOWNLOAD"] and args[-2] == "--"
        kind, source = "zip", env["TEST_ZIP"]
    if env["DOWNLOAD_FAULT"] == kind:
        output.write_bytes(b"partial download")
        sys.exit(22)
    if source is None:
        output.write_bytes(b"synthetic entry marker")
    else:
        shutil.copyfile(source, output)
    if kind == "zip" and env.get("INSTALL_APPEARS") == "path":
        (Path(env["HOST_ROOT"]) / "opt/codew").mkdir(parents=True)
    if kind == "zip" and env.get("INSTALL_APPEARS") == "unit":
        (Path(env["HOST_ROOT"]) / "late-unit").touch()
elif name == "unzip":
    assert len(args) == 4 and args[0] == "-q" and args[2] == "-d"
    if env.get("FRESH_FIXTURE") == "true":
        assert os.umask(0o022) == 0o022
    archive, target = (Path(args[i]).resolve() for i in (1, 3))
    assert archive.is_relative_to(scratch) and target.is_relative_to(scratch)
    relative = env["PACKAGE_ROOT"] + "/deploy/install.sh"
    script = target / relative
    script.parent.mkdir(parents=True)
    with zipfile.ZipFile(archive) as package:
        script.write_bytes(package.read(relative))
elif name == "bash":
    if args[-1] in ("--stable", "--fresh"):
        assert args[-1] == env["SHORT_FLAG"]
        assert len(args) == 2 and Path(args[0]).resolve().is_relative_to(scratch)
        assert Path(args[0]).read_bytes() == b"synthetic entry marker"
        if args[-1] == "--stable":
            assert env["CODEW_INSTALL_MODE"] == "fast" and env["FRESH_INSTALL"] == "false"
    else:
        assert args == ["deploy/install.sh"]
        assert Path.cwd().is_relative_to(scratch) and Path.cwd().name == env["PACKAGE_ROOT"]
        assert Path(args[0]).read_bytes() == b"synthetic deploy marker; never executed\n"
        assert env["CODEW_UPDATE_MANIFEST_URL"] == env.get("EXPECTED_UPDATE_MANIFEST", env["EXPECTED_MANIFEST"])
        if env.get("FRESH_FIXTURE") == "true":
            assert env["CODEW_INSTALL_MODE"] == "fast" and env["FRESH_INSTALL"] == "false"
            with Path(env["TEST_LOCK"]).open("r+b") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    sys.exit("fresh install lock was not held during deploy")
        if env.get("KEEP_OPTIONAL_COMPONENTS") == "true":
            assert env["AUTO_AGENT"] == "false" and env["INSTALL_XRAY"] == "false"
        for key, value in json.loads(env.get("EXPECTED_OVERRIDES", "{}")).items():
            assert env.get(key) == value, f"altered existing mode option: {key}"
        sys.exit(int(env["DEPLOY_EXIT"]))
else:
    sys.exit(f"Blocked unexpected command: {name}")
'''


class RootInstaller(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="codew-root-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        commands = self.root / "bin"
        self.scratch = self.root / "scratch"
        self.host_root = self.root / "host"
        commands.mkdir()
        self.scratch.mkdir()
        self.host_root.mkdir()
        self.os_release = self.host_root / "os-release"
        self.install_lock = self.host_root / "codew-fresh-install.lock"
        self.os_release.write_text("ID=ubuntu\nVERSION_ID=22.04\n", encoding="utf-8")
        self.bash = shutil.which("bash")
        self.assertIsNotNone(self.bash, "Bash is required")
        self.assertTrue(Path("/etc/ssl/certs/ca-certificates.crt").is_file(), "Use a Debian/Ubuntu test host with CA certificates")
        for name in ("date", "mktemp", "rm", "mkdir", "sha256sum", "tar", "gzip", "flock"):
            executable = shutil.which(name)
            self.assertIsNotNone(executable, f"Required existing tool: {name}")
            (commands / name).symlink_to(executable)
        (commands / "python3").symlink_to(sys.executable)
        shim = self.root / "fixture-command"
        shim.write_text("#!" + sys.executable + "\n" + SHIM, encoding="utf-8")
        shim.chmod(0o755)
        for name in ("id", "uname", "ps", "systemctl", "curl", "unzip", "bash", "apt-get", "dnf", "yum"):
            (commands / name).symlink_to(shim)
        self.installer = self.root / "install.sh"
        source = (REPO / "install.sh").read_text(encoding="utf-8")
        # Remap host-only file checks in the fixture; do not add runtime test switches.
        self.assertEqual(source.count("/etc/os-release"), 2)
        source = source.replace("/etc/os-release", shlex.quote(str(self.os_release)))
        self.assertEqual(source.count('FRESH_LOCK_FILE="/run/codew-fresh-install.lock"'), 1)
        source = source.replace('FRESH_LOCK_FILE="/run/codew-fresh-install.lock"',
                                f"FRESH_LOCK_FILE={shlex.quote(str(self.install_lock))}")
        paths = re.search(r"(?ms)^  local -a paths=\(\n(.*?)^  \)$", source)
        self.assertIsNotNone(paths, "Fresh host paths must be isolated before any installer run")
        paths_text = paths.group(1)
        markers = shlex.split(paths_text)
        self.assertTrue(markers and all(path.startswith("/") for path in markers))
        remapped = "".join(f"    {shlex.quote(str(self.host_root / path.lstrip('/')))}\n" for path in markers)
        self.installer.write_text(source[:paths.start(1)] + remapped + source[paths.end(1):], encoding="utf-8")
        self.trace = self.root / "trace.jsonl"
        self.zip_path = self.root / "fixture.zip"
        self.manifest_path = self.root / "manifest.json"
        self.env = {
            "PATH": str(commands), "HOME": str(self.root), "TMPDIR": str(self.scratch),
            "TRACE": str(self.trace), "TEST_ZIP": str(self.zip_path), "TEST_MANIFEST": str(self.manifest_path),
            "HOST_ROOT": str(self.host_root), "TEST_LOCK": str(self.install_lock),
            "PACKAGE_ROOT": RELEASE, "EXPECTED_MANIFEST": STABLE, "EXPECTED_DOWNLOAD": DOWNLOAD,
            "SHORT_ENTRY": SHORT_ENTRY, "SHORT_FLAG": "--fresh", "DOWNLOAD_FAULT": "", "DEPLOY_EXIT": "0",
        }
        self.write_zip()
        self.write_manifest()

    def write_zip(self, extra=None, omit=None, *, release=RELEASE):
        with zipfile.ZipFile(self.zip_path, "w") as package:
            for member in ASSETS:
                if member != omit:
                    package.writestr(f"{release}/{member}", DEPLOY if member == "deploy/install.sh" else b"fixture")
            if extra is not None:
                package.writestr(extra, b"unsafe fixture member")

    def write_manifest(self, *, fresh=False, **override):
        fields = {
            "version": "0.7.9", "codename": "test-fixture", "latest": "0.7.9-test-fixture",
            "download_url": DOWNLOAD, "package": f"{RELEASE}.zip",
            "sha256": hashlib.sha256(self.zip_path.read_bytes()).hexdigest(),
        }
        if fresh:
            fields.update(codename="stable-engineering", latest="0.7.9-stable-engineering",
                          package=f"{FRESH_RELEASE}.zip", download_url=FRESH_DOWNLOAD)
        fields.update(override)
        self.manifest_path.write_text(json.dumps(fields), encoding="utf-8")

    def check(self, command, steps, *, env=None, exit_code=0, error=None, umask=-1):
        self.trace.write_text("", encoding="utf-8")
        result = subprocess.run([self.bash, *command], cwd=self.root,
                                env={**self.env, **(env or {})}, umask=umask, timeout=30, capture_output=True,
                                text=True, encoding="utf-8")
        records = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        details = f"exit={result.returncode}; trace={records!r}\n{result.stdout}{result.stderr}"
        self.assertEqual([record[0] for record in records], steps.split(), details)
        self.assertEqual(result.returncode, exit_code, details)
        self.assertFalse(any(self.scratch.iterdir()), details)
        if error is not None:
            self.assertIn(error, result.stderr, details)
        return result

    def install(self, args=("--stable",), steps="id uname curl curl unzip bash", **kwargs):
        return self.check([str(self.installer), *args], steps, **kwargs)

    def use_fresh_fixture(self, **manifest_fields):
        self.write_zip(release=FRESH_RELEASE)
        self.write_manifest(fresh=True, **manifest_fields)

    def fresh(self, steps=f"{FRESH_PREFLIGHT} curl curl unzip {FRESH_RECHECK} bash", *, env=None, **kwargs):
        return self.install(("--fresh",), steps, env={
            "FRESH_FIXTURE": "true", "EXPECTED_MANIFEST": FRESH_MANIFEST,
            "EXPECTED_DOWNLOAD": FRESH_DOWNLOAD, "PACKAGE_ROOT": FRESH_RELEASE,
            "EXPECTED_UPDATE_MANIFEST": STABLE, **(env or {}),
        }, **kwargs)

    def test_stable_uses_and_persists_official_manifest(self):
        result = self.install()
        self.assertIn("安装完成", result.stdout)

    def test_custom_manifest_and_query_are_preserved(self):
        result = self.install((), env={"CODEW_UPDATE_MANIFEST_URL": CUSTOM, "EXPECTED_MANIFEST": CUSTOM})
        self.assertIn("安装完成", result.stdout)

    def test_no_implicit_selection(self):
        for env in ({}, {"CODEW_UPDATE_MANIFEST_URL": ""}, {"ZXY_UPDATE_MANIFEST_URL": CUSTOM}):
            with self.subTest(env=env):
                self.install((), "", env=env, exit_code=1, error="不会自动选择清单")

    def test_conflicting_selection_stops_before_side_effects(self):
        for manifest in (CUSTOM, STABLE, ""):
            with self.subTest(manifest=manifest):
                self.install(steps="", env={"CODEW_UPDATE_MANIFEST_URL": manifest}, exit_code=1, error="不能同时使用")

    def test_unsupported_or_multiple_arguments_are_rejected(self):
        for args in (("--other",), ("--stable", "--stable"), ("--stable", "extra")):
            with self.subTest(args=args):
                self.install(args, "", exit_code=1, error="用法：")

    def test_invalid_custom_url_is_never_requested(self):
        for manifest in ("http://manifest.invalid/version.json", "https://user@manifest.invalid/version.json"):
            with self.subTest(manifest=manifest):
                self.install((), "id uname", env={"CODEW_UPDATE_MANIFEST_URL": manifest},
                             exit_code=1, error="必须是无凭据的 HTTPS 地址")

    def test_download_failures_stop_without_deployment(self):
        for fault, steps, error in (("manifest", "id uname curl", "无法下载版本清单"),
                                    ("zip", "id uname curl curl", "无法下载 Codew 包")):
            with self.subTest(fault=fault):
                self.install(steps=steps, env={"DOWNLOAD_FAULT": fault}, exit_code=1, error=error)

    def test_bad_manifests_stop_before_package_download(self):
        valid = self.manifest_path.read_text(encoding="utf-8")
        invalid = (
            "{",
            valid[:-1] + ', "sha256": "' + "a" * 64 + '"}',
            json.dumps({**json.loads(valid), "download_url": DOWNLOAD.replace("/v0.7.9/", "/v0.7.8/")}),
        )
        for number, content in enumerate(invalid):
            with self.subTest(number=number):
                self.manifest_path.write_text(content, encoding="utf-8")
                self.install(steps="id uname curl", exit_code=1, error="版本清单无效")

    def test_bad_checksum_stops_before_extraction(self):
        self.write_manifest(sha256="0" * 64)
        self.install(steps="id uname curl curl", exit_code=1, error="SHA256 校验失败")

    def test_rejected_zip_with_valid_checksum_is_not_extracted(self):
        for fixture in ("corrupt", "traversal", "incomplete"):
            with self.subTest(fixture=fixture):
                if fixture == "corrupt":
                    self.zip_path.write_bytes(b"not a ZIP")
                elif fixture == "traversal":
                    self.write_zip(extra=f"{RELEASE}/../escape")
                else:
                    self.write_zip(omit="bin/codew-api-linux-amd64")
                self.write_manifest()
                self.install(steps="id uname curl curl", exit_code=1, error="ZIP 预检失败")

    def test_delegate_failure_never_prints_success(self):
        result = self.install(env={"DEPLOY_EXIT": "42"}, exit_code=42)
        self.assertNotIn("安装完成", result.stdout)

    def test_fresh_release_manifest_pins_accepted_asset(self):
        fields = json.loads((REPO / "releases/v0.7.9/install.json").read_text(encoding="utf-8"))
        self.assertEqual(fields, {
            "latest": "0.7.9-stable-engineering", "version": "0.7.9",
            "codename": "stable-engineering", "package": f"{FRESH_RELEASE}.zip",
            "download_url": FRESH_DOWNLOAD, "sha256": FRESH_SHA256,
        })

    def test_fresh_uses_fixed_manifest_but_persists_official_update_channel(self):
        self.use_fresh_fixture()
        result = self.fresh(umask=0o077, env={
            "CODEW_INSTALL_MODE": "docker", "FRESH_INSTALL": "true",
            "AUTO_AGENT": "true", "INSTALL_XRAY": "true", "SETUP_XRAY_SERVICE": "true",
            "APPLY_CONFIG": "true", "CODEW_APPLY_CONFIG": "true", "CODEW_SKIP_XRAY_INSTALL": "false",
        })
        self.assertIn("安装完成", result.stdout)
        self.assertEqual(self.install_lock.stat().st_mode & 0o777, 0o600)

    def test_fresh_refuses_concurrent_install_without_downloading(self):
        self.use_fresh_fixture()
        with self.install_lock.open("x+b") as lock:
            self.install_lock.chmod(0o600)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.fresh(FRESH_PREFLIGHT, exit_code=1, error="同机已有 --fresh 安装")
        self.fresh()

    def test_fresh_refuses_unsafe_install_lock_path(self):
        sentinel = self.host_root / "sentinel"
        sentinel.write_text("unchanged", encoding="utf-8")
        self.install_lock.symlink_to(sentinel)
        self.fresh(FRESH_PREFLIGHT, exit_code=1, error="安装锁路径不安全")
        self.assertTrue(self.install_lock.is_symlink())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "unchanged")

    def test_fresh_rechecks_host_before_deployment(self):
        self.use_fresh_fixture()
        self.fresh(f"{FRESH_PREFLIGHT} curl curl unzip ps", env={"INSTALL_APPEARS": "path"},
                   exit_code=1, error="发现已有安装路径")
        marker = self.host_root / "opt/codew"
        self.assertTrue(marker.is_dir())
        marker.rmdir()
        self.fresh(f"{FRESH_PREFLIGHT} curl curl unzip ps systemctl", env={"INSTALL_APPEARS": "unit"},
                   exit_code=1, error="发现已有服务文件")
        self.assertTrue((self.host_root / "late-unit").is_file())

    def test_fresh_rejects_settings_that_disable_runtime_components(self):
        for key in ("AUTO_AGENT", "INSTALL_XRAY", "SETUP_XRAY_SERVICE", "APPLY_CONFIG", "CODEW_APPLY_CONFIG"):
            with self.subTest(key=key):
                self.fresh("id uname", env={key: "false"}, exit_code=1, error=f"不能关闭：{key}")
        for value in ("1", "true", ""):
            with self.subTest(skip_xray=value):
                self.fresh("id uname", env={"CODEW_SKIP_XRAY_INSTALL": value}, exit_code=1,
                           error="不允许跳过 Xray 安装")

    def test_existing_modes_retain_optional_component_settings(self):
        env = {"AUTO_AGENT": "false", "INSTALL_XRAY": "false", "KEEP_OPTIONAL_COMPONENTS": "true"}
        self.install(env=env)
        self.install((), env={**env, "CODEW_UPDATE_MANIFEST_URL": CUSTOM, "EXPECTED_MANIFEST": CUSTOM})

    def test_fresh_rejects_agent_path_command_and_identity_overrides(self):
        for base, sample in (
            ("PANEL_BASE", "https://other-panel.invalid"),
            ("SERVER_ID", "fixture-remote-agent"),
            ("AGENT_TOKEN", "synthetic-token-never-used"),
            ("XRAY_CONFIG", "/alternate/xray.json"),
            ("XRAY_TEST_CMD", "fixture test command"),
            ("XRAY_RELOAD_CMD", "fixture reload command"),
        ):
            for key in (base, f"CODEW_{base}"):
                with self.subTest(key=key):
                    error = f"不接受已有部署路径或运行配置覆盖：{key}"
                    result = self.fresh("id uname", env={key: sample}, exit_code=1, error=error)
                    self.assertNotIn(sample, result.stdout + result.stderr)
                    self.fresh("id uname", env={key: ""}, exit_code=1, error=error)

    def test_existing_modes_preserve_agent_overrides(self):
        overrides = {
            "PANEL_BASE": "https://other-panel.invalid",
            "CODEW_SERVER_ID": "fixture-remote-agent",
            "CODEW_AGENT_TOKEN": "synthetic-token-never-used",
            "CODEW_XRAY_CONFIG": "/alternate/xray.json",
            "CODEW_XRAY_TEST_CMD": "fixture test command",
            "CODEW_XRAY_RELOAD_CMD": "fixture reload command",
        }
        env = {**overrides, "EXPECTED_OVERRIDES": json.dumps(overrides)}
        self.install(env=env)
        self.install((), env={**env, "CODEW_UPDATE_MANIFEST_URL": CUSTOM, "EXPECTED_MANIFEST": CUSTOM})

    def test_fresh_deploy_failure_releases_install_lock(self):
        self.use_fresh_fixture()
        result = self.fresh(env={"DEPLOY_EXIT": "42"}, exit_code=42)
        self.assertNotIn("安装完成", result.stdout)
        self.fresh()

    def test_fresh_rejects_conflicting_config_before_download(self):
        for key, value in (("CODEW_UPDATE_MANIFEST_URL", CUSTOM), ("CODEW_UPDATE_MANIFEST_URL", ""),
                           ("APP_DIR", "/alternate"), ("CONFIG_DIR", "/alternate"),
                           ("CODEW_DB_PATH", "/alternate/db"), ("XRAY_CONFIG", "/alternate/xray.json")):
            with self.subTest(key=key, value=value):
                if key == "CODEW_UPDATE_MANIFEST_URL":
                    self.fresh("", env={key: value}, exit_code=1, error="不能同时使用")
                else:
                    self.fresh("id uname", env={key: value}, exit_code=1, error="不接受已有部署路径")

    def test_fresh_requires_supported_uid_arch_os_and_init(self):
        self.fresh("id", env={"HOST_UID": "1000"}, exit_code=1, error="请使用 root")
        self.fresh("id uname", env={"HOST_ARCH": "aarch64"}, exit_code=1, error="仅支持 Linux amd64")
        self.fresh("id uname ps", env={"HOST_INIT": "init"}, exit_code=1, error="需要 systemd")
        for identity in ("ID=ubuntu\nVERSION_ID=24.04\n", "ID=debian\nVERSION_ID=12\n"):
            with self.subTest(os_release=identity):
                self.os_release.write_text(identity, encoding="utf-8")
                self.fresh("id uname", exit_code=1, error="仅支持 Ubuntu 22.04")

    def test_fresh_rejects_existing_paths_and_dangling_links(self):
        for path in ("opt/codew", "etc/zxy-panel", "etc/nginx", "usr/local/bin/xray"):
            with self.subTest(path=path):
                marker = self.host_root / path
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.symlink_to(self.host_root / "missing")
                self.fresh("id uname ps", exit_code=1, error="发现已有安装路径")
                self.assertTrue(marker.is_symlink())
                marker.unlink()
                marker.mkdir()
                self.fresh("id uname ps", exit_code=1, error="发现已有安装路径")
                self.assertTrue(marker.is_dir())
                marker.rmdir()

    def test_fresh_ignores_nonmatching_service_files_on_a_clean_host(self):
        self.use_fresh_fixture()
        entries = "ssh.service enabled enabled\nold-nginx.service disabled disabled\ncodew-api-helper.service static -"
        result = self.fresh(env={"INSTALLED_UNITS": entries})
        self.assertIn("安装完成", result.stdout)

    def test_fresh_rejects_unit_presence_or_unknown_systemd_state(self):
        for steps, env, error in (
            ("id uname ps systemctl", {"INSTALLED_UNITS": "nginx.service disabled"}, "发现已有服务文件"),
            ("id uname ps systemctl", {"INSTALLED_UNITS": "ssh.service enabled enabled\ncodew-agent.service masked -"},
             "发现已有服务文件：codew-agent.service"),
            (FRESH_PREFLIGHT, {"LOADED_UNITS": "xray.service loaded active running"}, "发现已加载的服务"),
            ("id uname ps systemctl", {"FAILED_SYSTEMCTL": "list-unit-files"}, "无法确认已有服务文件"),
            (FRESH_PREFLIGHT, {"FAILED_SYSTEMCTL": "list-units"}, "无法确认已加载的服务"),
        ):
            with self.subTest(env=env):
                self.fresh(steps, env=env, exit_code=1, error=error)

    def test_fresh_refuses_non_pinned_asset_before_package_download(self):
        self.write_manifest()
        self.fresh(f"{FRESH_PREFLIGHT} curl", exit_code=1, error="未指向固定的 Codew")
        self.use_fresh_fixture(download_url=FRESH_DOWNLOAD.replace("github.com", "example.invalid"))
        self.fresh(f"{FRESH_PREFLIGHT} curl", exit_code=1, error="未指向固定的 Codew")

    def test_fresh_download_failures_stop_before_extraction(self):
        self.use_fresh_fixture()
        for fault, steps, error in (("manifest", "curl", "无法下载版本清单"),
                                    ("zip", "curl curl", "无法下载 Codew 包")):
            with self.subTest(fault=fault):
                self.fresh(f"{FRESH_PREFLIGHT} {steps}", env={"DOWNLOAD_FAULT": fault}, exit_code=1, error=error)

    def test_fresh_bad_digest_and_damaged_zip_do_not_deploy(self):
        self.use_fresh_fixture(sha256="0" * 64)
        self.fresh(f"{FRESH_PREFLIGHT} curl curl", exit_code=1, error="SHA256 校验失败")
        self.write_zip(extra=f"{FRESH_RELEASE}/../escape", release=FRESH_RELEASE)
        self.write_manifest(fresh=True)
        self.fresh(f"{FRESH_PREFLIGHT} curl curl", exit_code=1, error="ZIP 预检失败")

    def readme_command(self, heading):
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        section = readme.split(f"### {heading}", 1)[1]
        return section.split("```bash\n", 1)[1].split("\n```", 1)[0]

    def test_readme_short_command_uses_main_fresh_entry(self):
        self.assertEqual(self.readme_command("短命令"), f"bash <(curl -fsSL {SHORT_ENTRY}) --fresh")

    def test_readme_download_first_command_runs_only_after_complete_download(self):
        command = self.readme_command("先下载再执行")
        self.check(["-c", command], "curl bash")
        self.check(["-c", command], "curl", env={"DOWNLOAD_FAULT": "entry"}, exit_code=22)


if __name__ == "__main__":
    unittest.main(verbosity=2)
