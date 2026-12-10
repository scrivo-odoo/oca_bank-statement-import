# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from base64 import b64encode
from io import BytesIO

import openpyxl

from odoo.exceptions import UserError
from odoo.tests import TransactionCase

HEADER = ["Date", "Label", "Ccy", "Amount", "OrigCcy", "OrigAmt", "TxId"]


class TestEmptyCellXlsx(TransactionCase):
    """An empty cell of an XLSX file reads as an empty cell of a CSV file."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.EUR").active = True
        cls.env.ref("base.USD").active = True
        cls.mapping = cls.env["account.statement.import.sheet.mapping"].create(
            {
                "name": "Empty cells",
                "header_lines_skip_count": 1,
                "float_thousands_sep": "none",
                "float_decimal_sep": "dot",
                "timestamp_format": "%m/%d/%Y",
                "timestamp_column": "Date",
                "amount_type": "simple_value",
                "amount_column": "Amount",
                "currency_column": "Ccy",
                "original_currency_column": "OrigCcy",
                "original_amount_column": "OrigAmt",
                "transaction_id_column": "TxId",
                "description_column": "Label",
            }
        )

    def _import(self, rows):
        """Import a workbook with a row per (label, currency, amount, original currency, original amount, id).

        A ``None`` is a cell left empty. Returns the lines of the journal by label.
        """
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(HEADER)
        for label, currency, amount, original_currency, original_amount, tx_id in rows:
            sheet.append(
                ["12/15/2026", label, currency, amount, original_currency, original_amount, tx_id]
            )
        stream = BytesIO()
        workbook.save(stream)
        journal = self.env["account.journal"].create(
            {
                "name": "Empty cell bank",
                "type": "bank",
                "code": "EMPC",
                "company_id": self.env.company.id,
            }
        )
        self.env["account.statement.import"].with_context(
            journal_id=journal.id
        ).create(
            {
                "statement_filename": "cells.xlsx",
                "statement_file": b64encode(stream.getvalue()).decode(),
                "sheet_mapping_id": self.mapping.id,
            }
        ).import_file_button()
        lines = self.env["account.bank.statement.line"].search(
            [("journal_id", "=", journal.id)]
        )
        return {line.payment_ref: line for line in lines}

    def test_a_row_with_an_empty_currency_cell_is_a_row_of_the_journal(self):
        lines = self._import(
            [("a1", None, "-10", None, None, "t1"), ("a2", "EUR", "20", None, None, "t2")]
        )
        self.assertEqual({k: v.amount for k, v in lines.items()}, {"a1": -10.0, "a2": 20.0})

    def test_a_row_with_an_empty_original_currency_cell_has_no_pair(self):
        lines = self._import([("b1", "EUR", "-10", None, "7", "t1")])
        self.assertFalse(lines["b1"].foreign_currency_id)

    def test_a_row_with_a_foreign_currency_is_still_not_a_row_of_the_journal(self):
        with self.assertRaises(UserError) as caught:
            self._import([("c1", "USD", "-10", None, None, "t1")])
        self.assertIn("USD", str(caught.exception))

    def test_empty_id_cells_do_not_make_one_id_for_all_rows(self):
        lines = self._import(
            [("d1", "EUR", "-10", None, None, None), ("d2", "EUR", "-20", None, None, None)]
        )
        self.assertEqual({k: v.amount for k, v in lines.items()}, {"d1": -10.0, "d2": -20.0})

    def test_an_empty_label_cell_is_not_the_text_none(self):
        lines = self._import([(None, "EUR", "-10", None, None, "t1")])
        self.assertEqual(list(lines), ["N/A"])
