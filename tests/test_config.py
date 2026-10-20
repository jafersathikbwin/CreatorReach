import os
import tempfile
import unittest
from pathlib import Path

from src import config


class ConfigTests(unittest.TestCase):
    def test_parse_env_file_handles_quotes_comments_and_inline_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / ".env"
            p.write_text(
                '# comment\nA="quoted value"\nB=plain # trailing\nexport C=\'single\'\n\nbad line\n',
                encoding="utf-8",
            )
            data = config.parse_env_file(p)
        self.assertEqual(data["A"], "quoted value")
        self.assertEqual(data["B"], "plain")
        self.assertEqual(data["C"], "single")
        self.assertNotIn("bad line", data)

    def test_save_env_values_roundtrip_keeps_comments_and_special_chars(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / ".env"
            p.write_text("# keep me\nOTHER=1\nSMTP_HOST=old\n", encoding="utf-8")
            config.save_env_values({"SMTP_HOST": "new", "SMTP_PASSWORD": 'p"a#s\\s'}, env_path=p)
            text = p.read_text(encoding="utf-8")
            data = config.parse_env_file(p)
        self.assertIn("# keep me", text)
        self.assertEqual(data["OTHER"], "1")
        self.assertEqual(data["SMTP_HOST"], "new")
        self.assertEqual(data["SMTP_PASSWORD"], 'p"a#s\\s')

    def test_groq_keys_are_cleaned(self):
        s = config.Settings(groq_api_keys=' "k1" , k2,, ')
        self.assertEqual(s.groq_keys(), ["k1", "k2"])

    def test_db_path_is_relative_to_project_root_not_cwd(self):
        s = config.Settings(database_path="x.db")
        self.assertEqual(s.resolve_db_path(), config.ROOT / "x.db")
        self.assertTrue(config.Settings(database_path="/tmp/y.db").resolve_db_path().is_absolute())

    def test_bad_numbers_fall_back_to_defaults(self):
        self.assertEqual(config._to_int("abc", 15, 0), 15)
        self.assertEqual(config._to_int("-5", 15, 0), 0)


if __name__ == "__main__":
    unittest.main()
