# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""A line keeps the currency and the amount the bank names, on every path the bank can name them by.

The pair (`foreign_currency_id`, `amount_currency`) is taken from the first of these that passes: `InstdAmt`, `TxAmt` and the
own `Amt` of the transaction (of the entry itself when there is no transaction). A candidate passes when its code is another
currency than the one of the statement, that currency is active in the book, and the user works with several currencies.
The one transaction that is the whole entry also reads `InstdAmt` and then `TxAmt` of the entry, after its own.
A batch whose transactions are in another currency than the statement is split like any other batch: the
amount of a line is the amount of the transaction turned into the currency of the journal, and what the rounding leaves
of the booked amount goes to the largest line, so the lines add up to the entry.

The expected values are written from the input files, which are made up for these tests.
"""
from odoo.tests.common import TransactionCase
from odoo.tools import BinaryBytes

NS = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.04"


def amount(tag, currency, value, rate=None):
    """`<TxAmt>`, `<InstdAmt>` or `<CntrValAmt>` of an `AmtDtls`; `rate` is (source, target, rate) of its `CcyXchg`."""
    exchange = ""
    if rate:
        source, target, number = rate
        exchange = f"<CcyXchg><SrcCcy>{source}</SrcCcy><TrgtCcy>{target}</TrgtCcy><XchgRate>{number}</XchgRate></CcyXchg>"
    return f'<{tag}><Amt Ccy="{currency}">{value}</Amt>{exchange}</{tag}>'


def transaction(label, amount_details="", own_amount="", direction=""):
    """A TxDtls; `own_amount` is a bare `<Amt>` written straight under it, as some banks do."""
    indicator = f"<CdtDbtInd>{direction}</CdtDbtInd>" if direction else ""
    details = f"<AmtDtls>{amount_details}</AmtDtls>" if amount_details else ""
    return f"<TxDtls>{own_amount}{indicator}{details}<RmtInf><Ustrd>{label}</Ustrd></RmtInf></TxDtls>"


def entry(currency, value, transactions, amount_details="", direction="CRDT", ref="OA-1"):
    details = f"<AmtDtls>{amount_details}</AmtDtls>" if amount_details else ""
    return f"""<Ntry><Amt Ccy="{currency}">{value}</Amt><CdtDbtInd>{direction}</CdtDbtInd><Sts>BOOK</Sts>
<BookgDt><Dt>2026-10-10</Dt></BookgDt><ValDt><Dt>2026-10-10</Dt></ValDt><AcctSvcrRef>{ref}</AcctSvcrRef>{details}
<NtryDtls>{"".join(transactions)}</NtryDtls></Ntry>"""


def document(iban, currency, entries):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="{NS}"><BkToCstmrStmt>
<GrpHdr><MsgId>OA/0001</MsgId><CreDtTm>2026-10-11T08:00:00</CreDtTm></GrpHdr>
<Stmt><Id>OA/2026-10-10</Id><CreDtTm>2026-10-11T08:00:00</CreDtTm>
<Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>{currency}</Ccy></Acct>
{"".join(entries)}
</Stmt></BkToCstmrStmt></Document>""".encode()


class TestTheOriginalAmountOfAnEntry(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for code in ("EUR", "USD", "CHF"):
            cls.env.ref(f"base.{code}").write({"active": True})
        cls.env.ref("base.GBP").write({"active": False})
        cls.journals = {}
        for number, code in enumerate(("EUR", "USD"), start=1):
            iban = f"LV80BANK000043519500{number}"
            company = cls.env.company
            account = cls.env["res.partner.bank"].create(
                {"account_number": iban, "partner_id": company.partner_id.id, "company_id": company.id}
            )
            journal = cls.env["account.journal"].create(
                {
                    "name": f"Bank {code} original amount",
                    "code": f"OA{code}",
                    "type": "bank",
                    "bank_account_id": account.id,
                    "currency_id": cls.env.ref(f"base.{code}").id,
                }
            )
            cls.journals[code] = (iban, journal)

    def _import(self, currency, entries):
        iban, journal = self.journals[currency]
        self.env["account.statement.import"].create(
            {"statement_filename": "oa.xml", "statement_file": BinaryBytes(document(iban, currency, entries))}
        ).import_file_button()
        return self.env["account.bank.statement.line"].search([("journal_id", "=", journal.id)], order="sequence, id")

    def _pairs(self, lines):
        return [
            (round(line.amount, 2), line.foreign_currency_id.name or False, round(line.amount_currency, 2))
            for line in lines
        ]

    def _switch_the_book_to_one_currency_group(self):
        """The state Odoo itself leaves when only one currency is active: internal users do not get `group_multi_currency`."""
        self.env.ref("base.group_user").sudo()._remove_group(self.env.ref("base.group_multi_currency").sudo())

    # --- which node names the pair -------------------------------------------------------------------------------

    def test_a_transaction_that_names_its_amount_in_txamt_alone_has_the_pair(self):
        """5.50 EUR out, the bank names 6.30 USD in `TxAmt` of the transaction and no `InstdAmt` at all."""
        tx = transaction("t", amount("TxAmt", "USD", "6.30"))
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, "USD", -6.3)])

    def test_a_txamt_on_the_entry_is_read_when_the_only_transaction_names_nothing(self):
        tx = transaction("t")
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], amount_details=amount("TxAmt", "USD", "6.30"), direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, "USD", -6.3)])

    def test_an_instructed_amount_in_the_currency_of_the_statement_does_not_stop_the_search(self):
        """`InstdAmt` says 5.50 EUR (the statement's own currency, no pair) and `TxAmt` says 6.30 USD: the pair is the USD one."""
        details = amount("InstdAmt", "EUR", "5.50") + amount("TxAmt", "USD", "6.30")
        lines = self._import("EUR", [entry("EUR", "5.50", [transaction("t")], amount_details=details, direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, "USD", -6.3)])

    def test_the_transaction_is_read_before_the_entry(self):
        """The entry says 6.30 USD, its transaction 6.40 USD: the line is the transaction's: the transaction is read before its entry."""
        by_entry = amount("InstdAmt", "USD", "6.30")
        tx = transaction("t", amount("InstdAmt", "USD", "6.40") + amount("TxAmt", "USD", "6.50"))
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], amount_details=by_entry, direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, "USD", -6.4)])

    def test_an_amount_written_straight_under_the_transaction_has_the_pair(self):
        """`TxDtls/Amt` in another currency, the entry names nothing."""
        tx = transaction("t", own_amount='<Amt Ccy="USD">6.30</Amt>')
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, "USD", -6.3)])

    def test_an_instructed_amount_of_the_transaction_wins_over_a_txamt_of_the_entry(self):
        tx = transaction("t", amount("InstdAmt", "USD", "6.40"))
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], amount_details=amount("TxAmt", "USD", "6.50"), direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, "USD", -6.4)])

    def test_a_txamt_in_the_currency_of_the_statement_has_no_pair(self):
        tx = transaction("t", amount("TxAmt", "EUR", "5.50"))
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, False, 0.0)])

    def test_a_txamt_in_a_currency_that_is_switched_off_has_no_pair_and_the_line_loads(self):
        tx = transaction("t", amount("TxAmt", "GBP", "4.20"))
        lines = self._import("EUR", [entry("EUR", "4.90", [tx], direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-4.9, False, 0.0)])

    # --- the book works with one currency ------------------------------------------------------------------------

    def test_with_several_currencies_in_the_book_the_pair_is_kept(self):
        tx = transaction("t", amount("InstdAmt", "USD", "6.30"))
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, "USD", -6.3)])

    def test_with_one_currency_in_the_book_there_is_no_pair_and_the_line_loads(self):
        self._switch_the_book_to_one_currency_group()
        tx = transaction("t", amount("InstdAmt", "USD", "6.30"))
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, False, 0.0)])

    def test_with_one_currency_in_the_book_a_txamt_gives_no_pair_either(self):
        self._switch_the_book_to_one_currency_group()
        tx = transaction("t", amount("TxAmt", "USD", "6.30"))
        lines = self._import("EUR", [entry("EUR", "5.50", [tx], direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-5.5, False, 0.0)])

    # --- a batch in another currency than the journal ------------------------------------------------------------

    def test_an_entry_in_dollars_made_of_one_euro_transaction_keeps_the_euro_amount(self):
        """A dollar journal gets 500.00 USD; the bank says it was 252.00 EUR (`TxAmt` of the entry, `Amt` of the transaction)."""
        details = amount("TxAmt", "EUR", "252.00") + amount("CntrValAmt", "USD", "500.00", ("EUR", "USD", "1.9841"))
        tx = transaction("t", own_amount='<Amt Ccy="EUR">252.00</Amt>', direction="CRDT")
        lines = self._import("USD", [entry("USD", "500.00", [tx], amount_details=details)])
        self.assertEqual(self._pairs(lines), [(500.0, "EUR", 252.0)])

    def test_a_batch_in_euro_on_a_dollar_journal_is_split_and_adds_up_to_the_entry(self):
        """50000.00 USD booked; three transactions of 9564.99, 14347.48 and 23912.47 EUR (47824.94 EUR together).

        The rate of the file (1.0455, written as USD to EUR) is the wrong way round: 50000 / 47824.94 = 1.04548 dollars for a
        euro. Each transaction is 10000.00, 15000.00 and 25000.00 dollars.
        """
        entry_details = amount("TxAmt", "EUR", "47824.94", ("USD", "EUR", "1.0455"))
        txs = [
            transaction("a", amount("TxAmt", "EUR", "9564.99")),
            transaction("b", amount("TxAmt", "EUR", "14347.48")),
            transaction("c", amount("TxAmt", "EUR", "23912.47")),
        ]
        lines = self._import("USD", [entry("USD", "50000.00", txs, amount_details=entry_details)])
        self.assertEqual(
            self._pairs(lines),
            [(10000.0, "EUR", 9564.99), (15000.0, "EUR", 14347.48), (25000.0, "EUR", 23912.47)],
        )
        self.assertEqual(round(sum(lines.mapped("amount")), 2), 50000.0)

    def test_what_the_rounding_leaves_goes_to_the_largest_line(self):
        """50000.00 USD for 19962.03 + 24806.00 + 7991.28 EUR (52759.31 EUR, rate 0.9477): the lines round to 50000.01, the largest takes the cent back."""
        entry_details = amount("InstdAmt", "EUR", "52759.31") + amount("TxAmt", "EUR", "52759.31", ("EUR", "USD", "0.9477"))
        txs = [
            transaction("a", own_amount='<Amt Ccy="EUR">19962.03</Amt>'),
            transaction("b", own_amount='<Amt Ccy="EUR">24806.00</Amt>'),
            transaction("c", own_amount='<Amt Ccy="EUR">7991.28</Amt>'),
        ]
        lines = self._import("USD", [entry("USD", "50000.00", txs, amount_details=entry_details)])
        self.assertEqual([round(a, 2) for a in lines.mapped("amount")], [18918.02, 23508.64, 7573.34])
        self.assertEqual(round(sum(lines.mapped("amount")), 2), 50000.0)

    def test_a_batch_with_no_rate_anywhere_is_split_in_proportion_to_its_transactions(self):
        """33.00 USD for 10.00 and 20.00 EUR: the file names no rate, the lines are one third and two thirds."""
        txs = [transaction("a", amount("TxAmt", "EUR", "10.00")), transaction("b", amount("TxAmt", "EUR", "20.00"))]
        lines = self._import("USD", [entry("USD", "33.00", txs)])
        self.assertEqual(self._pairs(lines), [(11.0, "EUR", 10.0), (22.0, "EUR", 20.0)])

    def test_a_batch_of_a_debit_in_another_currency_keeps_the_minus_sign(self):
        txs = [transaction("a", amount("TxAmt", "EUR", "10.00")), transaction("b", amount("TxAmt", "EUR", "20.00"))]
        lines = self._import("USD", [entry("USD", "33.00", txs, direction="DBIT")])
        self.assertEqual(self._pairs(lines), [(-11.0, "EUR", -10.0), (-22.0, "EUR", -20.0)])

    def test_a_batch_in_two_currencies_is_split_by_the_rate_of_each_transaction(self):
        """100.00 EUR booked for 55.00 USD at 0.9 (49.50 EUR) and 40.00 CHF at 1.25 (50.00 EUR): the 0.50 left goes to the larger line."""
        txs = [
            transaction("a", amount("TxAmt", "USD", "55.00", ("USD", "EUR", "0.9"))),
            transaction("b", amount("TxAmt", "CHF", "40.00", ("CHF", "EUR", "1.25"))),
        ]
        lines = self._import("EUR", [entry("EUR", "100.00", txs)])
        self.assertEqual(self._pairs(lines), [(49.5, "USD", 55.0), (50.5, "CHF", 40.0)])
        self.assertEqual(round(sum(lines.mapped("amount")), 2), 100.0)

    def test_a_batch_in_the_currency_of_the_journal_that_does_not_add_up_stays_one_line(self):
        """The rule for a batch in the journal's own currency is not changed: the booked amount is the line."""
        txs = [transaction("a", amount("TxAmt", "EUR", "6.00")), transaction("b", amount("TxAmt", "EUR", "3.00"))]
        lines = self._import("EUR", [entry("EUR", "10.00", txs)])
        self.assertEqual(self._pairs(lines), [(10.0, False, 0.0)])

    def test_a_batch_in_the_currency_of_the_journal_that_adds_up_is_split_as_before(self):
        txs = [transaction("a", amount("TxAmt", "EUR", "6.00")), transaction("b", amount("TxAmt", "EUR", "4.00"))]
        lines = self._import("EUR", [entry("EUR", "10.00", txs)])
        self.assertEqual(self._pairs(lines), [(6.0, False, 0.0), (4.0, False, 0.0)])

    def test_a_batch_keeps_the_rate_of_each_transaction(self):
        """230.00 USD for two payments of 100.00 EUR at 1.10 and at 1.20: the lines are 110.00 and 120.00, not 115.00 twice."""
        entry_details = amount("TxAmt", "EUR", "200.00")
        txs = [
            transaction("a", amount("TxAmt", "EUR", "100.00", ("EUR", "USD", "1.10"))),
            transaction("b", amount("TxAmt", "EUR", "100.00", ("EUR", "USD", "1.20"))),
        ]
        lines = self._import("USD", [entry("USD", "230.00", txs, amount_details=entry_details)])
        self.assertEqual(self._pairs(lines), [(110.0, "EUR", 100.0), (120.0, "EUR", 100.0)])


    def test_two_rates_on_both_sides_of_one_are_each_the_rate_of_its_own_transaction(self):
        """Two transactions of 100.00 EUR at 0.90 and at 1.20 (EUR to USD), the entry 210.00 USD: 90.00 and 120.00."""
        txs = [
            transaction("a", amount("TxAmt", "EUR", "100.00", ("EUR", "USD", "0.90"))),
            transaction("b", amount("TxAmt", "EUR", "100.00", ("EUR", "USD", "1.20"))),
        ]
        lines = self._import("USD", [entry("USD", "210.00", txs)])
        self.assertEqual(self._pairs(lines), [(90.0, "EUR", 100.0), (120.0, "EUR", 100.0)])

    def test_a_rate_written_the_other_way_round_is_turned_by_the_amount_of_its_own_transaction(self):
        """The transaction says 100.00 EUR and 120.00 USD, and the rate 0.8333333, the way round that does not give 120.00 USD."""
        txs = [
            transaction(
                "a",
                amount("TxAmt", "EUR", "100.00", ("EUR", "USD", "0.8333333")),
                own_amount='<Amt Ccy="USD">120.00</Amt>',
            ),
            transaction("b", amount("TxAmt", "EUR", "100.00", ("EUR", "USD", "1.10"))),
        ]
        lines = self._import("USD", [entry("USD", "230.00", txs, amount_details=amount("TxAmt", "EUR", "200.00"))])
        self.assertEqual(self._pairs(lines), [(120.0, "EUR", 100.0), (110.0, "EUR", 100.0)])

    def test_a_rate_written_the_other_way_round_is_turned_by_the_total_of_the_batch(self):
        """`Btch/TtlAmt` says 200.00 EUR for 240.00 USD; the rate 0.8333333 of both transactions gives 166.67 the way it is written, so the total turns it."""
        txs = [
            transaction("a", amount("TxAmt", "EUR", "100.00", ("EUR", "USD", "0.8333333"))),
            transaction("b", amount("TxAmt", "EUR", "100.00", ("EUR", "USD", "0.8333333"))),
        ]
        total = '<NtryDtls><Btch><TtlAmt Ccy="EUR">200.00</TtlAmt></Btch>'
        batch = entry("USD", "240.00", txs, amount_details=amount("TxAmt", "EUR", "200.00")).replace("<NtryDtls>", total, 1)
        lines = self._import("USD", [batch])
        self.assertEqual(self._pairs(lines), [(120.0, "EUR", 100.0), (120.0, "EUR", 100.0)])
