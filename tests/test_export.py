import unittest

from src import export


class ExportTests(unittest.TestCase):
    def test_formula_prefixes_are_neutralized(self):
        for text in ("=SUM(A1:A9)", "+1+1", "-2+3", "@cmd", "\tcell"):
            self.assertEqual(export.neutralize_formula(text), "'" + text)

    def test_plain_values_are_unchanged(self):
        self.assertEqual(export.neutralize_formula("Acme Reviews"), "Acme Reviews")
        self.assertEqual(export.neutralize_formula(""), "")
        self.assertEqual(export.neutralize_formula(42), 42)
        self.assertIsNone(export.neutralize_formula(None))

    def test_only_leading_characters_matter(self):
        self.assertEqual(export.neutralize_formula("a=b"), "a=b")
        self.assertEqual(export.neutralize_formula("Email: me@x.org"), "Email: me@x.org")


if __name__ == "__main__":
    unittest.main()
