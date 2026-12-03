# Copyright 2015 Odoo S. A.
# Copyright 2015 Laurent Mignon <laurent.mignon@acsone.eu>
# Copyright 2015 Ronald Portier <rportier@therp.nl>
# Copyright 2016-2017 Tecnativa - Pedro M. Baeza
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import re

import dateutil.parser

from odoo import api, models
from odoo.exceptions import UserError


class AccountStatementImport(models.TransientModel):
    _inherit = "account.statement.import"

    @api.model
    def _check_qif(self, data_file):
        return data_file.strip().startswith(b"!Type:")

    @api.model
    def _parse_qif_amount(self, text):
        """Read the amount of a T line: a point for decimals, a comma only
        between groups of three digits. Any other comma is not dropped silently:
        "40,50" would become 4050.
        """
        if not re.fullmatch(
            r"[+-]?(?=\.?\d)(?:\d{1,3}(?:,\d{3})+|\d*)(?:\.\d*)?", text
        ):
            raise UserError(
                self.env._(
                    "The amount %(amount)s is not written the way a QIF file "
                    "writes it: a point for the decimals and a comma only between "
                    "groups of three digits.",
                    amount=text,
                )
            )
        return float(text.replace(",", ""))

    def _parse_file(self, data_file):
        if not self._check_qif(data_file):
            return super()._parse_file(data_file)
        try:
            file_data = data_file.decode()
            if "\r" in file_data:
                data_list = file_data.split("\r")
            else:
                data_list = file_data.split("\n")
            header = data_list[0].strip()
            header = header.split(":")[1]
        except Exception as e:
            raise UserError(self.env._("Could not decipher the QIF file.")) from e
        transactions = []
        vals_line = {}
        memo = None
        total = 0
        if header in ("Bank", "CCard"):
            vals_bank_statement = {}
            for line in data_list:
                line = line.strip()
                if not line:
                    continue
                if line[0] == "D":  # date of transaction
                    vals_line["date"] = dateutil.parser.parse(
                        line[1:], fuzzy=True
                    ).date()
                elif line[0] == "T":  # Total amount
                    amount = self._parse_qif_amount(line[1:])
                    total += amount
                    vals_line["amount"] = amount
                elif line[0] == "N":  # Check number
                    vals_line["ref"] = line[1:]
                elif line[0] == "P":  # Payee: the counterparty
                    vals_line["partner_name"] = line[1:]
                elif line[0] == "M":  # Memo: the purpose
                    memo = line[1:]
                elif line[0] == "^" and (vals_line or memo):  # end of item
                    # The label reads "payee: memo", whichever of P and M
                    # comes first in the item.
                    label = ": ".join(
                        part for part in (vals_line.get("partner_name"), memo) if part
                    )
                    if label:
                        vals_line["payment_ref"] = label
                    transactions.append(vals_line)
                    vals_line = {}
                    memo = None
                elif line[0] == "\n":
                    transactions = []
                else:
                    pass
            if vals_line or memo:
                # Every item ends with "^"; an item without it means the
                # file was cut, and importing the rest would lose operations.
                raise UserError(
                    self.env._(
                        "The QIF file ends inside an item: the file is incomplete."
                    )
                )
        else:
            raise UserError(
                self.env._(
                    "This file is either not a bank statement or is "
                    "not correctly formed."
                )
            )
        vals_bank_statement.update(
            {"balance_end_real": total, "transactions": transactions}
        )
        journal = self.env["account.journal"].browse(self.env.context.get("journal_id"))
        return journal.currency_id.name, None, [vals_bank_statement]

    def _complete_stmts_vals(self, stmt_vals, journal_id, account_number):
        """Match partner_id if hasn't been deducted yet."""
        res = super()._complete_stmts_vals(stmt_vals, journal_id, account_number)
        # Since QIF doesn't provide account numbers (normal behaviour is to
        # provide 'account_number', which the generic module uses to find
        # the partner), we have to find res.partner through the name
        if not self.statement_file or not self._check_qif(self.statement_file.content):
            return res
        partner_obj = self.env["res.partner"]
        for statement in res:
            for line_vals in statement["transactions"]:
                payee = line_vals.get("partner_name") or line_vals.get("payment_ref")
                if not line_vals.get("partner_id") and payee:
                    partner = partner_obj.search([("name", "ilike", payee)], limit=1)
                    line_vals["partner_id"] = partner.id
        return res
