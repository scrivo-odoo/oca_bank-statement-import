# Copyright 2026 Konstantins Deruks
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The migration that gives the lines Revolut already gave by the API the key that a
pull gives them now.

Until 20.0.1.1.0 a pull wrote for a line of Revolut `<reference as the API gives
it>:<what the line says>`, with the account and the journal in front of it. Now the
key is the number of the operation, as the CAMT file of the bank writes it. A database
that holds lines of the old key meets the same operations again at the next pull of a
window that reaches their days, and takes them as new.

What the tests expect is written from these rules, not from the code: only a line of
a journal whose provider is of a bank whose reference is the number of the operation,
whose key is the old key of a UUID (the account and its own journal in front, the
UUID with dashes, a colon and sixteen hex), and which is the only line of that UUID in
its journal, is rewritten, to the key a pull writes now; a line whose new key is held
already, a line of another form and a line of another journal are left as they are;
the same run again changes nothing.
"""

import copy
import importlib.util
from pathlib import Path

from odoo.tests import tagged

from .test_enablebanking import EnableBankingCase, account, line, session
from .test_reference_is_the_number_of_the_operation import (
    REVOLUT_IBAN,
    SINCE,
    UNTIL,
    UUID_A,
    UUID_B,
)

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "20.0.1.1.0"
    / "post-migrate.py"
)
OTHER_IBAN = "LV80BANK0000435195003"
UUID_C = "6ac10972-f77e-aedf-9982-11810cebd015"


def the_migration():
    assert MIGRATION.is_file(), f"the migration is not there: {MIGRATION}"
    spec = importlib.util.spec_from_file_location(
        "enablebanking_key_migration", MIGRATION
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def number_of(uuid):
    return uuid.replace("-", "").lower()


@tagged("post_install", "-at_install")
class TestMigrationOfTheOldKey(EnableBankingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.revolut = cls.a_provider("REV", "Revolut", "REVOLT21", REVOLUT_IBAN)
        cls.other = cls.a_provider("ANB", "Another bank", "BANKLV22", OTHER_IBAN)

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

    def prefix(self, provider):
        return f"{provider.account_number}-{provider.journal_id.id}-"

    def take(self, provider, answer):
        data = (provider._enablebanking_lines(copy.deepcopy(answer)), {})
        provider._create_or_update_statement(data, SINCE, UNTIL)
        self.env.flush_all()

    def held(self, provider):
        return self.env["account.bank.statement.line"].search(
            [("journal_id", "=", provider.journal_id.id)]
        )

    def keys(self, provider):
        return sorted(self.held(provider).mapped("unique_import_id"))

    def made_before_the_update(self, provider, answer):
        """The lines of a pull, as a database made before 20.0.1.1.0 holds them: the
        lines are taken and then given the key that the pull wrote then."""
        self.take(provider, answer)
        for transaction in answer:
            digest = provider._enablebanking_digest(transaction)
            reference = transaction["entry_reference"]
            new = self.prefix(provider) + number_of(reference)
            old = f"{self.prefix(provider)}{reference}:{digest}"
            self.held(provider).filtered(
                lambda one, new=new: one.unique_import_id == new
            ).sudo().write({"unique_import_id": old})
        self.env.flush_all()

    def make(self, provider, key, amount=1.0):
        return self.env["account.bank.statement.line"].create(
            {
                "journal_id": provider.journal_id.id,
                "date": "2026-10-20",
                "payment_ref": "Made by the test",
                "amount": amount,
                "unique_import_id": key,
            }
        )

    def migrate(self):
        self.env.flush_all()
        the_migration().migrate(self.env.cr, "20.0.1.0.0")
        self.env.invalidate_all()

    def test_a_line_of_the_old_key_gets_the_key_a_pull_writes_now(self):
        answer = [line(UUID_A, "20.00"), line(UUID_B.upper(), "30.00")]
        self.made_before_the_update(self.revolut, answer)
        self.migrate()
        self.assertEqual(
            self.keys(self.revolut),
            sorted(self.prefix(self.revolut) + number_of(u) for u in (UUID_A, UUID_B)),
        )

    def test_without_the_migration_a_pull_of_the_same_window_takes_the_lines_twice(
        self,
    ):
        """The cause of the migration: the lines of the old key are not known by the
        key a pull writes now."""
        answer = [line(UUID_A, "20.00"), line(UUID_B, "30.00")]
        self.made_before_the_update(self.revolut, answer)
        self.take(self.revolut, answer)
        self.assertEqual(len(self.held(self.revolut)), 4)

    def test_a_pull_of_the_same_window_after_the_migration_adds_nothing(self):
        answer = [line(UUID_A, "20.00"), line(UUID_B, "30.00")]
        self.made_before_the_update(self.revolut, answer)
        self.migrate()
        self.take(self.revolut, answer)
        self.assertEqual(len(self.held(self.revolut)), 2)

    def test_two_operations_of_one_day_stay_two_lines(self):
        answer = [line(UUID_A, "20.00"), line(UUID_B, "20.00")]
        self.made_before_the_update(self.revolut, answer)
        self.migrate()
        self.assertEqual(len(set(self.keys(self.revolut))), 2)

    def test_the_run_again_changes_nothing(self):
        self.made_before_the_update(self.revolut, [line(UUID_A, "20.00")])
        self.migrate()
        once = self.keys(self.revolut)
        self.migrate()
        self.assertEqual(self.keys(self.revolut), once)

    def test_a_line_whose_new_key_is_held_already_is_left(self):
        self.made_before_the_update(self.revolut, [line(UUID_A, "20.00")])
        held = self.keys(self.revolut)
        self.make(self.revolut, self.prefix(self.revolut) + number_of(UUID_A), 5.0)
        self.migrate()
        self.assertEqual(
            sorted(self.keys(self.revolut)),
            sorted([*held, self.prefix(self.revolut) + number_of(UUID_A)]),
        )

    def test_one_number_that_two_lines_hold_is_left(self):
        """Two lines of one journal under one UUID are not one operation: the old
        keys tell them apart."""
        prefix = self.prefix(self.revolut)
        first = f"{prefix}{UUID_A}:0123456789abcdef"
        second = f"{prefix}{UUID_A}:fedcba9876543210"
        self.make(self.revolut, first)
        self.make(self.revolut, second)
        self.migrate()
        self.assertEqual(self.keys(self.revolut), sorted([first, second]))

    def test_a_key_of_another_form_is_left(self):
        prefix = self.prefix(self.revolut)
        other_journal = f"{REVOLUT_IBAN}-{self.revolut.journal_id.id + 1000}-"
        forms = [
            prefix + number_of(UUID_C),  # what a CAMT file wrote
            f"{prefix}15397525410675201267:8b4f7f4866997863",  # twenty digits
            f"{other_journal}{UUID_C}:0123456789abcdef",  # another journal
            f"{prefix}{UUID_C}:0123456789",  # not sixteen hex
            f"{prefix}{UUID_C}",  # no hash
        ]
        for key in forms:
            self.make(self.revolut, key)
        self.migrate()
        self.assertEqual(self.keys(self.revolut), sorted(forms))

    def test_a_journal_of_a_bank_that_is_not_on_the_list_is_left(self):
        answer = [line(UUID_A, "20.00"), line(UUID_B, "30.00")]
        self.take(self.other, answer)
        before = self.keys(self.other)
        shape = f"{self.prefix(self.other)}{UUID_A}:"
        self.assertTrue(before[0].startswith(shape) or before[1].startswith(shape))
        self.migrate()
        self.assertEqual(self.keys(self.other), before)

    def test_a_journal_with_no_provider_is_left(self):
        journal = self.env["account.journal"].create(
            {"name": "No provider", "code": "NOP", "type": "bank"}
        )
        key = f"{REVOLUT_IBAN}-{journal.id}-{UUID_A}:0123456789abcdef"
        stored = self.env["account.bank.statement.line"].create(
            {
                "journal_id": journal.id,
                "date": "2026-10-20",
                "payment_ref": "Made by the test",
                "amount": 1.0,
                "unique_import_id": key,
            }
        )
        self.migrate()
        self.assertEqual(stored.unique_import_id, key)

    def test_the_provider_that_is_archived_counts_as_well(self):
        self.made_before_the_update(self.revolut, [line(UUID_A, "20.00")])
        self.revolut.active = False
        self.migrate()
        self.assertEqual(
            self.keys(self.revolut), [self.prefix(self.revolut) + number_of(UUID_A)]
        )
