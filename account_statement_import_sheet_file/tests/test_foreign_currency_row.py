# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from base64 import b64encode

from odoo.exceptions import UserError
from odoo.tests import TransactionCase


class TestForeignCurrencyRow(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.EUR").active = True
        cls.env.ref("base.USD").active = True
        cls.env.ref("base.GBP").active = True
        cls.journal_ccy = cls.env.company.currency_id
        cls.mapping = cls.env["account.statement.import.sheet.mapping"].create(
            {
                "name": "Foreign currency row",
                "header_lines_skip_count": 1,
                "float_thousands_sep": "none",
                "float_decimal_sep": "dot",
                "delimiter": "comma",
                "quotechar": '"',
                "timestamp_format": "%m/%d/%Y",
                "timestamp_column": "Date",
                "amount_type": "simple_value",
                "amount_column": "Amount",
                "currency_column": "Ccy",
                "description_column": "Label",
            }
        )

    def _import(self, rows, mapping=None):
        """Import a file with a row per (label, currency, amount).

        Returns the lines by label and the text of the notification the import
        showed ("" when it showed none).
        """
        journal = self.env["account.journal"].create(
            {
                "name": "Foreign row bank",
                "type": "bank",
                "code": "FROW",
                "company_id": self.env.company.id,
            }
        )
        csv = "Date,Label,Ccy,Amount,OrigCcy,OrigAmt\n" + "".join(
            '"12/15/2026","%s","%s","%s","%s","%s"\n' % (row + ("", ""))[:5]
            for row in rows
        )
        wizard = (
            self.env["account.statement.import"]
            .with_context(journal_id=journal.id)
            .create(
                {
                    "statement_filename": "rows.csv",
                    "statement_file": b64encode(csv.encode()).decode(),
                    "sheet_mapping_id": (mapping or self.mapping).id,
                }
            )
        )
        action = wizard.import_file_button()
        lines = self.env["account.bank.statement.line"].search(
            [("journal_id", "=", journal.id)]
        )
        return (
            {line.payment_ref: line.amount for line in lines},
            action.get("params", {}).get("message", ""),
        )

    def _refused(self, rows):
        with self.assertRaises(UserError) as caught:
            self._import(rows)
        return str(caught.exception)

    def test_rows_in_journal_currency_are_imported_silently(self):
        lines, message = self._import(
            [("a1", "EUR", "-10"), ("a2", "EUR", "20"), ("a3", "", "5")]
        )
        self.assertEqual(lines, {"a1": -10.0, "a2": 20.0, "a3": 5.0})
        self.assertEqual(message, "")

    def test_code_is_read_without_case_and_edge_spaces(self):
        lines, message = self._import(
            [("f1", "eur", "-10"), ("g1", " EUR ", "20"), ("g2", "   ", "5")]
        )
        self.assertEqual(lines, {"f1": -10.0, "g1": 20.0, "g2": 5.0})
        self.assertEqual(message, "")

    def test_file_with_no_row_in_journal_currency_is_refused_by_name(self):
        for rows in (
            [("b1", "USD", "-10")],
            [("c1", "USD", "-10"), ("c2", "GBP", "5"), ("c3", "usd", "1")],
        ):
            text = self._refused(rows)
            self.assertNotIn("already imported", text)
            self.assertIn("EUR", text)
            self.assertIn(str(len(rows)), text)
            for code in {row[1].upper() for row in rows}:
                self.assertIn(code, text)

    def test_refusal_names_an_unknown_code_too(self):
        text = self._refused([("x1", "XXQ", "-10")])
        self.assertNotIn("already imported", text)
        self.assertIn("XXQ", text)

    def test_mixed_file_imports_its_own_rows_and_names_the_skipped(self):
        lines, message = self._import(
            [
                ("d1", "EUR", "-10"),
                ("d2", "USD", "-7"),
                ("d3", "USD", "3"),
                ("e1", "XXQ", "1"),
            ]
        )
        self.assertEqual(lines, {"d1": -10.0})
        self.assertIn("3", message)
        self.assertIn("USD", message)
        self.assertIn("XXQ", message)
        self.assertIn("EUR", message)

    def test_mixed_file_with_the_foreign_row_first(self):
        lines, message = self._import([("j1", "USD", "-7"), ("j2", "EUR", "-10")])
        self.assertEqual(lines, {"j2": -10.0})
        self.assertIn("USD", message)

    def test_foreign_row_with_original_currency_columns_is_named_too(self):
        mapping = self.mapping.copy(
            {
                "name": "Foreign currency row with original currency",
                "original_currency_column": "OrigCcy",
                "original_amount_column": "OrigAmt",
            }
        )
        with self.assertRaises(UserError) as caught:
            self._import([("h1", "USD", "-10", "USD", "-11")], mapping)
        text = str(caught.exception)
        self.assertNotIn("already imported", text)
        self.assertIn("USD", text)
        self.assertIn("EUR", text)
