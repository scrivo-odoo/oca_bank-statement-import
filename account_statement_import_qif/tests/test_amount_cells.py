# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""A QIF amount is read as the number it shows, or the file is refused."""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase
from odoo.tools import BinaryBytes


class TestAmountCells(TransactionCase):
    def _import(self, amount, number):
        journal = self.env["account.journal"].create(
            {
                "name": f"QIF amount probe {number}",
                "code": f"QA{number:03d}",
                "type": "bank",
                "currency_id": self.env.company.currency_id.id,
            }
        )
        data = f"!Type:Bank\nD11/02/2026\nT{amount}\nPSIA Paraugs\n^\n".encode()
        self.env["account.statement.import"].with_context(journal_id=journal.id).create(
            {
                "statement_filename": "amount-probe.qif",
                "statement_file": BinaryBytes(data),
            }
        ).import_file_button()
        return self.env["account.bank.statement.line"].search(
            [("journal_id", "=", journal.id)]
        )

    def test_an_amount_with_a_thousands_comma_is_read(self):
        read = [
            ("250.50", 250.5),
            ("-120.00", -120.0),
            ("40", 40.0),
            ("1,000", 1000.0),
            ("1,000.50", 1000.5),
            ("-1,234,567.89", -1234567.89),
        ]
        for number, (cell, expected) in enumerate(read, start=1):
            with self.subTest(cell=cell):
                self.assertEqual(
                    self._import(cell, number).mapped("amount"), [expected]
                )

    def test_a_comma_that_is_not_a_thousands_separator_is_refused(self):
        # "40,50" was read as 4050.0: the comma was dropped, no error was raised.
        for number, cell in enumerate(["40,50", "-40,50", "1,00", "12,34.56"], start=1):
            with self.subTest(cell=cell):
                with self.assertRaises(UserError) as refusal:
                    self._import(cell, number)
                self.assertIn(cell, str(refusal.exception))
                self.assertFalse(
                    self.env["account.bank.statement.line"].search(
                        [("payment_ref", "=", "SIA Paraugs")]
                    )
                )
