"""python3 tests/test_sorting.py: newsletters of shops that nothing in the headers gives away."""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "collector"))
import mailbox_scan as ms  # noqa: E402

SHOP = {"shop.example": "shop"}


def sort(mails, types=SHOP):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE msgs (folder, uid, addr, subject, list_id, unsub_http, unsub_mailto, one_click, flags, cat, received)")
    db.execute("CREATE TABLE overrides (k, cat)")
    db.executemany("INSERT INTO msgs VALUES ('INBOX', ?, ?, ?, '', '', '', 0, '', 'primary', 0)", [(i, *m) for i, m in enumerate(mails)])
    return [r[4] for r in ms.sort_mail(db, ["INBOX"], types)]


class Sorting(unittest.TestCase):
    ADS = [("info@shop.example", s) for s in ("Spar 20%", "Weekendtilbud", "SALE slutter i dag", "Se vores nye lamper", "Klar til sommer?")]

    def test_newsletter_without_unsubscribe(self):
        self.assertEqual(sort(self.ADS), ["promotions"] * 5)
        self.assertEqual(sort(self.ADS, {"shop.example": "industry"})[3], "primary")

    def test_unknown_company(self):
        got = sort(self.ADS * 4 + [("info@shop.example", s) for s in ("Ordre opdatering", "Velkommen", "Re: Ordre 4525 bekræftet")], {"x.example": "bank"})
        self.assertEqual(got, ["promotions"] * 20 + ["transactions", "primary", "primary"])
        some = [("support@shop.example", s) for s in ("Up to 70% off", "Holiday Sale", "Shop deals", *("New crews",) * 6)]
        self.assertEqual(sort(some, {"x.example": "bank"}), ["promotions"] * 9)
        self.assertEqual(sort(some[2:], {"x.example": "bank"}), ["primary"] * 7)
        self.assertEqual(sort([("peter@shop.example", s) for _, s in self.ADS], {"x.example": "bank"}), ["primary"] * 5)

    def test_order_mail_of_the_same_address_stays_out(self):
        got = sort(self.ADS + [("info@shop.example", s) for s in ("Ordrekvittering", "Returlabel", "Opdatering vedr. reklamationssag 7418", "SV: Spar 20%")])
        self.assertEqual(got[5:], ["transactions", "transactions", "transactions", "primary"])

    def test_shop_address_that_does_not_advertise(self):
        self.assertEqual(sort([("support@shop.example", "Hej Peter")] * 6), ["primary"] * 6)

    def test_newsletter_host(self):
        ads = [("tips@email.park.example", s) for _, s in self.ADS]
        self.assertEqual(sort(ads, {"park.example": "entertainment"}), ["promotions"] * 5)
        self.assertEqual(sort(ads + [("show@email.park.example", "Tre musicaloplevelser")], {"park.example": "leisure"})[5], "promotions")

    def test_nl_host(self):
        got = sort([("air@nl.air.example", s) for s in ("Her er 3000 Ekstrapoint", "Re: Min rejse")], {"air.example": "travel"})
        self.assertEqual(got, ["promotions", "primary"])

    def test_just_under_a_third(self):
        some = [("hello@shop.example", s) for s in ("Up to 70% off", "Holiday Sale", "Shop deals", *("New crews",) * 7)]
        self.assertEqual(sort(some, {"x.example": "bank"}), ["promotions"] * 10)

    def test_meant_for_you(self):
        own = [("info@shop.example", s) for s in ("Your newsletter registration", "DPD Paket Info Email", "Our GDPR compliance")]
        self.assertEqual(sort(self.ADS * 4 + own, {"x.example": "bank"})[20:], ["primary"] * 3)

    def test_bank_named_after_saving(self):
        self.assertFalse(ms.PROMO_SUBJECT.search("Evaluering af møde i Lån & Spar"))
        self.assertTrue(ms.PROMO_SUBJECT.search("Køb nu og spar"))

    def test_notices(self):
        self.assertEqual(sort([("post@bank.example", f"Ny besked {i}") for i in range(20)]), ["updates"] * 20)
        self.assertEqual(sort([("peter@bank.example", f"SV: Ny besked {i}") for i in range(20)]), ["primary"] * 20)
        self.assertEqual(sort([("peter@gmail.com", "Billeder")] * 20), ["primary"] * 20)

    def test_no_reply_with_underscore(self):
        self.assertEqual(sort([("no_reply@app.example", "Dit abonnement udløber")]), ["updates"])


if __name__ == "__main__":
    unittest.main()
