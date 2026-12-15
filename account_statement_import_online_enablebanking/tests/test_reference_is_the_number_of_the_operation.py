# Copyright 2026 Konstantins Deruks
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""A line of Revolut that comes by Enable Banking is known by the number of the
operation, as the CAMT file of the bank writes it; a line of any other bank keeps the
key it had.

Revolut gives every operation one reference, the same in the API (a UUID with dashes)
and in its CAMT file (`AcctSvcrRef`, the UUID without dashes), and the books already
take the reference of that file as the number
of the operation. The key of a line of a bank of that list is that number, in one
writing (lower case, no dashes), whatever else the answer holds. A bank that is not on
the list keeps `<reference>:<what the line says>`
whatever the answer holds: one reference for two different lines gives two lines in
every order of pulls, as it did before.

What the tests expect is written from these rules and from keys saved before the change.
The data goes into the real transformation (`_enablebanking_lines`) and the real writing
(`_create_or_update_statement`); only
the call to the bank is not made.
"""

import copy
from datetime import datetime

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .test_enablebanking import EnableBankingCase, account, line, session

REVOLUT_IBAN = "LV80BANK0000435195002"
SINCE, UNTIL = datetime(2026, 10, 1), datetime(2026, 11, 1)
UUID_A = "6adae28e-e62c-a544-a517-4c026d7871a9"
UUID_B = "6ac4945c-d22c-a108-b16a-fcc056874eed"
# Keys that the provider wrote for these lines before the change, kept as they were
# written.
SEB_REFERENCE = "15397525410675201267"
SEB_KEY_OF_11 = "8b4f7f4866997863"
UUID_KEY_OF_20 = "dfbfe5db2d18fe08"


@tagged("post_install", "-at_install")
class TestTheReferenceIsTheNumberOfTheOperation(EnableBankingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        partner_bank = cls.env["res.partner.bank"].create(
            {
                "account_number": REVOLUT_IBAN,
                "partner_id": cls.env.company.partner_id.id,
                "bank_name": "Test Bank",
                "bank_bic": "REVOLT21",
            }
        )
        cls.revolut_journal = cls.env["account.journal"].create(
            {
                "name": "Revolut",
                "code": "REV",
                "type": "bank",
                "bank_account_id": partner_bank.id,
                "bank_statements_source": "online",
                "suspense_account_id": cls.journal.suspense_account_id.id,
            }
        )
        application = cls.env["enablebanking.application"].create(
            {
                "application_id": "revolut-application-id",
                "bank_bic": "REVOLT21",
                "psu_type": "business",
                "aspsp_name": "Revolut",
            }
        )
        application.session = session([account("uid-rev", iban=REVOLUT_IBAN)])
        cls.revolut = cls.env["online.bank.statement.provider"].create(
            {
                "service": "enablebanking",
                "journal_id": cls.revolut_journal.id,
                "statement_creation_mode": "monthly",
                "enablebanking_application_id": application.id,
            }
        )

    def take(self, provider, answer):
        """What a pull does after the bank has answered: the answer is turned into lines
        and the lines are written."""
        data = (provider._enablebanking_lines(copy.deepcopy(answer)), {})
        provider._create_or_update_statement(data, SINCE, UNTIL)
        self.env.flush_all()

    def held(self, provider):
        return self.env["account.bank.statement.line"].search(
            [("journal_id", "=", provider.journal_id.id)]
        )

    def amounts(self, provider):
        return sorted(
            round(amount, 2) for amount in self.held(provider).mapped("amount")
        )

    def prefix(self, provider):
        return f"{provider.account_number}-{provider.journal_id.id}-"

    # -- Revolut: the number of the operation ------------------------------------------

    def test_the_key_is_the_number_as_the_file_writes_it(
        self,
    ):
        answer = [
            line(UUID_A, "20.00"),
            line(UUID_B.upper(), "30.00"),
            line("6AC10972F77EAEDF998211810CEBD015", "40.00"),
        ]
        self.take(self.revolut, answer)
        numbers = [
            "6adae28ee62ca544a5174c026d7871a9",
            "6ac4945cd22ca108b16afcc056874eed",
            "6ac10972f77eaedf998211810cebd015",
        ]
        self.assertEqual(
            sorted(self.held(self.revolut).mapped("unique_import_id")),
            sorted(self.prefix(self.revolut) + number for number in numbers),
        )

    def test_the_same_answer_twice_adds_nothing(self):
        answer = [line(UUID_A, "20.00"), line(UUID_B, "20.00")]
        self.take(self.revolut, answer)
        self.take(self.revolut, answer)
        self.assertEqual(self.amounts(self.revolut), [-20.0, -20.0])

    def pulled(self, provider, first, second):
        """Two pulls whose answers hold what the bank held on two days: the lines the
        books hold after the second."""
        self.take(provider, first)
        self.take(provider, second)
        return self.amounts(provider)

    def test_two_operations_with_two_numbers_one_after_the_other_are_two_lines(self):
        a, b = line(UUID_A, "90.00"), line(UUID_B, "90.00")
        self.assertEqual(self.pulled(self.revolut, [a], [b]), [-90.0, -90.0])

    def test_two_numbers_second_pull_holds_both_are_two_lines(
        self,
    ):
        a, b = line(UUID_A, "90.00"), line(UUID_B, "90.00")
        self.assertEqual(self.pulled(self.revolut, [a], [a, b]), [-90.0, -90.0])

    def test_two_numbers_second_pull_holds_one_are_two_lines(
        self,
    ):
        a, b = line(UUID_A, "90.00"), line(UUID_B, "90.00")
        self.assertEqual(self.pulled(self.revolut, [a, b], [a]), [-90.0, -90.0])

    def test_a_number_twice_with_the_same_content_is_two_lines(
        self,
    ):
        self.take(self.revolut, [line(UUID_A, "9.99"), line(UUID_A.upper(), "9.99")])
        number = "6adae28ee62ca544a5174c026d7871a9"
        # the keys, not only the amounts: the amounts are the same under the key of the
        # file and under the key with what the line says
        self.assertEqual(
            sorted(self.held(self.revolut).mapped("unique_import_id")),
            sorted(
                [
                    self.prefix(self.revolut) + number,
                    self.prefix(self.revolut) + number + ":2",
                ]
            ),
        )

    def test_a_number_for_two_different_operations_is_refused(
        self,
    ):
        with self.assertRaises(ValidationError):
            self.take(
                self.revolut, [line(UUID_A, "5.00"), line(UUID_A.upper(), "7.00")]
            )
        self.assertEqual(self.amounts(self.revolut), [])

    # -- lines with no reference: the rule of the number has nothing to guard ----------

    def test_two_lines_without_a_reference_are_two_lines(
        self,
    ):
        self.take(
            self.revolut, [line(None, "5.00"), line("", "7.00", booking="2026-10-11")]
        )
        self.assertEqual(self.amounts(self.revolut), [-7.0, -5.0])

    def test_two_different_lines_without_a_reference_pulled_again_add_nothing(self):
        answer = [line(None, "5.00"), line(None, "7.00", booking="2026-10-11")]
        self.assertEqual(self.pulled(self.revolut, answer, answer), [-7.0, -5.0])

    def test_a_line_without_a_reference_is_known_by_what_it_says(self):
        self.take(self.revolut, [line(None, "5.00")])
        (key,) = self.held(self.revolut).mapped("unique_import_id")
        self.assertRegex(key, "^" + self.prefix(self.revolut) + "h:[0-9a-f]{16}$")

    def test_a_line_without_a_reference_beside_one_with_it(
        self,
    ):
        self.take(self.revolut, [line(None, "5.00"), line(UUID_A, "6.00")])
        keys = sorted(self.held(self.revolut).mapped("unique_import_id"))
        self.assertEqual(len(keys), 2)
        self.assertIn(
            self.prefix(self.revolut) + "6adae28ee62ca544a5174c026d7871a9", keys
        )

    # -- the bank is found by its BIC, by its name where there is no BIC --------------

    def key_of_one_line_after(self, **application):
        """The application of the Revolut provider changed as named, one line taken: the
        key it got."""
        self.revolut.enablebanking_application_id.write(application)
        self.take(self.revolut, [line(UUID_A, "20.00")])
        (key,) = self.held(self.revolut).mapped("unique_import_id")
        return key

    def test_the_rule_stands_when_the_bank_is_renamed_and_the_bic_kept(
        self,
    ):
        key = self.key_of_one_line_after(aspsp_name="Revolut Bank UAB")
        self.assertEqual(
            key, self.prefix(self.revolut) + "6adae28ee62ca544a5174c026d7871a9"
        )

    def test_an_application_made_with_the_name_and_no_bic_is_found_by_the_name(self):
        key = self.key_of_one_line_after(bank_bic=False, aspsp_name="Revolut")
        self.assertEqual(
            key, self.prefix(self.revolut) + "6adae28ee62ca544a5174c026d7871a9"
        )

    def test_the_bic_decides_when_the_application_has_one(self):
        key = self.key_of_one_line_after(bank_bic="UNLALV2X", aspsp_name="Revolut")
        self.assertEqual(key, f"{self.prefix(self.revolut)}{UUID_A}:" + UUID_KEY_OF_20)

    def test_no_bic_and_another_name_keeps_the_key_with_the_hash(
        self,
    ):
        key = self.key_of_one_line_after(bank_bic=False, aspsp_name="SEB")
        self.assertEqual(key, f"{self.prefix(self.revolut)}{UUID_A}:" + UUID_KEY_OF_20)

    def test_a_pull_says_in_the_log_which_rule_made_the_keys(self):
        module = "account_statement_import_online_enablebanking"
        logger = f"odoo.addons.{module}.models.online_bank_statement_provider"
        with self.assertLogs(logger, "INFO") as logs:
            self.take(self.revolut, [line(UUID_A, "20.00")])
        said = " ".join(logs.output)
        self.assertIn("number of the operation", said)
        self.assertIn("REVOLT21", said)
        with self.assertLogs(logger, "INFO") as logs:
            self.take(self.provider, [line(UUID_A, "20.00")])
        self.assertIn("what the line says", " ".join(logs.output))

    # -- a bank that is not on the list keeps its key ----------------------------------

    def test_one_reference_two_lines_pulled_twice_is_two_lines(
        self,
    ):
        a, b = line(UUID_A, "90.00"), line(UUID_A, "7.00", booking="2026-10-11")
        self.assertEqual(self.pulled(self.provider, [a, b], [a, b]), [-90.0, -7.0])

    def test_one_reference_for_two_different_lines_one_after_the_other_is_two_lines(
        self,
    ):
        a, b = line(UUID_A, "90.00"), line(UUID_A, "7.00", booking="2026-10-11")
        self.assertEqual(self.pulled(self.provider, [a], [b]), [-90.0, -7.0])

    def test_one_reference_second_pull_holds_both(
        self,
    ):
        a, b = line(UUID_A, "90.00"), line(UUID_A, "7.00", booking="2026-10-11")
        self.assertEqual(self.pulled(self.provider, [a], [a, b]), [-90.0, -7.0])

    def test_one_reference_second_pull_holds_one(
        self,
    ):
        a, b = line(UUID_A, "90.00"), line(UUID_A, "7.00", booking="2026-10-11")
        self.assertEqual(self.pulled(self.provider, [a, b], [a]), [-90.0, -7.0])

    def test_the_same_reference_in_other_case_in_one_answer_is_two_lines(self):
        self.take(self.provider, [line(UUID_A, "5.00"), line(UUID_A.upper(), "7.00")])
        self.assertEqual(self.amounts(self.provider), [-7.0, -5.0])

    def test_a_uuid_reference_keeps_the_key_with_what_the_line_says(self):
        self.take(self.provider, [line(UUID_A, "20.00")])
        self.assertEqual(
            self.held(self.provider).mapped("unique_import_id"),
            [f"{self.prefix(self.provider)}{UUID_A}:" + UUID_KEY_OF_20],
        )

    def test_a_twenty_digit_line_saved_before_is_found_again(
        self,
    ):
        saved = self.env["account.bank.statement.line"].create(
            {
                "journal_id": self.journal.id,
                "date": "2026-10-10",
                "payment_ref": "Payment",
                "amount": -11.0,
                "unique_import_id": f"{self.prefix(self.provider)}{SEB_REFERENCE}:"
                + SEB_KEY_OF_11,
            }
        )
        self.take(self.provider, [line(SEB_REFERENCE, "11.00")])
        self.assertEqual(self.held(self.provider), saved)
        self.assertEqual(self.amounts(self.provider), [-11.0])

    def test_two_operations_with_twenty_digit_numbers_and_one_text_are_two_lines(self):
        self.take(
            self.provider,
            [line(SEB_REFERENCE, "11.00"), line("15397525410675201268", "11.00")],
        )
        self.assertEqual(self.amounts(self.provider), [-11.0, -11.0])
