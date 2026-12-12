"""Integration tests for scripts/update.py.

They drive the whole "Update dependencies" step against a fixture directory
with `pnpm` stubbed (test/stubs/pnpm), and assert on the commands it invokes.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from support import SCRIPT, STUB


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # Put the pnpm stub first on PATH.
        bin_dir = os.path.join(self.tmp, "bin")
        os.mkdir(bin_dir)
        shutil.copy(STUB, os.path.join(bin_dir, "pnpm"))
        os.chmod(os.path.join(bin_dir, "pnpm"), 0o755)
        # The project lives next to the stub, not around it, so globs over the
        # project never see the bin directory.
        self.project = os.path.join(self.tmp, "project")
        os.mkdir(self.project)
        self.pnpm_log = os.path.join(self.tmp, "pnpm.log")
        self.cwd_log = os.path.join(self.tmp, "pnpm-cwd.log")
        open(self.pnpm_log, "w").close()
        open(self.cwd_log, "w").close()
        # Defaults matching the action's inputs; individual tests override them.
        self.env = {
            **{key: value for key, value in os.environ.items() if not key.startswith("STUB_")},
            "PATH": bin_dir + os.pathsep + os.environ["PATH"],
            "PNPM_LOG": self.pnpm_log,
            "PNPM_CWD_LOG": self.cwd_log,
            "PNPM_CWD_BASE": self.project,
            "UPDATE_DEPS": "latest",
            "AUDIT_FIX": "update",
            "REFRESH_LOCKFILE": "false",
            "EXCLUDE": "",
            "INCLUDE_GITHUB_ACTIONS": "false",
            "CHANGESETS": "true",
            "UPDATE_PNPM": "false",
            "UPDATE_PNPM_MINIMUM_RELEASE_AGE": "",
            "NODE": "",
            "DIRECTORIES": ".",
        }
        self.env.pop("PNPM_CONFIG_MINIMUM_RELEASE_AGE", None)
        self.write("package.json", '{"name":"fixture","devEngines":{"runtime":{"name":"node","version":"^24.4.0"}}}')

    # --- helpers ---

    def path(self, relative):
        return os.path.join(self.project, relative)

    def write(self, relative, content="{}"):
        os.makedirs(os.path.dirname(self.path(relative)), exist_ok=True)
        with open(self.path(relative), "w") as stream:
            stream.write(content)

    def mkdir(self, *relatives):
        for relative in relatives:
            os.makedirs(self.path(relative), exist_ok=True)

    def exists(self, relative):
        return os.path.lexists(self.path(relative))

    def run_script(self, **overrides):
        """Run the step; the result's `output` holds stdout and stderr together."""
        env = {**self.env, **overrides}
        result = subprocess.run(
            [sys.executable, "-I", SCRIPT],
            cwd=self.project,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
        )
        result.output = result.stdout
        return result

    def ok(self, **overrides):
        result = self.run_script(**overrides)
        self.assertEqual(result.returncode, 0, result.output)
        return result

    def fails(self, **overrides):
        result = self.run_script(**overrides)
        self.assertNotEqual(result.returncode, 0, result.output)
        self.assertNotIn("Traceback", result.output)
        return result

    def log(self):
        with open(self.pnpm_log) as stream:
            return stream.read().splitlines()

    def cwd(self):
        with open(self.cwd_log) as stream:
            return stream.read().splitlines()

    def assertLogged(self, *lines):
        for line in lines:
            self.assertIn(line, self.log())

    def assertNotLogged(self, *fragments):
        for fragment in fragments:
            self.assertFalse([line for line in self.log() if fragment in line], f"{fragment!r} in {self.log()}")

    def assertNothingRan(self):
        self.assertEqual(self.log(), [])


class RegularUpdateTest(UpdateTest):
    def test_latest_pins_the_runtime_major_and_updates_recursively_with_changeset(self):
        self.ok()
        self.assertLogged("runtime set node 24", "update --recursive --latest --changeset")

    def test_ranges_omits_latest(self):
        self.ok(UPDATE_DEPS="ranges")
        self.assertLogged("update --recursive --changeset")

    def test_invalid_update_deps_fails(self):
        result = self.fails(UPDATE_DEPS="bogus")
        self.assertIn("::error::", result.output)
        self.assertNothingRan()

    def test_a_missing_input_fails_cleanly(self):
        del self.env["EXCLUDE"]
        result = self.fails()
        self.assertIn("::error::Missing environment variables: EXCLUDE.", result.output)

    def test_false_runs_a_plain_install_not_update(self):
        self.ok(UPDATE_DEPS="false")
        self.assertLogged("install")
        self.assertNotLogged("--recursive")

    def test_false_with_github_actions_warns_that_it_is_skipped(self):
        result = self.ok(UPDATE_DEPS="false", INCLUDE_GITHUB_ACTIONS="true")
        self.assertIn("::notice::", result.output)
        self.assertIn("github-actions updates are skipped", result.output)

    def test_changesets_false_passes_no_changeset(self):
        self.ok(CHANGESETS="false")
        self.assertLogged("update --recursive --latest --no-changeset")

    def test_unsupported_pnpm_skips_the_changeset_flag_with_a_notice(self):
        result = self.ok(STUB_SUPPORTS_CHANGESET="0")
        self.assertLogged("update --recursive --latest")
        self.assertIn("has no --changeset flag", result.output)

    def test_github_actions_adds_include_github_actions(self):
        self.ok(INCLUDE_GITHUB_ACTIONS="true")
        self.assertLogged("update --recursive --latest --include-github-actions --changeset")

    def test_exclude_patterns_become_negation_selectors(self):
        # A path the pattern would match if it were expanded.
        self.mkdir("@types/node")
        self.ok(EXCLUDE="webpack @types/*")
        self.assertLogged("update --recursive --latest --changeset !webpack !@types/*")

    def test_a_failing_update_fails_the_step(self):
        self.fails(STUB_FAIL_UPDATE="1")


class RuntimeTest(UpdateTest):
    def test_explicit_node_version_is_used_verbatim(self):
        self.ok(NODE="22")
        self.assertLogged("runtime set node 22")

    def test_node_false_skips_the_runtime_update(self):
        self.ok(NODE="false")
        self.assertNotLogged("runtime set node")

    def test_no_pinned_runtime_skips_the_runtime_update_with_a_message(self):
        self.write("package.json", '{"name":"fixture"}')
        result = self.ok()
        self.assertNotLogged("runtime set node")
        self.assertIn("No Node.js version pinned", result.output)


class SelfUpdateTest(UpdateTest):
    def test_default_stays_on_the_pinned_major_from_pnpm_version(self):
        self.ok(UPDATE_PNPM="", STUB_PNPM_VERSION="11.5.0")
        self.assertLogged("self-update 11")

    def test_explicit_dist_tag_is_passed_through(self):
        self.ok(UPDATE_PNPM="next-12")
        self.assertLogged("self-update next-12")

    def test_self_update_runs_before_the_dependency_update(self):
        self.ok(UPDATE_PNPM="next-12")
        log = self.log()
        self.assertLess(log.index("self-update next-12"), log.index("update --recursive --latest --changeset"))

    def test_false_skips_self_update(self):
        self.ok(UPDATE_PNPM="false")
        self.assertNotLogged("self-update")

    def test_minimum_release_age_applies_to_self_update_only(self):
        self.ok(UPDATE_PNPM="next-12", UPDATE_PNPM_MINIMUM_RELEASE_AGE="0")
        self.assertLogged(
            "update --recursive --latest --changeset",
            "PNPM_CONFIG_MINIMUM_RELEASE_AGE=0 self-update next-12",
        )

    def test_minimum_release_age_unset_leaves_self_update_env_alone(self):
        self.ok(UPDATE_PNPM="next-12")
        self.assertLogged("self-update next-12")
        self.assertNotLogged("PNPM_CONFIG_MINIMUM_RELEASE_AGE")


class RefreshLockfileTest(UpdateTest):
    def test_removes_the_lockfile_and_node_modules(self):
        self.write("pnpm-lock.yaml", "")
        self.mkdir("node_modules/.pnpm")
        self.ok(REFRESH_LOCKFILE="true")
        self.assertFalse(self.exists("pnpm-lock.yaml"))
        self.assertFalse(self.exists("node_modules"))

    def test_removes_a_node_modules_symlink_without_touching_its_target(self):
        self.write("elsewhere/keep", "")
        os.symlink("elsewhere", self.path("node_modules"))
        self.ok(REFRESH_LOCKFILE="true")
        self.assertFalse(self.exists("node_modules"))
        self.assertTrue(self.exists("elsewhere/keep"))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can delete anything")
    def test_a_node_modules_that_cannot_be_deleted_stops_the_run(self):
        self.write("node_modules/locked/file", "")
        os.chmod(self.path("node_modules/locked"), 0o555)
        self.addCleanup(os.chmod, self.path("node_modules/locked"), 0o755)
        result = self.fails(REFRESH_LOCKFILE="true")
        self.assertIn("::error::", result.output)
        self.assertNotLogged("update --recursive")

    def test_loaded_removes_installation_state_and_preserves_unrelated_pnpm_files(self):
        self.write(".pnpm/.pnpm/lock.yaml", "")
        self.write(".pnpm/keep", "")
        self.ok(REFRESH_LOCKFILE="true", UPDATE_DEPS="false", STUB_CONFIG='{"nodeLinker":{"type":"loaded"}}')
        self.assertFalse(self.exists(".pnpm/.pnpm/lock.yaml"))
        self.assertTrue(self.exists(".pnpm/keep"))
        self.assertLogged("install")

    def test_respects_explicitly_configured_installation_directories(self):
        for file in ("custom modules/.pnpm/lock.yaml", ".pnpm/.pnpm/lock.yaml", "unrelated-store/lock.yaml"):
            self.write(file, "")
        self.ok(
            REFRESH_LOCKFILE="true",
            UPDATE_DEPS="false",
            STUB_CONFIG='{"nodeLinker":{"type":"loaded"},"modulesDir":"custom modules","virtualStoreDir":"unrelated-store"}',
        )
        self.assertFalse(self.exists("custom modules/.pnpm/lock.yaml"))
        self.assertTrue(self.exists(".pnpm/.pnpm/lock.yaml"))
        self.assertTrue(self.exists("unrelated-store/lock.yaml"))

    def test_isolated_removes_custom_virtual_store_current_lockfile_only(self):
        for file in ("custom store/lock.yaml", "custom store/keep", ".pnpm/keep"):
            self.write(file, "")
        self.ok(REFRESH_LOCKFILE="true", UPDATE_DEPS="false", STUB_CONFIG='{"virtualStoreDir":"custom store"}')
        self.assertFalse(self.exists("custom store/lock.yaml"))
        self.assertTrue(self.exists("custom store/keep"))
        self.assertTrue(self.exists(".pnpm/keep"))

    def test_kebab_case_settings_are_understood(self):
        self.write("custom store/lock.yaml", "")
        self.ok(REFRESH_LOCKFILE="true", UPDATE_DEPS="false", STUB_CONFIG='{"virtual-store-dir":"custom store"}')
        self.assertFalse(self.exists("custom store/lock.yaml"))

    def test_an_empty_installation_directory_fails(self):
        result = self.fails(REFRESH_LOCKFILE="true", STUB_CONFIG='{"modulesDir":""}')
        self.assertIn("::error::The installation directory must be a nonempty path", result.output)


class DirectoriesTest(UpdateTest):
    def test_runs_the_whole_pass_in_every_listed_directory(self):
        self.write(".config/tools/package.json", '{"name":"tools"}')
        result = self.ok(UPDATE_PNPM="next-12", DIRECTORIES=".\n.config/tools")
        cwd = self.cwd()
        for line in (
            "/: self-update next-12",
            "/: runtime set node 24",
            "/: update --recursive --latest --changeset",
            "/.config/tools: self-update next-12",
            "/.config/tools: update --recursive --latest --changeset",
        ):
            self.assertIn(line, cwd)
        # The nested project pins no runtime.
        self.assertFalse([line for line in cwd if line.startswith("/.config/tools: runtime set node")])
        self.assertIn("::group::Update .config/tools", result.output)
        self.assertEqual(result.output.count("::group::"), result.output.count("::endgroup::"))

    def test_a_single_directory_is_not_grouped(self):
        self.assertNotIn("::group::", self.ok().output)

    def test_globs_expand_to_the_directories_holding_a_package_json(self):
        self.write("tools/a/package.json")
        self.write("tools/b/package.json")
        self.mkdir("tools/not-a-project")
        self.ok(DIRECTORIES="tools/*")
        cwd = self.cwd()
        self.assertIn("/tools/a: update --recursive --latest --changeset", cwd)
        self.assertIn("/tools/b: update --recursive --latest --changeset", cwd)
        self.assertFalse([line for line in cwd if "/tools/not-a-project" in line or line.startswith("/: update")])

    def test_github_actions_only_applies_to_the_repository_root(self):
        self.write("tools/package.json")
        self.ok(INCLUDE_GITHUB_ACTIONS="true", DIRECTORIES=".\ntools")
        self.assertIn("/: update --recursive --latest --include-github-actions --changeset", self.cwd())
        self.assertIn("/tools: update --recursive --latest --changeset", self.cwd())

    def test_github_actions_without_the_root_is_skipped_with_a_notice(self):
        self.write("tools/package.json")
        result = self.ok(INCLUDE_GITHUB_ACTIONS="true", DIRECTORIES="tools")
        self.assertNotLogged("--include-github-actions")
        self.assertIn("does not include the repository root", result.output)

    def test_refresh_lockfile_applies_to_each_directory(self):
        self.write("tools/package.json")
        self.mkdir("tools/node_modules")
        self.write("pnpm-lock.yaml", "")
        self.write("tools/pnpm-lock.yaml", "")
        self.ok(REFRESH_LOCKFILE="true", DIRECTORIES=".\ntools")
        for gone in ("pnpm-lock.yaml", "tools/pnpm-lock.yaml", "tools/node_modules"):
            self.assertFalse(self.exists(gone))

    def test_a_missing_directory_fails_before_anything_is_updated(self):
        result = self.fails(DIRECTORIES=".\nmissing")
        self.assertIn("::error::", result.output)
        self.assertNothingRan()

    def test_a_failing_update_stops_the_run(self):
        self.write("tools/package.json")
        self.fails(DIRECTORIES="tools\n.", STUB_FAIL_UPDATE="1")
        self.assertFalse([line for line in self.cwd() if line.startswith("/: update --recursive")])

    def test_an_explicitly_empty_input_fails_instead_of_updating_the_root(self):
        result = self.fails(DIRECTORIES="")
        self.assertIn("::error::", result.output)
        self.assertNothingRan()

    def test_an_unset_input_defaults_to_the_root(self):
        del self.env["DIRECTORIES"]
        self.ok()
        self.assertIn("/: update --recursive --latest --changeset", self.cwd())

    def test_aliases_of_one_directory_are_updated_once(self):
        self.write("tools/package.json")
        os.symlink("tools", self.path("link"))
        self.ok(DIRECTORIES="tools\ntools/.\nlink")
        self.assertEqual(len([line for line in self.cwd() if "update --recursive" in line]), 1)

    def test_a_directory_inside_an_enclosing_workspace_fails_before_anything_is_updated(self):
        self.write("packages/a/package.json")
        self.write("pnpm-workspace.yaml", "")
        result = self.fails(DIRECTORIES=".\npackages/a")
        self.assertIn('::error::The directory "packages/a" belongs to the pnpm workspace at "."', result.output)
        self.assertNothingRan()

    def test_the_enclosing_workspace_is_named_relative_to_the_root(self):
        self.write("apps/web/sub/package.json")
        self.write("apps/web/pnpm-workspace.yaml", "")
        result = self.fails(DIRECTORIES="apps/web/sub")
        self.assertIn('belongs to the pnpm workspace at "apps/web"', result.output)

    def test_a_nested_project_with_its_own_pnpm_workspace_yaml_is_independent(self):
        self.write("tools/package.json")
        self.write("pnpm-workspace.yaml", "")
        self.write("tools/pnpm-workspace.yaml", "")
        self.ok(DIRECTORIES=".\ntools")
        self.assertIn("/tools: update --recursive --latest --changeset", self.cwd())


class AuditTest(UpdateTest):
    def setUp(self):
        super().setUp()
        self.env["UPDATE_DEPS"] = "audit"

    def test_fixes_by_updating_and_leaves_pnpm_the_runtime_and_the_lockfile_alone(self):
        self.write("pnpm-lock.yaml", "")
        self.ok(UPDATE_PNPM="", NODE="", REFRESH_LOCKFILE="true")
        self.assertLogged("audit --fix=update", "install --no-frozen-lockfile")
        self.assertNotIn("audit --fix", self.log())
        self.assertNotLogged("self-update", "runtime set", "--recursive")
        self.assertTrue(self.exists("pnpm-lock.yaml"))

    def test_explicit_update_pnpm_and_node_are_still_honored(self):
        self.ok(UPDATE_PNPM="12", NODE="24")
        self.assertLogged("self-update 12", "runtime set node 24")

    def test_override_only_adds_overrides_then_installs(self):
        self.ok(AUDIT_FIX="override", STUB_SUPPORTS_AUDIT_FIX_UPDATE="0")
        self.assertNotLogged("--fix=update")
        log = self.log()
        self.assertEqual(log[log.index("audit --fix") + 1], "install --no-frozen-lockfile")

    def test_both_updates_first_then_adds_overrides(self):
        result = self.ok(AUDIT_FIX="both", STUB_AUDIT_FIX_UPDATE_EXIT="1")
        self.assertNotIn("::warning::", result.output)
        log = self.log()
        self.assertLess(log.index("audit --fix=update"), log.index("audit --fix"))
        self.assertLess(log.index("audit --fix"), log.index("install --no-frozen-lockfile"))

    def test_vulnerabilities_left_after_updating_warn_instead_of_failing(self):
        result = self.ok(STUB_AUDIT_FIX_UPDATE_EXIT="1")
        self.assertIn("::warning::`pnpm audit --fix=update` exited with code 1", result.output)
        self.assertLogged("install --no-frozen-lockfile")

    def test_a_pnpm_without_fix_update_fails_instead_of_adding_overrides(self):
        result = self.fails(STUB_SUPPORTS_AUDIT_FIX_UPDATE="0")
        self.assertIn("::error::", result.output)
        self.assertNotLogged("audit --fix")

    def test_an_invalid_audit_fix_fails(self):
        result = self.fails(AUDIT_FIX="bogus")
        self.assertIn("::error::", result.output)
        self.assertNothingRan()

    def test_github_actions_warns_that_it_is_skipped(self):
        result = self.ok(INCLUDE_GITHUB_ACTIONS="true")
        self.assertIn('github-actions updates are skipped because update-deps is "audit"', result.output)

    def test_runs_in_every_listed_directory(self):
        self.write("tools/package.json", '{"name":"tools"}')
        self.ok(DIRECTORIES=".\ntools")
        self.assertIn("/: audit --fix=update", self.cwd())
        self.assertIn("/tools: audit --fix=update", self.cwd())

    def test_a_changesets_repository_gets_a_notice_that_no_changeset_is_generated(self):
        self.write(".changeset/config.json")
        self.assertIn("No changeset is generated", self.ok().output)

    def test_no_changeset_notice_without_changesets_or_with_changesets_false(self):
        self.assertNotIn("No changeset is generated", self.ok().output)
        self.write(".changeset/config.json")
        self.assertNotIn("No changeset is generated", self.ok(CHANGESETS="false").output)


if __name__ == "__main__":
    unittest.main()
