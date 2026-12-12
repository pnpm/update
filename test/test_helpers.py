"""Unit tests for the helpers of scripts/update.py."""

import os
import shutil
import tempfile
import time
import unittest

from support import load_script

update = load_script()


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)

    def make(self, *paths):
        """Create files (and their directories); a trailing slash makes a directory."""
        for path in paths:
            if path.endswith("/"):
                os.makedirs(path, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                open(path, "w").close()

    def write(self, path, content):
        with open(path, "w") as stream:
            stream.write(content)


class ValidateChoiceTest(unittest.TestCase):
    def test_accepts_every_choice(self):
        for value in ["latest", "ranges", "audit", "false"]:
            update.validate_choice("update-deps", value, ["latest", "ranges", "audit", "false"])

    def test_rejects_an_unknown_value_naming_it_and_the_choices(self):
        with self.assertRaises(update.ActionError) as raised:
            update.validate_choice("audit-fix", "overrides", ["update", "override", "both"])
        self.assertEqual(
            str(raised.exception),
            "Invalid value for the audit-fix input: overrides. Expected update, override, or both.",
        )


class PnpmUpdateArgsTest(unittest.TestCase):
    def test_latest_adds_recursive_and_latest(self):
        self.assertEqual(update.pnpm_update_args("latest", False, ""), ["--recursive", "--latest"])

    def test_ranges_omits_latest(self):
        self.assertEqual(update.pnpm_update_args("ranges", False, ""), ["--recursive"])

    def test_include_github_actions_adds_the_flag(self):
        self.assertIn("--include-github-actions", update.pnpm_update_args("latest", True, ""))

    def test_exclude_patterns_become_negation_selectors(self):
        self.assertEqual(
            update.pnpm_update_args("latest", False, "webpack  @types/*\n"),
            ["--recursive", "--latest", "!webpack", "!@types/*"],
        )

    def test_changeset_arg_is_appended_when_set(self):
        self.assertEqual(update.pnpm_update_args("latest", False, "", "--changeset")[2], "--changeset")
        self.assertEqual(update.pnpm_update_args("ranges", False, "", "--no-changeset")[1], "--no-changeset")

    def test_no_changeset_arg_when_empty(self):
        self.assertFalse([arg for arg in update.pnpm_update_args("latest", True, "webpack", "") if "changeset" in arg])


class ExcludeIsNotExpandedTest(TempDirTest):
    def test_glob_patterns_are_not_expanded_against_the_tree(self):
        # A path that "@types/*" would match if it were expanded.
        self.make("@types/node/x")
        self.assertEqual(update.pnpm_update_args("ranges", False, "@types/*"), ["--recursive", "!@types/*"])


class NodeMajorFromManifestTest(TempDirTest):
    def test_object_form(self):
        self.write("package.json", '{"devEngines":{"runtime":{"name":"node","version":"^24.4.0"}}}')
        self.assertEqual(update.node_major_from_manifest("package.json"), "24")

    def test_array_form_picks_the_node_entry(self):
        self.write("package.json", '{"devEngines":{"runtime":[{"name":"bun","version":"1.2"},{"name":"node","version":"26.5.0"}]}}')
        self.assertEqual(update.node_major_from_manifest("package.json"), "26")

    def test_no_runtime_pinned(self):
        self.write("package.json", '{"name":"x"}')
        self.assertIsNone(update.node_major_from_manifest("package.json"))

    def test_missing_or_malformed_file(self):
        self.assertIsNone(update.node_major_from_manifest("does-not-exist.json"))
        self.write("package.json", "{not json")
        self.assertIsNone(update.node_major_from_manifest("package.json"))


class ResolveDirectoriesTest(TempDirTest):
    def assertFails(self, value, *fragments):
        with self.assertRaises(update.ActionError) as raised:
            update.resolve_directories(value)
        for fragment in fragments:
            self.assertIn(fragment, str(raised.exception))

    def test_the_default_resolves_to_the_current_directory(self):
        self.assertEqual(update.resolve_directories("."), ["."])

    def test_keeps_input_order_trims_and_drops_duplicates(self):
        self.make("a/", "b/")
        self.assertEqual(update.resolve_directories("  ./b/ \r\n\n.\na\nb\n./"), ["b", ".", "a"])

    def test_a_glob_keeps_only_directories_with_a_package_json(self):
        self.make("tools/a/package.json", "tools/b/package.json", "tools/empty/", "tools/node_modules/package.json", "tools/file")
        self.assertEqual(update.resolve_directories("tools/*"), ["tools/a", "tools/b"])

    def test_a_glob_also_matches_projects_without_a_package_json(self):
        # pnpm manages Cargo and Python projects too, which need no package.json.
        self.make(
            "p/cargo/Cargo.toml",
            "p/python/pyproject.toml",
            "p/workspace/pnpm-workspace.yaml",
            "p/npm/package.json",
            "p/other/README.md",
            "p/requirements/requirements.txt",
        )
        self.assertEqual(update.resolve_directories("p/*"), ["p/cargo", "p/npm", "p/python", "p/workspace"])

    def test_double_star_recurses_and_skips_node_modules(self):
        self.make("x/package.json", "x/y/z/package.json", "x/node_modules/dep/package.json")
        self.assertEqual(update.resolve_directories("x/**"), ["x", "x/y/z"])

    def test_double_star_in_the_middle_and_at_the_start(self):
        self.make("package.json", "a/pkg/package.json", "a/b/pkg/package.json", "a/b/other/package.json")
        self.assertEqual(update.resolve_directories("a/**/pkg"), ["a/b/pkg", "a/pkg"])
        self.assertEqual(update.resolve_directories("**"), [".", "a/b/other", "a/b/pkg", "a/pkg"])

    def test_double_star_does_not_follow_symlinks(self):
        # pnpm links workspace packages into each other's node_modules, and
        # other tools do the same outside of it: following links could loop.
        self.make("x/package.json", "x/real/package.json")
        os.symlink("..", "x/real/loop")
        os.symlink("real", "x/alias")
        self.assertEqual(update.resolve_directories("x/**"), ["x", "x/real"])

    def test_a_star_does_not_match_hidden_directories(self):
        self.make(".config/tools/package.json", "visible/package.json")
        self.assertEqual(update.resolve_directories("*"), ["visible"])
        self.assertEqual(update.resolve_directories(".config/*"), [".config/tools"])
        self.assertFails(".c*", "matches no project")

    def test_question_mark_and_brackets(self):
        self.make("p1/package.json", "p2/package.json", "p3/package.json", "pa/package.json")
        self.assertEqual(update.resolve_directories("p[12]"), ["p1", "p2"])
        self.assertEqual(update.resolve_directories("p?"), ["p1", "p2", "p3", "pa"])

    def test_brackets_follow_the_rules_of_bash(self):
        self.make("tools/a/package.json", "tools/b/package.json", "tools/1/package.json", "tools/^/package.json")
        self.assertEqual(update.resolve_directories("tools/[^a]"), ["tools/1", "tools/^", "tools/b"])
        self.assertEqual(update.resolve_directories("tools/[!a]"), ["tools/1", "tools/^", "tools/b"])
        self.assertEqual(update.resolve_directories("tools/[a^]"), ["tools/^", "tools/a"])
        self.assertEqual(update.resolve_directories("tools/[[:alpha:]]"), ["tools/a", "tools/b"])
        self.assertEqual(update.resolve_directories("tools/[![:alpha:]]"), ["tools/1", "tools/^"])
        self.assertEqual(update.resolve_directories("tools/[[:digit:]b]"), ["tools/1", "tools/b"])
        self.assertEqual(update.resolve_directories("tools/[a-b]"), ["tools/a", "tools/b"])

    def test_glob_segment_edge_cases(self):
        matches = update.glob_match

        # A leading "]" is a member of the set, and so is a trailing "-".
        self.assertTrue(matches("[]a]", "]"))
        self.assertTrue(matches("[a-]", "-"))
        self.assertFalse(matches("[a-]", "b"))
        # An unclosed "[" is literal.
        self.assertTrue(matches("a[b", "a[b"))
        # A backslash makes the next character literal.
        self.assertTrue(matches("a\\*", "a*"))
        self.assertFalse(matches("a\\*", "ab"))
        # Regular expression syntax in a name or a set is not special.
        self.assertTrue(matches("a.b+", "a.b+"))
        self.assertFalse(matches("a.b", "axb"))
        self.assertTrue(matches("[\\w]", "w"))
        self.assertFalse(matches("[\\w]", "a"))
        self.assertTrue(matches("*", "with\nnewline"))
        # Stars match nothing, anything, and backtrack where needed.
        self.assertTrue(matches("*", ""))
        self.assertTrue(matches("a*b*c", "abc"))
        self.assertTrue(matches("a*b*c", "a-b-b-c"))
        self.assertTrue(matches("*.d", "x.d.d"))
        self.assertFalse(matches("a*b", "ab-"))
        self.assertFalse(matches("a?", "a"))
        self.assertTrue(matches("**a", "bba"))

    def test_many_stars_do_not_take_exponential_time(self):
        started = time.monotonic()
        self.assertFalse(update.glob_match("*a" * 12 + "*b", "a" * 200 + "c"))
        self.assertLess(time.monotonic() - started, 1)

    def test_paths_with_spaces_survive(self):
        self.make("my tools/a/package.json")
        self.assertEqual(update.resolve_directories("my tools\nmy tools/*"), ["my tools", "my tools/a"])

    def test_a_missing_plain_directory_is_an_error(self):
        self.assertFails("missing", "missing", "is not a directory")

    def test_a_glob_matching_nothing_is_an_error(self):
        self.make("tools/empty/")
        self.assertFails("tools/*", 'The directories pattern "tools/*" matches no project: no directory with a package.json, pnpm-workspace.yaml, Cargo.toml, or pyproject.toml.')

    def test_an_empty_input_is_an_error(self):
        self.assertFails("\n  \n", "empty")

    def test_spellings_of_the_same_directory_collapse_to_the_first(self):
        self.make("tools/")
        os.symlink("tools", "link")
        self.assertEqual(update.resolve_directories("tools\ntools/.\nlink\n./tools/../tools"), ["tools"])

    def test_a_glob_match_with_a_newline_in_its_name_is_an_error(self):
        self.make("tools/a/package.json", "tools/a\nb/package.json")
        self.assertFails("tools/*", "newline")

    def test_a_symlink_to_a_directory_with_a_newline_in_its_path_is_an_error(self):
        self.make("tools/", "tools\n/", "parent\n/child/")
        os.symlink("tools\n", "trailing")
        os.symlink("parent\n/child", "nested")
        self.assertFails("tools\ntrailing", "newline")
        self.assertFails("nested", "newline")


class EnclosingWorkspaceDirTest(TempDirTest):
    def test_finds_the_nearest_ancestor_workspace_up_to_the_root(self):
        self.make("a/b/c/", "pnpm-workspace.yaml", "a/pnpm-workspace.yaml")
        self.assertEqual(
            update.enclosing_workspace_dir(os.path.join(self.tmp, "a/b/c"), self.tmp),
            os.path.join(self.tmp, "a"),
        )

    def test_a_directory_with_its_own_workspace_file_is_independent(self):
        self.make("pnpm-workspace.yaml", "a/pnpm-workspace.yaml")
        self.assertIsNone(update.enclosing_workspace_dir(os.path.join(self.tmp, "a"), self.tmp))

    def test_nothing_for_the_root_or_without_any_workspace(self):
        self.make("a/")
        self.assertIsNone(update.enclosing_workspace_dir(os.path.join(self.tmp, "a"), self.tmp))
        self.make("pnpm-workspace.yaml")
        self.assertIsNone(update.enclosing_workspace_dir(self.tmp, self.tmp))

    def test_does_not_look_above_the_root(self):
        self.make("pnpm-workspace.yaml", "repo/a/")
        root = os.path.join(self.tmp, "repo")
        self.assertIsNone(update.enclosing_workspace_dir(os.path.join(root, "a"), root))


if __name__ == "__main__":
    unittest.main()
