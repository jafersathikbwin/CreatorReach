import sqlite3
import unittest

from src import database as db
from tests.helpers import DbTestCase, make_lead


class DatabaseTests(DbTestCase):
    def test_insert_dedupes_by_channel_id(self):
        self.assertTrue(db.insert_lead(make_lead("UC1")))
        self.assertFalse(db.insert_lead(make_lead("UC1", channel_name="Changed")))
        self.assertEqual(db.count_leads(), 1)

    def test_insert_requires_a_contact_method(self):
        with self.assertRaises(ValueError):
            db.insert_lead(make_lead("UC2", email=""))
        db.insert_lead(make_lead("UC3", email="", linkedin="https://linkedin.com/in/x"))
        self.assertEqual(db.count_leads(), 1)

    def test_priority_is_absolute_not_relative_to_batch(self):
        weak = db.calculate_lead_score(1_000, 1_000, 0, "", 0)
        strong = db.calculate_lead_score(60_000, 6_000_000, 0, "US", 1, has_email=True)
        self.assertEqual(db.priority_for_score(weak), "B")
        self.assertEqual(db.priority_for_score(strong), "A")
        batch = [{"lead_score": 10}, {"lead_score": 20}, {"lead_score": 30}]
        db.assign_batch_priorities(batch)
        self.assertTrue(all(lead["priority"] == "B" for lead in batch))  # no forced "top 5%"

    def test_unknown_country_gets_partial_credit_from_search_region(self):
        none = db.calculate_lead_score(50_000, 500_000, 0, "", 0)
        hinted = db.calculate_lead_score(50_000, 500_000, 0, "", 0, region_hint="US")
        declared = db.calculate_lead_score(50_000, 500_000, 0, "US", 0)
        self.assertLess(none, hinted)
        self.assertLess(hinted, declared)

    def test_query_filters_and_pagination(self):
        for i in range(7):
            db.insert_lead(make_lead(f"UC{i}", lead_score=100 + i, priority="A" if i < 2 else "B",
                                     email="" if i == 6 else f"u{i}@x.org", linkedin="https://linkedin.com/in/x" if i == 6 else ""))
        rows, total = db.query_leads(limit=3, offset=0)
        self.assertEqual((len(rows), total), (3, 7))
        rows, total = db.query_leads(priorities=["A"])
        self.assertEqual(total, 2)
        rows, total = db.query_leads(email_only=True)
        self.assertEqual(total, 6)
        rows, total = db.query_leads(search="uc3")
        self.assertEqual(total, 1)
        page2, _ = db.query_leads(limit=3, offset=3)
        page1, _ = db.query_leads(limit=3, offset=0)
        self.assertFalse({r["channel_id"] for r in page1} & {r["channel_id"] for r in page2})

    def test_search_treats_wildcards_literally(self):
        db.insert_lead(make_lead("UC1", channel_name="100% Real Talk"))
        db.insert_lead(make_lead("UC2", channel_name="100 Real Talk"))
        db.insert_lead(make_lead("UC3", channel_name="Tech_Tips"))
        db.insert_lead(make_lead("UC4", channel_name="TechXTips"))
        _, total = db.query_leads(search="100%")
        self.assertEqual(total, 1)
        _, total = db.query_leads(search="tech_tips")
        self.assertEqual(total, 1)

    def test_mark_sent_moves_stage_and_counts_today(self):
        db.insert_lead(make_lead("UC1"))
        db.mark_sent("UC1")
        lead = db.get_lead("UC1")
        self.assertEqual(lead["email_status"], "sent")
        self.assertEqual(lead["stage"], "contacted")
        self.assertEqual(db.count_sent_today(), 1)
        _, total = db.query_leads(unsent_only=True)
        self.assertEqual(total, 0)

    def test_mark_failed_stores_reason(self):
        db.insert_lead(make_lead("UC1"))
        db.mark_failed("UC1", "Login failed")
        self.assertEqual(db.get_lead("UC1")["last_error"], "Login failed")

    def test_crm_update_validates_stage(self):
        db.insert_lead(make_lead("UC1"))
        db.update_lead_crm("UC1", "replied", "Sounds interested")
        self.assertEqual(db.get_lead("UC1")["stage"], "replied")
        with self.assertRaises(ValueError):
            db.update_lead_crm("UC1", "bogus", "")

    def test_completing_a_different_search_does_not_erase_a_paused_one(self):
        db.save_search_paused("saas", '{"tokens":{"US":"t"}}', 3, 5000, 90000, ["US", "GB"])
        db.mark_search_completed("fitness")
        paused = db.get_paused_search()
        self.assertEqual(paused["query"], "saas")
        self.assertEqual(paused["regions"], "US,GB")
        db.mark_search_completed("saas")
        self.assertIsNone(db.get_paused_search())

    def test_migrates_old_schema_in_place(self):
        path = db.get_db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE leads (channel_id TEXT PRIMARY KEY, channel_name TEXT NOT NULL, "
                     "subscriber_count INTEGER DEFAULT 0, avg_views INTEGER DEFAULT 0, email TEXT DEFAULT '', "
                     "description TEXT DEFAULT '', pitch_draft TEXT DEFAULT '', email_status TEXT DEFAULT 'pending')")
        conn.execute("INSERT INTO leads (channel_id, channel_name, email) VALUES ('OLD', 'Old Co', 'a@b.co')")
        conn.execute("CREATE TABLE search_state (id INTEGER PRIMARY KEY CHECK (id = 1), query TEXT, next_page_token TEXT, status TEXT)")
        conn.commit()
        conn.close()
        db.init_db()
        lead = db.get_lead("OLD")
        self.assertEqual(lead["stage"], "new")
        self.assertIn("notes", lead)
        self.assertIn("regions", {k for k in (db.get_search_state() or {"regions": 1})})

    def test_stats(self):
        db.insert_lead(make_lead("UC1", priority="A"))
        db.insert_lead(make_lead("UC2", email="", linkedin="https://linkedin.com/in/q"))
        db.mark_sent("UC1")
        stats = db.get_stats()
        self.assertEqual((stats["total"], stats["priority_a"], stats["with_email"], stats["sent"]), (2, 1, 1, 1))


if __name__ == "__main__":
    unittest.main()
