import unittest
from unittest import mock

from src import llm_pipeline as llm
from tests.helpers import DbTestCase


class LlmTests(DbTestCase):
    def test_template_makes_no_false_claims_and_uses_brand(self):
        text = llm.template_pitch("Acme Reviews", "We do SaaS reviews and software tutorials for startups")
        self.assertNotIn("following", text.lower())
        self.assertNotIn("/", text)  # no "ai/growth" style artifacts
        self.assertIn("IncuBrix", text)
        self.assertIn("Acme Reviews", text)

    def test_template_handles_empty_description(self):
        text = llm.template_pitch("", "")
        self.assertIn("your channel", text)

    def test_fallback_when_no_keys_records_reason(self):
        errors = []
        pitch, fallback = llm.generate_pitch("X", "fitness coaching", errors)
        self.assertTrue(fallback)
        self.assertTrue(pitch)
        self.assertIn("No Groq API key", errors[0])

    def test_failover_across_keys_and_models(self):
        import os
        from src import config
        os.environ["GROQ_API_KEYS"] = "bad,good"
        config.reload_settings()

        def fake(api_key, model, name, desc):
            if api_key == "bad":
                raise RuntimeError("quota")
            return "Real pitch."

        with mock.patch.object(llm, "_call_groq", side_effect=fake) as m:
            pitch, fallback = llm.generate_pitch("X", "d")
        self.assertEqual((pitch, fallback), ("Real pitch.", False))
        self.assertEqual(m.call_count, len(llm.FALLBACK_MODELS) + 1)

    def test_all_failures_fall_back_to_template(self):
        import os
        from src import config
        os.environ["GROQ_API_KEYS"] = "k"
        config.reload_settings()
        errors = []
        with mock.patch.object(llm, "_call_groq", side_effect=RuntimeError("boom")):
            pitch, fallback = llm.generate_pitch("X", "d", errors)
        self.assertTrue(fallback)
        self.assertEqual(len(errors), len(llm.FALLBACK_MODELS))

    def test_clean_pitch_strips_subject_and_quotes(self):
        self.assertEqual(llm._clean_pitch('Subject: Hi\n\n"Hello there."'), "Hello there.")

    def test_bulk_generation(self):
        leads = [{"channel_id": f"c{i}", "channel_name": f"N{i}", "description": "tech reviews"} for i in range(5)]
        out = llm.generate_pitches_bulk(leads)
        self.assertEqual(set(out), {f"c{i}" for i in range(5)})
        self.assertTrue(all(v["pitch"] for v in out.values()))
        self.assertEqual(llm.generate_pitches_bulk([]), {})

    def test_prompt_uses_brand_and_forbids_invented_facts(self):
        self.assertIn("IncuBrix", llm._system_prompt())
        self.assertIn("never invent", llm._system_prompt().lower())


if __name__ == "__main__":
    unittest.main()
