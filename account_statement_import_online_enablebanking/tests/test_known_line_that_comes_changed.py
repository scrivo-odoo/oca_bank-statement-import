# Copyright 2026 Konstantins Deruks
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""A line that a pull gives under a key the books know already, with another amount or
another date than the line that is stored, is named in the log.

For a bank whose reference is the number of the operation (Revolut) the key of a line
is that number, whatever else the answer holds. A bank that corrects a booked
operation in place would give the same number with the new amount or date, and the
pull drops it as known. The line in the books stays as it is, and the drop is no
longer silent: a WARNING names the key, what the bank gives now and what is stored,
so that a bookkeeper can see it. A line that comes again as it is stored is no news,
and a bank that is not on the list keeps its key with what the line says, so a
changed line there is another line.
"""

import copy

from odoo.tests import tagged

from .test_enablebanking import EnableBankingCase, account, line, session
from .test_reference_is_the_number_of_the_operation import (
    REVOLUT_IBAN,
    SINCE,
    UNTIL,
    UUID_A,
    UUID_B,
)

LOGGER = (
    "odoo.addons.account_statement_import_online_enablebanking.models."
    "online_bank_statement_provider"
)
OTHER_IBAN = "LV80BANK0000435195004"


@tagged("post_install", "-at_install")
class TestKnownLineThatComesChanged(EnableBankingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.revolut = cls.a_provider("RVW", "Revolut", "REVOLT21", REVOLUT_IBAN)
        cls.other = cls.a_provider("ANW", "Another bank", "BANKLV22", OTHER_IBAN)

    @classmethod
    def a_provider(cls, code, name, bic, iban):
        partner_bank = cls.env["res.partner.bank"].create(
            {
                "account_number": iban,
                "partner_id": cls.env.company.partner_id.id,
                "bank_name": name,
                "bank_bic": bic,
            }
        )
        journal = cls.env["account.journal"].create(
            {
                "name": name,
                "code": code,
                "type": "bank",
                "bank_account_id": partner_bank.id,
                "bank_statements_source": "online",
                "suspense_account_id": cls.journal.suspense_account_id.id,
            }
        )
        application = cls.env["enablebanking.application"].create(
            {
                "application_id": f"{code}-application-id",
                "bank_bic": bic,
                "psu_type": "business",
                "aspsp_name": name,
            }
        )
        application.session = session([account(f"uid-{code}", iban=iban)])
        return cls.env["online.bank.statement.provider"].create(
            {
                "service": "enablebanking",
                "journal_id": journal.id,
                "statement_creation_mode": "monthly",
                "enablebanking_application_id": application.id,
            }
        )

    def take(self, provider, answer):
        data = (provider._enablebanking_lines(copy.deepcopy(answer)), {})
        provider._create_or_update_statement(data, SINCE, UNTIL)
        self.env.flush_all()

    def held(self, provider):
        return self.env["account.bank.statement.line"].search(
            [("journal_id", "=", provider.journal_id.id)]
        )

    def test_a_known_number_with_another_amount_is_named_and_the_line_stays(self):
        self.take(self.revolut, [line(UUID_A, "20.00")])
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.take(self.revolut, [line(UUID_A, "25.00")])
        text = "\n".join(logs.output)
        self.assertIn(UUID_A.replace("-", ""), text)
        self.assertIn("amount", text)
        self.assertIn("25.0", text)
        self.assertIn("-20.0", text)
        self.assertEqual(self.held(self.revolut).mapped("amount"), [-20.0])

    def test_a_known_number_with_another_date_is_named_and_the_line_stays(self):
        self.take(self.revolut, [line(UUID_A, "20.00", booking="2026-10-10")])
        with self.assertLogs(LOGGER, "WARNING") as logs:
            self.take(self.revolut, [line(UUID_A, "20.00", booking="2026-10-12")])
        text = "\n".join(logs.output)
        self.assertIn("date", text)
        self.assertIn("2026-10-12", text)
        self.assertIn("2026-10-10", text)
        self.assertEqual(len(self.held(self.revolut)), 1)

    def test_a_known_number_that_comes_as_it_is_stored_is_no_news(self):
        answer = [line(UUID_A, "20.00"), line(UUID_B, "30.00")]
        self.take(self.revolut, answer)
        with self.assertNoLogs(LOGGER, "WARNING"):
            self.take(self.revolut, answer)
        self.assertEqual(len(self.held(self.revolut)), 2)

    def test_a_new_number_is_no_news(self):
        self.take(self.revolut, [line(UUID_A, "20.00")])
        with self.assertNoLogs(LOGGER, "WARNING"):
            self.take(self.revolut, [line(UUID_A, "20.00"), line(UUID_B, "30.00")])
        self.assertEqual(len(self.held(self.revolut)), 2)

    def test_a_changed_line_of_a_bank_that_is_not_on_the_list_is_another_line(self):
        self.take(self.other, [line(UUID_A, "20.00")])
        with self.assertNoLogs(LOGGER, "WARNING"):
            self.take(self.other, [line(UUID_A, "25.00")])
        self.assertEqual(sorted(self.held(self.other).mapped("amount")), [-25.0, -20.0])
