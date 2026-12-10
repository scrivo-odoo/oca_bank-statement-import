# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""The original currency and amount of a sheet row stay on the line only when Odoo can keep them there."""

from base64 import b64encode

from odoo.tests.common import TransactionCase


class TestOriginalCurrencyPair(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.mapping = cls.env["account.statement.import.sheet.mapping"].create(
            {
                "name": "Original currency pair",
                "header_lines_skip_count": 1,
                "float_thousands_sep": "none",
                "float_decimal_sep": "dot",
                "delimiter": "comma",
                "quotechar": '"',
                "timestamp_format": "%m/%d/%Y",
                "timestamp_column": "Date",
                "amount_type": "simple_value",
                "amount_column": "Amount",
                "original_currency_column": "OrigCcy",
                "original_amount_column": "OrigAmt",
                "description_column": "Label",
            }
        )
        cls.journal_ccy = cls.env.company.currency_id
        cls.usd = cls.env.ref("base.USD")
        cls.gbp = cls.env.ref("base.GBP")

    def _book(self, active):
        """Make exactly the currencies of `active` (plus the journal's) the active ones."""
        Currency = self.env["res.currency"]
        wanted = Currency.browse([c.id for c in active]) | self.journal_ccy
        Currency.search([("active", "=", True), ("id", "not in", wanted.ids)]).write({"active": False})
        wanted.write({"active": True})
        self.env.invalidate_all()

    def _import_rows(self, rows):
        """Import one file with a row per (label, amount, original currency, original amount); return its lines by label."""
        journal = self.env["account.journal"].create(
            {
                "name": "Pair bank",
                "type": "bank",
                "code": "PAIR",
                "company_id": self.env.company.id,
            }
        )
        csv = "Date,Label,Amount,OrigCcy,OrigAmt\n" + "".join(
            '"12/15/2026","%s","%s","%s","%s"\n' % row for row in rows
        )
        wizard = (
            self.env["account.statement.import"]
            .with_context(journal_id=journal.id)
            .create(
                {
                    "statement_filename": "pair.csv",
                    "statement_file": b64encode(csv.encode()).decode(),
                    "sheet_mapping_id": self.mapping.id,
                }
            )
        )
        wizard.import_file_button()
        lines = self.env["account.bank.statement.line"].search([("journal_id", "=", journal.id)])
        return {line.payment_ref: line for line in lines}

    def _import(self, amount, original_currency, original_amount):
        return self._import_rows([("pair", amount, original_currency, original_amount)])["pair"]

    def _assert_pair(self, line, currency, amount_currency):
        self.assertEqual(line.foreign_currency_id, currency)
        self.assertAlmostEqual(line.amount_currency, amount_currency)

    def _assert_no_pair(self, line):
        self.assertFalse(line.foreign_currency_id)
        self.assertFalse(line.amount_currency)

    # Inputs the pair stays on

    def test_debit_keeps_the_pair(self):
        self._book(self.usd)
        line = self._import("-50", "USD", "60")
        self.assertEqual(line.amount, -50)
        self._assert_pair(line, self.usd, -60)

    def test_credit_keeps_the_pair(self):
        self._book(self.usd)
        line = self._import("50", "USD", "60")
        self._assert_pair(line, self.usd, 60)

    def test_other_active_currency_keeps_the_pair_when_usd_is_inactive(self):
        self._book(self.gbp)
        line = self._import("-50", "GBP", "40")
        self._assert_pair(line, self.gbp, -40)

    def test_lowercase_code_is_the_same_currency(self):
        self._book(self.usd)
        line = self._import("-50", "usd", "60")
        self._assert_pair(line, self.usd, -60)

    def test_code_with_spaces_is_the_same_currency(self):
        self._book(self.usd)
        line = self._import("-50", " USD ", "60")
        self._assert_pair(line, self.usd, -60)

    # Inputs the line comes without the pair on, and the statement is imported

    def test_journal_currency_has_no_pair(self):
        self._book(self.usd)
        line = self._import("-50", self.journal_ccy.name, "-60")
        self.assertEqual(line.amount, -50)
        self._assert_no_pair(line)

    def test_unknown_code_has_no_pair(self):
        self._book(self.usd)
        line = self._import("-50", "XXQ", "60")
        self.assertEqual(line.amount, -50)
        self._assert_no_pair(line)

    def test_inactive_currency_has_no_pair(self):
        self._book(self.gbp)
        line = self._import("-50", "USD", "60")
        self.assertEqual(line.amount, -50)
        self._assert_no_pair(line)

    def test_one_active_currency_has_no_pair(self):
        self._book(self.env["res.currency"])
        line = self._import("-50", "USD", "60")
        self.assertEqual(line.amount, -50)
        self._assert_no_pair(line)

    def test_amount_without_code_has_no_pair(self):
        self._book(self.usd)
        line = self._import("-50", "", "60")
        self.assertEqual(line.amount, -50)
        self._assert_no_pair(line)

    def test_code_without_amount_has_no_pair(self):
        self._book(self.usd)
        line = self._import("-50", "USD", "")
        self._assert_no_pair(line)

    def test_code_with_zero_amount_has_no_pair(self):
        self._book(self.usd)
        line = self._import("-50", "USD", "0")
        self._assert_no_pair(line)

    def test_zero_line_amount_has_no_pair(self):
        self._book(self.usd)
        line = self._import("0", "USD", "60")
        self.assertEqual(line.amount, 0)
        self._assert_no_pair(line)

    # One file with good and bad rows side by side

    def test_bad_rows_do_not_refuse_the_good_one(self):
        self._book(self.gbp)
        lines = self._import_rows(
            [
                ("good", "-50", "GBP", "40"),
                ("unknown", "-30", "XXQ", "20"),
                ("inactive", "-20", "USD", "25"),
                ("no code", "-10", "", "12"),
            ]
        )
        self.assertEqual(set(lines), {"good", "unknown", "inactive", "no code"})
        self.assertEqual(lines["good"].statement_id, lines["unknown"].statement_id)
        self._assert_pair(lines["good"], self.gbp, -40)
        for label, amount in (("unknown", -30), ("inactive", -20), ("no code", -10)):
            self.assertEqual(lines[label].amount, amount)
            self._assert_no_pair(lines[label])
