# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""A CAMT entry that names the amount in the currency of the payment keeps that currency and that amount.

The amount in the original currency is `InstdAmt/Amt` of the entry's `AmtDtls` (or of a `TxDtls`), with the currency in its
`Ccy` attribute. The line of the book takes it as `foreign_currency_id` and `amount_currency`, with the sign of `amount`.
An entry that names only the rate (`CcyXchg` under `TxAmt`, the form Revolut writes) names no amount in the other currency:
the amount is not worked out from the rate, the line comes without the pair and the statement is accepted as before.

What the tests expect is written here from the input entries. Files are made up; none holds data of a bank or a firm.
"""
from odoo.tests.common import TransactionCase
from odoo.tools import BinaryBytes

NS = {"053": "urn:iso:std:iso:20022:tech:xsd:camt.053.001.12", "054": "urn:iso:std:iso:20022:tech:xsd:camt.054.001.12"}
OWN_IBAN = "LV80BANK0000435195001"


def entry(amount, direction="DBIT", ref="FX-0001", details="", tx_details=""):
    """One booked entry in EUR: `details` goes under AmtDtls of the entry, `tx_details` into a TxDtls under NtryDtls."""
    amount_details = f"<AmtDtls>{details}</AmtDtls>" if details else ""
    return f"""<Ntry>
<Amt Ccy="EUR">{amount}</Amt><CdtDbtInd>{direction}</CdtDbtInd><Sts>BOOK</Sts>
<BookgDt><Dt>2026-10-10</Dt></BookgDt><ValDt><Dt>2026-10-10</Dt></ValDt>
<AcctSvcrRef>{ref}</AcctSvcrRef>{amount_details}
<NtryDtls><TxDtls>{tx_details}<RmtInf><Ustrd>Card payment {ref}</Ustrd></RmtInf></TxDtls></NtryDtls>
</Ntry>"""


def instructed(currency, amount):
    ccy = f' Ccy="{currency}"' if currency else ""
    return f"<InstdAmt><Amt{ccy}>{amount}</Amt></InstdAmt>"


def document(entries, version="053"):
    root, message = ("BkToCstmrStmt", "Stmt") if version == "053" else ("BkToCstmrDbtCdtNtfctn", "Ntfctn")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="{NS[version]}"><{root}>
<GrpHdr><MsgId>FXPROBE/0001</MsgId><CreDtTm>2026-10-11T08:00:00</CreDtTm></GrpHdr>
<{message}><Id>FXPROBE/2026-10-10</Id><CreDtTm>2026-10-11T08:00:00</CreDtTm>
<Acct><Id><IBAN>{OWN_IBAN}</IBAN></Id><Ccy>EUR</Ccy></Acct>
{"".join(entries)}
</{message}></{root}></Document>""".encode()


class TestACamtEntryKeepsTheCurrencyTheBankNamed(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.eur = cls.env.ref("base.EUR")
        cls.eur.write({"active": True})
        cls.env.ref("base.USD").write({"active": True})
        cls.env.ref("base.GBP").write({"active": False})
        company = cls.env.company
        own_account = cls.env["res.partner.bank"].create(
            {"account_number": OWN_IBAN, "partner_id": company.partner_id.id, "company_id": company.id}
        )
        cls.journal = cls.env["account.journal"].create(
            {
                "name": "Bank FX probe",
                "code": "FXPRB",
                "type": "bank",
                "bank_account_id": own_account.id,
                "currency_id": cls.eur.id,
            }
        )

    def _import(self, data):
        return (
            self.env["account.statement.import"]
            .create({"statement_filename": "fx-probe.xml", "statement_file": BinaryBytes(data)})
            .import_file_button()
        )

    def _lines(self):
        return self.env["account.bank.statement.line"].search([("journal_id", "=", self.journal.id)])

    def _one_line(self, data):
        self._import(data)
        lines = self._lines()
        self.assertEqual(len(lines), 1, "the import should have made exactly one line")
        return lines

    def _assert_no_pair(self, line):
        self.assertFalse(line.foreign_currency_id)
        self.assertEqual(line.amount_currency, 0.0)

    def test_a_debit_with_an_instructed_amount_keeps_the_dollars(self):
        """5.50 EUR left the account for a purchase of 6.30 USD."""
        line = self._one_line(document([entry("5.50", details=instructed("USD", "6.30"))]))
        self.assertEqual(line.foreign_currency_id.name, "USD")
        self.assertEqual(round(line.amount_currency, 2), -6.30)
        self.assertEqual(round(line.amount, 2), -5.50)

    def test_a_credit_with_an_instructed_amount_has_the_plus_sign(self):
        line = self._one_line(document([entry("100.00", "CRDT", details=instructed("USD", "110.50"))]))
        self.assertEqual(line.foreign_currency_id.name, "USD")
        self.assertEqual(round(line.amount_currency, 2), 110.5)

    def test_an_instructed_amount_inside_the_transaction_details_is_read(self):
        line = self._one_line(document([entry("5.50", tx_details=f"<AmtDtls>{instructed('USD', '6.30')}</AmtDtls>")]))
        self.assertEqual(line.foreign_currency_id.name, "USD")
        self.assertEqual(round(line.amount_currency, 2), -6.30)

    def test_a_notification_is_read_the_same_way(self):
        """camt.054 goes through the same parser."""
        line = self._one_line(document([entry("5.50", details=instructed("USD", "6.30"))], version="054"))
        self.assertEqual(line.foreign_currency_id.name, "USD")
        self.assertEqual(round(line.amount_currency, 2), -6.30)

    def test_a_currency_switched_off_in_the_book_has_no_pair_and_the_statement_loads(self):
        """Odoo refuses to post a line in an inactive currency, which would refuse the whole statement: the line comes without the pair."""
        self.assertFalse(self.env.ref("base.GBP").active)
        line = self._one_line(document([entry("4.90", details=instructed("GBP", "4.20"))]))
        self._assert_no_pair(line)
        self.assertEqual(round(line.amount, 2), -4.9)

    def test_an_entry_without_an_exchange_has_no_pair(self):
        self._assert_no_pair(self._one_line(document([entry("12.00")])))

    def test_an_instructed_amount_in_the_currency_of_the_entry_has_no_pair(self):
        self._assert_no_pair(self._one_line(document([entry("12.00", details=instructed("EUR", "12.00"))])))

    def test_a_rate_without_an_instructed_amount_has_no_pair_and_the_statement_is_accepted(self):
        """The form of Revolut: the amount of the entry in EUR and `CcyXchg` with the rate. The amount in USD is not the file's to give, so it is not worked out."""
        rate = (
            '<TxAmt><Amt Ccy="EUR">5.50</Amt><CcyXchg><SrcCcy>EUR</SrcCcy><TrgtCcy>USD</TrgtCcy>'
            "<UnitCcy>EUR</UnitCcy><XchgRate>1.1454545455</XchgRate></CcyXchg></TxAmt>"
        )
        line = self._one_line(document([entry("5.50", details=rate)]))
        self._assert_no_pair(line)
        self.assertEqual(round(line.amount, 2), -5.50)

    def test_a_code_the_book_does_not_know_has_no_pair_and_the_line_loads(self):
        line = self._one_line(document([entry("5.50", details=instructed("ZZZ", "6.30"))]))
        self._assert_no_pair(line)
        self.assertEqual(round(line.amount, 2), -5.50)

    def _batch(self, entry_details, parts):
        """One entry of 10.00 EUR made of two transactions of 6.00 and 4.00, each with the TxDtls in `parts`."""
        tx = "".join(
            f'<TxDtls><AmtDtls><TxAmt><Amt Ccy="EUR">{amount}</Amt></TxAmt>{extra}</AmtDtls>'
            f"<RmtInf><Ustrd>Part {amount}</Ustrd></RmtInf></TxDtls>"
            for amount, extra in parts
        )
        amount_details = f"<AmtDtls>{entry_details}</AmtDtls>" if entry_details else ""
        return f"""<Ntry><Amt Ccy="EUR">10.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>BOOK</Sts>
<BookgDt><Dt>2026-10-10</Dt></BookgDt><ValDt><Dt>2026-10-10</Dt></ValDt><AcctSvcrRef>FX-BATCH</AcctSvcrRef>
{amount_details}<NtryDtls>{tx}</NtryDtls></Ntry>"""

    def test_the_instructed_amount_of_a_whole_batch_is_not_given_to_a_part_of_it(self):
        """The entry says 11.00 USD for all 10.00 EUR; one part of 6.00 EUR is not 11.00 USD."""
        batch = self._batch(instructed("USD", "11.00"), [("6.00", ""), ("4.00", "")])
        self._import(document([batch]))
        lines = self._lines()
        self.assertEqual(sorted(round(a, 2) for a in lines.mapped("amount")), [-6.0, -4.0])
        for line in lines:
            self._assert_no_pair(line)

    def test_each_part_of_a_batch_keeps_its_own_instructed_amount(self):
        batch = self._batch("", [("6.00", instructed("USD", "6.60")), ("4.00", instructed("USD", "4.40"))])
        self._import(document([batch]))
        by_amount = {round(line.amount, 2): line for line in self._lines()}
        self.assertEqual(
            {amount: (line.foreign_currency_id.name, round(line.amount_currency, 2)) for amount, line in by_amount.items()},
            {-6.0: ("USD", -6.6), -4.0: ("USD", -4.4)},
        )

    def test_an_instructed_amount_without_a_currency_or_with_no_number_has_no_pair(self):
        entries = [
            entry("1.00", ref="B-1", details=instructed(None, "6.30")),
            entry("2.00", ref="B-2", details=instructed("USD", "0.00")),
            entry("3.00", ref="B-3", details=instructed("USD", "six")),
        ]
        self._import(document(entries))
        lines = self._lines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self._assert_no_pair(line)

    def test_a_transaction_that_contradicts_the_entry_in_direction_has_no_pair(self):
        """The entry says 5.00 EUR went out and its only transaction says 6.00 USD came in: they cannot be one payment, so the line keeps the amount of the entry and gets no pair."""
        details = f"<CdtDbtInd>CRDT</CdtDbtInd><AmtDtls>{instructed('USD', '6.00')}</AmtDtls>"
        line = self._one_line(document([entry("5.00", "DBIT", tx_details=details)]))
        self.assertEqual(round(line.amount, 2), -5.0)
        self._assert_no_pair(line)

    def test_a_transaction_that_agrees_with_the_entry_in_direction_keeps_its_pair(self):
        details = f"<CdtDbtInd>DBIT</CdtDbtInd><AmtDtls>{instructed('USD', '6.00')}</AmtDtls>"
        line = self._one_line(document([entry("5.00", "DBIT", tx_details=details)]))
        self.assertEqual(line.foreign_currency_id.name, "USD")
        self.assertEqual((round(line.amount, 2), round(line.amount_currency, 2)), (-5.0, -6.0))

    def test_an_instructed_amount_that_is_no_finite_number_has_no_pair_and_the_statement_loads(self):
        """NaN, the infinities and a number too big for a float are numbers to `float()` and no amount of money; the entry beside them with a real amount keeps its pair."""
        entries = [
            entry("1.00", ref=f"V-{index}", details=instructed("USD", text))
            for index, text in enumerate(("NaN", "Infinity", "-Infinity", "1e999"))
        ] + [entry("2.00", ref="V-OK", details=instructed("USD", "2.20"))]
        self._import(document(entries))
        lines = self._lines()
        self.assertEqual(len(lines), 5)
        paired = lines.filtered("foreign_currency_id")
        self.assertEqual([(round(line.amount, 2), round(line.amount_currency, 2)) for line in paired], [(-2.0, -2.2)])
        for line in lines - paired:
            self._assert_no_pair(line)

