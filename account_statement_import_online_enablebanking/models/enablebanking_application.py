import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit

import jwt as pyjwt
import requests

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

#: Kinds of a member that are no Python type: a list of texts, and a text or a number (the amount of a transaction is a text in the API reference).
TEXTS = "texts"
NUMBER = "number"

#: What is said of the country of a bank in a text when it is no country of Odoo: the text that came is read by nobody.
UNREADABLE = "?"


class Aspsp(NamedTuple):
    """A bank of the list as the module reads it: the list leaves `_enablebanking_call` only in this form. `country` is a record of `res.country`, the empty one when the entry gives no country of Odoo."""

    name: str
    bic: str
    country: Any
    maximum_consent_validity: Any

#: What every account of a session must carry: its currency (the reference calls it required, and the journal of the account is told by it). The IBAN, the uid and the name are not named: the reference lets an account leave them out.
ACCOUNT_FIELDS = {"currency": str}


class EnablebankingApplication(models.Model):
    _name = "enablebanking.application"
    _description = "Application for Enablebanking authentication"
    _order = "application_id"
    _rec_name = "application_id"

    online_bank_statement_provider_ids = fields.One2many(
        comodel_name="online.bank.statement.provider",
        inverse_name="enablebanking_application_id",
        string="Bank statement providers",
    )
    application_id = fields.Char(
        string="Application ID",
        help="Application ID from your EnableBanking.com portal",
        required=True,
    )
    bank_bic = fields.Char(
        string="Bank BIC",
        help="BIC of the bank, as the bank account of the journal carries it (Odoo 20 has no res.bank). "
        "It is only a way to find the bank in the list of Enable Banking (Get ASPSP info): a bank that gives no BIC "
        "is named by its ASPSP name and country, which are set by hand or from the list.",
    )
    redirect_url = fields.Char(
        string="Redirect URL", default=lambda self: self._default_redirect_url()
    )
    api_origin = fields.Char(
        string="API Origin", default="https://api.enablebanking.com", readonly=True
    )
    auth_code = fields.Char(string="Auth code", readonly=False, copy=False)
    session = fields.Char(string="Latest session", readonly=True)
    valid_until = fields.Datetime(
        string="Valid until",
        help="Authentication valid until",
        readonly=True,
        compute="_compute_session_data",
    )
    authenticated_bank_accounts = fields.Char(
        help="List of bank accounts that are authenticated",
        compute="_compute_session_data",
    )

    aspsp_name = fields.Char(string="ASPSP name")
    aspsp_country = fields.Many2one(string="ASPSP country", comodel_name="res.country")
    psu_type = fields.Selection(
        string="Account type",
        selection=[("business", "Business"), ("personal", "Personal")],
        default="personal",
    )
    enablebanking_state = fields.Char(
        help="SHA-256 of the state sent to the bank with the request of consent; it names the application on the way back"
    )
    user_id = fields.Many2one(
        comodel_name="res.users",
        string="Responsible",
        help="The person to be notified about expired authentication or other problems",
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )

    @api.constrains("company_id")
    def _check_company_of_providers(self):
        """An application does not move to another company under a provider of the first: its session is the bank access of one firm."""
        for application in self:
            foreign = application.online_bank_statement_provider_ids.filtered(
                lambda provider, application=application: provider.company_id != application.company_id
            )
            if foreign:
                raise ValidationError(
                    self.env._(
                        "The application %(application)s is used by the journal(s) %(journals)s of another company: "
                        "change those providers first.",
                        application=application.application_id,
                        journals=", ".join(foreign.mapped("journal_id.display_name")),
                    )
                )

    @api.onchange("user_id")
    def onchange_user_id(self):
        """
        When responsible user is changed, add them to follower
        """
        for record in self:
            if record.user_id:
                for provider in record.online_bank_statement_provider_ids:
                    provider.message_subscribe(
                        partner_ids=[record.user_id.partner_id.id]
                    )

    def _default_redirect_url(self):
        url = self.env["ir.config_parameter"].sudo().get_str("web.base.url")
        url += "/enablebanking_auth"

        return url

    def _get_session_dict(self):
        """
        Get session as dict
        """
        self.ensure_one()
        if not self.session:
            return {}
        return json.loads(self.session)

    @staticmethod
    def _enablebanking_utc(text):
        """A date-time of the API as the naive UTC moment Odoo keeps.

        The API writes moments with an offset (Z, +02:00, -02:00); dropping the offset as it is changes the moment. A moment
        without an offset is read as UTC, as the API reference says of its dates.
        """
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).replace(tzinfo=None)

    def _compute_session_data(self):
        for record in self:
            session = record._get_session_dict()

            vals = {
                "valid_until": False,
                "authenticated_bank_accounts": False,
            }

            if session:
                _logger.debug(
                    "Enable Banking %s: session with %s account(s)",
                    record.application_id,
                    len(session.get("accounts") or []),
                )

                # Get valid until from session data
                valid_until = session.get("access", {}).get("valid_until")
                if valid_until:
                    vals["valid_until"] = self._enablebanking_utc(valid_until)

                accounts = []
                for account in session.get("accounts", []):
                    iban = account.get("account_id", {}).get("iban")
                    account_name = account.get("name")
                    accounts.append(f"{iban} - {account_name}")

                vals["authenticated_bank_accounts"] = ", ".join(accounts)

            record.update(vals)

    # Enablebanking
    def action_enablebanking_authenticate(self):
        self._enablebanking_check_may_ask_for_consent()
        return self._enablebanking_authorize()

    #: Who asks the bank for a consent, and renews it: the accountants of the firm (`account.group_account_user`, the group the access to the application and to its provider is given to) and an
    #: administrator. The manager group of accounting (`account.group_account_manager`) is not named: in Odoo 20 it implies the invoicing group only, so a manager who is no accountant would pass this door and
    #: be refused one step after it. The application itself (its key, its bank, its address) stays the administrator's: `security/ir.access.csv` gives the accountants no right to make or change it, and the
    #: session is written by the code of this module, not by the user.
    ASKS_FOR_A_CONSENT = ("base.group_system", "account.group_account_user")

    @api.model
    def _enablebanking_check_may_ask_for_consent(self):
        """A consent opens the accounts of the firm to the application: an administrator and the accountants ask the bank for one."""
        if not any(self.env.user.has_group(group) for group in self.ASKS_FOR_A_CONSENT):
            raise AccessError(self.env._("Only an administrator or an accountant can ask the bank for a consent."))

    def action_enablebanking_deauthorize(self):
        """
        Deauthorize the application by clearing the session.
        This will require re-authentication.
        """
        self.write({"session": {}, "enablebanking_state": False})

    def action_enablebanking_get_aspsp(self):
        """
        Fetch ASPSP information using bank BIC in bank account
        """
        self.ensure_one()

        if not self.bank_bic:
            raise ValidationError(
                self.env._(
                    "Please add the BIC of the bank, or set the ASPSP name and country of the application by hand"
                )
            )

        bic = self.bank_bic

        jwt = self._enablebanking_get_jwt_token()
        base_headers = self._enablebanking_get_basic_headers(jwt)

        if not self.company_id.country_code:
            raise ValidationError(
                self.env._(
                    "Country code is missing! Please add a country for your company."
                )
            )

        skipped = []
        aspsps = self._enablebanking_call(
            "GET",
            "/aspsps",
            "GET /aspsps",
            base_headers,
            params={"psu_type": self.psu_type, "country": self.company_id.country_code},
            skipped=skipped,
        )
        # Banks of one group may share a BIC (the FAQ of Enable Banking says so): one match is a choice, none or several
        # are a refusal, and the bank chosen earlier is neither kept nor replaced behind the owner's back.
        bic = bic.strip().upper()
        candidates = [a for a in aspsps if a.bic == bic]
        # A bank is a name and a country together: of the entries that carry the BIC, one that gives no usable country is no second bank beside one that does. When none gives a country,
        # the first of them is read below and refused as an answer this module cannot read.
        located = [a for a in candidates if a.country]
        candidates = located or candidates
        if not candidates:
            # An entry may be the bank asked for when it carries this BIC or none: one with another BIC is no reason to say the list cannot be read when the BIC is mistyped.
            self._enablebanking_refuse_nameless([a for a in skipped if a.bic in (bic, "")])
            raise ValidationError(
                self.env._(
                    "Could not find ASPSP info for the BIC %(bic)s. "
                    "Please check account type and your bank BIC. \n"
                    "Found ASPSPs: %(aspsp_names)s",
                    bic=bic,
                    aspsp_names=", ".join(a.name for a in aspsps),
                )
            )
        if len(candidates) > 1:
            raise ValidationError(
                self.env._(
                    "%(count)s banks of Enable Banking have the BIC %(bic)s: %(aspsp_names)s. "
                    "Set the ASPSP name and country of the application by hand.",
                    count=len(candidates),
                    bic=bic,
                    aspsp_names=", ".join(f"{a.name} ({a.country.code or UNREADABLE})" for a in candidates),
                )
            )
        # An entry of this BIC with no name is a second bank of it, whatever its country.
        self._enablebanking_refuse_nameless([a for a in skipped if a.bic == bic])
        # The bank chosen becomes the application with its country, so its country is read, and a chosen bank that names none is an answer this module cannot read, not a bank with no country.
        country = self._enablebanking_chosen(candidates[0], "GET /aspsps")
        self.aspsp_name = candidates[0].name
        self.aspsp_country = country

    def _enablebanking_get_basic_headers(self, jwt):
        base_headers = {"Authorization": f"Bearer {jwt}"}

        # Requesting application details
        # This doesn't really do anything but fetch and print the details
        app = self._enablebanking_call("GET", "/application", "GET /application", base_headers)
        self._enablebanking_fields(app, {"active": bool, "redirect_urls": TEXTS}, "GET /application")

        if not app["active"]:
            raise ValidationError(
                self.env._(
                    "This application is not yet activated. "
                    "Please do that before continuing"
                )
            )

        if self.redirect_url not in app["redirect_urls"]:
            raise ValidationError(
                self.env._(
                    "Redirect URL is not registered with your application. \n"
                    "Please add '%s' to allowed redirect URLs.",
                    self.redirect_url,
                )
            )

        return base_headers

    def _enablebanking_private_key(self):
        """The private key of the application: the file the stand names, never a column of the database.

        The key of the application is a secret of the stand. A column of the database goes into every copy of it (the copy taken
        before each deploy, the dump a head restores to try a change), so the key is read from the file whose path the
        environment of Odoo holds in ENABLEBANKING_KEY_FILE.
        """
        path = os.environ.get("ENABLEBANKING_KEY_FILE")
        if not path:
            raise UserError(
                self.env._(
                    "The private key of the Enable Banking application is a file of the stand: "
                    "set ENABLEBANKING_KEY_FILE in the environment of Odoo to its path."
                )
            )
        try:
            with open(path, "rb") as key_file:
                return key_file.read()
        except OSError as error:
            raise UserError(
                self.env._(
                    "Cannot read the private key of the Enable Banking application from %(path)s (ENABLEBANKING_KEY_FILE): %(error)s",
                    path=path,
                    error=error.strerror or error,
                )
            ) from error

    def _enablebanking_get_jwt_token(self):
        self.ensure_one()
        iat = int(datetime.now().timestamp())

        # Generate JWT token
        jwt_body = {
            "iss": "enablebanking.com",
            "aud": "api.enablebanking.com",
            "iat": iat,
            "exp": iat + 3600,
        }
        try:
            jwt = pyjwt.encode(
                jwt_body,
                self._enablebanking_private_key(),
                algorithm="RS256",
                headers={"kid": self.application_id},
            )
        except (ValueError, pyjwt.PyJWTError) as error:
            raise UserError(
                self.env._(
                    "The file named by ENABLEBANKING_KEY_FILE is not an RSA private key in PEM form: %(error)s",
                    error=error,
                )
            ) from error

        if not isinstance(jwt, str):
            jwt = jwt.decode("utf-8")

        return jwt

    def _enablebanking_max_validity(self, headers):
        """The longest consent the bank allows, less an hour so that a slow clock cannot make the request exceed it.

        valid_until cannot exceed now + maximum_consent_validity of the bank in GET /aspsps (180 days for most banks): the longer
        the consent, the more rarely the owner has to go to the bank to renew it.
        """
        self.ensure_one()
        skipped = []
        listed = self._enablebanking_call(
            "GET",
            "/aspsps",
            "GET /aspsps",
            headers,
            params={"country": self.aspsp_country.code, "psu_type": self.psu_type},
            skipped=skipped,
        )
        # A bank is a name and a country together: the application names both, so an entry that gives no usable country cannot be the bank, however it is called. The empty country of an entry and the empty
        # country of an application are not the same country.
        named = [aspsp for aspsp in listed if aspsp.name == self.aspsp_name]
        matched = [aspsp for aspsp in named if aspsp.country and aspsp.country == self.aspsp_country]
        if len(matched) > 1:
            raise UserError(
                self.env._(
                    "The bank %(bank)s is listed %(count)s times for %(country)s: the term of the consent cannot be told. "
                    "Check the ASPSP name and country of the application.",
                    bank=self.aspsp_name,
                    count=len(matched),
                    country=self.aspsp_country.code,
                )
            )
        if not matched:
            # An entry of this name that names no country is an answer this module cannot read, not a bank that is missing.
            for aspsp in named:
                self._enablebanking_chosen(aspsp, "GET /aspsps")
            self._enablebanking_refuse_nameless(skipped)
            raise UserError(
                self.env._(
                    "The bank %(bank)s is not in the list of banks of Enable Banking for %(country)s: get the ASPSP info again.",
                    bank=self.aspsp_name,
                    country=self.aspsp_country.code,
                )
            )
        # The term is read from the one entry that names the bank: an entry that gives none is an answer this module cannot read, not a bank that is missing.
        validity = matched[0].maximum_consent_validity
        if not self._enablebanking_of_kind(validity, int):
            raise ValidationError(self._enablebanking_unreadable("GET /aspsps", "aspsps", "maximum_consent_validity"))
        return timedelta(seconds=validity) - timedelta(hours=1)

    def _enablebanking_authorize(self):
        """
        Enable Banking: authorization
        """

        jwt = self._enablebanking_get_jwt_token()
        base_headers = self._enablebanking_get_basic_headers(jwt)
        enablebanking_state = str(uuid.uuid4())

        # Starting authorization, for as long as the bank allows
        validity = self._enablebanking_max_validity(base_headers)

        body = {
            "access": {
                "valid_until": (datetime.now(timezone.utc) + validity).isoformat()
            },
            "aspsp": {"name": self.aspsp_name, "country": self.aspsp_country.code},
            "state": enablebanking_state,
            "redirect_url": self.redirect_url,
            "psu_type": self.psu_type,
        }
        answer = self._enablebanking_call("POST", "/auth", "POST /auth", base_headers, json=body)
        # The address is read first: a consent that gave no address is not started, and no state is kept for it.
        url = self._enablebanking_member(answer, "url", str, "POST /auth")
        self._enablebanking_remember_state(enablebanking_state)
        return {
            "type": "ir.actions.act_url",
            "url": url,
            "target": "self",
        }

    @staticmethod
    def _enablebanking_state_hash(state):
        return hashlib.sha256(state.encode()).hexdigest()

    def _enablebanking_remember_state(self, state):
        """Keep only the hash of the state sent to the bank: a reader of the application cannot forge the way back."""
        self.ensure_one()
        self.sudo().enablebanking_state = self._enablebanking_state_hash(state)

    @api.model
    def _enablebanking_by_state(self, state):
        """The application the bank returns to, found as the current user so that the rule of the companies holds."""
        if not state:
            return self.browse()
        return self.search([("enablebanking_state", "=", self._enablebanking_state_hash(state))])

    def _enablebanking_open_session(self, auth_code, headers, send=None):
        """Exchange the code the bank returned for a session (POST /sessions) and return the session.

        `send` is the function that posts the request, `requests.post` when not given (the door of the module takes it).
        """
        self.ensure_one()
        r = self._enablebanking_call("POST", "/sessions", "POST /sessions", headers, json={"code": auth_code}, send=send, answer=True)
        if r.status_code != 200:
            _logger.info("Enable Banking %s: the bank refused the code of the consent, status %s", self.application_id, r.status_code)
            raise ValidationError(self._enablebanking_error_text(r))
        session = self._enablebanking_body(r, "POST /sessions")
        # The end of the consent is read from the session whenever the application is shown: a session that names none is no consent that has ended, it is an answer this module cannot read. The same holds for the number
        # of the session: it is what `DELETE /sessions/<id>` and `GET /sessions/<id>` need, and a consent kept without it can be shown and cannot be ended at the bank or looked at.
        self._enablebanking_fields(session, {"access.valid_until": str, "session_id": str}, "POST /sessions")
        accounts = self._enablebanking_member(session, "accounts", list, "POST /sessions", fields=ACCOUNT_FIELDS)
        _logger.info(
            "Enable Banking %s: a new session with %s account(s) has been created",
            self.application_id,
            len(accounts),
        )
        return session

    def _enablebanking_call(self, method, path, request_name, headers, *, params=None, json=None, timeout=10, send=None, answer=False, skipped=None):
        """The one door of the module to the service: every request is made here (a probe refuses the name `requests` outside this function). `params` and `json` the caller did not give are not sent.

        The answer is the body (`_enablebanking_body`), or the answer as it is when the caller reads the codes itself (`answer=True`). The list of banks is returned only as `Aspsp` records, whatever `answer` says and
        however its address is written: it is judged by the request as it is prepared and by the address the answer came from.
        `skipped`, a list of the caller, takes the entries of the list of banks that name no bank, as `Aspsp` records.
        """
        self.ensure_one()
        url = f"{self.api_origin}{path}"
        sent = {name: value for name, value in (("params", params), ("json", json)) if value is not None}
        try:
            prepared = requests.Request(method, url, params=params, json=json, headers=headers).prepare().url
        except requests.RequestException:  # the library would not send such an address either; a substitute for it is still called
            prepared = url
        send = send or {"GET": requests.get, "POST": requests.post}[method]
        reply = send(url, headers=headers, timeout=timeout, **sent)
        if self._enablebanking_names_the_list(prepared) or self._enablebanking_names_the_list(getattr(reply, "url", None)):
            return self._enablebanking_aspsps_in(self._enablebanking_body(reply, request_name), [] if skipped is None else skipped)
        return reply if answer else self._enablebanking_body(reply, request_name)

    @staticmethod
    def _enablebanking_names_the_list(url):
        """Whether an address is the one of the list of banks: its path, decoded and without the slashes at the end, ends in `/aspsps`."""
        return isinstance(url, str) and unquote(urlsplit(url).path).rstrip("/").endswith("/aspsps")

    def _enablebanking_aspsps_in(self, body, skipped):
        """The banks of the body of an answer of the list as `Aspsp` records. The country of an entry is read here and nowhere else: by its code in capitals, blanks off; what is no code of Odoo is the empty record.

        A bank is chosen from this list, so an entry that names no bank is left out with a WARNING and the others stay.
        It goes to `skipped` as a record with an empty name: the reader that chooses judges what it could have been.
        A list that holds entries and names no bank at all is refused: it is not an empty list.
        """
        listed = body.get("aspsps")
        if not isinstance(listed, list):
            raise ValidationError(
                self._enablebanking_unreadable("GET /aspsps", "aspsps")
            )
        nothing = self.env["res.country"]
        by_code = {country.code: country for country in nothing.get_all()}
        banks = []
        for number, entry in enumerate(listed, start=1):
            entry = entry if isinstance(entry, dict) else {}
            name, bic = entry.get("name"), entry.get("bic")
            code = entry.get("country")
            code = code.strip().upper() if isinstance(code, str) else ""
            bank = Aspsp(
                name=name if self._enablebanking_of_kind(name, str) else "",
                bic=bic.strip().upper() if isinstance(bic, str) else "",
                country=by_code.get(code, nothing),
                maximum_consent_validity=entry.get("maximum_consent_validity"),
            )
            if bank.name:
                banks.append(bank)
                continue
            skipped.append(bank)
            _logger.warning(
                "Enable Banking GET /aspsps: entry %s of %s names no bank "
                "and is left out of the list",
                number,
                len(listed),
            )
        if not banks:
            self._enablebanking_refuse_nameless(skipped)
        return banks

    def _enablebanking_refuse_nameless(self, nameless):
        """Refuse the answer when one of these entries may be the bank asked for."""
        if nameless:
            raise ValidationError(
                self._enablebanking_unreadable("GET /aspsps", "aspsps", "name")
            )

    def _enablebanking_chosen(self, aspsp, request_name):
        """The country of the bank a place chooses: a bank whose country cannot be read is an answer this module cannot read, not a bank with no country."""
        if not aspsp.country:
            raise ValidationError(self._enablebanking_unreadable(request_name, "aspsps", "country"))
        return aspsp.country

    def _enablebanking_take_code(self, auth_code):
        """Take the code the bank returned for a session and store the session on this application; return the session.

        This is all the return of the bank does to an application it has found, so a caller that found the application by its own means (not by `enablebanking_state`, which a new consent replaces and
        the end of a consent erases) takes the code the same way and does not repeat the steps. An accountant reads the application but does not write it; storing the session is this method's job.
        """
        self.ensure_one()
        jwt = self._enablebanking_get_jwt_token()
        session = self._enablebanking_open_session(auth_code, {"Authorization": f"Bearer {jwt}"})
        self.sudo().session = json.dumps(session)
        return session

    @api.model
    def _enablebanking_body(self, answer, request_name):
        """The body of an answer of the API as an object: the one door through which this module reads what the bank said.

        The log says that it came and its status, never what it holds. An answer that is not a 200 is the refusal the bank gave; an answer that is no JSON, or is JSON and no object, is a refusal in
        words. None of them is read as an empty answer: "the bank gave nothing" and "the bank gave something this module cannot read" are two different things for the person.
        """
        _logger.debug("Enable Banking %s: status %s", request_name, answer.status_code)
        if answer.status_code != 200:
            raise ValidationError(self._enablebanking_error_text(answer))
        try:
            body = answer.json()
        except ValueError as error:
            raise ValidationError(self._enablebanking_unreadable(request_name)) from error
        if not isinstance(body, dict):
            raise ValidationError(self._enablebanking_unreadable(request_name))
        return body

    @api.model
    def _enablebanking_member(self, body, member, kind, request_name, fields=None):
        """The member of the body of an answer that a place needs, in the kind it needs: a `list` of objects, or a text that is not empty.

        A member that is missing and a member of another kind are a refusal in words, not an empty one: a bank that lists no bank and an answer that has no list of banks are not the same answer.
        `fields` is what every entry of a list must carry for the place that reads it (see `_enablebanking_fields`): an entry that lacks one is the same refusal, because a place that finds nothing by a member
        the entry does not have would tell "the bank is not in the list" of an answer that never said so.
        """
        value = body.get(member)
        if kind is list:
            readable = isinstance(value, list) and all(isinstance(entry, dict) for entry in value)
        else:
            readable = self._enablebanking_of_kind(value, kind)
        if not readable:
            raise ValidationError(self._enablebanking_unreadable(request_name, member))
        if kind is list:
            for entry in value:
                self._enablebanking_fields(entry, fields, request_name, member)
        return value

    @api.model
    def _enablebanking_fields(self, entry, fields, request_name, member=None):
        """What an entry (an object of the answer, or one entry of a list) must carry: `fields` maps a name to its kind, a name that holds a dot (`access.valid_until`) goes into the object it names.

        Only what the place reads and the API reference calls required is named: a member the reference lets an entry leave out (the BIC of a bank, the IBAN, the uid and the name of an account, the dates of a transaction)
        is never named here, and an entry without it is a good entry. An entry that lacks a member that is named is a refusal in words that names the member, never a thing the place reads as nothing.
        """
        for path, kind in (fields or {}).items():
            value = entry
            for step in path.split("."):
                value = value.get(step) if isinstance(value, dict) else None
            if not self._enablebanking_of_kind(value, kind):
                raise ValidationError(self._enablebanking_unreadable(request_name, member, path))
        return entry

    @staticmethod
    def _enablebanking_of_kind(value, kind):
        """Whether a member is of the kind a place needs: `str` a text that is not blank, `bool` yes or no, `list` or `dict` as they are, `int` a whole number above zero (seconds), `TEXTS` a list of texts, `NUMBER` a text or a number."""
        if kind is bool or kind is list or kind is dict:
            return isinstance(value, kind)
        if kind is int:
            return isinstance(value, int) and not isinstance(value, bool) and value > 0
        if kind is str:
            return isinstance(value, str) and bool(value.strip())
        if kind == TEXTS:
            return isinstance(value, list) and all(isinstance(entry, str) for entry in value)
        if kind == NUMBER:
            return not isinstance(value, bool) and ((isinstance(value, str) and bool(value.strip())) or isinstance(value, (int, float)))
        raise ValueError(f"no such kind of a member: {kind!r}")

    @api.model
    def _enablebanking_unreadable(self, request_name, member=None, field=None):
        if member and field:
            return self.env._(
                "Enable Banking answered %(request)s with something this module cannot read: an entry of '%(member)s' has no usable '%(field)s', "
                "so nothing was taken from it; asking again later is safe.",
                request=request_name,
                member=member,
                field=field,
            )
        if member or field:
            return self.env._(
                "Enable Banking answered %(request)s with something this module cannot read: there is no usable '%(member)s' in it, "
                "so nothing was taken from it; asking again later is safe.",
                request=request_name,
                member=member or field,
            )
        return self.env._(
            "Enable Banking answered %(request)s with something this module cannot read: it is no JSON object, "
            "so nothing was taken from it; asking again later is safe.",
            request=request_name,
        )

    @api.model
    def _enablebanking_error_text(self, answer):
        """The text of an error for an answer of the API: its status and the message and error code the bank gives.

        The rest of the body stays out: the text goes to the screen, the chatter of the provider and the log.
        """
        try:
            body = answer.json()
        except ValueError:
            body = None
        said = []
        if isinstance(body, dict):
            said = [str(body[key]) for key in ("message", "error") if body.get(key)]
        if said:
            return self.env._(
                "Error response %(status_code)s: %(message)s",
                status_code=answer.status_code,
                message=" / ".join(said),
            )
        return self.env._("Error response %(status_code)s", status_code=answer.status_code)

    def _enablebanking_get_account_ids(self):
        """
        Enablebanking: get available accounts
        """
        _logger.warning("Fetching accounts is not implemented")
        pass
