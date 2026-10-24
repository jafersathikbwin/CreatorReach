import smtplib
import socket
import unittest
from unittest import mock

from src import mailer
from src.mailer import MailError, SmtpConfig


def cfg(**kw):
    base = dict(host="smtp.test", port=587, username="me@co.com", password="pw",
                sender_name="Alex", reply_to="reply@co.com", brand_name="Co", postal_address="1 Main St")
    base.update(kw)
    return SmtpConfig(**base)


class MailerTests(unittest.TestCase):
    def test_message_has_headers_and_unsubscribe_footer(self):
        msg = mailer.build_message(cfg(), "to@x.org", "Hi", "Body text")
        self.assertEqual(msg["To"], "to@x.org")
        self.assertIn("reply@co.com", msg["Reply-To"])
        self.assertIn("unsubscribe", msg["List-Unsubscribe"])
        body = msg.get_content()
        self.assertIn("Body text", body)
        self.assertIn("unsubscribe", body.lower())
        self.assertIn("1 Main St", body)
        self.assertIn("Alex", msg["From"])

    def test_list_unsubscribe_uses_bare_address(self):
        msg = mailer.build_message(cfg(reply_to="Alex <reply@co.com>"), "to@x.org", "Hi", "Body")
        self.assertEqual(msg["List-Unsubscribe"], "<mailto:reply@co.com?subject=unsubscribe>")
        msg = mailer.build_message(cfg(reply_to=""), "to@x.org", "Hi", "Body")
        self.assertEqual(msg["List-Unsubscribe"], "<mailto:me@co.com?subject=unsubscribe>")

    def test_invalid_recipient_rejected(self):
        with self.assertRaises(MailError):
            mailer.build_message(cfg(), "not-an-email", "s", "b")
        self.assertTrue(mailer.is_valid_email("a.b+c@d.co"))
        self.assertFalse(mailer.is_valid_email(""))

    def test_subject(self):
        self.assertEqual(mailer.default_subject("Acme", "Co"), "Quick idea for Acme - Co")
        self.assertEqual(mailer.default_subject("", ""), "Quick idea for your channel")

    def test_subject_is_kept_on_one_line(self):
        self.assertEqual(
            mailer.default_subject("Acme\r\nBcc: x@y.org", "Co"),
            "Quick idea for Acme Bcc: x@y.org - Co",
        )
        msg = mailer.build_message(cfg(), "to@x.org", "Line one\nLine two", "Body")
        self.assertEqual(msg["Subject"], "Line one Line two")

    def test_configured_flag(self):
        self.assertTrue(cfg().configured)
        self.assertFalse(cfg(password="").configured)

    def test_friendly_errors(self):
        self.assertIn("App Password", mailer.friendly_error(smtplib.SMTPAuthenticationError(535, b"x")))
        self.assertIn("host name", mailer.friendly_error(socket.gaierror()))
        self.assertIn("timed out", mailer.friendly_error(TimeoutError()))
        self.assertIn("refused", mailer.friendly_error(smtplib.SMTPRecipientsRefused({})))

    def test_port_465_uses_ssl_and_587_uses_starttls(self):
        with mock.patch("smtplib.SMTP_SSL") as ssl_cls, mock.patch("smtplib.SMTP") as plain_cls:
            mailer._connect(cfg(port=465))
            ssl_cls.assert_called_once()
            plain_cls.assert_not_called()
        with mock.patch("smtplib.SMTP_SSL") as ssl_cls, mock.patch("smtplib.SMTP") as plain_cls:
            mailer._connect(cfg(port=587))
            plain_cls.return_value.starttls.assert_called_once()
            ssl_cls.assert_not_called()

    def test_send_one_wraps_errors_with_reason(self):
        with mock.patch.object(mailer, "_connect", side_effect=smtplib.SMTPAuthenticationError(535, b"bad")):
            with self.assertRaises(MailError) as ctx:
                mailer.send_one(cfg(), "to@x.org", "s", "b")
        self.assertIn("Login failed", str(ctx.exception))

    def test_send_many_delay_cap_and_callbacks(self):
        items = [{"channel_id": f"c{i}", "to": f"u{i}@x.org", "subject": "s", "body": "b"} for i in range(4)]
        sleeps, persisted = [], []

        def fake_send(c, to, s, b):
            if to == "u1@x.org":
                raise MailError("boom")

        with mock.patch.object(mailer, "send_one", side_effect=fake_send):
            results = mailer.send_many(cfg(), items, delay_seconds=7, max_to_send=3,
                                       on_result=persisted.append, sleep=sleeps.append)
        self.assertEqual([r["ok"] for r in results], [True, False, True, False])
        self.assertTrue(results[3]["skipped"])
        self.assertEqual(results[1]["error"], "boom")
        self.assertEqual(sleeps, [7, 7])  # between attempts only, none after the cap
        self.assertEqual(len(persisted), 4)  # every outcome persisted immediately

    def test_send_many_continues_after_unexpected_error(self):
        items = [{"channel_id": f"c{i}", "to": f"u{i}@x.org", "subject": "s", "body": "b"} for i in range(3)]

        def fake_send(c, to, s, b):
            if to == "u1@x.org":
                raise ValueError("bad header")

        with mock.patch.object(mailer, "send_one", side_effect=fake_send):
            results = mailer.send_many(cfg(), items, delay_seconds=0)
        self.assertEqual([r["ok"] for r in results], [True, False, True])
        self.assertIn("ValueError", results[1]["error"])

    def test_send_many_zero_cap_sends_nothing(self):
        items = [{"channel_id": "c", "to": "u@x.org", "subject": "s", "body": "b"}]
        with mock.patch.object(mailer, "send_one") as m:
            results = mailer.send_many(cfg(), items, delay_seconds=0, max_to_send=0)
        m.assert_not_called()
        self.assertTrue(results[0]["skipped"])


if __name__ == "__main__":
    unittest.main()
