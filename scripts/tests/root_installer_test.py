"""Exercise the root installer without touching packages, services, or the network."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

REPO = Path(__file__).resolve().parents[2]
STABLE = "https://raw.githubusercontent.com/toolbbs/codew/main/version.json"
CUSTOM = "https://manifest.invalid/version.json?channel=test&v=1"
SHORT_ENTRY = "https://raw.githubusercontent.com/toolbbs/codew/v0.7.9/install.sh"
RELEASE = "codew-v0.7.9-test-fixture"
DOWNLOAD = f"https://releases.invalid/releases/download/v0.7.9/{RELEASE}.zip?test=1"
DEPLOY = b"synthetic deploy marker; never executed\n"
ASSETS = (
    "deploy/install.sh", "deploy/agent-install.sh", "scripts/codew", "scripts/codew-netopt",
    "bin/codew-api-linux-amd64", "bin/codew-agent-linux-amd64", "frontend/dist/index.html",
)

SHIM = r'''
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
    print(0)
elif name == "uname":
    assert args == ["-m"]
    print("x86_64")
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
elif name == "unzip":
    assert len(args) == 4 and args[0] == "-q" and args[2] == "-d"
    archive, target = (Path(args[i]).resolve() for i in (1, 3))
    assert archive.is_relative_to(scratch) and target.is_relative_to(scratch)
    relative = env["PACKAGE_ROOT"] + "/deploy/install.sh"
    script = target / relative
    script.parent.mkdir(parents=True)
    with zipfile.ZipFile(archive) as package:
        script.write_bytes(package.read(relative))
elif name == "bash":
    if args[-1] == "--stable":
        assert len(args) == 2 and Path(args[0]).resolve().is_relative_to(scratch)
        assert Path(args[0]).read_bytes() == b"synthetic entry marker"
        assert env["CODEW_INSTALL_MODE"] == "fast" and env["FRESH_INSTALL"] == "false"
    else:
        assert args == ["deploy/install.sh"]
        assert Path.cwd().is_relative_to(scratch) and Path.cwd().name == env["PACKAGE_ROOT"]
        assert Path(args[0]).read_bytes() == b"synthetic deploy marker; never executed\n"
        assert env["CODEW_UPDATE_MANIFEST_URL"] == env["EXPECTED_MANIFEST"]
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
        commands.mkdir()
        self.scratch.mkdir()
        self.bash = shutil.which("bash")
        self.assertIsNotNone(self.bash, "Bash is required")
        self.assertTrue(Path("/etc/ssl/certs/ca-certificates.crt").is_file(), "Use a Debian/Ubuntu test host with CA certificates")
        for name in ("date", "mktemp", "rm", "mkdir", "sha256sum", "tar", "gzip"):
            executable = shutil.which(name)
            self.assertIsNotNone(executable, f"Required existing tool: {name}")
            (commands / name).symlink_to(executable)
        (commands / "python3").symlink_to(sys.executable)
        shim = self.root / "fixture-command"
        shim.write_text("#!" + sys.executable + "\n" + SHIM, encoding="utf-8")
        shim.chmod(0o755)
        for name in ("id", "uname", "curl", "unzip", "bash", "apt-get", "dnf", "yum"):
            (commands / name).symlink_to(shim)
        self.trace = self.root / "trace.jsonl"
        self.zip_path = self.root / "fixture.zip"
        self.manifest_path = self.root / "manifest.json"
        self.env = {
            "PATH": str(commands), "HOME": str(self.root), "TMPDIR": str(self.scratch),
            "TRACE": str(self.trace), "TEST_ZIP": str(self.zip_path), "TEST_MANIFEST": str(self.manifest_path),
            "PACKAGE_ROOT": RELEASE, "EXPECTED_MANIFEST": STABLE, "EXPECTED_DOWNLOAD": DOWNLOAD,
            "SHORT_ENTRY": SHORT_ENTRY, "DOWNLOAD_FAULT": "", "DEPLOY_EXIT": "0",
        }
        self.write_zip()
        self.write_manifest()

    def write_zip(self, extra=None, omit=None):
        with zipfile.ZipFile(self.zip_path, "w") as package:
            for member in ASSETS:
                if member != omit:
                    package.writestr(f"{RELEASE}/{member}", DEPLOY if member == "deploy/install.sh" else b"fixture")
            if extra is not None:
                package.writestr(extra, b"unsafe fixture member")

    def write_manifest(self, **override):
        fields = {
            "version": "0.7.9", "codename": "test-fixture", "latest": "0.7.9-test-fixture",
            "download_url": DOWNLOAD, "package": f"{RELEASE}.zip",
            "sha256": hashlib.sha256(self.zip_path.read_bytes()).hexdigest(),
        }
        fields.update(override)
        self.manifest_path.write_text(json.dumps(fields), encoding="utf-8")

    def check(self, command, steps, *, env=None, exit_code=0, error=None):
        self.trace.write_text("", encoding="utf-8")
        result = subprocess.run([self.bash, *command], cwd=self.root,
                                env={**self.env, **(env or {})}, timeout=30, capture_output=True,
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
        return self.check([str(REPO / "install.sh"), *args], steps, **kwargs)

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

    def test_readme_short_command_runs_only_after_complete_download(self):
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        section = readme.split("### 短命令", 1)[1]
        command = section.split("```bash\n", 1)[1].split("\n```", 1)[0]
        self.check(["-c", command], "curl bash")
        self.check(["-c", command], "curl", env={"DOWNLOAD_FAULT": "entry"}, exit_code=22)


if __name__ == "__main__":
    unittest.main(verbosity=2)
