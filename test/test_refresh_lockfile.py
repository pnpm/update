"""The lockfile refresh against a real pnpm and a local registry.

Skipped unless PNPM_TEST_BINARY names the pnpm to test with, which has to
support the loaded linker:

    PNPM_TEST_BINARY=/path/to/pnpm python3 -m unittest discover -s test
"""

import base64
import hashlib
import http.server
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest

from support import SCRIPT

BINARY = os.environ.get("PNPM_TEST_BINARY")


def tarball(version):
    manifest = json.dumps({"name": "refresh-fixture", "version": version}).encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
    return buffer.getvalue()


@unittest.skipUnless(BINARY, "set PNPM_TEST_BINARY to run against a real pnpm")
class RefreshLockfileTest(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="update-refresh-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        artifacts = {version: tarball(version) for version in ("1.0.0", "1.1.0")}
        self.published = ["1.0.0"]
        test = self

        class Registry(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                origin = f"http://127.0.0.1:{self.server.server_port}"
                version = self.path[1:-len(".tgz")] if self.path.endswith(".tgz") else None
                if version in artifacts:
                    body = artifacts[version]
                elif self.path == "/refresh-fixture":
                    body = json.dumps({
                        "name": "refresh-fixture",
                        "dist-tags": {"latest": test.published[-1]},
                        "time": {version: "2020-01-01T00:00:00.000Z" for version in test.published},
                        "versions": {
                            version: {
                                "name": "refresh-fixture",
                                "version": version,
                                "dist": {
                                    "tarball": f"{origin}/{version}.tgz",
                                    "integrity": "sha512-" + base64.b64encode(hashlib.sha512(artifacts[version]).digest()).decode(),
                                },
                            }
                            for version in test.published
                        },
                    }).encode()
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.registry = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Registry)
        threading.Thread(target=self.registry.serve_forever, daemon=True).start()
        self.addCleanup(self.registry.server_close)
        self.addCleanup(self.registry.shutdown)

    def refresh(self, linker):
        workspace = os.path.join(self.root, "workspace")
        cache = os.path.join(self.root, "cache")
        os.mkdir(workspace)
        with open(os.path.join(workspace, "package.json"), "w") as stream:
            json.dump({"name": "workspace", "dependencies": {"refresh-fixture": "^1.0.0"}}, stream)
        with open(os.path.join(workspace, ".npmrc"), "w") as stream:
            stream.write(f"registry=http://127.0.0.1:{self.registry.server_port}\n")
        with open(os.path.join(workspace, "pnpm-workspace.yaml"), "w") as stream:
            stream.write("\n".join([
                "nodeLinker: " + ("{ type: loaded }" if linker == "loaded" else "isolated"),
                f"storeDir: {os.path.join(self.root, 'store')}",
                f"cacheDir: {cache}",
                "minimumReleaseAge: 0",
                "ignoreScripts: true",
            ]) + "\n")

        # A `pnpm` on PATH that is the binary under test.
        bin_dir = os.path.join(self.root, "bin")
        os.mkdir(bin_dir)
        resolved = shutil.which(BINARY) or os.path.abspath(BINARY)
        with open(os.path.join(bin_dir, "pnpm"), "w") as stream:
            stream.write(f'#!/usr/bin/env bash\nexec {shlex.quote(resolved)} "$@"\n')
        os.chmod(os.path.join(bin_dir, "pnpm"), 0o755)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.lower().startswith(("npm_config_", "pnpm_config_"))
        }
        env["PATH"] = bin_dir + os.pathsep + env["PATH"]

        def lockfile():
            with open(os.path.join(workspace, "pnpm-lock.yaml")) as stream:
                return stream.read()

        subprocess.run(["pnpm", "install"], cwd=workspace, env=env, check=True, timeout=60, stdout=subprocess.DEVNULL)
        self.assertIn("refresh-fixture@1.0.0", lockfile())

        self.published = ["1.0.0", "1.1.0"]
        shutil.rmtree(cache, ignore_errors=True)
        subprocess.run(
            [sys.executable, "-I", SCRIPT],
            cwd=workspace,
            env={
                **env,
                "UPDATE_PNPM": "false", "UPDATE_PNPM_MINIMUM_RELEASE_AGE": "", "NODE": "false",
                "UPDATE_DEPS": "false", "AUDIT_FIX": "update", "REFRESH_LOCKFILE": "true",
                "INCLUDE_GITHUB_ACTIONS": "false", "CHANGESETS": "false", "EXCLUDE": "",
            },
            check=True,
            timeout=60,
            stdout=subprocess.DEVNULL,
        )
        self.assertIn("refresh-fixture@1.1.0", lockfile())
        self.assertNotIn("refresh-fixture@1.0.0", lockfile())

    def test_resolves_newer_matching_versions_with_isolated(self):
        self.refresh("isolated")

    def test_resolves_newer_matching_versions_with_loaded(self):
        self.refresh("loaded")


if __name__ == "__main__":
    unittest.main()
