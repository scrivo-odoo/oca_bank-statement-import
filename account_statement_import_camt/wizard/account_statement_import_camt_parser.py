"""Class to parse camt files."""

# Copyright 2013-2016 Therp BV <https://therp.nl>
# Copyright 2017 Open Net Sàrl
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
import logging
import math
import re

from lxml import etree

from odoo import models
from odoo.exceptions import UserError
from odoo.tools import float_compare

_logger = logging.getLogger(__name__)

RE_CAMT = re.compile(r"(^urn:iso:std:iso:20022:tech:xsd:camt." r"|^ISO:camt.)")
# Message elements of camt.052, camt.053 and camt.054 under the Document root.
CAMT_MESSAGE_TAGS = frozenset(
    {"BkToCstmrAcctRpt", "BkToCstmrStmt", "BkToCstmrDbtCdtNtfctn"}
)


class AccountStatementImportCamtParser(models.AbstractModel):
    _name = "account.statement.import.camt.parser"
    _description = "Account Bank Statement Import CAMT parser"

    def _credit_debit_sign(self, ns, node):
        """-1 for a debit, 1 otherwise: the indicator of the node, or of the entry above a TxDtls."""
        sign_node = node.xpath("ns:CdtDbtInd", namespaces={"ns": ns})
        if not sign_node:
            sign_node = node.xpath("../../ns:CdtDbtInd", namespaces={"ns": ns})
        return -1 if sign_node and sign_node[0].text == "DBIT" else 1

    def _book(self):
        """What the book says about currencies, read once for a statement: the active ones by code, and whether it works with several."""
        return {
            "currencies": {c.name: c.id for c in self.env["res.currency"].search([])},
            "several": self.env.user.has_group("base.group_multi_currency"),
        }

    def _original_amount_nodes(self, entry, details=None, entry_too=False):
        """The (node, getter) pairs the original amount is read from, in the order they are tried.

        A transaction is read by ``InstdAmt``, ``TxAmt`` and its own ``Amt`` (the entry is read only
        when there is no transaction). ``entry_too`` adds ``InstdAmt`` and ``TxAmt`` of the entry after them, for the one
        transaction that is the whole entry.
        """
        if details is None:
            return [(entry, "InstdAmt"), (entry, "TxAmt"), (entry, "Amt")]
        nodes = [(details, "InstdAmt"), (details, "TxAmt"), (details, "Amt")]
        if entry_too:
            nodes += [(entry, "InstdAmt"), (entry, "TxAmt")]
        return nodes

    def _original_amount_values(self, ns, node, code, text, statement_currency, book):
        """The values of a line for an amount of `text` in `code`, or ``{}`` when the pair cannot stay on the line.

        It cannot when there is no code or no finite amount, when the code is the currency of the statement (the journal's),
        when the book works with one currency, or when the currency is unknown or not active: Odoo refuses a line in such a
        currency and that would refuse the whole statement.
        """
        try:
            amount = float(text)
        except (TypeError, ValueError):
            return {}
        # `float()` reads NaN, the infinities and a number too big for a float: none is an amount of money.
        if not code or not math.isfinite(amount) or not amount or code == statement_currency:
            return {}
        if not book["several"]:
            return {}
        currency_id = book["currencies"].get(code)
        if not currency_id:
            _logger.info(
                "The bank named the currency %s, which is unknown or not active in "
                "this book: the line comes without the original currency.",
                code,
            )
            return {}
        return {
            "foreign_currency_id": currency_id,
            "amount_currency": self._credit_debit_sign(ns, node) * abs(amount),
        }

    def parse_original_amount(self, ns, candidates, statement_currency, book):
        """Currency and amount of the payment as the bank named them: the first candidate that can stay on the line.

        ``candidates`` are (node, ``InstdAmt``, ``TxAmt`` or ``Amt``) in the order of ``_original_amount_nodes``. Returns the
        values of the line (``foreign_currency_id`` and ``amount_currency``, signed like ``amount``), or ``{}``. Nothing is
        worked out from an exchange rate (``CcyXchg``): an amount the bank did not state would look like one it did.
        """
        for node, kind in candidates:
            xpath = "./ns:Amt" if kind == "Amt" else f"./ns:AmtDtls/ns:{kind}/ns:Amt"
            amount_node = node.xpath(xpath, namespaces={"ns": ns})
            if not amount_node:
                continue
            values = self._original_amount_values(
                ns, node, amount_node[0].get("Ccy"), amount_node[0].text, statement_currency, book
            )
            if values:
                return values
        return {}

    def _drop_pair_that_contradicts_the_line(self, transaction):
        """Keep the original currency and amount on a line only when they agree with the line.

        Both amounts must be finite and the amount in the currency must have the sign of the amount of the
        line. The amount of the line comes from the entry and the original amount from its transaction, and
        they can disagree (an entry that says a debit, its only transaction a credit): a line signed one way
        in euro and the other in dollars is no payment, and Odoo refuses to post it, which would refuse the
        whole statement. Such a line comes without the pair and the statement is accepted.
        """
        original = transaction.get("amount_currency")
        if original is None:
            return
        amount = transaction["amount"]
        agrees = (
            math.isfinite(amount)
            and math.isfinite(original)
            and amount != 0
            and original != 0
            and (amount > 0) == (original > 0)
        )
        if not agrees:
            transaction.pop("foreign_currency_id", None)
            transaction.pop("amount_currency", None)
            _logger.info(
                "The original amount %s of an entry of %s does not agree with it: "
                "the line comes without the original currency.",
                original,
                amount,
            )

    def parse_amount(self, ns, node):
        """Parse element that contains Amount and CreditDebitIndicator."""
        if node is None:
            return 0.0
        sign = self._credit_debit_sign(ns, node)
        amount = 0.0
        amount_node = self._amount_node(ns, node)
        if amount_node is not None:
            amount = sign * float(amount_node.text)
        return amount

    def _amount_node(self, ns, node):
        """The ``Amt`` of the node itself, else the one of its ``AmtDtls/TxAmt``."""
        amount_node = node.xpath("ns:Amt", namespaces={"ns": ns})
        if not amount_node:
            amount_node = node.xpath("./ns:AmtDtls/ns:TxAmt/ns:Amt", namespaces={"ns": ns})
        return amount_node[0] if amount_node else None

    def add_value_from_node(self, ns, node, xpath_str, obj, attr_name, join_str=None):
        """Add value to object from first or all nodes found with xpath.

        If xpath_str is a list (or iterable), it will be seen as a series
        of search path's in order of preference. The first item that results
        in a found node will be used to set a value."""
        if not isinstance(xpath_str, list | tuple):
            xpath_str = [xpath_str]
        for search_str in xpath_str:
            found_node = node.xpath(search_str, namespaces={"ns": ns})
            if found_node:
                if isinstance(found_node[0], str):
                    attr_value = found_node[0]
                elif join_str is None:
                    attr_value = found_node[0].text
                else:
                    attr_value = join_str.join([x.text for x in found_node])
                obj[attr_name] = attr_value
                break

    def parse_transaction_details(self, ns, node, transaction):
        """Parse TxDtls node."""
        # message
        self.add_value_from_node(
            ns,
            node,
            [
                "./ns:RmtInf/ns:Ustrd|./ns:RtrInf/ns:AddtlInf",
                "./ns:AddtlNtryInf",
                "./ns:Refs/ns:InstrId",
            ],
            transaction,
            "payment_ref",
            join_str="\n",
        )

        self.add_value_from_node(
            ns,
            node,
            ["./ns:RmtInf/ns:Ustrd"],
            transaction["narration"],
            f"{self.env._('Unstructured Reference')} (RmtInf/Ustrd)",
            join_str=" ",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:RmtInf/ns:Strd/ns:CdtrRefInf/ns:Ref"],
            transaction["narration"],
            f"{self.env._('Structured Reference')} (RmtInf/Strd/CdtrRefInf/Ref)",
            join_str=" ",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:AddtlTxInf"],
            transaction["narration"],
            f"{self.env._('Additional Transaction Information')} (AddtlTxInf)",
            join_str=" ",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:RtrInf/ns:Rsn/ns:Cd"],
            transaction["narration"],
            f"{self.env._('Return Reason Code')} (RtrInf/Rsn/Cd)",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:RtrInf/ns:Rsn/ns:Cd"],
            transaction["narration"],
            f"{self.env._('Return Reason Code (Proprietary)')} (RtrInf/Rsn/Prtry)",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:RtrInf/ns:AddtlInf"],
            transaction["narration"],
            f"{self.env._('Return Reason Additional Information')} (RtrInf/AddtlInf)",
            join_str=" ",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:Refs/ns:MsgId"],
            transaction["narration"],
            f"{self.env._('Msg Id')} (Refs/MsgId)",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:Refs/ns:AcctSvcrRef"],
            transaction["narration"],
            f"{self.env._('Account Servicer Reference')} (Refs/AcctSvcrRef)",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:Refs/ns:EndToEndId"],
            transaction["narration"],
            f"{self.env._('End To End Id')} (Refs/EndToEndId)",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:Refs/ns:InstrId"],
            transaction["narration"],
            f"{self.env._('Instructed Id')} (Refs/InstrId)",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:Refs/ns:TxId"],
            transaction["narration"],
            f"{self.env._('Transaction Identification')} (Refs/TxId)",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:Refs/ns:MntId"],
            transaction["narration"],
            f"{self.env._('Mandate Id')} (Refs/MntId)",
        )
        self.add_value_from_node(
            ns,
            node,
            ["./ns:Refs/ns:ChqNb"],
            transaction["narration"],
            f"{self.env._('Cheque Number')} (Refs/ChqNb)",
        )

        self.add_value_from_node(
            ns, node, ["./ns:AddtlTxInf"], transaction, "payment_ref", join_str="\n"
        )
        # eref
        self.add_value_from_node(
            ns,
            node,
            [
                "./ns:RmtInf/ns:Strd/ns:CdtrRefInf/ns:Ref",
                "./ns:Refs/ns:EndToEndId",
                "./ns:Ntry/ns:AcctSvcrRef",
            ],
            transaction,
            "ref",
        )
        # remote party values
        party_type = "Dbtr"
        party_type_node = node.xpath("../../ns:CdtDbtInd", namespaces={"ns": ns})
        if party_type_node and party_type_node[0].text != "CRDT":
            party_type = "Cdtr"
        party_node = node.xpath(
            f"./ns:RltdPties/ns:{party_type}", namespaces={"ns": ns}
        )
        if party_node:
            name_node = node.xpath(
                f"./ns:RltdPties/ns:{party_type}/ns:Nm |"
                f"./ns:RltdPties/ns:{party_type}/ns:Pty/ns:Nm",
                namespaces={"ns": ns},
            )
            if name_node:
                transaction["partner_name"] = name_node[0].text
            else:
                self.add_value_from_node(
                    ns,
                    party_node[0],
                    "./ns:PstlAdr/ns:AdrLine",
                    transaction,
                    "partner_name",
                )
            self.add_value_from_node(
                ns,
                party_node[0],
                "./ns:PstlAdr/ns:StrtNm|"
                "./ns:PstlAdr/ns:BldgNb|"
                "./ns:PstlAdr/ns:BldgNm|"
                "./ns:PstlAdr/ns:PstBx|"
                "./ns:PstlAdr/ns:PstCd|"
                "./ns:PstlAdr/ns:TwnNm|"
                "./ns:PstlAdr/ns:TwnLctnNm|"
                "./ns:PstlAdr/ns:DstrctNm|"
                "./ns:PstlAdr/ns:CtrySubDvsn|"
                "./ns:PstlAdr/ns:Ctry|"
                "./ns:PstlAdr/ns:AdrLine",
                transaction["narration"],
                f"{self.env._('Postal Address')} (PstlAdr)",
                join_str=" | ",
            )
        # Get remote_account from iban or from domestic account:
        account_node = node.xpath(
            f"./ns:RltdPties/ns:{party_type}Acct/ns:Id", namespaces={"ns": ns}
        )
        if account_node:
            iban_node = account_node[0].xpath("./ns:IBAN", namespaces={"ns": ns})
            if iban_node:
                transaction["account_number"] = iban_node[0].text
            else:
                self.add_value_from_node(
                    ns,
                    account_node[0],
                    "./ns:Othr/ns:Id",
                    transaction,
                    "account_number",
                )

    def generate_narration(self, transaction):
        # this block ensure compatibility with v13
        transaction["narration"] = {
            "{} (RltdPties/Nm)".format(self.env._("Partner Name")): transaction.get(
                "partner_name", ""
            ),
            "{} (RltdPties/Acct)".format(
                self.env._("Partner Account Number")
            ): transaction.get("account_number", ""),
            "{} (BookgDt)".format(self.env._("Transaction Date")): transaction.get(
                "date", ""
            ),
            self.env._("Reference"): transaction.get("ref", ""),
            self.env._("Communication"): transaction.get("name", ""),
            "{} (BkTxCd)".format(self.env._("Transaction Type")): transaction.get(
                "transaction_type", ""
            ),
            **transaction["narration"],
        }

        transaction["narration"] = "\n".join(
            [f"{key}: {val}" for key, val in transaction["narration"].items()]
        )

    def parse_entry(self, ns, node, statement_currency=None, book=None):
        """Parse an Ntry node and yield transactions"""
        transaction = {
            "payment_ref": "/",
            "amount": 0.0,
            "narration": {},
            "transaction_type": {},
        }  # fallback defaults
        self.add_value_from_node(
            ns, node, "./ns:BookgDt/ns:Dt | ./ns:BookgDt/ns:DtTm", transaction, "date"
        )
        amount = self.parse_amount(ns, node)
        if amount != 0.0:
            transaction["amount"] = amount
        currency = statement_currency or node.xpath("string(./ns:Amt/@Ccy)", namespaces={"ns": ns})
        book = book or self._book()
        self.add_value_from_node(
            ns,
            node,
            [
                "./ns:NtryDtls/ns:RmtInf/ns:Strd/ns:CdtrRefInf/ns:Ref",
                "./ns:NtryDtls/ns:Btch/ns:PmtInfId",
                "./ns:NtryDtls/ns:TxDtls/ns:Refs/ns:AcctSvcrRef",
            ],
            transaction,
            "ref",
        )

        # enrich the notes with some more infos when they are available
        self.add_value_from_node(
            ns,
            node,
            "./ns:AddtlNtryInf",
            transaction["narration"],
            f"{self.env._('Additional Entry Information')} (AddtlNtryInf)",
        )
        self.add_value_from_node(
            ns,
            node,
            "./ns:RvslInd",
            transaction["narration"],
            f"{self.env._('Reversal Indicator')} (RvslInd)",
        )

        self.add_value_from_node(
            ns,
            node,
            "./ns:BkTxCd/ns:Domn/ns:Cd",
            transaction["transaction_type"],
            "Code",
        )
        self.add_value_from_node(
            ns,
            node,
            "./ns:BkTxCd/ns:Domn/ns:Fmly/ns:Cd",
            transaction["transaction_type"],
            "FmlyCd",
        )
        self.add_value_from_node(
            ns,
            node,
            "./ns:BkTxCd/ns:Domn/ns:Fmly/ns:SubFmlyCd",
            transaction["transaction_type"],
            "SubFmlyCd",
        )
        transaction["transaction_type"] = (
            "-".join(transaction["transaction_type"].values()) or ""
        )

        details_nodes = node.xpath("./ns:NtryDtls/ns:TxDtls", namespaces={"ns": ns})
        if len(details_nodes) == 0:
            if amount != 0.0:
                transaction.update(
                    self.parse_original_amount(ns, self._original_amount_nodes(node), currency, book)
                )
            self.generate_narration(transaction)
            yield transaction
            return
        # The booked amount (Ntry/Amt) is what moved the account. A batch entry is split into one line
        # per TxDtls when the lines can be made to add up to it, so the lines match the balances;
        # a batch that cannot be split keeps the booked amount on one line.
        details_amounts = [self.parse_amount(ns, d) for d in details_nodes]
        parts = None
        if len(details_nodes) > 1:
            parts = self._split_batch(ns, node, details_nodes, transaction["amount"], currency)
            if parts is None:
                if amount != 0.0:
                    transaction.update(
                        self.parse_original_amount(ns, self._original_amount_nodes(node), currency, book)
                    )
                self.generate_narration(transaction)
                yield transaction
                return
        transaction_base = transaction
        for index, (details_node, details_amount) in enumerate(
            zip(details_nodes, details_amounts, strict=True)
        ):
            transaction = transaction_base.copy()
            self.parse_transaction_details(ns, details_node, transaction)
            # The original amount of the whole entry is not that of one part of it.
            whole_entry = parts is None
            if parts is not None:
                transaction["amount"] = parts[index]
            elif transaction["amount"] == 0.0 and details_amount != 0.0:
                transaction["amount"] = details_amount
                whole_entry = False
            transaction.update(
                self.parse_original_amount(
                    ns,
                    self._original_amount_nodes(node, details_node, entry_too=whole_entry),
                    currency,
                    book,
                )
            )
            self.generate_narration(transaction)
            yield transaction

    _AMOUNT_GETTERS = ("TxAmt", "CntrValAmt", "InstdAmt", None)

    def _amount_and_currency(self, ns, node, currency=None, own_only=False):
        """(amount, code) of the first of ``TxAmt``, ``CntrValAmt``, ``InstdAmt`` and the own ``Amt`` of the node that has one.

        With ``currency`` only an amount in that currency counts; ``own_only`` reads the own ``Amt`` alone.
        """
        for kind in (None,) if own_only else self._AMOUNT_GETTERS:
            xpath = "./ns:Amt" if kind is None else f"./ns:AmtDtls/ns:{kind}/ns:Amt"
            found = node.xpath(xpath, namespaces={"ns": ns})
            if not found or not found[0].text:
                continue
            code = found[0].get("Ccy")
            if currency is None or code == currency:
                return float(found[0].text), code
        return None, None

    def _exchange_rate(self, ns, nodes):
        """The rate the bank wrote for the first of the nodes that has one, as the number to multiply by.

        A rate under ``TxAmt`` or ``InstdAmt`` is the one to multiply by, one under ``CntrValAmt`` is turned over.
        """
        ns_map = {"ns": ns}
        for node in nodes:
            source = node.xpath(
                "./ns:AmtDtls/ns:TxAmt/ns:CcyXchg/ns:XchgRate | ./ns:AmtDtls/ns:InstdAmt/ns:CcyXchg/ns:XchgRate",
                namespaces=ns_map,
            )
            target = node.xpath("./ns:AmtDtls/ns:CntrValAmt/ns:CcyXchg/ns:XchgRate", namespaces=ns_map)
            source_rate = float(source[0].text) if source and source[0].text else None
            target_rate = float(target[0].text) if target and target[0].text else None
            if source_rate:
                return source_rate
            if target_rate:
                return 1 / target_rate
        return None

    def _detail_in_journal_currency(self, ns, detail, entry, journal, currency):
        """The amount of a transaction in the currency of the journal, unsigned, or None.

        The rate is the one the bank wrote for the transaction (else for the entry), turned the way the amounts of that
        transaction (else of the entry) say. None when the bank wrote no rate and no amount in the currency of the journal for it.
        """

        def same(first, second, digits=None):
            if digits:
                return float_compare(first, second, precision_digits=digits) == 0
            if currency:
                return currency.compare_amounts(first, second) == 0
            return float_compare(first, second, precision_digits=2) == 0

        entry_amount = self._amount_and_currency(ns, entry, currency=journal, own_only=True)[0]
        details_amount = self._amount_and_currency(ns, detail, currency=journal, own_only=True)[0]
        amount, code = self._amount_and_currency(ns, detail)
        if not amount:
            amount, code = self._amount_and_currency(ns, entry)
        if not amount:
            return None
        entry_in_currency = self._amount_and_currency(ns, entry, currency=code)[0]
        details_in_currency = self._amount_and_currency(ns, detail, currency=code)[0]
        if code == journal:
            rate = 1.0
        else:
            rate = self._exchange_rate(ns, (detail, entry))
            entry_amount = details_amount or entry_amount
            if details_amount:
                entry_in_currency = details_in_currency
            elif not entry_in_currency:
                entry_in_currency = amount
            computed = entry_amount / entry_in_currency if entry_amount and entry_in_currency else None
            if rate and computed:
                if same(rate, computed, digits=4):
                    rate = computed
                elif same(rate, 1 / computed, digits=4):
                    rate = 1 / computed
            elif not rate:
                # The amount of the entry would be the amount of the whole batch, not of this transaction.
                own = self._amount_and_currency(ns, detail, currency=journal)[0]
                if own:
                    amount, rate = own, 1.0
            if not rate:
                return None
        result = amount * rate
        total_node = entry.xpath("./ns:NtryDtls/ns:Btch/ns:TtlAmt", namespaces={"ns": ns})
        total = float(total_node[0].text) if total_node and total_node[0].text else None
        total_code = total_node[0].get("Ccy") if total_node else None
        if not total or total_code != journal:
            entry_amount = details_amount or entry_amount
            total = total or amount
            if entry_amount:
                if same(total * rate, entry_amount):
                    result = amount * rate
                elif same(total / rate, entry_amount):
                    result = amount / rate
        return result

    def _split_batch(self, ns, entry, details_nodes, booked, statement_currency):
        """The amounts of the lines of a batch entry, one per TxDtls, or None when it stays one line.

        A batch in the currency of the statement is split when its transactions add up to the booked amount and none is
        zero. A batch with a transaction in another currency is always split: each transaction is turned into the currency of
        the statement (``_detail_in_journal_currency``), and what the rounding leaves of the booked amount goes to the largest
        line, so the lines add up to the entry. A transaction with no rate and no amount in the currency of the statement is
        turned by the rate the other transactions of its currency leave in the booked amount. None when even that is not possible or a transaction names no amount.
        """
        found = [self._amount_and_currency(ns, d) for d in details_nodes]
        if any(not amount for amount, _code in found):
            return None
        if all(not code or code == statement_currency or not statement_currency for _amount, code in found):
            amounts = [self.parse_amount(ns, d) for d in details_nodes]
            if round(sum(amounts), 2) != round(booked, 2) or 0.0 in amounts:
                return None
            return amounts
        if not booked:
            return None
        currency = self.env["res.currency"].search([("name", "=", statement_currency)], limit=1)
        rounding = currency.round if currency else (lambda value: round(value, 2))
        signs = [self._credit_debit_sign(ns, d) for d in details_nodes]
        lines = []
        for detail, sign in zip(details_nodes, signs, strict=True):
            converted = self._detail_in_journal_currency(ns, detail, entry, statement_currency, currency)
            lines.append(None if converted is None else sign * converted)
        missing = [i for i, line in enumerate(lines) if line is None]
        if missing:
            codes = {found[i][1] for i in missing}
            denominator = sum(signs[i] * found[i][0] for i in missing)
            numerator = booked - sum(line for line in lines if line is not None)
            if len(codes) != 1 or not denominator or numerator / denominator <= 0:
                return None
            for i in missing:
                lines[i] = signs[i] * found[i][0] * numerator / denominator
        lines = [rounding(line) for line in lines]
        largest = max(range(len(lines)), key=lambda i: (abs(lines[i]), i))
        lines[largest] = rounding(lines[largest] + booked - sum(lines))
        return lines

    def get_balance_amounts(self, ns, node):
        """Return opening and closing balance.

        Depending on kind of balance and statement, the balance might be in a
        different kind of node:
        OPBD = OpeningBalance
        PRCD = PreviousClosingBalance
        ITBD = InterimBalance (first ITBD is start-, second is end-balance)
        CLBD = ClosingBalance
        """
        start_balance_node = None
        end_balance_node = None
        for node_name in ["OPBD", "PRCD", "CLBD", "ITBD"]:
            code_expr = (
                f'./ns:Bal/ns:Tp/ns:CdOrPrtry/ns:Cd[text()="{node_name}"]/../../..'
            )
            balance_node = node.xpath(code_expr, namespaces={"ns": ns})
            if balance_node:
                if node_name in ["OPBD", "PRCD"]:
                    start_balance_node = balance_node[0]
                elif node_name == "CLBD":
                    end_balance_node = balance_node[0]
                else:
                    if not start_balance_node:
                        start_balance_node = balance_node[0]
                    if not end_balance_node:
                        end_balance_node = balance_node[-1]
        return (
            self.parse_amount(ns, start_balance_node),
            self.parse_amount(ns, end_balance_node),
        )

    def _get_entry_import_id(self, ns, entry_node, statement_name, entry_index, used_ids):
        """Return a key that identifies an entry across imports of the same file.

        The bank's own reference of the entry (AcctSvcrRef, with NtryRef when
        given) identifies the operation on the account, so a re-sent file maps
        to the same keys while another operation with the same date and amount
        does not. Without a usable reference, or when it repeats within the
        statement, the key falls back to the statement id, booking date and the
        entry's position. The journal and account prefix is added by
        ``account.journal._statement_line_import_update_unique_import_id``.
        """
        bank_ref = "".join(
            entry_node.xpath("./ns:AcctSvcrRef/text()", namespaces={"ns": ns})
        ).strip()
        entry_ref = "".join(
            entry_node.xpath("./ns:NtryRef/text()", namespaces={"ns": ns})
        ).strip()
        if bank_ref.strip("0") and bank_ref.upper() != "NOTPROVIDED":
            entry_id = f"{bank_ref}-{entry_ref}" if entry_ref else bank_ref
            if entry_id not in used_ids:
                used_ids.add(entry_id)
                return entry_id
        booking_date = entry_node.xpath(
            "./ns:BookgDt/ns:Dt/text() | ./ns:BookgDt/ns:DtTm/text()",
            namespaces={"ns": ns},
        )
        entry_id = "-".join(
            [statement_name or "", booking_date[0] if booking_date else "", str(entry_index)]
        )
        used_ids.add(entry_id)
        return entry_id

    def parse_statement(self, ns, node):
        """Parse a single Stmt node."""
        result = {}
        self.add_value_from_node(
            ns,
            node,
            ["./ns:Acct/ns:Id/ns:IBAN", "./ns:Acct/ns:Id/ns:Othr/ns:Id"],
            result,
            "account_number",
        )
        self.add_value_from_node(ns, node, "./ns:Id", result, "name")
        self.add_value_from_node(
            ns,
            node,
            [
                "./ns:Acct/ns:Ccy",
                "./ns:Bal/ns:Amt/@Ccy",
                "./ns:Ntry/ns:Amt/@Ccy",
            ],
            result,
            "currency",
        )
        result["balance_start"], result["balance_end_real"] = self.get_balance_amounts(
            ns, node
        )
        entry_nodes = node.xpath("./ns:Ntry", namespaces={"ns": ns})
        transactions = []
        used_ids = set()
        book = self._book()
        for entry_index, entry_node in enumerate(entry_nodes, start=1):
            entry_transactions = list(
                self.parse_entry(ns, entry_node, result.get("currency"), book)
            )
            for transaction in entry_transactions:
                self._drop_pair_that_contradicts_the_line(transaction)
            entry_id = self._get_entry_import_id(
                ns, entry_node, result.get("name"), entry_index, used_ids
            )
            for tx_index, transaction in enumerate(entry_transactions, start=1):
                transaction["unique_import_id"] = (
                    f"{entry_id}-{tx_index}"
                    if len(entry_transactions) > 1
                    else entry_id
                )
            transactions.extend(entry_transactions)
        result["transactions"] = transactions
        result["date"] = None
        if transactions:
            result["date"] = max(t["date"] for t in transactions)
        return result

    def check_version(self, ns, root):
        """Validate validity of camt file."""
        # Check whether it is camt at all:
        if not RE_CAMT.search(ns):
            raise ValueError("no camt: " + ns)
        # Check whether version 052 ,053 or 054:
        re_camt_version = re.compile(
            r"(^urn:iso:std:iso:20022:tech:xsd:camt.054."
            r"|^urn:iso:std:iso:20022:tech:xsd:camt.053."
            r"|^urn:iso:std:iso:20022:tech:xsd:camt.052."
            r"|^ISO:camt.054."
            r"|^ISO:camt.053."
            r"|^ISO:camt.052.)"
        )
        if not re_camt_version.search(ns):
            raise ValueError("no camt 052 or 053 or 054:" + ns)
        # Check GrpHdr element:
        if not len(root) or not len(root[0]):
            raise ValueError("expected GrpHdr, got an empty document")
        root_0_0 = root[0][0].tag[len(ns) + 2 :]  # strip namespace
        if root_0_0 != "GrpHdr":
            raise ValueError("expected GrpHdr, got:", root_0_0)

    def _check_namespace_missing(self, root):
        """Refuse a CAMT document written without the ISO 20022 namespace.

        Without the namespace the elements cannot be told from those of any
        other XML format, so such a file would fall through to the message for
        an unknown format. A ``Document`` root holding a CAMT message element
        is recognised by its tag names and refused with the actual reason.
        """
        if root.tag != "Document" or not len(root):
            return
        if root[0].tag in CAMT_MESSAGE_TAGS:
            raise UserError(
                self.env._(
                    "The file looks like a CAMT bank statement (%(message)s), but "
                    "its Document element has no ISO 20022 namespace (xmlns), so "
                    "the CAMT version cannot be determined. Ask the bank for a "
                    "file with the namespace declared.",
                    message=root[0].tag,
                )
            )

    def _check_not_truncated(self, data, error_log):
        """Reject a file that ends before its document is complete.

        The recovering parser keeps whatever it read before the end of a
        truncated file, which would import part of a statement without any
        warning. Other malformations it recovers from (a stray ampersand, a
        bad byte) lose nothing and are tolerated. A truncated file is told
        apart by a fatal error reported at the very end of the input;
        libxml2 counts columns in characters, hence the decoded last line.
        """
        last_line = data.count(b"\n") + 1
        last_column = len(data.rsplit(b"\n", 1)[-1].decode("utf-8", errors="ignore"))
        for error in error_log:
            if (
                error.level_name == "FATAL"
                and error.type_name != "ERR_DOCUMENT_END"
                and (error.line, error.column) >= (last_line, last_column)
            ):
                raise UserError(
                    self.env._(
                        "The CAMT file is damaged: it ends before the statement "
                        "is complete (line %(line)s). Nothing was imported; "
                        "download the statement from the bank again.",
                        line=error.line,
                    )
                )

    def parse(self, data):
        """Parse a camt.052 or camt.053 or camt.054 file."""
        xml_parser = etree.XMLParser(recover=True)
        try:
            root = etree.fromstring(data, parser=xml_parser)
        except etree.XMLSyntaxError:
            xml_parser = None
            try:
                # ABNAmro is known to mix up encodings
                root = etree.fromstring(data.decode("iso-8859-15").encode("utf-8"))
            except etree.XMLSyntaxError:
                root = None
        if root is None:
            raise ValueError("Not a valid xml file, or not an xml file at all.")
        if "}" not in root.tag:
            self._check_namespace_missing(root)
            raise ValueError("no namespace: not a camt file")
        ns = root.tag[1 : root.tag.index("}")]
        if xml_parser is not None and RE_CAMT.search(ns):
            self._check_not_truncated(data, xml_parser.error_log)
        self.check_version(ns, root)
        # A file may hold statements of several currencies or accounts (one Stmt
        # per currency of a multi-currency account). Each (currency, account)
        # pair is returned as its own triplet so that it is matched to the
        # journal of that currency; a file with one pair keeps the single
        # triplet of the import contract.
        groups = {}
        for node in root[0][1:]:
            statement = self.parse_statement(ns, node)
            if len(statement["transactions"]):
                key = (
                    statement.pop("currency", None),
                    statement.pop("account_number", None),
                )
                groups.setdefault(key, []).append(statement)
        if not groups:
            return None, None, []
        triplets = [
            (currency, account, stmts) for (currency, account), stmts in groups.items()
        ]
        return triplets[0] if len(triplets) == 1 else triplets
