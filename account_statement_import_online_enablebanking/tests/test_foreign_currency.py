# Copyright 2026 Konstantins Deruks
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""A line the bank paid in another currency keeps that currency and the amount the bank named in it.

Enable Banking names the original amount of a cross-currency payment in `exchange_rate.instructed_amount`
(`currency` and `amount`, both as the API returns them: text). The line of the book takes it as `foreign_currency_id`
and `amount_currency`, with the sign of `amount`. What the bank did not name is not made up: a rate alone gives no
amount in the other currency (the answer names no source and no target of the rate), so such a line comes without the pair.

What the tests expect is written here from the input lines, not read back from the code. The pairs: a payment in another
currency lands with it (debit, credit), and a payment that names no other currency, the same currency, a rate without
an amount, a code the book does not know or has switched off, or a malformed member lands as before, without the pair
and without a failed pull.
"""
from datetime import datetime

from odoo.tests import tagged

from .test_enablebanking import EnableBankingCase, line

OCTOBER = (datetime(2026, 10, 1), datetime(2026, 10, 31))


def instructed(currency, amount, **member):
    """The `exchange_rate` member of a transaction that was paid in `currency`, `amount` of it."""
    return {"exchange_rate": {"instructed_amount": {"currency": currency, "amount": amount}, **member}}


@tagged("post_install", "-at_install")
class TestALineKeepsTheCurrencyTheBankNamed(EnableBankingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.USD").active = True
        cls.env.ref("base.GBP").active = False

    def one_line(self):
        lines = self.lines()
        self.assertEqual(len(lines), 1, "the pull should have made exactly one line")
        return lines

    def test_a_debit_paid_in_dollars_keeps_the_dollars(self):
        """5.50 EUR left the account for a purchase of 6.30 USD."""
        self.pull({"uid-eur": [line("F-1", "5.50", **instructed("USD", "6.30"))]}, *OCTOBER)
        row = self.one_line()
        self.assertEqual(row.foreign_currency_id.name, "USD")
        self.assertEqual(round(row.amount_currency, 2), -6.30)
        self.assertEqual(round(row.amount, 2), -5.50)

    def test_a_credit_in_another_currency_has_the_plus_sign(self):
        """100.00 EUR came in for a payment of 110.50 USD."""
        self.pull({"uid-eur": [line("F-2", "100.00", "CRDT", **instructed("USD", "110.50"))]}, *OCTOBER)
        row = self.one_line()
        self.assertEqual(row.foreign_currency_id.name, "USD")
        self.assertEqual(round(row.amount_currency, 2), 110.5)
        self.assertEqual(round(row.amount, 2), 100.0)

    def test_a_currency_switched_off_in_the_book_has_no_pair_and_the_line_loads(self):
        """Odoo refuses to post a line in an inactive currency, which would refuse the whole pull: the line comes without the pair."""
        self.assertFalse(self.env.ref("base.GBP").active)
        self.pull({"uid-eur": [line("F-3", "4.90", **instructed("GBP", "4.20"))]}, *OCTOBER)
        row = self.one_line()
        self.assertFalse(row.foreign_currency_id)
        self.assertEqual(row.amount_currency, 0.0)
        self.assertEqual(round(row.amount, 2), -4.9)

    def test_a_payment_that_names_no_other_currency_has_no_pair(self):
        self.pull({"uid-eur": [line("N-1", "12.00")]}, *OCTOBER)
        row = self.one_line()
        self.assertFalse(row.foreign_currency_id)
        self.assertEqual(row.amount_currency, 0.0)

    def test_an_instructed_amount_in_the_currency_of_the_account_has_no_pair(self):
        self.pull({"uid-eur": [line("N-2", "12.00", **instructed("EUR", "12.00"))]}, *OCTOBER)
        row = self.one_line()
        self.assertFalse(row.foreign_currency_id)
        self.assertEqual(row.amount_currency, 0.0)

    def test_a_rate_without_an_instructed_amount_has_no_pair(self):
        """The rate names one currency (`unit_currency`) and no direction: the amount in the other currency is not the bank's to name."""
        rate = {"exchange_rate": {"unit_currency": "EUR", "exchange_rate": "1.1454545455"}}
        self.pull({"uid-eur": [line("N-3", "5.50", **rate)]}, *OCTOBER)
        row = self.one_line()
        self.assertFalse(row.foreign_currency_id)
        self.assertEqual(row.amount_currency, 0.0)

    def test_a_code_the_book_does_not_know_has_no_pair_and_the_line_loads(self):
        self.pull({"uid-eur": [line("N-4", "5.50", **instructed("ZZZ", "6.30"))]}, *OCTOBER)
        row = self.one_line()
        self.assertFalse(row.foreign_currency_id)
        self.assertEqual(row.amount_currency, 0.0)
        self.assertEqual(round(row.amount, 2), -5.50)

    def test_a_malformed_instructed_amount_has_no_pair_and_the_line_loads(self):
        """Members the reference allows to be absent are no reason to refuse the line: no amount, no currency, a zero amount, an amount that is no number."""
        broken = [
            {"exchange_rate": {"instructed_amount": {"currency": "USD"}}},
            {"exchange_rate": {"instructed_amount": {"amount": "6.30"}}},
            instructed("USD", "0.00"),
            instructed("USD", "six"),
            {"exchange_rate": {"instructed_amount": None}},
        ]
        lines = [line(f"M-{n}", f"{n + 1}.00", **extra) for n, extra in enumerate(broken)]
        self.pull({"uid-eur": lines}, *OCTOBER)
        self.assertEqual(len(self.lines()), len(broken))
        self.assertFalse(self.lines().mapped("foreign_currency_id"))
        self.assertEqual(sum(self.lines().mapped("amount_currency")), 0.0)

    def test_a_line_already_in_the_book_without_the_pair_is_not_made_twice(self):
        """The key of a line does not depend on the exchange block: the same payment pulled again with it is the same line."""
        plain = line("K-1", "5.50")
        self.pull({"uid-eur": [plain]}, *OCTOBER)
        self.assertEqual(len(self.one_line()), 1)
        self.pull({"uid-eur": [line("K-1", "5.50", **instructed("USD", "6.30"))]}, *OCTOBER)
        row = self.one_line()
        self.assertFalse(row.foreign_currency_id)

    def test_an_amount_against_the_direction_has_no_pair(self):
        """The API gives the amount unsigned and the direction apart: a debit that says -5.50 cannot say how much went out in dollars."""
        self.pull({"uid-eur": [line("S-1", "-5.50", **instructed("USD", "6.30"))]}, *OCTOBER)
        row = self.one_line()
        self.assertFalse(row.foreign_currency_id)
        self.assertEqual(row.amount_currency, 0.0)

    def test_an_instructed_amount_that_is_no_finite_number_has_no_pair_and_the_pull_loads(self):
        """NaN, the infinities and a number too big for a float are numbers to `Decimal` or `float` and no amount of money; the line beside them with a real amount keeps its pair."""
        lines = [line(f"V-{n}", "1.00", **instructed("USD", text)) for n, text in enumerate(("NaN", "Infinity", "-Infinity", "1e999"))]
        lines.append(line("V-OK", "2.00", **instructed("USD", "2.20")))
        self.pull({"uid-eur": lines}, *OCTOBER)
        rows = self.lines()
        self.assertEqual(len(rows), 5)
        paired = rows.filtered("foreign_currency_id")
        self.assertEqual([(round(row.amount, 2), round(row.amount_currency, 2)) for row in paired], [(-2.0, -2.2)])
        self.assertEqual(sum((rows - paired).mapped("amount_currency")), 0.0)

