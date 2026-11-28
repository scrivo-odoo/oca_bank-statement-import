# Copyright 2026 Konstantins Deruks
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""What the bank answered is read as it is, or refused in words; it is never read as nothing.

The class: an answer of the API that is not what its reference says (a body that is no JSON object, has no member where
the member is, or holds one of another kind) was read as an empty list, a missing key or a crash, and the person was told
"the bank is not in the list", "no accounts" or nothing at all. Five places read the body of an answer: the lookup of a bank
by its BIC, the longest consent a bank allows, the start of an authorization, the session the bank gives for a code, and a
page of transactions. Each is held by a pair: an answer that really holds nothing is read as nothing, and an answer that is
no answer of the API is a refusal that names the request.
"""
from types import SimpleNamespace
from unittest import mock

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .test_enablebanking import EnableBankingCase, account

NOT_ANSWERS = [{}, {"other": []}, [], "text", None, 3]
"""Bodies of a 200 that are not an object holding the member a place needs."""


def answered(body, status=200):
    return SimpleNamespace(status_code=status, text="answer", json=lambda: body)


def not_json():
    def fail():
        raise ValueError("Expecting value: line 1 column 1 (char 0)")

    return SimpleNamespace(status_code=200, text="<html>", json=fail)


@tagged("post_install", "-at_install")
class TestWhatTheBankAnswered(EnableBankingCase):
    def assertRefused(self, call, *parts, absent=()):
        """`call` is refused in words (a `ValidationError`) and the words hold every one of `parts` and none of `absent`; a crash of another kind is a failure of the probe, not a refusal."""
        with self.assertRaises(ValidationError) as caught:
            call()
        for part in parts:
            self.assertIn(part, str(caught.exception))
        for part in absent:
            self.assertNotIn(part, str(caught.exception))

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.country_id = cls.env.ref("base.lv")
        cls.application.aspsp_country = cls.env.ref("base.lv")

    def signed(self):
        return mock.patch.object(
            self.registry["enablebanking.application"], "_enablebanking_get_jwt_token", return_value="test-jwt"
        )

    def api(self, aspsps=None, auth=None):
        """`requests.get` and `requests.post` that serve the registered application, the list of banks and the start of a consent as given."""

        def get(url, params=None, headers=None, timeout=None):
            if url.endswith("/application"):
                return answered({"active": True, "redirect_urls": [self.application.redirect_url]})
            if url.endswith("/aspsps"):
                return aspsps
            raise AssertionError(url)

        def post(url, json=None, headers=None, timeout=None):
            return auth

        return mock.patch("requests.get", side_effect=get), mock.patch("requests.post", side_effect=post)

    # ---------------------------------------------------------------------------------------------- the bank by its BIC
    def look_up_the_bank(self, aspsps):
        get, post = self.api(aspsps=aspsps)
        with get, post, self.signed():
            self.application.action_enablebanking_get_aspsp()

    def test_a_list_of_banks_that_is_really_empty_is_told_as_no_bank_for_the_bic(self):
        self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": []})), "Could not find ASPSP info")

    def test_an_answer_that_is_no_list_of_banks_is_refused_as_an_answer_that_cannot_be_read_and_not_as_no_bank(self):
        for body in NOT_ANSWERS + [{"aspsps": "none"}, {"aspsps": None}, {"aspsps": ["Test ASPSP"]}]:
            with self.subTest(body=body):
                self.assertRefused(lambda: self.look_up_the_bank(answered(body)), "cannot read", "GET /aspsps", absent=("Could not find ASPSP info",))
        self.assertRefused(lambda: self.look_up_the_bank(not_json()), "cannot read")

    def test_a_bank_the_list_holds_is_found_by_its_bic(self):
        self.look_up_the_bank(answered({"aspsps": [{"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22"}]}))
        self.assertEqual((self.application.aspsp_name, self.application.aspsp_country.code), ("Test ASPSP", "LV"))

    # -------------------------------------------------------------------------------- the longest consent a bank allows
    def ask_for_a_consent(self, aspsps, auth=None):
        get, post = self.api(aspsps=aspsps, auth=auth or answered({"url": "https://bank.test/consent"}))
        with get, post, self.signed():
            return self.application.action_enablebanking_authenticate()

    def test_a_bank_the_list_does_not_hold_is_told_so_and_an_answer_that_is_no_list_is_not_told_so(self):
        with self.assertRaises(UserError) as caught:
            self.ask_for_a_consent(answered({"aspsps": [{"name": "Other Bank", "country": "LV", "maximum_consent_validity": 86400}]}))
        self.assertIn("is not in the list of banks", str(caught.exception))
        for body in NOT_ANSWERS + [{"aspsps": "none"}, {"aspsps": [3]}]:
            with self.subTest(body=body):
                self.assertRefused(lambda: self.ask_for_a_consent(answered(body)), "cannot read", absent=("is not in the list of banks",))

    # --------------------------------------------------------------------------------- the start of an authorization
    def test_a_start_of_a_consent_gives_the_address_of_the_bank(self):
        action = self.ask_for_a_consent(
            answered({"aspsps": [{"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 15552000}]}),
            auth=answered({"url": "https://bank.test/consent"}),
        )
        self.assertEqual(action["url"], "https://bank.test/consent")

    def test_a_start_that_gives_no_address_is_refused_as_an_answer_that_cannot_be_read_and_is_no_crash(self):
        listed = answered({"aspsps": [{"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 15552000}]})
        for body in NOT_ANSWERS + [{"url": None}, {"url": 3}, {"url": ""}]:
            with self.subTest(body=body):
                self.assertRefused(lambda: self.ask_for_a_consent(listed, auth=answered(body)), "cannot read", "POST /auth")
        self.assertFalse(self.application.sudo().enablebanking_state)  # no state is kept for a consent that was not started

    # ------------------------------------------------------------------------------------- the session for a code
    def open_session(self, body):
        return self.application._enablebanking_open_session("a-code", {}, send=lambda *a, **k: body)

    def test_a_session_that_names_accounts_is_taken_and_a_session_that_names_an_empty_list_is_taken_too(self):
        self.assertEqual(self.open_session(answered({"session_id": "s", "accounts": [account("uid-1")]}))["session_id"], "s")
        self.assertEqual(self.open_session(answered({"session_id": "s", "accounts": []}))["accounts"], [])

    def test_a_session_that_names_no_list_of_accounts_is_refused_and_is_not_taken_for_a_session_with_none(self):
        for body in NOT_ANSWERS + [{"session_id": "s"}, {"session_id": "s", "accounts": None}, {"session_id": "s", "accounts": "none"}, {"accounts": ["LV00"]}]:
            with self.subTest(body=body):
                self.assertRefused(lambda: self.open_session(answered(body)), "cannot read", "POST /sessions")

    # ----------------------------------------------------------------------------------- a page of transactions
    def test_a_page_with_no_transactions_is_a_page_and_a_body_that_holds_no_list_of_them_is_refused(self):
        provider = self.provider
        self.assertEqual(provider._enablebanking_transactions_page(answered({"transactions": []}))["transactions"], [])
        for body in NOT_ANSWERS + [{"transactions": None}, {"transactions": "none"}, {"transactions": ["x"]}]:
            with self.subTest(body=body):
                self.assertRefused(lambda: provider._enablebanking_transactions_page(answered(body)), "cannot read", "transactions")
