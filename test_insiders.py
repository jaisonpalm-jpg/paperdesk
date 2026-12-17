import unittest
import catalysts

T = 1_800_000_000.0   # 2027-01-15


def form4(name, title, rows, director=False):
    tx = "".join(f"""<nonDerivativeTransaction><transactionDate><value>{d}</value></transactionDate>
      <transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
      <transactionAmounts><transactionShares><value>{sh}</value></transactionShares><transactionPricePerShare><value>{px}</value></transactionPricePerShare>
      <transactionAcquiredDisposedCode><value>{ad}</value></transactionAcquiredDisposedCode></transactionAmounts></nonDerivativeTransaction>""" for d, code, sh, px, ad in rows)
    rel = f"<isDirector>{'1' if director else '0'}</isDirector>" + (f"<isOfficer>1</isOfficer><officerTitle>{title}</officerTitle>" if title else "")
    return f"""<?xml version="1.0"?><ownershipDocument><issuer><issuerTradingSymbol>ACME</issuerTradingSymbol></issuer>
      <reportingOwner><reportingOwnerId><rptOwnerName>{name}</rptOwnerName></reportingOwnerId><reportingOwnerRelationship>{rel}</reportingOwnerRelationship></reportingOwner>
      <nonDerivativeTable>{tx}</nonDerivativeTable></ownershipDocument>""".encode()


DOCS = {"000111": form4("DOE JANE", "Chief Executive Officer", [("2027-01-10", "P", 10000, 120.0, "A"), ("2027-01-10", "S", 500, 121.0, "D")]),
        "000222": form4("ROE RICHARD", "", [("2027-01-12", "P", 2000, 118.5, "A")], director=True),
        "000333": form4("POE ED", "CFO", [("2027-01-13", "M", 5000, 0, "A"), ("2027-01-13", "S", 5000, 119, "D")])}


class Fake:
    def __init__(self): self.raw = []
    def json(self, url, body=None, headers=None):
        if "company_tickers" in url: return {"0": {"cik_str": 1234, "ticker": "ACME"}}
        return {"filings": {"recent": {"form": ["4", "8-K", "4", "4", "4"], "filingDate": ["2027-01-14", "2027-01-13", "2027-01-13", "2027-01-12", "2026-11-01"],
                                       "accessionNumber": ["0000-26-000333", "x", "0000-26-000222", "0000-26-000111", "0000-26-000999"],
                                       "primaryDocument": ["xslF345X05/f.xml", "a.htm", "xslF345X05/f.xml", "xslF345X05/f.xml", "xslF345X05/f.xml"], "items": ["", "8.01", "", "", ""]}}}
    def get(self, url, headers=None):
        self.raw.append((url, headers)); return DOCS[url.split("/")[-2][-6:]]


class InsiderTests(unittest.TestCase):
    def test_parse_keeps_only_open_market_buys(self):
        out = catalysts.parse_form4(DOCS["000111"])
        self.assertEqual(len(out), 1); self.assertEqual(out[0]["usd"], 1_200_000); self.assertEqual(out[0]["title"], "Chief Executive Officer")
        self.assertEqual(catalysts.parse_form4(DOCS["000333"]), [])                     # an option exercise and a sale are not buys
        self.assertEqual(catalysts.parse_form4(DOCS["000222"])[0]["title"], "Director")

    def test_a_cluster_is_reported_and_each_form_is_read_once(self):
        f = Fake(); c = catalysts.Catalysts(f.json, {"SEC_USER_AGENT": "Echelon 21 paperdesk a@b.com"}, now=lambda: T, get_raw=f.get)
        i = c.insiders("ACME")
        self.assertEqual(i["people"], 2); self.assertEqual(i["usd"], 1_200_000 + 237_000); self.assertTrue(i["cluster"])
        self.assertEqual(len(f.raw), 3)                                                  # the November filing is too old
        self.assertTrue(all("/xslF345X05/" not in u and u.endswith("/f.xml") for u, h in f.raw))
        self.assertTrue(all(h["User-Agent"].startswith("Echelon 21") for u, h in f.raw))
        note = c.insider_note("ACME")
        self.assertIn("Insider buying cluster", note); self.assertIn("2 insiders bought $1.4M", note); self.assertIn("Chief Executive Officer Doe Jane $1.2M", note)
        c.insiders("ACME"); self.assertEqual(len(f.raw), 3)
        self.assertIn("Insider buying cluster", c.line("ACME"))

    def test_none_for_crypto_and_quiet_when_off(self):
        f = Fake(); c = catalysts.Catalysts(f.json, {}, now=lambda: T)
        self.assertIsNone(c.insiders("ACME")); self.assertEqual(c.insider_note("BTC/USD"), "")


if __name__ == "__main__":
    unittest.main()
