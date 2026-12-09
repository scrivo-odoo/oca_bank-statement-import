# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The original currency of an Enable Banking line is checked against the currency of the journal and the book.

Odoo refuses a line whose foreign currency is the currency of its journal, and that refuses the whole pull, so a line
carries the pair only when `instructed_amount.currency` is neither the currency of the journal nor the one of
`transaction_amount`, and only when the user works with several currencies. The answer of the API is given to the mapper as
it comes (a dict); the answer is written from the members the mapper reads.
"""
from odoo.tests import tagged

from .test_enablebanking import EnableBankingCase, line


def paid(currency, amount, account_currency: str | None = "EUR"):
    """A debit of 5.50 in `account_currency` that the bank says was `amount` of `currency`."""
    transaction = line("OC-1", "5.50", exchange_rate={"instructed_amount": {"currency": currency, "amount": amount}})
    if account_currency:
        transaction["transaction_amount"]["currency"] = account_currency
    else:
        del transaction["transaction_amount"]["currency"]
    return transaction


@tagged("post_install", "-at_install")
class TestTheOriginalCurrencyOfALine(EnableBankingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.USD").active = True
        cls.env.ref("base.GBP").active = True

    def vals(self, transaction):
        return self.provider._get_transaction_vals(transaction, 1)

    def pair(self, transaction):
        values = self.vals(transaction)
        currency = self.env["res.currency"].browse(values.get("foreign_currency_id"))
        return currency.name or False, values.get("amount_currency", 0.0)

    def test_a_payment_in_dollars_from_a_euro_account_has_the_pair(self):
        self.assertEqual(self.pair(paid("USD", "6.30")), ("USD", -6.30))

    def test_an_instructed_amount_in_the_currency_of_the_journal_has_no_pair_when_the_account_says_another(self):
        """The journal is in EUR, the amount of the line says GBP, the bank says it was 5.50 EUR: that is the journal's own currency, Odoo refuses it as a foreign one."""
        self.assertEqual(self.pair(paid("EUR", "5.50", account_currency="GBP")), (False, 0.0))

    def test_an_instructed_amount_in_the_currency_of_the_journal_has_no_pair_when_the_account_says_nothing(self):
        self.assertEqual(self.pair(paid("EUR", "5.50", account_currency=None)), (False, 0.0))

    def test_a_dollar_payment_has_the_pair_when_the_account_says_nothing_of_its_currency(self):
        self.assertEqual(self.pair(paid("USD", "6.30", account_currency=None)), ("USD", -6.30))

    def test_an_instructed_amount_in_the_currency_of_the_transaction_has_no_pair(self):
        self.assertEqual(self.pair(paid("GBP", "4.20", account_currency="GBP")), (False, 0.0))

    def test_with_one_currency_in_the_book_there_is_no_pair(self):
        """The state Odoo leaves when only one currency is active: internal users do not get `group_multi_currency`."""
        self.env.ref("base.group_user").sudo()._remove_group(self.env.ref("base.group_multi_currency").sudo())
        self.assertEqual(self.pair(paid("USD", "6.30")), (False, 0.0))
