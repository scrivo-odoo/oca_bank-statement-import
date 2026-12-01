# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""An amount written with a separator the mapping does not name is refused."""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase
from odoo.tools import BinaryBytes

HEADER = '"Date","Label","Amount"\n'


class TestAmountSeparators(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.eur = cls.env.ref("base.EUR")
        cls.eur.write({"active": True})
        cls.journal = cls.env["account.journal"].create(
            {
                "name": "Bank separators probe",
                "code": "SEPCS",
                "type": "bank",
                "currency_id": cls.eur.id,
            }
        )

    def _mapping(self, thousands, decimal):
        return self.env["account.statement.import.sheet.mapping"].create(
            {
                "name": f"separators {thousands}/{decimal}",
                "header_lines_skip_count": 1,
                "footer_lines_skip_count": 0,
                "float_thousands_sep": thousands,
                "float_decimal_sep": decimal,
                "delimiter": "comma",
                "quotechar": '"',
                "timestamp_format": "%Y-%m-%d",
                "timestamp_column": "Date",
                "amount_type": "simple_value",
                "amount_column": "Amount",
                "description_column": "Label",
            }
        )

    def _import(self, mapping, amounts):
        rows = "".join(
            f'"2026-11-0{n}","Row {n}","{amount}"\n'
            for n, amount in enumerate(amounts, start=1)
        )
        return (
            self.env["account.statement.import"]
            .with_context(journal_id=self.journal.id)
            .create(
                {
                    "statement_filename": "separators-probe.csv",
                    "statement_file": BinaryBytes((HEADER + rows).encode()),
                    "sheet_mapping_id": mapping.id,
                }
            )
            .import_file_button()
        )

    def _amounts_in_the_journal(self):
        lines = self.env["account.bank.statement.line"].search(
            [("journal_id", "=", self.journal.id)]
        )
        return sorted(lines.mapped("amount"))

    def _assert_refused(self, mapping, amounts, cell):
        with self.assertRaises(UserError) as refusal:
            self._import(mapping, amounts)
        self.assertIn(cell, str(refusal.exception))
        self.assertEqual(self._amounts_in_the_journal(), [])

    def test_decimal_comma_under_a_decimal_point_mapping_is_refused(self):
        # 40,50 was read as 4050.0: the comma is dropped, no error is raised.
        self._assert_refused(self._mapping("none", "dot"), ["12.00", "40,50"], "40,50")

    def test_decimal_point_under_a_decimal_comma_mapping_is_refused(self):
        self._assert_refused(
            self._mapping("none", "comma"), ["12,00", "40.50"], "40.50"
        )

    def test_unnamed_thousands_comma_is_refused(self):
        # The mapping names no thousands separator: the file is not the layout
        # the mapping describes, and the cell is not guessed.
        self._assert_refused(self._mapping("none", "dot"), ["1,004.13"], "1,004.13")

    def test_amounts_in_the_form_of_the_mapping_are_read(self):
        self._import(self._mapping("none", "dot"), ["40.50", "-1004.13"])
        self.assertEqual(self._amounts_in_the_journal(), [-1004.13, 40.5])

    def test_the_thousands_separator_of_the_mapping_is_read(self):
        self._import(self._mapping("comma", "dot"), ["1,004.13"])
        self.assertEqual(self._amounts_in_the_journal(), [1004.13])

    def test_the_decimal_comma_of_the_mapping_is_read(self):
        self._import(self._mapping("dot", "comma"), ["1.004,13", "-40,50"])
        self.assertEqual(self._amounts_in_the_journal(), [-40.5, 1004.13])

    def test_a_currency_mark_and_spaces_around_the_amount_are_still_ignored(self):
        self._import(self._mapping("none", "dot"), ["EUR 40.50", " 12.00 "])
        self.assertEqual(self._amounts_in_the_journal(), [12.0, 40.5])

    def test_unnamed_comma_without_a_decimal_separator_is_refused(self):
        # With no decimal separator the last two digits are the cents: "1,000"
        # was read as 10.00.
        self._assert_refused(self._mapping("none", "none"), ["1,000"], "1,000")

    def test_unnamed_point_without_a_decimal_separator_is_refused(self):
        self._assert_refused(self._mapping("comma", "none"), ["1.000"], "1.000")

    def test_amounts_without_a_decimal_separator_are_read_as_cents(self):
        self._import(self._mapping("none", "none"), ["1000", "-250"])
        self.assertEqual(self._amounts_in_the_journal(), [-2.5, 10.0])

    def test_the_thousands_separator_without_a_decimal_separator_is_read(self):
        self._import(self._mapping("comma", "none"), ["1,000"])
        self.assertEqual(self._amounts_in_the_journal(), [10.0])

    def test_a_currency_mark_with_a_point_is_still_ignored(self):
        self._import(self._mapping("none", "comma"), ["kr. 40,50", "12,00 kr."])
        self.assertEqual(self._amounts_in_the_journal(), [12.0, 40.5])

    def test_an_unnamed_separator_in_the_number_beside_a_currency_mark_is_refused(
        self,
    ):
        self._assert_refused(
            self._mapping("none", "comma"), ["12,00", "kr. 40.50"], "kr. 40.50"
        )

    def test_a_thousands_and_decimal_amount_beside_a_currency_mark_is_read(self):
        self._import(self._mapping("dot", "comma"), ["kr. 1.000,50"])
        self.assertEqual(self._amounts_in_the_journal(), [1000.5])

    def test_a_separator_split_from_the_digits_by_text_is_refused(self):
        # The cleanup joins every digit of the cell, so "1 text,000" is the
        # number 1000 whatever the text between the digits says.
        self._assert_refused(
            self._mapping("none", "none"), ["1 text,000"], "1 text,000"
        )

    def test_a_decimal_separator_split_by_text_is_refused_under_a_named_mapping(
        self,
    ):
        self._assert_refused(
            self._mapping("none", "dot"), ["12.00", "40 EUR,50"], "40 EUR,50"
        )

    def test_text_around_the_digits_is_ignored_without_a_decimal_separator(self):
        self._import(self._mapping("none", "none"), ["kr. 1000", "-1000 EUR"])
        self.assertEqual(self._amounts_in_the_journal(), [-10.0, 10.0])

    # The cells below are the labelled sample of the class "an amount cell read
    # as another magnitude or another sign": each answer comes from what the
    # cell shows under the separators the mapping names, not from the code.

    def _parse(self, thousands, decimal, cell):
        parser = self.env["account.statement.import.sheet.parser"].with_context(
            journal_id=self.journal.id
        )
        return parser._parse_decimal(cell, self._mapping(thousands, decimal))

    def test_a_cell_in_the_form_the_mapping_names_is_read(self):
        read = [
            ("none", "dot", "40.50", 40.5),
            ("none", "comma", "40,50", 40.5),
            ("none", "none", "1000", 10.0),
            ("comma", "none", "1,000", 10.0),
            ("dot", "none", "1.000", 10.0),
            ("quote", "comma", "1'000,50", 1000.5),
            ("quote", "dot", "1'000.50", 1000.5),
            ("quote", "comma", "1'000'000,50", 1000000.5),
            ("dot", "comma", "1.234", 1234.0),
            ("comma", "dot", "1,234", 1234.0),
            ("comma", "dot", "1,000.50", 1000.5),
            ("dot", "comma", "1.000,50", 1000.5),
            ("comma", "dot", "1,000,000.50", 1000000.5),
            ("dot", "comma", "1.000.000", 1000000.0),
            # A currency mark and a sign around the number.
            ("none", "comma", "kr. 40,50", 40.5),
            ("none", "comma", "12,00 kr.", 12.0),
            ("none", "dot", "EUR 34.50", 34.5),
            ("none", "comma", "34,50 EUR", 34.5),
            ("none", "comma", "-kr. 40,50", -40.5),
            ("none", "comma", "kr. -40,50", -40.5),
            ("none", "comma", "+40,50", 40.5),
            ("none", "comma", "- 40,50", -40.5),
            # An apostrophe or a space between groups of three digits.
            ("none", "dot", "1 234.50", 1234.5),
            ("none", "comma", "1 000,50", 1000.5),
            ("none", "comma", "1 000,50", 1000.5),
            ("none", "comma", "1'000,50", 1000.5),
            ("none", "comma", "1’000,50", 1000.5),
        ]
        for thousands, decimal, cell, expected in read:
            with self.subTest(mapping=f"{thousands}/{decimal}", cell=cell):
                self.assertEqual(self._parse(thousands, decimal, cell), expected)

    def test_a_named_separator_where_the_decimals_stand_is_refused(self):
        # "40.50" under the default mapping (point for thousands, comma for
        # decimals) was read as 4050.0, a hundred times the cell.
        refused = [
            ("dot", "comma", "40.50"),
            ("comma", "dot", "40,50"),
            ("comma", "dot", "-40,50"),
            ("dot", "comma", "kr. 40.50"),
            ("quote", "comma", "1'00"),
            ("dot", "comma", "1.000.50"),
        ]
        for thousands, decimal, cell in refused:
            with self.subTest(mapping=f"{thousands}/{decimal}", cell=cell):
                with self.assertRaises(UserError):
                    self._parse(thousands, decimal, cell)

    def test_the_thousands_separator_after_the_decimal_one_is_refused(self):
        # "1,000.50" under point-thousands and comma-decimals was read as 1.0005.
        refused = [("dot", "comma", "1,000.50"), ("comma", "dot", "1.000,50")]
        for thousands, decimal, cell in refused:
            with self.subTest(mapping=f"{thousands}/{decimal}", cell=cell):
                with self.assertRaises(UserError):
                    self._parse(thousands, decimal, cell)

    def test_every_group_of_thousands_without_decimals_has_three_digits(self):
        # "1.23.456" was read as 123456 and "1.2.345" as 12345: only the last
        # group was looked at.
        refused = [
            ("dot", "comma", "1.23.456"),
            ("dot", "comma", "1.2.345"),
            ("comma", "dot", "1,23,456"),
            ("dot", "comma", "1234.567"),
            ("quote", "none", "1'23'456"),
            ("none", "none", "1 23 456"),
        ]
        for thousands, decimal, cell in refused:
            with self.subTest(mapping=f"{thousands}/{decimal}", cell=cell):
                with self.assertRaises(UserError):
                    self._parse(thousands, decimal, cell)

    def test_groups_of_three_digits_without_decimals_are_read(self):
        read = [
            ("dot", "comma", "1.234.567", 1234567.0),
            ("comma", "dot", "1,234,567", 1234567.0),
            ("none", "none", "1 234 567", 12345.67),
        ]
        for thousands, decimal, cell, expected in read:
            with self.subTest(mapping=f"{thousands}/{decimal}", cell=cell):
                self.assertEqual(self._parse(thousands, decimal, cell), expected)

    def test_every_group_of_thousands_with_decimals_has_three_digits(self):
        # "1.23.456,50" was read as 123456.5, and "12,34.56" as 1234.56: a
        # separator that does not stand between groups of three digits was
        # dropped because decimals followed.
        refused = [
            ("dot", "comma", "1.23.456,50"),
            ("comma", "dot", "1,23,456.50"),
            ("dot", "comma", "1.2.345,50"),
            ("dot", "comma", "12.34,56"),
            ("quote", "comma", "1'2'345,50"),
            ("comma", "dot", "12,34.56"),
            ("comma", "dot", "1234,567.89"),
            ("dot", "comma", "1234.567,89"),
        ]
        for thousands, decimal, cell in refused:
            with self.subTest(mapping=f"{thousands}/{decimal}", cell=cell):
                with self.assertRaises(UserError):
                    self._parse(thousands, decimal, cell)

    def test_groups_of_three_digits_with_decimals_are_read(self):
        read = [
            ("dot", "comma", "1.234.567,89", 1234567.89),
            ("comma", "dot", "1,234,567.89", 1234567.89),
            ("dot", "comma", "123.456,50", 123456.5),
            ("comma", "dot", "1,234.5", 1234.5),
        ]
        for thousands, decimal, cell, expected in read:
            with self.subTest(mapping=f"{thousands}/{decimal}", cell=cell):
                self.assertEqual(self._parse(thousands, decimal, cell), expected)

    def test_more_than_one_number_in_a_cell_is_refused(self):
        # "12 EUR 34.50" was read as 1234.5: the text between the numbers was
        # dropped and the two numbers were joined.
        refused = [
            ("none", "dot", "12 EUR 34.50"),
            ("none", "comma", "12 EUR 34,50"),
            ("none", "comma", "40,50 / 12,00"),
            ("none", "dot", "12 34.50"),
            ("none", "comma", "1 00,50"),
        ]
        for thousands, decimal, cell in refused:
            with self.subTest(mapping=f"{thousands}/{decimal}", cell=cell):
                with self.assertRaises(UserError):
                    self._parse(thousands, decimal, cell)

    def test_a_sign_the_import_does_not_read_is_not_dropped(self):
        # Brackets, a minus after the number and the typographic minus were
        # dropped, and the amount came out with the opposite sign.
        for cell in ["(40,50)", "(kr. 40,50)", "40,50-", "−40,50"]:
            with self.subTest(cell=cell):
                try:
                    result = self._parse("none", "comma", cell)
                except UserError:
                    continue
                self.assertNotEqual(result, 40.5)

    def test_the_default_mapping_refuses_a_decimal_point_through_the_import(self):
        self._assert_refused(self._mapping("dot", "comma"), ["12,00", "40.50"], "40.50")

    def test_two_numbers_in_a_cell_are_refused_through_the_import(self):
        self._assert_refused(
            self._mapping("none", "dot"), ["12.00", "12 EUR 34.50"], "12 EUR 34.50"
        )

    def test_a_number_in_brackets_is_refused_through_the_import(self):
        self._assert_refused(
            self._mapping("none", "comma"), ["12,00", "(40,50)"], "(40,50)"
        )
