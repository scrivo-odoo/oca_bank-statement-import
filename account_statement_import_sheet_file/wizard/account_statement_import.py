# Copyright 2020 CorporateHub (https://corporatehub.eu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class AccountStatementImport(models.TransientModel):
    _inherit = "account.statement.import"

    def _get_default_mapping_id(self):
        return (
            self.env["account.journal"]
            .browse(self.env.context.get("journal_id"))
            .default_sheet_mapping_id
        )

    sheet_mapping_id = fields.Many2one(
        string="Sheet mapping",
        comodel_name="account.statement.import.sheet.mapping",
        default=lambda self: self._get_default_mapping_id(),
    )

    def _parse_file(self, data_file):
        self.ensure_one()
        if self.sheet_mapping_id:
            try:
                Parser = self.env["account.statement.import.sheet.parser"]
                return Parser.parse(
                    data_file, self.sheet_mapping_id, self.statement_filename
                )
            except UserError:
                raise
            except BaseException as exc:
                if self.env.context.get("account_statement_import_sheet_file_test"):
                    raise
                raise UserError(self.env._("Bad file/mapping: ") + str(exc)) from exc
        return super()._parse_file(data_file)

    def import_single_statement(self, single_statement_data, result):
        """Name the rows of the file that are in other currencies than the journal."""
        if isinstance(single_statement_data, tuple):
            currency_code, _account_number, stmts_vals = single_statement_data
            codes = []
            for st_vals in stmts_vals:
                codes.extend(st_vals.pop("foreign_currency_codes", []))
            if codes:
                Parser = self.env["account.statement.import.sheet.parser"]
                result["notifications"].append(
                    self.env._(
                        "%(count)d row(s) in other currencies were skipped, the "
                        "journal currency is %(journal)s: %(codes)s.",
                        count=len(codes),
                        journal=currency_code,
                        codes=Parser._foreign_codes_text(codes),
                    )
                )
        return super().import_single_statement(single_statement_data, result)

    def _create_bank_statements(self, stmts_vals, result):
        """Set balance_end_real if not already provided by the file."""
        res = super()._create_bank_statements(stmts_vals, result)
        statements = self.env["account.bank.statement"].browse(result["statement_ids"])
        for statement in statements:
            if not statement.balance_end_real:
                amount = sum(statement.line_ids.mapped("amount"))
                statement.balance_end_real = statement.balance_start + amount
        return res
