# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Who asks the bank for a consent: the accountants (on the form of the application, on the journal and by a direct call), and nobody else but an administrator."""
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .test_classes_of_review import FirmsCase

BUTTON = 'name="action_enablebanking_authenticate"'
DEAUTHORIZE = 'name="action_enablebanking_deauthorize"'


@tagged("post_install", "-at_install")
class TestWhoAsksForAConsent(FirmsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        group_user = cls.env.ref("base.group_user")
        # The journal is opened by an administrator who also keeps the books; the administrator of FirmsCase does not see it.
        cls.accounting_admin = cls._user("test-eb-accounting-admin", cls.own_company, group_user | cls.env.ref("base.group_system") | cls.env.ref("account.group_account_user"))
        # The manager group of Odoo 20 implies the invoicing group and not the accountant group: a manager who is no accountant has no access to the application and its provider, and is refused at the door.
        manager_group = cls.env.ref("account.group_account_manager")
        cls.manager = cls._user("test-eb-manager", cls.own_company, group_user | manager_group | manager_group.all_implied_ids)
        cls.manager_accountant = cls._user("test-eb-manager-accountant", cls.own_company, group_user | manager_group | manager_group.all_implied_ids | cls.env.ref("account.group_account_user"))
        cls.invoicer = cls._user("test-eb-invoicer", cls.own_company, group_user | cls.env.ref("account.group_account_invoice"))
        cls.plain = cls._user("test-eb-plain", cls.own_company, group_user)

    def refusal_of(self, call):
        with self.assertRaises(UserError) as caught:
            call()
        return caught.exception

    def assert_goes_on_to_the_bank(self, call):
        """The door lets the call through: what stops it is the missing key of the test database, the step after the door, and not a refusal of rights."""
        error = self.refusal_of(call)
        self.assertNotIsInstance(error, AccessError)
        self.assertIn("ENABLEBANKING_KEY_FILE", str(error))

    def assert_refused_by_the_door(self, call):
        error = self.refusal_of(call)
        self.assertIsInstance(error, AccessError)
        self.assertFalse(self.application.enablebanking_state)

    # ---- the door: the users of accounting and an administrator pass

    def test_an_accountant_goes_on_to_the_request_to_the_bank_on_the_method_of_the_application(self):
        self.assert_goes_on_to_the_bank(self.application.with_user(self.accountant).action_enablebanking_authenticate)

    def test_an_accountant_goes_on_to_the_request_to_the_bank_on_the_method_of_the_journal(self):
        self.assert_goes_on_to_the_bank(self.journal.with_user(self.accountant).action_enablebanking_authenticate)

    def test_a_manager_who_is_also_an_accountant_goes_on_to_the_request_to_the_bank_on_the_method_of_the_application(self):
        self.assert_goes_on_to_the_bank(self.application.with_user(self.manager_accountant).action_enablebanking_authenticate)

    def test_a_manager_who_is_also_an_accountant_goes_on_to_the_request_to_the_bank_on_the_method_of_the_journal(self):
        self.assert_goes_on_to_the_bank(self.journal.with_user(self.manager_accountant).action_enablebanking_authenticate)

    def test_an_administrator_goes_on_to_the_request_to_the_bank_on_the_method_of_the_application(self):
        self.assert_goes_on_to_the_bank(self.application.with_user(self.admin).action_enablebanking_authenticate)

    def test_an_administrator_goes_on_to_the_request_to_the_bank_on_the_method_of_the_journal(self):
        self.assert_goes_on_to_the_bank(self.journal.with_user(self.accounting_admin).action_enablebanking_authenticate)

    # ---- the door: a user of the firm who is no accountant (a plain user, an invoicer, a manager who is no accountant) is refused, and nothing is kept

    def test_a_user_of_the_firm_who_is_no_accountant_is_refused_on_the_method_of_the_application(self):
        for user in (self.plain, self.invoicer, self.manager):
            with self.subTest(user=user.login):
                self.assert_refused_by_the_door(self.application.with_user(user).action_enablebanking_authenticate)

    def test_a_user_of_the_firm_who_is_no_accountant_is_refused_on_the_method_of_the_journal(self):
        for user in (self.plain, self.invoicer, self.manager):
            with self.subTest(user=user.login):
                self.assert_refused_by_the_door(self.journal.with_user(user).action_enablebanking_authenticate)

    # ---- what stays with the administrator: the application itself

    def test_an_accountant_cannot_make_an_application_and_an_administrator_can(self):
        values = {"application_id": "made-by-a-test", "bank_bic": "TESTLV22", "company_id": self.own_company.id}
        with self.assertRaises(AccessError):
            self.env["enablebanking.application"].with_user(self.accountant).create(values)
        made = self.env["enablebanking.application"].with_user(self.admin).create(values)
        self.assertEqual(made.application_id, "made-by-a-test")

    # ---- what a person sees: the button follows the door, and the buttons of the administrator stay his

    def test_the_form_of_the_application_gives_an_accountant_the_button_of_the_request_and_not_the_one_that_takes_the_consent_away(self):
        arch = self.env["enablebanking.application"].with_user(self.accountant).get_view(view_type="form")["arch"]
        self.assertIn(BUTTON, arch)
        self.assertNotIn(DEAUTHORIZE, arch)

    def test_the_form_of_the_application_gives_an_administrator_both_buttons(self):
        arch = self.env["enablebanking.application"].with_user(self.admin).get_view(view_type="form")["arch"]
        self.assertIn(BUTTON, arch)
        self.assertIn(DEAUTHORIZE, arch)

    def test_the_form_of_the_journal_gives_an_accountant_the_button_of_the_request(self):
        self.assertIn(BUTTON, self.env["account.journal"].with_user(self.accountant).get_view(view_type="form")["arch"])

    def test_the_form_of_the_journal_gives_a_user_without_a_group_of_accounting_no_button_of_the_request(self):
        self.assertNotIn(BUTTON, self.env["account.journal"].with_user(self.invoicer).get_view(view_type="form")["arch"])
