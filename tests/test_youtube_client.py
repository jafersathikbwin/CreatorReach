import json
import unittest
from unittest import mock

from src import database as db
from src import youtube_client as yt
from tests.helpers import DbTestCase, make_lead


class ExtractionTests(unittest.TestCase):
    def test_email_skips_images_noreply_and_placeholders(self):
        text = "logo@2x.png noreply@brand.com test@example.com real.person@studio.io"
        self.assertEqual(yt.extract_email(text), "real.person@studio.io")

    def test_email_deobfuscation(self):
        self.assertEqual(yt.extract_email("write to hello [at] studio [dot] com"), "hello@studio.com")

    def test_no_email(self):
        self.assertIsNone(yt.extract_email("nothing here"))

    def test_contacts_hierarchy(self):
        c = yt.extract_contacts("linkedin.com/in/jane instagram.com/jane_ig x.com/jane")
        self.assertEqual(c["linkedin"], "https://linkedin.com/in/jane")
        self.assertTrue(yt.has_contact(c))
        self.assertFalse(yt.has_contact(yt.extract_contacts("no contact")))

    def test_monetization_uses_whole_words(self):
        self.assertEqual(yt.detect_monetization("Join my course and buy merch"), 1)
        self.assertEqual(yt.detect_monetization("Visit my store.example.com"), 1)
        self.assertEqual(yt.detect_monetization("business inquiries: me@x.com"), 1)
        # substrings must NOT count
        self.assertEqual(yt.detect_monetization("I restore old workshops, shopify fan, buyers guide"), 0)

    def test_geo_mapping(self):
        self.assertEqual(yt.map_geo_to_region_codes(["United States", "gb", "United States", "Nowhere"]), ["US", "GB"])
        self.assertEqual(yt._normalize_regions([]), list(yt.GEO_REGION_CODES))

    def test_resume_state_roundtrip_and_legacy(self):
        raw = yt._encode_state({"US": "tok"}, {"GB"})
        state = yt._decode_state(raw, ["US", "GB"])
        self.assertEqual(state, {"tokens": {"US": "tok"}, "exhausted": ["GB"]})
        self.assertEqual(yt._decode_state("plainToken", ["CA", "US"])["tokens"], {"CA": "plainToken"})
        self.assertIsNone(yt._encode_state({}, set()))
        self.assertEqual(yt._decode_state("{bad json", ["US"]), {"tokens": {}, "exhausted": []})


def _channel(cid, subs=50_000, desc="SaaS reviews. Contact: biz@%s.com", country="US"):
    return {
        "id": cid,
        "snippet": {"title": f"T-{cid}", "description": desc % cid if "%s" in desc else desc},
        "statistics": {"subscriberCount": str(subs), "viewCount": "2000000", "videoCount": "100"},
        "brandingSettings": {"channel": {"country": country}},
    }


class FakeYouTube:
    """Scripted stand-in for the googleapiclient resource."""

    def __init__(self, pages):
        self.pages = pages  # {(region, token or None): (channel_ids, next_token)}
        self.calls = []
        self.channels_by_id = {}

    def search(self):
        outer = self

        class S:
            def list(self, **kw):
                outer.calls.append(kw)
                ids, nxt = outer.pages[(kw["regionCode"], kw.get("pageToken"))]

                class R:
                    def execute(_):
                        resp = {"items": [{"id": {"channelId": i}, "snippet": {"channelId": i}} for i in ids]}
                        if nxt:
                            resp["nextPageToken"] = nxt
                        return resp
                return R()
        return S()

    def channels(self):
        outer = self

        class C:
            def list(self, **kw):
                wanted = kw["id"].split(",")

                class R:
                    def execute(_):
                        return {"items": [outer.channels_by_id[i] for i in wanted]}
                return R()
        return C()


class OfficialApiTests(DbTestCase):
    def _run(self, fake, **kw):
        defaults = dict(query="saas", min_subs=1_000, max_subs=900_000, max_results=3,
                        page_token=None, start_page=1, progress_callback=None, region_codes=["US", "GB"])
        defaults.update(kw)
        with mock.patch.object(yt, "_get_youtube", return_value=fake):
            return yt._fetch_via_official_api(**defaults)

    def _fake(self):
        fake = FakeYouTube({
            ("US", None): (["a", "b"], "US2"),
            ("GB", None): (["c", "d"], "GB2"),
            ("US", "US2"): (["e", "f"], None),
            ("GB", "GB2"): (["g"], None),
        })
        for cid in "abcdefg":
            fake.channels_by_id[cid] = _channel(cid)
        return fake

    def test_markets_are_rotated_not_exhausted_one_by_one(self):
        fake = self._fake()
        leads, _ = self._run(fake, max_results=4)
        regions_called = [c["regionCode"] for c in fake.calls]
        self.assertEqual(regions_called[:2], ["US", "GB"])
        self.assertEqual(len(leads), 4)
        self.assertEqual({lead["region_hint"] for lead in leads}, {"US", "GB"})

    def test_known_leads_are_skipped_and_all_results_have_pitch(self):
        db.insert_lead(make_lead("a"))
        leads, _ = self._run(self._fake(), max_results=3)
        self.assertNotIn("a", [lead["channel_id"] for lead in leads])
        self.assertTrue(all(lead["pitch_draft"] for lead in leads))  # template fallback, no Groq key

    def test_leads_without_email_get_no_pitch(self):
        fake = self._fake()
        fake.channels_by_id["a"] = _channel("a", desc="find me at linkedin.com/in/someone")
        leads, _ = self._run(fake, max_results=1)
        lead = leads[0]
        self.assertEqual(lead["channel_id"], "a")
        self.assertEqual(lead["pitch_draft"], "")

    def test_resume_state_returned_when_stopping_midway_then_completes(self):
        fake = self._fake()
        leads, state = self._run(fake, max_results=2)
        self.assertEqual(len(leads), 2)
        self.assertIsNotNone(state)
        self.assertIn("tokens", json.loads(state))
        leads2, state2 = self._run(fake, max_results=50, page_token=state)
        got = {lead["channel_id"] for lead in leads} | {lead["channel_id"] for lead in leads2}
        self.assertEqual(got, set("abcdefg"))  # nothing lost, nothing duplicated
        self.assertEqual(len(leads) + len(leads2), 7)
        self.assertIsNone(state2)  # every market fully paged

    def test_subscriber_filter(self):
        fake = self._fake()
        fake.channels_by_id["a"] = _channel("a", subs=100)
        leads, _ = self._run(fake, max_results=7, min_subs=5_000)
        self.assertNotIn("a", [lead["channel_id"] for lead in leads])

    def test_quota_error_carries_resume_snapshot(self):
        class Boom(yt.HttpError):
            def __init__(self):
                self.resp = mock.Mock(status=403)
                self.content = b'{"error": {"errors": [{"reason": "quotaExceeded"}]}}'

        fake = self._fake()
        original = fake.search

        def search():
            s = original()
            real = s.list

            def list_(**kw):
                if kw["regionCode"] == "GB":
                    raise Boom()
                return real(**kw)
            s.list = list_
            return s
        fake.search = search
        with mock.patch.object(yt, "_get_youtube", return_value=fake):
            with self.assertRaises(yt.HttpError) as ctx:
                yt._fetch_via_official_api("saas", 1000, 900000, 7, None, 1, None, ["US", "GB"])
        self.assertTrue(yt._is_quota_error(ctx.exception))
        self.assertEqual([lead["channel_id"] for lead in ctx.exception.partial_leads], ["a", "b"])
        self.assertIn("US2", ctx.exception.resume_token)


class FetchLeadsFallbackTests(DbTestCase):
    def test_quota_pauses_search_and_uses_scraper(self):
        class Boom(yt.HttpError):
            def __init__(self):
                self.resp = mock.Mock(status=429)
                self.content = b"quota"
                self.resume_token = '{"tokens": {"US": "t"}, "exhausted": []}'
                self.resume_page = 2
                self.partial_leads = []

        scraped = [make_lead("S1", lead_score=90)]
        with mock.patch.object(yt, "_fetch_via_official_api", side_effect=Boom()), \
                mock.patch.object(yt, "_fetch_via_ytscrape", return_value=scraped) as scr:
            leads, token, fallback = yt.fetch_leads("saas", region_codes=["US", "CA"])
        self.assertTrue(fallback)
        self.assertEqual([lead["channel_id"] for lead in leads], ["S1"])
        paused = db.get_paused_search()
        self.assertEqual(paused["regions"], "US,CA")
        self.assertEqual(paused["page_number"], 2)
        self.assertEqual(scr.call_args.args[4], ["US", "CA"])  # scraper respects chosen markets

    def test_scraper_failure_raises_quota_error_with_partials(self):
        class Boom(yt.HttpError):
            def __init__(self):
                self.resp = mock.Mock(status=403)
                self.content = b"quotaExceeded"

        with mock.patch.object(yt, "_fetch_via_official_api", side_effect=Boom()), \
                mock.patch.object(yt, "_fetch_via_ytscrape", side_effect=RuntimeError("no ytscrape")):
            with self.assertRaises(yt.QuotaExceededError) as ctx:
                yt.fetch_leads("saas")
        self.assertIn("no ytscrape", str(ctx.exception))

    def test_non_quota_errors_propagate(self):
        class Other(yt.HttpError):
            def __init__(self):
                self.resp = mock.Mock(status=400)
                self.content = b"bad request"

        with mock.patch.object(yt, "_fetch_via_official_api", side_effect=Other()):
            with self.assertRaises(yt.HttpError):
                yt.fetch_leads("saas")


if __name__ == "__main__":
    unittest.main()
