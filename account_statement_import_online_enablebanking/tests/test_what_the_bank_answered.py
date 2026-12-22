# Copyright 2026 Konstantins Deruks
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""What the bank answered is read as it is, or refused in words; it is never read as nothing.

The class: an answer of the API that is not what its reference says (a body that is no JSON object, has no member where
the member is, or holds one of another kind) was read as an empty list, a missing key or a crash, and the person was told
"the bank is not in the list", "no accounts" or nothing at all. Five places read the body of an answer: the lookup of a bank
by its BIC, the longest consent a bank allows, the start of an authorization, the session the bank gives for a code, and a
page of transactions. Each is held by a pair: an answer that really holds nothing is read as nothing, and an answer that is
no answer of the API is a refusal that names the request.

The second half of the class (an entry of a list that lacks what its reader needs): a list whose entry has no member the place
reads is no list the place can read from, and the place must not take the missing member for a fact about the world ("the bank is not in the list", "the
consent has no end", "the application is not active"). The members a place needs are the ones the API reference calls required
and that the place really reads; a member the reference allows to be absent (the BIC of a bank, the IBAN, the uid and the name of an
account, the dates and the reference of a transaction) is no reason to refuse an entry, and the pairs of the tests say so.
A bank is chosen from the list of banks, so there an entry with no name is left out and
the others stay; a list that names no bank at all is refused.
"""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .test_enablebanking import OWN_IBAN, EnableBankingCase, account, line, session

APPLICATION_LOG = (
    "odoo.addons.account_statement_import_online_enablebanking"
    ".models.enablebanking_application"
)

ACCESS = {"valid_until": "2099-01-01T00:00:00.000000Z"}
"""What a session of the API names of its consent: the day it ends (`valid_until` is required by the reference)."""

NOT_ANSWERS = [{}, {"other": []}, [], "text", None, 3]
"""Bodies of a 200 that are not an object holding the member a place needs."""

ABSENT = object()
NAMELESS_ENTRIES = [
    {},
    {"name": None},
    {"name": ""},
    {"name": "   "},
    {"name": 3},
    None,
    "Test ASPSP",
    3,
    [],
]
"""Entries that name no bank: an object with no usable name, or no object."""
UNUSABLE_COUNTRIES = [ABSENT, None, True, 7, ["LV"], {"code": "LV"}, "", "   "]
UNKNOWN_CODES = ["ZZ", "XX", "LVA", "L V"]
"""Texts that are the country of a bank to nobody: no `res.country` of Odoo has such a code. The entry gives a country that is a text that is not blank, and the country is still not usable."""
"""What an entry of the list may hold as the country of a bank without being a text that is not blank: the reference calls the country required, and the entries of the list that a place does not choose are not read for it."""


def with_country(entry, country):
    """`entry` with the country given, or with none when the country is `ABSENT`."""
    return dict(entry) if country is ABSENT else {**entry, "country": country}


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

    def assertTaken(self, call, what):
        """`call` is taken: an answer that is a refusal in words is a failure of the probe that names what was refused."""
        try:
            return call()
        except UserError as refused:  # a `ValidationError` is a `UserError`: every refusal in words is a failure here
            self.fail(f"{what} was refused: {refused}")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.country_id = cls.env.ref("base.lv")
        cls.application.aspsp_country = cls.env.ref("base.lv")

    def signed(self):
        return mock.patch.object(
            self.registry["enablebanking.application"], "_enablebanking_get_jwt_token", return_value="test-jwt"
        )

    def api(self, aspsps=None, auth=None, application=None):
        """`requests.get` and `requests.post` that serve the registered application (or the answer about it that is given), the list of banks and the start of a consent as given."""

        def get(url, params=None, headers=None, timeout=None):
            if url.endswith("/application"):
                return application or answered({"active": True, "redirect_urls": [self.application.redirect_url]})
            if url.endswith("/aspsps"):
                return aspsps
            raise AssertionError(url)

        self.posted = []

        def post(url, json=None, headers=None, timeout=None):
            self.posted.append(json)
            return auth

        return mock.patch("requests.get", side_effect=get), mock.patch("requests.post", side_effect=post)

    # ---------------------------------------------------------------------------------------------- the bank by its BIC
    def look_up_the_bank(self, aspsps, application=None):
        get, post = self.api(aspsps=aspsps, application=application)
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
    def ask_for_a_consent(self, aspsps, auth=None, application=None):
        get, post = self.api(aspsps=aspsps, auth=auth or answered({"url": "https://bank.test/consent"}), application=application)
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
        self.assertEqual(self.open_session(answered({"session_id": "s", "access": ACCESS, "accounts": [account("uid-1")]}))["session_id"], "s")
        self.assertEqual(self.open_session(answered({"session_id": "s", "access": ACCESS, "accounts": []}))["accounts"], [])

    def test_a_session_that_names_no_list_of_accounts_is_refused_and_is_not_taken_for_a_session_with_none(self):
        for body in NOT_ANSWERS + [{"session_id": "s"}, {"session_id": "s", "accounts": None}, {"session_id": "s", "accounts": "none"}, {"accounts": ["LV00"]}]:
            with self.subTest(body=body):
                self.assertRefused(lambda: self.open_session(answered(body)), "cannot read", "POST /sessions")

    def test_a_session_that_names_no_number_of_itself_is_refused_because_the_bank_cannot_be_asked_to_end_it(self):
        """The number of the session is what `DELETE /sessions/<id>` and `GET /sessions/<id>` need: a consent kept without it can be shown and cannot be ended or looked at the bank."""
        for number in ({}, {"session_id": None}, {"session_id": ""}, {"session_id": "  "}, {"session_id": 3}, {"session_id": ["s"]}):
            with self.subTest(number=number):
                self.assertRefused(lambda: self.open_session(answered({**number, "access": ACCESS, "accounts": [account("uid-1")]})), "cannot read", "POST /sessions")

    # ----------------------------------------------------------------------------------- a page of transactions
    def test_a_page_with_no_transactions_is_a_page_and_a_body_that_holds_no_list_of_them_is_refused(self):
        provider = self.provider
        self.assertEqual(provider._enablebanking_transactions_page(answered({"transactions": []}))["transactions"], [])
        for body in NOT_ANSWERS + [{"transactions": None}, {"transactions": "none"}, {"transactions": ["x"]}]:
            with self.subTest(body=body):
                self.assertRefused(lambda: provider._enablebanking_transactions_page(answered(body)), "cannot read", "transactions")

    # ======================================================================================== an entry that lacks what its reader needs
    # ------------------------------------------------------------------------ the bank by its BIC: a bank is a name and a country
    def test_an_entry_of_the_list_that_names_no_bank_is_refused_and_is_not_no_bank_for_the_bic(self):
        for aspsps in ([{}], [{"bic": "BANKLV22"}], [{"name": "Test ASPSP", "bic": "BANKLV22"}], [{"name": "", "country": "LV"}], [{"name": 3, "country": "LV"}]):
            with self.subTest(aspsps=aspsps):
                self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": aspsps})), "cannot read", "GET /aspsps", absent=("Could not find ASPSP info",))

    def test_a_list_of_other_banks_and_of_banks_that_give_no_bic_is_a_list_and_the_bank_is_told_not_found(self):
        listed = [{"name": "Other Bank", "country": "LV", "bic": "OTHRLV22"}, {"name": "No Bic Bank", "country": "LV"}]
        self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": listed})), "Could not find ASPSP info", absent=("cannot read",))

    # ------------------------------------------------------- the longest consent: the bank is found by its name, and says how long
    def test_an_entry_of_the_list_that_names_no_bank_or_no_term_is_refused_and_is_not_no_bank_when_a_consent_starts(self):
        for aspsps in (
            [{}],
            [{"maximum_consent_validity": 86400}],
            [{"name": "Test ASPSP", "country": "LV"}],
            [{"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 0}],
            [{"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": "long"}],
        ):
            with self.subTest(aspsps=aspsps):
                self.assertRefused(lambda: self.ask_for_a_consent(answered({"aspsps": aspsps})), "cannot read", absent=("is not in the list of banks",))

    def test_a_list_that_holds_other_banks_says_the_bank_is_not_in_it_and_a_bank_with_only_its_name_country_and_term_is_a_bank(self):
        others = [{"name": "Other Bank", "country": "LV", "maximum_consent_validity": 86400}, {"name": "No Bic Bank", "country": "LV", "maximum_consent_validity": 86400}]
        with self.assertRaises(UserError) as caught:
            self.ask_for_a_consent(answered({"aspsps": others}))
        self.assertIn("is not in the list of banks", str(caught.exception))
        self.assertNotIn("cannot read", str(caught.exception))
        action = self.ask_for_a_consent(answered({"aspsps": [{"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 86400}]}))
        self.assertEqual(action["url"], "https://bank.test/consent")

    # ------------------------- an entry that names no bank does not close the others
    def with_a_nameless(self, entry, bank):
        """The list with the nameless entry before and after the bank."""
        if isinstance(entry, dict):
            entry = {"country": "LV", "maximum_consent_validity": 86400, **entry}
        return answered({"aspsps": [entry, bank, entry]})

    def test_a_nameless_entry_does_not_stop_the_consent_of_another_bank(self):
        """The first consent and the renewal of one the books hold."""
        bank = {
            "name": "Test ASPSP",
            "country": "LV",
            "maximum_consent_validity": 15552000,
        }
        held = session([account("uid-1")])
        for kept in (False, held):
            for entry in NAMELESS_ENTRIES:
                with self.subTest(entry=entry, renewal=bool(kept)):
                    self.application.session = kept
                    listed = self.with_a_nameless(entry, bank)
                    with self.assertLogs(APPLICATION_LOG, "WARNING") as logged:
                        action = self.assertTaken(
                            lambda listed=listed: self.ask_for_a_consent(listed),
                            f"the list with the entry {entry!r}",
                        )
                    self.assertEqual(action["url"], "https://bank.test/consent")
                    self.assertEqual(len(logged.output), 2)  # one for each entry

    def test_a_nameless_entry_does_not_stop_the_lookup_of_another_bank(self):
        bank = {"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22"}
        for entry in NAMELESS_ENTRIES:
            with self.subTest(entry=entry):
                self.application.write({"aspsp_name": "not yet"})
                listed = self.with_a_nameless(entry, bank)
                self.assertTaken(
                    lambda listed=listed: self.look_up_the_bank(listed),
                    f"the list with the entry {entry!r}",
                )
                self.assertEqual(self.application.aspsp_name, "Test ASPSP")

    def test_a_bank_not_found_beside_a_nameless_entry_is_not_told_as_not_listed(self):
        """The nameless entry may be the bank that is asked for."""
        other = {
            "name": "Other Bank",
            "country": "LV",
            "bic": "OTHRLV22",
            "maximum_consent_validity": 86400,
        }
        for entry in NAMELESS_ENTRIES:
            listed = self.with_a_nameless(entry, other)
            with self.subTest(entry=entry):
                self.assertRefused(
                    lambda listed=listed: self.ask_for_a_consent(listed),
                    "cannot read",
                    absent=("is not in the list of banks",),
                )

    def test_a_bic_not_found_beside_a_nameless_entry_is_not_told_as_not_listed(self):
        other = {"name": "Other Bank", "country": "LV", "bic": "OTHRLV22"}
        for entry in NAMELESS_ENTRIES:
            listed = self.with_a_nameless(entry, other)
            with self.subTest(entry=entry):
                self.assertRefused(
                    lambda listed=listed: self.look_up_the_bank(listed),
                    "cannot read",
                    absent=("Could not find ASPSP info",),
                )

    def test_a_bank_is_not_chosen_by_a_bic_that_a_nameless_entry_carries_too(self):
        """Two banks of one BIC are a choice of the owner, also when one has no name."""
        estonia = self.env.ref("base.ee")
        before = {"aspsp_name": "Chosen Before", "aspsp_country": estonia.id}
        bank = {"name": "Other Bank", "country": "LV", "bic": "BANKLV22"}
        for country in ["LV", " lv ", "EE", *UNUSABLE_COUNTRIES]:
            nameless = with_country({"bic": " banklv22 "}, country)
            for listed in ([nameless, bank], [bank, nameless]):
                with self.subTest(country=repr(country), first=listed[0]):
                    self.application.write(before)
                    self.assertRefused(
                        lambda listed=listed: self.look_up_the_bank(
                            answered({"aspsps": listed})
                        ),
                        "cannot read",
                    )
                    self.assertEqual(self.application.aspsp_name, "Chosen Before")
                    self.assertEqual(self.application.aspsp_country, estonia)

    def test_a_nameless_entry_of_another_bic_does_not_stop_the_lookup(self):
        bank = {"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22"}
        self.application.write({"aspsp_name": "not yet"})
        self.look_up_the_bank(self.with_a_nameless({"bic": "OTHRLV22"}, bank))
        self.assertEqual(self.application.aspsp_name, "Test ASPSP")

    # ------------------------------------------------------- the country of a bank is read of the bank a place chooses, and of no other
    def test_a_bank_of_the_list_with_no_usable_country_is_no_reason_to_refuse_the_list_when_a_bank_is_found_by_its_bic(self):
        for country in UNUSABLE_COUNTRIES:
            with self.subTest(country=repr(country)):
                self.application.write({"aspsp_name": "not yet", "aspsp_country": False})
                other = with_country({"name": "Other Bank", "bic": "OTHRLV22"}, country)
                self.assertTaken(lambda: self.look_up_the_bank(answered({"aspsps": [other, {"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22"}]})), f"the list with a bank of the country {country!r}")
                self.assertEqual((self.application.aspsp_name, self.application.aspsp_country.code), ("Test ASPSP", "LV"))

    def test_the_bank_found_by_its_bic_names_a_usable_country_or_the_list_is_refused(self):
        """The pair: the bank that is chosen becomes an application with its country, so a chosen bank with no usable country is an answer that cannot be read, and is not a bank with no country."""
        for country in UNUSABLE_COUNTRIES:
            with self.subTest(country=repr(country)):
                chosen = with_country({"name": "Test ASPSP", "bic": "BANKLV22"}, country)
                self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": [chosen]})), "cannot read", "GET /aspsps", absent=("Could not find ASPSP info",))

    def test_a_bank_of_the_list_with_no_usable_country_is_no_reason_to_refuse_the_list_when_a_consent_starts(self):
        for country in UNUSABLE_COUNTRIES:
            with self.subTest(country=repr(country)):
                other = with_country({"name": "Other Bank", "maximum_consent_validity": 86400}, country)
                action = self.assertTaken(lambda: self.ask_for_a_consent(answered({"aspsps": [other, {"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 15552000}]})), f"the list with a bank of the country {country!r}")
                self.assertEqual(action["url"], "https://bank.test/consent")

    def test_the_bank_a_consent_is_asked_for_is_found_by_its_name_and_its_country_together_and_an_entry_with_no_usable_country_is_not_it(self):
        """A bank is a name and a country: the application names both, and the entry that gives no usable country is an answer that cannot be read, not a bank that is found."""
        for country in UNUSABLE_COUNTRIES:
            with self.subTest(country=repr(country)):
                chosen = with_country({"name": "Test ASPSP", "maximum_consent_validity": 15552000}, country)
                self.assertRefused(lambda: self.ask_for_a_consent(answered({"aspsps": [chosen]})), "cannot read", "GET /aspsps", absent=("is not in the list of banks",))

    def test_a_bank_of_the_same_name_that_gives_no_usable_country_is_not_the_bank_a_consent_is_asked_for(self):
        """The class: one bank is a name and a country, so a second entry of the same name that gives no usable country cannot be taken for it, whichever comes first.

        Expected from the inputs: the consent starts, and the term it asks for is the 180 days of the bank that names the country (less an hour), never the day of the twin.
        """
        healthy = {"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 15552000}
        for country in UNUSABLE_COUNTRIES:
            for first in ("healthy", "twin"):
                with self.subTest(country=repr(country), first=first):
                    twin = with_country({"name": "Test ASPSP", "maximum_consent_validity": 86400}, country)
                    listed = [healthy, twin] if first == "healthy" else [twin, healthy]
                    action = self.assertTaken(lambda: self.ask_for_a_consent(answered({"aspsps": listed})), f"the list with a twin of the country {country!r}")
                    self.assertEqual(action["url"], "https://bank.test/consent")
                    until = datetime.fromisoformat(self.posted[-1]["access"]["valid_until"])
                    self.assertAlmostEqual((until - datetime.now(timezone.utc)).total_seconds(), 15552000 - 3600, delta=120)

    def test_a_bank_that_writes_its_country_in_lower_case_or_padded_is_the_bank_of_that_country_and_a_bank_of_another_country_is_not(self):
        """The country is compared as a code: two capitals once the blanks around them are taken off. A bank that writes `lv` or ` lv ` is a bank of Latvia, and one of another country is no bank of the application."""
        for country in ("lv", " lv ", "LV"):
            with self.subTest(country=country):
                action = self.assertTaken(lambda: self.ask_for_a_consent(answered({"aspsps": [{"name": "Test ASPSP", "country": country, "maximum_consent_validity": 15552000}]})), f"the bank of the country {country!r}")
                self.assertEqual(action["url"], "https://bank.test/consent")
        with self.assertRaises(UserError) as caught:
            self.ask_for_a_consent(answered({"aspsps": [{"name": "Test ASPSP", "country": "EE", "maximum_consent_validity": 15552000}]}))
        self.assertIn("is not in the list of banks", str(caught.exception))

    def test_two_entries_of_one_name_and_one_country_are_still_refused_when_a_consent_starts(self):
        """The pair: a bank listed twice under its name and its country is ambiguous, and the term of the consent cannot be told."""
        twice = [{"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 15552000}, {"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 86400}]
        with self.assertRaises(UserError) as caught:
            self.ask_for_a_consent(answered({"aspsps": twice}))
        self.assertIn("is listed 2 times for LV", str(caught.exception))

    def test_a_bank_of_the_same_name_that_gives_no_usable_country_is_not_the_bank_found_by_its_bic(self):
        """The same class at the other place: the bank a BIC names is one of a name and a country, so a twin that gives no country is no second bank."""
        healthy = {"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22"}
        for country in UNUSABLE_COUNTRIES:
            for first in ("healthy", "twin"):
                with self.subTest(country=repr(country), first=first):
                    self.application.write({"aspsp_name": "not yet", "aspsp_country": False})
                    twin = with_country({"name": "Test ASPSP", "bic": "BANKLV22"}, country)
                    listed = [healthy, twin] if first == "healthy" else [twin, healthy]
                    self.assertTaken(lambda: self.look_up_the_bank(answered({"aspsps": listed})), f"the list with a twin of the country {country!r}")
                    self.assertEqual((self.application.aspsp_name, self.application.aspsp_country.code), ("Test ASPSP", "LV"))

    def test_two_banks_of_one_bic_that_both_name_a_country_are_still_refused_when_a_bank_is_found_by_its_bic(self):
        """The pair: banks of different names that share a BIC and give their countries are a real choice the owner makes by hand."""
        listed = [{"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22"}, {"name": "Other Bank", "country": "LV", "bic": "BANKLV22"}]
        self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": listed})), "2 banks of Enable Banking have the BIC BANKLV22", "Test ASPSP (LV)", "Other Bank (LV)")

    # ---------------------------------------------------------------------------- the application: the flags are said, not guessed
    def test_an_answer_about_the_application_that_names_no_flag_or_no_redirects_is_refused_and_a_flag_that_says_no_is_told_as_no(self):
        redirects = [self.application.redirect_url]
        for body in ({"redirect_urls": redirects}, {"active": True}, {"active": "yes", "redirect_urls": redirects}, {"active": True, "redirect_urls": "none"}, {"active": True, "redirect_urls": [3]}):
            with self.subTest(body=body):
                self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": []}), application=answered(body)), "cannot read", "GET /application", absent=("not yet activated", "not registered"))
        self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": []}), application=answered({"active": False, "redirect_urls": redirects})), "not yet activated", absent=("cannot read",))
        self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": []}), application=answered({"active": True, "redirect_urls": ["https://elsewhere.test/"]})), "not registered", absent=("cannot read",))

    # ------------------------------------------------------------- the session: the end of the consent and the currency of an account
    def test_a_session_that_names_no_end_of_its_consent_is_refused_and_is_not_a_consent_that_has_ended(self):
        for access in (None, {}, {"valid_until": ""}, {"valid_until": 20990101}, "2099-01-01"):
            body = {"session_id": "s", "accounts": [account("uid-1")]}
            if access is not None:
                body["access"] = access
            with self.subTest(access=access):
                self.assertRefused(lambda: self.open_session(answered(body)), "cannot read", "POST /sessions")
        self.assertEqual(self.open_session(answered({"session_id": "s", "access": ACCESS, "accounts": [account("uid-1")]}))["access"], ACCESS)

    def test_an_account_of_a_session_that_names_no_currency_is_refused_and_one_that_names_no_iban_no_uid_and_no_name_is_taken(self):
        for accounts in ([{}], [{"uid": "uid-1"}], [{"currency": ""}], [account("uid-1"), {"uid": "uid-2"}], [{"currency": 978}]):
            with self.subTest(accounts=accounts):
                self.assertRefused(lambda: self.open_session(answered({"session_id": "s", "access": ACCESS, "accounts": accounts})), "cannot read", "POST /sessions")
        bare = [{"currency": "EUR"}]  # the reference lets an account give no IBAN, no uid, no name
        self.assertEqual(self.open_session(answered({"session_id": "s", "access": ACCESS, "accounts": bare}))["accounts"], bare)

    # ---------------------------------------------------------------------------- the account chosen for the journal: its uid
    def test_an_account_chosen_for_the_journal_that_has_no_uid_is_an_error_in_words_and_is_no_crash(self):
        own = {"account_id": {"iban": OWN_IBAN}, "currency": "EUR"}
        with self.assertRaises(UserError) as caught:
            self.provider._enablebanking_account_uid({"accounts": [own]})
        self.assertIn("uid", str(caught.exception))
        self.assertEqual(self.provider._enablebanking_account_uid({"accounts": [{**own, "uid": "uid-1"}]}), "uid-1")

    # ------------------------------------------------------------------------ a transaction: its amount, its direction, its status
    def test_a_transaction_that_lacks_its_amount_its_direction_or_its_status_is_refused_and_a_bare_one_is_taken(self):
        provider = self.provider
        full = line("E-1", "1.00")
        lacking = [
            {},
            {key: value for key, value in full.items() if key != "transaction_amount"},
            {**full, "transaction_amount": {}},
            {**full, "transaction_amount": {"currency": "EUR"}},
            {key: value for key, value in full.items() if key != "credit_debit_indicator"},
            {key: value for key, value in full.items() if key != "status"},
        ]
        for transaction in lacking:
            with self.subTest(transaction=transaction):
                self.assertRefused(lambda: provider._enablebanking_transactions_page(answered({"transactions": [full, transaction]})), "cannot read", "transactions")
        bare = {"transaction_amount": {"currency": "EUR", "amount": "1.00"}, "credit_debit_indicator": "CRDT", "status": "BOOK"}  # the reference lets a transaction give no reference, no dates, no parties
        self.assertEqual(provider._enablebanking_transactions_page(answered({"transactions": [full, bare]}))["transactions"], [full, bare])

    # ------------------------------------------------------------- one door for the country of a bank: a text that is no code of Odoo, and a code written in another way
    def test_a_bank_of_the_same_bic_that_names_a_code_odoo_does_not_know_is_no_second_bank_beside_one_that_names_a_country(self):
        """A bank is a name and a country, and a country that Odoo has no code for is no country. Expected from the inputs: the bank of Latvia is the one chosen, whichever entry comes first."""
        healthy = {"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22"}
        for country in UNKNOWN_CODES:
            for first in ("healthy", "twin"):
                with self.subTest(country=country, first=first):
                    twin = {"name": "Twin Bank", "country": country, "bic": "BANKLV22"}
                    self.application.write({"aspsp_name": "not yet", "aspsp_country": False})
                    self.assertTaken(lambda: self.look_up_the_bank(answered({"aspsps": [healthy, twin] if first == "healthy" else [twin, healthy]})), f"the list with a twin of the code {country!r}")
                    self.assertEqual((self.application.aspsp_name, self.application.aspsp_country.code), ("Test ASPSP", "LV"))

    def test_the_only_bank_of_the_bic_that_names_a_code_odoo_does_not_know_is_an_answer_that_cannot_be_read_and_writes_no_country(self):
        """The pair: the bank that is chosen becomes an application with its country; a code that is no country of Odoo is not read as a bank with no country, and the application keeps what it had."""
        for country in UNKNOWN_CODES:
            with self.subTest(country=country):
                self.application.write({"aspsp_name": "not yet", "aspsp_country": False})
                chosen = {"name": "Test ASPSP", "country": country, "bic": "BANKLV22"}
                self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": [chosen]})), "cannot read", "GET /aspsps", absent=("Could not find ASPSP info",))
                self.assertFalse(self.application.aspsp_country)
                self.assertEqual(self.application.aspsp_name, "not yet")

    def test_a_bank_that_writes_its_country_in_lower_case_or_padded_is_found_by_its_bic_as_the_bank_of_that_country(self):
        """The code is read the same way on every road: the blanks around it off, in capitals. The pair: another real country is that country, and the application gets the record of Odoo for it."""
        for country, code in (("lv", "LV"), (" lv ", "LV"), ("LV", "LV"), ("\tLv\n", "LV"), ("ee", "EE")):
            with self.subTest(country=country):
                self.application.write({"aspsp_name": "not yet", "aspsp_country": False})
                chosen = {"name": "Test ASPSP", "country": country, "bic": "BANKLV22"}
                self.assertTaken(lambda: self.look_up_the_bank(answered({"aspsps": [chosen]})), f"the bank of the country {country!r}")
                self.assertEqual((self.application.aspsp_name, self.application.aspsp_country.code), ("Test ASPSP", code))

    def test_a_bank_of_the_same_name_that_names_a_code_odoo_does_not_know_is_not_the_bank_a_consent_is_asked_for(self):
        healthy = {"name": "Test ASPSP", "country": "LV", "maximum_consent_validity": 15552000}
        for country in UNKNOWN_CODES:
            for first in ("healthy", "twin"):
                with self.subTest(country=country, first=first):
                    twin = {"name": "Test ASPSP", "country": country, "maximum_consent_validity": 86400}
                    action = self.assertTaken(lambda: self.ask_for_a_consent(answered({"aspsps": [healthy, twin] if first == "healthy" else [twin, healthy]})), f"the list with a twin of the code {country!r}")
                    self.assertEqual(action["url"], "https://bank.test/consent")
                    until = datetime.fromisoformat(self.posted[-1]["access"]["valid_until"])
                    self.assertAlmostEqual((until - datetime.now(timezone.utc)).total_seconds(), 15552000 - 3600, delta=120)

    def test_the_only_entry_of_the_bank_that_names_a_code_odoo_does_not_know_is_an_answer_that_cannot_be_read_when_a_consent_starts(self):
        for country in UNKNOWN_CODES:
            with self.subTest(country=country):
                chosen = {"name": "Test ASPSP", "country": country, "maximum_consent_validity": 15552000}
                self.assertRefused(lambda: self.ask_for_a_consent(answered({"aspsps": [chosen]})), "cannot read", "GET /aspsps", absent=("is not in the list of banks",))

    # ------------------------------------------------------------- an entry the module cannot read is told as that, beside any other entry
    def test_an_entry_of_the_name_that_names_a_known_other_country_is_a_bank_that_is_not_in_the_list_and_is_no_answer_that_cannot_be_read(self):
        """The pair of the next probe: another country that Odoo knows says where the bank is, so the bank of this country is not in the list."""
        with self.assertRaises(UserError) as caught:
            self.ask_for_a_consent(answered({"aspsps": [{"name": "Test ASPSP", "country": "DE", "maximum_consent_validity": 15552000}]}))
        self.assertIn("is not in the list of banks", str(caught.exception))
        self.assertNotIn("cannot read", str(caught.exception))

    def test_an_entry_of_the_name_whose_country_cannot_be_read_is_an_answer_that_cannot_be_read_even_beside_an_entry_of_another_known_country(self):
        """The entry may be the bank that is looked for, so "the bank is not in the list" would be untrue; the entry of another known country does not say it is not."""
        for country in UNKNOWN_CODES:
            for first in ("unreadable", "other"):
                with self.subTest(country=country, first=first):
                    unreadable = {"name": "Test ASPSP", "country": country, "maximum_consent_validity": 15552000}
                    other = {"name": "Test ASPSP", "country": "DE", "maximum_consent_validity": 86400}
                    listed = [unreadable, other] if first == "unreadable" else [other, unreadable]
                    self.assertRefused(lambda: self.ask_for_a_consent(answered({"aspsps": listed})), "cannot read", "GET /aspsps", absent=("is not in the list of banks",))

    def test_banks_of_one_bic_whose_countries_cannot_be_read_are_told_with_a_question_mark_and_banks_whose_countries_can_are_told_with_them(self):
        """A country that is no country of Odoo is shown as `?`, never as the text that came: the text that came is read by nobody. The pair: two banks of Latvia are shown with `LV`."""
        for countries in (("ZZ", "ZZ"), ("ZZ", "XX"), ("", None)):
            with self.subTest(countries=countries):
                listed = [{"name": "Test ASPSP", "country": countries[0], "bic": "BANKLV22"}, {"name": "Other Bank", "country": countries[1], "bic": "BANKLV22"}]
                self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": listed})), "2 banks of Enable Banking have the BIC BANKLV22", "Test ASPSP (?)", "Other Bank (?)", absent=("ZZ", "XX", "None"))
        listed = [{"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22"}, {"name": "Other Bank", "country": "lv", "bic": "BANKLV22"}]
        self.assertRefused(lambda: self.look_up_the_bank(answered({"aspsps": listed})), "Test ASPSP (LV)", "Other Bank (LV)", absent=("?",))

    def test_an_application_with_no_country_does_not_take_an_entry_whose_country_cannot_be_read_for_its_bank_and_no_consent_is_asked(self):
        """Nothing is the same as nothing: an application with no country and an entry with no readable country are not one bank. Written with the code of the lookup, so it is green before it."""
        self.application.write({"aspsp_country": False})
        for country in UNKNOWN_CODES:
            with self.subTest(country=country):
                with self.assertRaises(UserError):
                    self.ask_for_a_consent(answered({"aspsps": [{"name": "Test ASPSP", "country": country, "maximum_consent_validity": 15552000}]}))
                self.assertEqual(self.posted, [], "a consent was asked for a bank that is not the bank of the application")
