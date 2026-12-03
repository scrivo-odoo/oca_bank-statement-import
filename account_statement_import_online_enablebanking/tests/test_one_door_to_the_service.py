# Copyright 2026 Konstantins Deruks
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Every request of the module to Enable Banking goes through one door, `_enablebanking_call`, and the list of banks comes out of it as records, never as the answer.

The class: the country of an entry of the list of banks arrives as a text, and a place that gets the answer of the list can judge that text in its own way (a text that is not blank, a search by the
raw text, a comparison), and the forms of such a judgment are without end. The protection stands where every road to the raw answer passes: the request. The name
`requests` is used by the door and by nothing else, and the door gives an answer of the list of banks only as `Aspsp` records, whatever way the address is written, because it reads the address of the
request it prepared and the address the answer came from, not the text of the code.

What each check says is fixed by labelled samples first, and then asked of the real files of the module.
"""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .test_enablebanking import EnableBankingCase

ROOT = Path(__file__).resolve().parent.parent
DOOR = "_enablebanking_call"
TRANSPORT = ("requests", "urllib.request", "urllib3", "http.client", "httpx", "aiohttp", "socket")
"""The libraries by which a request to the service could be made, by their dotted names (`urllib.parse` makes none): only `requests` is used, and only by the door."""


def is_transport(dotted: str) -> bool:
    return any(dotted == name or dotted.startswith(name + ".") for name in TRANSPORT)
ORIGIN = "https://api.enablebanking.com"
THE_BANK = {"name": "Test ASPSP", "country": "LV", "bic": "BANKLV22", "maximum_consent_validity": 15552000}
LIST_ADDRESSES = ["/aspsps", "/%61spsps", "//aspsps", "/aspsps/", "/aspsps?x=1", "/%2Faspsps", "/a/../aspsps", "/./aspsps"]
"""Ways to write the address of the list of banks that name one request: the first of them is the plain one, the others are what `requests` prepares into it or a server reads as it."""


def uses_requests_outside_the_door(source: str, holds_the_door: bool) -> list[int]:
    """The lines of a source that name a library of requests anywhere but in the door: any use of the name `requests` (a call, a reference, an alias, `getattr`), a string that is its name, and an import of
    any library of transport. The one import of `requests` that a file that holds the door makes at its top is the door's own. A string that stands by itself as a statement is a docstring and is not a use."""
    tree = ast.parse(source)
    inside = {id(node) for function in ast.walk(tree) if isinstance(function, ast.FunctionDef) and function.name == DOOR for node in ast.walk(function)}
    notes = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)}
    found = set()
    for node in ast.walk(tree):
        if id(node) in inside:
            continue
        if isinstance(node, ast.Name) and node.id == "requests":
            found.add(node.lineno)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if is_transport(alias.name) and not (holds_the_door and alias.name == "requests" and alias.asname is None):
                    found.add(node.lineno)
        elif isinstance(node, ast.ImportFrom) and any(is_transport(f"{node.module or ''}.{alias.name}") or is_transport(node.module or "") for alias in node.names):
            found.add(node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in notes and (node.value == "requests" or node.value.startswith("requests.")):
            found.add(node.lineno)
    return sorted(found)


def answer_of(body, status=200, url=None):
    answered = SimpleNamespace(status_code=status, text="answer", json=lambda: body)
    if url is not None:
        answered.url = url
    return answered


DOOR_OF_THE_SAMPLES = "import requests\n\n\nclass A:\n    def _enablebanking_call(self, method, path):\n        return requests.get(path)\n"


@tagged("post_install", "-at_install")
class TestOneDoorToTheService(EnableBankingCase):
    # ------------------------------------------------------------------------------------------ the border: the name `requests`
    def test_a_source_that_names_requests_outside_the_door_is_found(self):
        samples = [
            DOOR_OF_THE_SAMPLES + "\n    def other(self, base):\n        return requests.get(base + '/' + 'aspsps')\n",  # the address built of pieces: no literal holds `/aspsps`
            DOOR_OF_THE_SAMPLES + "\n    def other(self):\n        send = requests.post\n        return send\n",  # a reference with no call
            DOOR_OF_THE_SAMPLES + "\n    def other(self):\n        return getattr(requests, 'get')\n",
            DOOR_OF_THE_SAMPLES + "\n    def other(self):\n        session = requests.Session()\n        return session\n",
            DOOR_OF_THE_SAMPLES + "\nimport requests as r\n",
            DOOR_OF_THE_SAMPLES + "\nfrom requests import get\n",
            DOOR_OF_THE_SAMPLES + "\nimport urllib.request\n",
            DOOR_OF_THE_SAMPLES + "\nimport httpx\n",
            DOOR_OF_THE_SAMPLES + "\ndef other():\n    return __import__('requests')\n",
            DOOR_OF_THE_SAMPLES + "\nimport http.client\n",
            DOOR_OF_THE_SAMPLES + "\nfrom urllib import request\n",
            DOOR_OF_THE_SAMPLES + "\nfrom http import client\n",
        ]
        for source in samples:
            with self.subTest(source=source.splitlines()[-2:]):
                self.assertTrue(uses_requests_outside_the_door(source, holds_the_door=True), "a use of requests outside the door was let through")
        self.assertTrue(uses_requests_outside_the_door("import requests\n\n\ndef f(url):\n    return requests.get(url)\n", holds_the_door=False), "a file that holds no door may not import requests")

    def test_a_source_that_uses_the_door_or_only_speaks_of_requests_is_let_through(self):
        samples = [
            (DOOR_OF_THE_SAMPLES, True),  # the door itself: the import at the top, the call inside
            (DOOR_OF_THE_SAMPLES + "\n    def other(self):\n        return self._enablebanking_call('GET', '/aspsps')\n", True),
            (DOOR_OF_THE_SAMPLES + "\n    def other(self):\n        '''Asks the service by `requests` through the door.'''\n        # requests.get is in the door\n        return {'country': 'LV'}\n", True),
            ("def f(self):\n    return self._enablebanking_call('POST', '/auth')\n", False),
            ("import json\nimport logging\nfrom datetime import datetime\n", False),
            ("from urllib.parse import unquote, urlsplit\nfrom odoo import http\nfrom odoo.http import request\n", False),  # a parser of addresses and the controller of Odoo make no request
        ]
        for source, holds_the_door in samples:
            with self.subTest(source=source.splitlines()[-1:]):
                self.assertEqual(uses_requests_outside_the_door(source, holds_the_door), [])

    def test_no_file_of_the_module_names_requests_but_the_door(self):
        found = {}
        for path in sorted(ROOT.rglob("*.py")):
            relative = path.relative_to(ROOT)
            if "tests" in relative.parts:
                continue
            source = path.read_text(encoding="utf-8")
            lines = uses_requests_outside_the_door(source, holds_the_door=f"def {DOOR}(" in source)
            if lines:
                found[str(relative)] = lines
        self.assertEqual(found, {}, "these files make a request to the service on their own, line by line")
        holders = [str(path.relative_to(ROOT)) for path in sorted(ROOT.rglob("*.py")) if "tests" not in path.relative_to(ROOT).parts and f"def {DOOR}(" in path.read_text(encoding="utf-8")]
        self.assertEqual(len(holders), 1, f"the door must be in one file: {holders}")

    # ------------------------------------------------------------------------------------ the list of banks comes out of the door as records
    def listed(self, address, answer=False, body=None, url=None):
        with mock.patch("requests.get", return_value=answer_of(body or {"aspsps": [THE_BANK]}, url=url)):
            return self.application._enablebanking_call("GET", address, "GET /aspsps", {"Authorization": "Bearer t"}, params={"country": "LV"}, answer=answer)

    def test_the_list_of_banks_is_given_as_records_whatever_way_its_address_is_written_and_whether_or_not_the_answer_is_asked_for(self):
        for address in LIST_ADDRESSES:
            for answer in (False, True):
                with self.subTest(address=address, answer=answer):
                    banks = self.listed(address, answer=answer)
                    self.assertIsInstance(banks, list)
                    self.assertEqual([(bank.name, bank.bic, bank.country.code) for bank in banks], [("Test ASPSP", "BANKLV22", "LV")])
                    self.assertEqual(banks[0].country._name, "res.country")

    def test_an_answer_that_comes_from_the_list_of_banks_after_a_redirect_is_given_as_records_too(self):
        banks = self.listed("/somewhere", url=f"{ORIGIN}/aspsps")
        self.assertEqual([bank.name for bank in banks], ["Test ASPSP"])
        banks = self.listed("/somewhere", url=f"{ORIGIN}/aspsps/?psu_type=business", answer=True)
        self.assertEqual([bank.name for bank in banks], ["Test ASPSP"])
        elsewhere = self.listed("/somewhere", body={"active": True}, url=f"{ORIGIN}/application")  # the pair: an answer that comes from another address is the answer
        self.assertEqual(elsewhere, {"active": True})

    def test_any_other_address_gives_its_answer_as_it_is_and_the_door_hands_the_answer_itself_over_when_asked_for_it(self):
        for address in ("/application", "/auth", "/sessions", "/accounts/uid-1/transactions"):
            with self.subTest(address=address):
                self.assertEqual(self.listed(address, body={"active": True}), {"active": True})
                answered = answer_of({"active": True})
                with mock.patch("requests.get", return_value=answered):
                    self.assertIs(self.application._enablebanking_call("GET", address, "GET /x", {}, answer=True), answered)

    def test_a_country_that_odoo_does_not_know_is_an_empty_record_of_countries_and_never_none(self):
        body = {"aspsps": [{**THE_BANK, "country": code} for code in ("ZZ", "lv", " lv ", "", None, 7, ["LV"])] + [{"name": "No Country"}]}
        banks = self.listed("/aspsps", body=body)
        self.assertEqual([bank.country.code or "?" for bank in banks], ["?", "LV", "LV", "?", "?", "?", "?", "?"])
        for bank in banks:
            self.assertEqual(bank.country._name, "res.country")

    # ----------------------------------------------------------------------------------------- the door passes on what the caller gave
    def sent_to(self, method, path, **given):
        """The names of the arguments the door sent to `requests.<method>` for a request, and what each held."""
        sent = {}

        def record(url, **kwargs):
            sent.update(kwargs)
            sent["url"] = url
            return answer_of({"aspsps": []} if url.endswith("/aspsps") else {"active": True})

        with mock.patch(f"requests.{method.lower()}", side_effect=record):
            self.application._enablebanking_call(method, path, f"{method} {path}", {"Authorization": "Bearer t"}, **given)
        return sent

    def test_the_door_sends_the_names_that_the_caller_used_before_it_and_no_name_the_caller_did_not_give(self):
        expected = {
            ("GET", "/aspsps", frozenset({"params"})): {"params", "headers", "timeout"},
            ("GET", "/application", frozenset()): {"headers", "timeout"},
            ("POST", "/auth", frozenset({"json"})): {"json", "headers", "timeout"},
            ("POST", "/sessions", frozenset({"json"})): {"json", "headers", "timeout"},
            ("GET", "/accounts/uid-1/transactions", frozenset({"params"})): {"params", "headers", "timeout"},
        }
        for (method, path, names), arguments in expected.items():
            with self.subTest(request=f"{method} {path}"):
                sent = self.sent_to(method, path, **{name: {"a": 1} for name in names}, **({"timeout": 30} if "transactions" in path else {}))
                self.assertEqual(set(sent) - {"url"}, arguments)
        self.assertEqual(self.sent_to("GET", "/application")["timeout"], 10)
        self.assertEqual(self.sent_to("GET", "/accounts/uid-1/transactions", params={"date_from": "2026-01-01"}, timeout=30)["timeout"], 30)

    def test_what_the_caller_gave_goes_to_the_request_as_it_was_given_and_what_it_did_not_give_does_not_go(self):
        sent = self.sent_to("GET", "/x", params={"country": "LV"})
        self.assertEqual((sent["params"], "json" in sent), ({"country": "LV"}, False))
        sent = self.sent_to("POST", "/x", json={"code": "c"})
        self.assertEqual((sent["json"], "params" in sent), ({"code": "c"}, False))
        sent = self.sent_to("POST", "/x", json={})  # an empty body is a body the caller gave
        self.assertEqual(sent["json"], {})
        sent = self.sent_to("GET", "/x")
        self.assertEqual(set(sent) - {"url"}, {"headers", "timeout"})

    def test_a_substitute_that_takes_only_the_names_the_module_used_before_is_called_by_the_door_without_a_crash(self):
        def get(url, params=None, headers=None, timeout=None):
            return answer_of({"aspsps": []} if url.endswith("/aspsps") else {"active": True})

        def send(url, json=None, headers=None, timeout=None):
            return answer_of({"active": True})

        with mock.patch("requests.get", side_effect=get):
            self.assertEqual(self.application._enablebanking_call("GET", "/application", "GET /application", {}), {"active": True})
            self.assertEqual(self.application._enablebanking_call("GET", "/aspsps", "GET /aspsps", {}, params={"country": "LV"}), [])
        self.assertEqual(self.application._enablebanking_call("POST", "/sessions", "POST /sessions", {}, json={"code": "c"}, send=send), {"active": True})

    def test_an_address_the_requests_library_would_not_send_still_reaches_the_substitute_that_stands_for_it(self):
        """The door prepares the request to read its address, and a library that cannot prepare an address would not send it; a substitute that stands for the library is still called, with the address as it was."""
        self.application.api_origin = "bank.test"
        with mock.patch("requests.get", return_value=answer_of({"active": True})) as get:
            self.assertEqual(self.application._enablebanking_call("GET", "/application", "GET /application", {}), {"active": True})
        self.assertEqual(get.call_args.args, ("bank.test/application",))

    # ------------------------------------------------------------------------------------- a refusal the caller reads itself is read by it
    # The refusal of the session (the log that the bank refused the code, then the words of the refusal) is held by `test_secrets_out_of_log.py`, which is not edited: it is the pair of this door.
    def test_a_page_of_transactions_that_the_bank_refuses_as_not_authorized_is_the_same_words_as_before_and_any_other_refusal_is_a_refusal_of_the_bank(self):
        with mock.patch("requests.get", return_value=answer_of({"message": "Not authorized"}, status=401)):
            refused = self.application._enablebanking_call("GET", "/accounts/uid-1/transactions", "GET /accounts/{uid}/transactions", {}, params={}, timeout=30, answer=True)
        with self.assertRaises(UserError) as caught:
            self.provider._enablebanking_transactions_page(refused)
        self.assertNotIsInstance(caught.exception, ValidationError)
        self.assertEqual(str(caught.exception), "Bank authentication is invalid. Please re-authenticate to fetch bank statements.")
        with mock.patch("requests.get", return_value=answer_of({"message": "boom"}, status=500)):
            failed = self.application._enablebanking_call("GET", "/accounts/uid-1/transactions", "GET /accounts/{uid}/transactions", {}, params={}, timeout=30, answer=True)
        with self.assertRaises(ValidationError) as caught:
            self.provider._enablebanking_transactions_page(failed)
        self.assertNotIn("Bank authentication is invalid", str(caught.exception))

    def test_a_not_authorized_answer_about_the_application_is_the_refusal_of_the_bank_and_not_the_words_of_the_pull(self):
        with mock.patch("requests.get", return_value=answer_of({"message": "Not authorized"}, status=401)):
            with self.assertRaises(ValidationError) as caught:
                self.application._enablebanking_call("GET", "/application", "GET /application", {})
        self.assertNotIn("Bank authentication is invalid", str(caught.exception))
