import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_models import AgentModelPlanError, Cancelled, select_agents


def agent_md(model_line=None, eol="\n", body="Handle notes."):
    """A markdown agent: frontmatter (description, optional model), body."""
    front = ["---", 'description: "A test agent."']
    if model_line is not None:
        front.append(model_line)
    front.append("---")
    return (eol.join([*front, "", body]) + eol).encode("utf-8")


def gmail_md(model_line='model: "basalt/old"', guard="basalt/old", eol="\n"):
    """The installed Gmail agent shape, guard sentence included."""
    front = ["---", 'description: "Gmail."', "mode: all"]
    if model_line is not None:
        front.append(model_line)
    front.append("---")
    body = ("Handle mailbox operations using only OpenCode's gmail MCP tools. If the"
            + eol)
    if guard is not None:
        body += f"active model is not {guard}, stop before accessing mail." + eol
    body += "If the MCP is unavailable, report that and stop." + eol
    return (eol.join(front) + eol + eol + body).encode("utf-8")


class AgentModelsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "config"
        self.root.mkdir()

    def write_agent(self, name, data):
        path = self.root / "agents" / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def select(self, config, model="basalt/new", choice="1"):
        """Run select_agents with a canned prompt answer; capture the menu."""
        output = io.StringIO()
        if isinstance(choice, BaseException):
            context = patch("builtins.input", side_effect=choice)
        else:
            context = patch("builtins.input", return_value=choice)
        with context as prompt, redirect_stdout(output):
            changes = select_agents(self.root, config, model)
        return changes, prompt, output.getvalue()

    # Discovery and the menu.

    def test_menu_lists_names_and_current_models(self):
        self.write_agent("local", agent_md())
        self.write_agent("scout", agent_md('model: "basalt/old"'))
        config = {"agents": {"alpha": {"model": "basalt/json"}}}
        changes, prompt, output = self.select(config, choice="none")
        self.assertEqual(changes, {})
        self.assertEqual(
            output,
            "Agents:\n"
            "  1. alpha (basalt/json)\n"
            "  2. local (inherited)\n"
            "  3. scout (basalt/old)\n")
        self.assertEqual(prompt.call_args[0][0],
                         "Retarget agents to basalt/new? [1-3 comma-separated, none, q] ")

    def test_prompt_without_any_agents(self):
        changes, prompt, output = self.select({}, choice="none")
        self.assertEqual(output, "No agents found.\n")
        self.assertEqual(prompt.call_args[0][0], "Retarget agents to basalt/new? [none, q] ")
        self.assertEqual(changes, {})
        with self.assertRaises(AgentModelPlanError):
            self.select({}, choice="1")

    def test_subdirectory_agent_uses_full_path_key(self):
        path = self.write_agent("team/scout", agent_md('model: "basalt/old"'))
        changes, _, _ = self.select({}, choice="1")
        self.assertEqual(list(changes), [path])
        self.assertTrue(path.is_absolute())
        self.assertEqual(changes[path],
                         (agent_md('model: "basalt/old"'), agent_md('model: "basalt/new"')))

    def test_symlink_inside_the_tree_is_discovered(self):
        scout = self.write_agent("scout", agent_md('model: "basalt/old"'))
        link = self.root / "agents" / "link.md"
        link.symlink_to(scout)
        _, _, output = self.select({}, choice="none")
        self.assertIn("  1. link (basalt/old)\n", output)
        self.assertIn("  2. scout (basalt/old)\n", output)
        changes, _, _ = self.select({}, choice="1")
        self.assertEqual(changes[link],
                         (scout.read_bytes(), agent_md('model: "basalt/new"')))

    def test_symlink_escape_is_refused(self):
        outside = self.root.parent / "outside.md"
        outside.write_bytes(agent_md('model: "basalt/old"'))
        link = self.root / "agents" / "escape.md"
        link.parent.mkdir(parents=True)
        link.symlink_to(outside)
        with self.assertRaisesRegex(AgentModelPlanError, "symlink leaves agents/"):
            self.select({}, choice="1")

    def test_agents_entry_is_a_file(self):
        (self.root / "agents").write_text("not a directory")
        with self.assertRaisesRegex(AgentModelPlanError, "directory of agent files"):
            self.select({}, choice="none")

    def test_duplicate_markdown_stems_are_ambiguous(self):
        self.write_agent("team/scout", agent_md())
        self.write_agent("solo/scout", agent_md())
        with self.assertRaisesRegex(AgentModelPlanError, "Duplicate agent name 'scout'"):
            self.select({}, choice="1")

    def test_name_claimed_by_both_sources_is_ambiguous(self):
        self.write_agent("scout", agent_md())
        config = {"agents": {"scout": {"model": "basalt/old"}}}
        with self.assertRaisesRegex(AgentModelPlanError, "defined by"):
            self.select(config, choice="1")

    def test_bad_config_shapes(self):
        cases = [
            {"agents": ["scout"]},                     # not an object
            {"agents": {"scout": "basalt/old"}},       # entry not an object
            {"agents": {"scout": {"model": 5}}},       # model not a string
            {"agents": {"scout": {"model": "x"}}},     # no slash
            {"agents": {"scout": {"model": "x/y#z w"}}},  # variant with a space
            ["not", "a", "dict"],                      # config itself
        ]
        for index, config in enumerate(cases):
            with self.subTest(config=config):
                with self.assertRaises(AgentModelPlanError):
                    self.select(config, choice="1")

    def test_unsupported_model_values(self):
        bad = ['model: "not a model"', "model: bare", "model:", 'model: "x"',
               'model: "basalt/old#high extra"', 'model: "basalt/old" extra',
               'model: "basalt/old\'']
        for line in bad:
            with self.subTest(line=line):
                self.write_agent("scout", agent_md(line))
                with self.assertRaises(AgentModelPlanError):
                    self.select({}, choice="1")

    def test_two_model_lines_are_ambiguous(self):
        self.write_agent("scout", b'---\nmodel: "basalt/old"\nmodel: "x/y"\n---\n\nBody.\n')
        with self.assertRaisesRegex(AgentModelPlanError, "2 model: lines"):
            self.select({}, choice="1")

    def test_missing_frontmatter_is_refused(self):
        self.write_agent("scout", b"# Scout\n\nNo frontmatter.\n")
        with self.assertRaisesRegex(AgentModelPlanError, "missing YAML frontmatter"):
            self.select({}, choice="1")

    # Prompt handling.

    def test_retargets_a_markdown_agent(self):
        path = self.write_agent("scout", agent_md('model: "basalt/old"'))
        config = {}
        changes, _, _ = self.select(config, choice="1")
        self.assertEqual(list(changes), [path])
        old, new = changes[path]
        self.assertEqual(old, agent_md('model: "basalt/old"'))
        self.assertEqual(new, agent_md('model: "basalt/new"'))
        self.assertEqual(config, {})  # no JSON agents pinned, nothing created

    def test_inherited_agent_gets_the_inserted_model_line(self):
        path = self.write_agent("scout", agent_md())
        old = path.read_bytes()
        changes, _, _ = self.select({}, choice="1")
        self.assertEqual(changes[path][0], old)
        # Pinned as the first frontmatter key, with the file's line ending.
        self.assertEqual(changes[path][1],
                         old[:4] + b'model: "basalt/new"\n' + old[4:])

    def test_quote_styles_and_gaps_survive(self):
        cases = {"model: 'basalt/old'": "model: 'basalt/new'",
                 "model: basalt/old": "model: basalt/new",
                 'model:   "basalt/old"  ': 'model:   "basalt/new"  '}
        for index, (old_line, new_line) in enumerate(cases.items()):
            path = self.write_agent(f"agent{index}", agent_md(old_line))
            changes, _, _ = self.select({}, choice=str(index + 1))
            self.assertEqual(changes[path][1], agent_md(new_line))

    def test_crlf_line_endings_survive(self):
        path = self.write_agent("scout", agent_md('model: "basalt/old"', eol="\r\n"))
        changes, _, _ = self.select({}, choice="1")
        self.assertEqual(changes[path][1], agent_md('model: "basalt/new"', eol="\r\n"))
        self.assertIn(b"\r\n", changes[path][1])
        local = self.write_agent("local", agent_md(eol="\r\n"))
        old = local.read_bytes()
        changes, _, _ = self.select({}, choice="1")  # local sorts first
        self.assertEqual(changes[local][1],
                         old[:5] + b'model: "basalt/new"\r\n' + old[5:])

    def test_unrelated_content_survives(self):
        path = self.write_agent("scout", agent_md(
            'model: "basalt/old"', body="Notes.\n\n- item one\n- item two\n\nTrailing.  \n"))
        changes, _, _ = self.select({}, choice="1")
        old, new = changes[path]
        self.assertEqual(old, new.replace(b'model: "basalt/new"', b'model: "basalt/old"'))

    def test_json_agents_mutate_the_config_in_memory(self):
        config = {"model": "cloud/other",
                  "agents": {"alpha": {"model": "basalt/old", "description": "keep"},
                             "beta": {}}}
        changes, _, _ = self.select(config, choice="1,2")
        self.assertEqual(changes, {})  # markdown changes only are returned
        self.assertEqual(config["agents"]["alpha"],
                         {"model": "basalt/new", "description": "keep"})
        self.assertEqual(config["agents"]["beta"], {"model": "basalt/new"})
        self.assertEqual(config["model"], "cloud/other")

    def test_json_and_markdown_agents_together(self):
        path = self.write_agent("scout", agent_md('model: "basalt/old"'))
        config = {"agents": {"alpha": {"model": "basalt/old"}}}
        changes, _, _ = self.select(config, choice="1,2")
        self.assertEqual(changes, {path: (agent_md('model: "basalt/old"'),
                                          agent_md('model: "basalt/new"'))})
        self.assertEqual(config["agents"]["alpha"]["model"], "basalt/new")

    def test_json_agent_already_current_stays_unchanged(self):
        config = {"agents": {"alpha": {"model": "basalt/new"}}}
        changes, _, _ = self.select(config, choice="1")
        self.assertEqual(changes, {})
        self.assertEqual(config["agents"]["alpha"]["model"], "basalt/new")

    def test_variants_are_preserved(self):
        pinned = self.write_agent("pinned", agent_md('model: "basalt/old#high"'))
        inherited = self.write_agent("inherited", agent_md())
        changes, _, _ = self.select({}, model="basalt/new", choice="1,2")
        self.assertEqual(changes[pinned][1], agent_md('model: "basalt/new#high"'))
        self.assertEqual(changes[inherited][1],
                         agent_md()[:4] + b'model: "basalt/new"\n' + agent_md()[4:])
        # A proposed variant overrides the agent's own.
        config = {"agents": {"alpha": {"model": "basalt/old#high"}}}
        changes, _, _ = self.select(config, model="basalt/new#low", choice="1")
        self.assertEqual(config["agents"]["alpha"]["model"], "basalt/new#low")
        changes, _, _ = self.select({"agents": {"alpha": {"model": "basalt/old#high"}}},
                                    model="basalt/new#low", choice="1")
        self.assertEqual(changes, {})

    def test_none_selects_no_agents(self):
        path = self.write_agent("scout", agent_md('model: "basalt/old"'))
        config = {"agents": {"alpha": {"model": "basalt/old"}}}
        before = path.read_bytes()
        for choice in ("none", "NONE", " none "):
            with self.subTest(choice=choice):
                changes, _, _ = self.select(config, choice=choice)
                self.assertEqual(changes, {})
                self.assertEqual(config["agents"]["alpha"]["model"], "basalt/old")
                self.assertEqual(path.read_bytes(), before)

    def test_blank_eof_and_quit_cancel(self):
        path = self.write_agent("scout", agent_md('model: "basalt/old"'))
        before = path.read_bytes()
        for choice in ("", "   ", "q", "Q", "quit", " Quit ",
                       EOFError(), KeyboardInterrupt()):
            with self.subTest(choice=repr(choice)):
                with self.assertRaises(Cancelled):
                    self.select({}, choice=choice)
        self.assertEqual(path.read_bytes(), before)

    def test_invalid_selections(self):
        self.write_agent("local", agent_md())
        self.write_agent("scout", agent_md())
        for choice in ("abc", "0", "3", "1,", ",", "1,,2", "-1", "1.5",
                       "none,1", "1 none", "1\t2", "１２"):  # last: full-width digits
            with self.subTest(choice=choice):
                with self.assertRaises(AgentModelPlanError):
                    self.select({}, choice=choice)

    def test_repeated_numbers_collapse(self):
        self.write_agent("local", agent_md())
        scout = self.write_agent("scout", agent_md('model: "basalt/old"'))
        changes, _, _ = self.select({}, choice="2,2")
        self.assertEqual(list(changes), [scout])

    def test_model_is_validated_before_the_prompt(self):
        for bad in ("", "no-slash", "basalt/", "basalt/new#", "#x/y", None, 5, ["x/y"]):
            with self.subTest(model=bad):
                output = io.StringIO()
                with patch("builtins.input") as prompt, redirect_stdout(output), \
                        self.assertRaisesRegex(AgentModelPlanError, "provider/model"):
                    select_agents(self.root, {}, bad)
                prompt.assert_not_called()
                self.assertEqual(output.getvalue(), "")

    def test_everything_is_validated_before_the_first_edit(self):
        # The Gmail guard mismatch fails during planning; the JSON pin for
        # alpha must not have been applied by then.
        path = self.write_agent("gmail", gmail_md(guard="basalt/other"))
        config = {"agents": {"alpha": {"model": "basalt/old"}}}
        with self.assertRaisesRegex(AgentModelPlanError, "guard names"):
            self.select(config, choice="1,2")  # alpha=1, gmail=2
        self.assertEqual(config["agents"]["alpha"]["model"], "basalt/old")
        self.assertEqual(path.read_bytes(), gmail_md(guard="basalt/other"))

    def test_string_root_is_accepted(self):
        path = self.write_agent("scout", agent_md('model: "basalt/old"'))
        old = path.read_bytes()
        with patch("builtins.input", return_value="1"), redirect_stdout(io.StringIO()):
            changes = select_agents(str(self.root), {}, "basalt/new")
        self.assertEqual(changes, {path: (old, agent_md('model: "basalt/new"'))})

    # The Gmail guard.

    def test_gmail_guard_is_synchronised(self):
        path = self.write_agent("gmail", gmail_md())
        changes, _, _ = self.select({}, choice="1")
        old, new = changes[path]
        self.assertEqual(old, gmail_md())
        self.assertEqual(new, gmail_md('model: "basalt/new"', guard="basalt/new"))
        self.assertIn(b"active model is not basalt/new, stop before accessing mail.", new)

    def test_gmail_guard_uses_the_base_without_variant(self):
        path = self.write_agent("gmail", gmail_md('model: "basalt/old#high"'))
        changes, _, _ = self.select({}, choice="1")
        new = changes[path][1]
        self.assertIn(b'model: "basalt/new#high"', new)
        self.assertIn(b"active model is not basalt/new, stop before accessing mail.", new)

    def test_gmail_guard_guarding_a_variant_is_ambiguous(self):
        path = self.write_agent("gmail", gmail_md('model: "basalt/old#high"',
                                                  guard="basalt/old#high"))
        with self.assertRaisesRegex(AgentModelPlanError, "guard names"):
            self.select({}, choice="1")

    def test_gmail_guard_mismatch_fails_closed(self):
        self.write_agent("gmail", gmail_md(guard="basalt/other"))
        with self.assertRaisesRegex(AgentModelPlanError, "guard names basalt/other"):
            self.select({}, choice="1")

    def test_gmail_guard_missing_fails_when_pinned(self):
        self.write_agent("gmail", gmail_md(guard=None))
        with self.assertRaisesRegex(AgentModelPlanError, "guard sentence is missing"):
            self.select({}, choice="1")

    def test_gmail_two_guards_are_ambiguous(self):
        text = ('---\nmodel: "basalt/old"\n---\n\n'
                "active model is not basalt/old, stop before accessing mail.\n"
                "active model is not basalt/old, stop before accessing mail.\n")
        self.write_agent("gmail", text.encode())
        with self.assertRaisesRegex(AgentModelPlanError, "2 Gmail model guards"):
            self.select({}, choice="1")

    def test_gmail_inherited_guard_is_synchronised(self):
        path = self.write_agent("gmail", gmail_md(model_line=None, guard="cloud/old"))
        old = path.read_bytes()
        changes, _, _ = self.select({}, choice="1")
        new = changes[path][1]
        self.assertEqual(new[:4], old[:4])
        self.assertIn(b'model: "basalt/new"', new)
        self.assertIn(b"active model is not basalt/new, stop before accessing mail.", new)
        self.assertNotIn(b"cloud/old", new)

    def test_gmail_inherited_without_a_guard_is_left_alone(self):
        path = self.write_agent("gmail", gmail_md(model_line=None, guard=None))
        old = path.read_bytes()
        changes, _, _ = self.select({}, choice="1")
        self.assertEqual(changes[path][1], old[:4] + b'model: "basalt/new"\n' + old[4:])

    def test_gmail_already_current_is_omitted(self):
        path = self.write_agent("gmail", gmail_md('model: "basalt/new"',
                                                  guard="basalt/new"))
        changes, _, _ = self.select({}, choice="1")
        self.assertEqual(changes, {})
        self.assertEqual(path.read_bytes(),
                         gmail_md('model: "basalt/new"', guard="basalt/new"))

    def test_gmail_in_a_subdirectory_is_not_guard_synced(self):
        text = ('---\nmodel: "basalt/old"\n---\n\n'
                "active model is not stale/old, stop before accessing mail.\n")
        path = self.write_agent("team/gmail", text.encode())
        changes, _, _ = self.select({}, choice="1")
        self.assertEqual(changes[path][1],
                         b'---\nmodel: "basalt/new"\n---\n\n'
                         b"active model is not stale/old, stop before accessing mail.\n")


if __name__ == "__main__":
    unittest.main()
