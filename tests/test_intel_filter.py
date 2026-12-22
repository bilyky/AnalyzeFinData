"""The intel marketing filter (research service domain) and its use in external_intel.

Daily-report review 2026-12-21: 49 of the 75 emails in PROD's intel caches were shop promos and
personal notices. The old check passed any email holding a "$" or a keyword
substring, read only text/plain, and never decoded the subject (reports showed "=?UTF-8?B?...").
"""
import unittest
from email.message import EmailMessage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from unittest import mock

from aether.services.research import api as research_api
from aether.services.research.domain import intel_filter as f

PROMO_RAW_SUBJECT = ("=?UTF-8?B?VXAgdG8gMzUlIE9GRiBzZWxlY3QgYXBwbGlhbmNlcz8gTm93IHdl?=\r\n"
                     " =?UTF-8?B?4oCZcmUgdGFsa2luZw==?=")


class DecodeSubjectTest(unittest.TestCase):
    def test_rfc2047_subject_is_decoded(self):
        self.assertEqual(f.decode_subject(PROMO_RAW_SUBJECT),
                         "Up to 35% OFF select appliances? Now we’re talking")

    def test_plain_and_empty_subjects(self):
        self.assertEqual(f.decode_subject("Time to Take Profits"), "Time to Take Profits")
        self.assertEqual(f.decode_subject(None), "")


class MessageTextTest(unittest.TestCase):
    def test_html_only_newsletter_gives_text(self):
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText("<html><body><p>Financial <b>sector</b> stocks</p><style>x{}</style></body></html>",
                            "html"))
        self.assertEqual(f.message_text(msg), "Financial sector stocks")

    def test_plain_part_wins_over_html(self):
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText("plain words", "plain"))
        msg.attach(MIMEText("<p>html words</p>", "html"))
        self.assertEqual(f.message_text(msg), "plain words")

    def test_single_part_and_attachment(self):
        msg = EmailMessage()
        msg.set_content("just text")
        self.assertEqual(f.message_text(msg).strip(), "just text")
        mixed = MIMEMultipart()
        att = MIMEText("attached", "plain")
        att.add_header("Content-Disposition", "attachment", filename="a.txt")
        mixed.attach(att)
        self.assertEqual(f.message_text(mixed), "")


class IntelVerdictTest(unittest.TestCase):
    def test_shop_promos_with_prices_are_skipped(self):
        for sender, subject, body in [
            ('"Lowe\'s Pro" <x@e.lowes.com>', "2 FREE power tools. Both DEWALT.", "Buy now, $199. Pick up today."),
            ('"Home Store" <x@home.example>', "Hurry! Final days to save up to $100", "Shop the sale $4.99"),
            ("Bargain Mart <x@mart.example>", "Restocked: Up to 90% off now", "Get coupon codes, $1 deals, best pick"),
            ('"SiriusXM" <x@siriusxm.example>', "14 days of holiday favorites for $4.", "Payment options."),
        ]:
            ok, why = f.intel_verdict(sender, subject, body)
            self.assertFalse(ok, (sender, why))

    def test_known_newsletter_sender_passes_without_finance_words(self):
        ok, why = f.intel_verdict('"TradeSmith\'s Market Minute" <x@tradesmith.example>',
                                  "Go Green for Tech Buying Opportunities", "")
        self.assertTrue(ok)
        self.assertEqual(why, "allowed sender")

    def test_unknown_sender_with_real_content_passes(self):
        ok, why = f.intel_verdict("New Letter <x@new.example>", "Two Themes to Own",
                                  "Three dividend stocks for the energy sector.")
        self.assertTrue(ok, why)
        self.assertIn("DIVIDEND", why)

    def test_cashtag_counts_but_a_price_does_not(self):
        self.assertEqual(f.finance_terms("buy $AAPL now"), {"CASHTAG"})
        self.assertEqual(f.finance_terms("only $4, save $300"), set())
        self.assertTrue(f.intel_verdict("x", "Stock alert", "buy $AAPL now!")[0])

    def test_whole_words_only(self):
        # "STOCKING", "SHARED" and "EFTPOS" are not finance words.
        self.assertEqual(f.finance_terms("stocking stuffers shared via EFTPOS"), set())
        self.assertEqual(f.finance_terms("S&P 500 and the NASDAQ"), {"S&P", "NASDAQ"})

    def test_allowed_sender_passes_before_the_subject_skip(self):
        # review of #363: "transaction" / "milestone" in a newsletter subject must not drop it
        self.assertEqual(f.intel_verdict("TradeSmith Daily", "Insider transaction alert", ""),
                         (True, "allowed sender"))
        self.assertTrue(f.intel_verdict("Chaikin PowerFeed", "Portfolio summary: 3 new picks", "")[0])

    def test_skip_subjects_still_apply_to_other_senders(self):
        self.assertEqual(f.intel_verdict("Shop <x@shop.example>", "Your receipt", "stocks earnings"),
                         (False, "skipped subject"))
        self.assertFalse(f.intel_verdict("x", "AETHER Daily Autopilot Report", "stocks earnings")[0])

    def test_config_list_replaces_the_default(self):
        self.assertTrue(f.intel_verdict("Acme Research <x@acme.example>", "Notes", "", ["acme research"])[0])
        self.assertFalse(f.intel_verdict("TradeSmith", "Notes", "", ["acme research"])[0])

    def test_api_exports(self):
        self.assertIs(research_api.intel_verdict, f.intel_verdict)
        self.assertEqual(research_api.API_VERSION, "0.3.0")


class ScanUsesTheFilterTest(unittest.TestCase):
    """fetch_idea_emails sends a newsletter to the AI, skips a promo, and counts the skip."""

    def _scan(self, raw_messages):
        import external_intel
        with mock.patch("external_intel.CFG") as cfg, \
             mock.patch("external_intel._log"), \
             mock.patch("imaplib.IMAP4_SSL") as imap_cls, \
             mock.patch("external_intel.os.path.exists", return_value=False), \
             mock.patch("external_intel.analyze_email_content", return_value=[]) as analyze, \
             mock.patch("extract_email_intel.extract", return_value={}):
            cfg.mailboxes = [{"email": "test@example.org", "password_env": "TEST_ENV_PASS",
                              "imap_server": "imap.example.org"}]
            cfg.smtp_password = "dummy"
            cfg.ai_max_intel_emails = 20
            cfg.ai_max_parallel_extractions = 1
            cfg.intel_allow_senders = []
            mail = mock.MagicMock()
            imap_cls.return_value = mail
            mail.select.return_value = ("OK", b"1")
            nums = " ".join(str(i + 1) for i in range(len(raw_messages))).encode()
            mail.search.side_effect = [("OK", [nums]), ("OK", [b""]), ("OK", [b""])]
            mail.fetch.side_effect = [("OK", [(None, m.as_bytes())]) for m in reversed(raw_messages)]
            external_intel.fetch_idea_emails()
        return analyze, external_intel

    @staticmethod
    def _mail(sender, subject, body, mid):
        m = EmailMessage()
        m["From"], m["Subject"], m["Message-ID"] = sender, subject, mid
        m.set_content(body)
        return m

    def test_promo_skipped_newsletter_kept(self):
        promo = self._mail('"Lowe\'s Pro" <x@e.lowes.com>', "Up to 50% OFF", "Buy now $199", "<m1>")
        letter = self._mail('"Dividend Dispatch" <x@dd.example>', "Thursday Edition", "Yields today", "<m2>")
        analyze, ei = self._scan([promo, letter])
        subjects = [c.args[0] for c in analyze.call_args_list]
        self.assertEqual(subjects, ["Thursday Edition"])
        self.assertEqual(ei.last_scan["skipped"], 1)
        self.assertEqual(ei.last_scan["candidates"], 1)

    def test_only_promos_reason_says_skipped(self):
        promo = self._mail("Bargain Mart <x@mart.example>", "Get coupon codes today", "$1 deals", "<m3>")
        _, ei = self._scan([promo])
        self.assertIn("1 skipped as marketing", ei.zero_ideas_reason())


if __name__ == "__main__":
    unittest.main()
