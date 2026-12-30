import tempfile
import unittest
from pathlib import Path

from extra.core import rule_block as rb

RULE = "---\nname: extra-automation\ntrigger: always_on\ndescription: d\n---\n## Extra Protocol\nbody\n"


class RuleBlock(unittest.TestCase):
    def test_user_content_survives_update(self):
        first = rb.upsert_block("# My rules\nkeep me\n", RULE)
        self.assertIn("keep me", first)
        self.assertIn("## Extra Protocol", first)
        self.assertNotIn("trigger: always_on", first)
        second = rb.upsert_block(first, RULE.replace("body", "body v2"))
        self.assertIn("keep me", second)
        self.assertIn("body v2", second)
        self.assertEqual(second.count(rb.START), 1)

    def test_remove_restores_user_content(self):
        text = rb.upsert_block("# My rules\nkeep me\n", RULE)
        self.assertEqual(rb.remove_block(text), "# My rules\nkeep me\n")

    def test_legacy_unmarked_install_is_migrated(self):
        legacy = "# Mine\nhello\n\n" + RULE
        out = rb.upsert_block(legacy, RULE)
        self.assertIn("hello", out)
        self.assertEqual(out.count("## Extra Protocol"), 1)
        self.assertNotIn("trigger: always_on", out)
        self.assertEqual(rb.remove_block(legacy), "# Mine\nhello\n")

    def test_file_deleted_when_only_extra_content(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "GEMINI.md"
            rb.upsert_file(p, RULE)
            self.assertTrue(rb.remove_from_file(p))
            self.assertFalse(p.exists())

    def test_empty_file_gets_block(self):
        self.assertEqual(rb.upsert_block("", RULE), rb.render_block(RULE))


class ShippedRules(unittest.TestCase):
    def test_every_automation_rule_declares_name_and_description(self):
        rules = Path(__file__).resolve().parents[1] / "rules"
        for f in rules.glob("extra_automation*.md"):
            head = f.read_text(encoding="utf-8").split("---")[1]
            self.assertIn("name: extra-automation", head, f.name)
            self.assertIn("description:", head, f.name)


if __name__ == "__main__":
    unittest.main()
