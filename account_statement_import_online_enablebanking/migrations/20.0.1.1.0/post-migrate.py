# Copyright 2026 Konstantins Deruks
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import logging
import re
from collections import defaultdict

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import table_exists

_logger = logging.getLogger(__name__)

# What a pull wrote as the key of a line whose reference is a UUID (Revolut) before
# 20.0.1.1.0: the prefix of the base module (the account without signs, which may be
# missing, and the number of the journal), the UUID as the API gives it, a colon and
# sixteen hex of what the line says; a twin of a line in one answer has `:<n>` after.
OLD_KEY = re.compile(
    r"^(?P<prefix>(?:[A-Za-z0-9]+-)?(?P<journal>\d+)-)"
    r"(?P<uuid>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}):[0-9a-f]{16}(?::\d+)?$"
)
# The same shape for the database, so that only the lines that can be of it are read.
SQL_OLD_KEY = (
    "^([A-Za-z0-9]+-)?[0-9]+-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
    "[0-9a-f]{12}:[0-9a-f]{16}(:[0-9]+)?$"
)


def migrate(cr, version):
    """Give the lines that a bank of the list gave by the API the key a pull writes now.

    A line is rewritten only if it is of a journal whose provider of Enable Banking is
    of a bank whose reference is the number of the operation (an archived provider
    counts), its key is the old key of a UUID (OLD_KEY), the number of the journal in
    front of the key is the journal's own, it is the only line of that UUID in the
    journal and the new key (the old one with the dashes taken out of the UUID, in
    lower case) is held by no line. Every other line is left as it is. A run again
    changes nothing.
    """
    if not table_exists(cr, "online_bank_statement_provider"):
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    providers = (
        env["online.bank.statement.provider"]
        .with_context(active_test=False)
        .search([("service", "=", "enablebanking")])
    )
    journals = providers.filtered(
        lambda provider: provider._enablebanking_reference_is_the_operation()
    ).journal_id.ids
    if not journals:
        return
    cr.execute(
        "SELECT id, journal_id, unique_import_id FROM account_bank_statement_line "
        "WHERE journal_id IN %s AND unique_import_id ~* %s",
        (tuple(journals), SQL_OLD_KEY),
    )
    holders = defaultdict(list)
    for line_id, journal_id, key in cr.fetchall():
        parts = OLD_KEY.match(key)
        if parts and int(parts["journal"]) == journal_id:
            number = parts["uuid"].replace("-", "").lower()
            holders[(journal_id, number)].append((line_id, parts["prefix"]))
    rewritten = left = 0
    for (_journal_id, number), lines in holders.items():
        # One UUID that two lines of a journal hold is no number of one operation:
        # their keys tell them apart.
        if len(lines) != 1:
            left += len(lines)
            continue
        line_id, prefix = lines[0]
        new_key = f"{prefix}{number}"
        cr.execute(
            "SELECT 1 FROM account_bank_statement_line WHERE unique_import_id = %s",
            (new_key,),
        )
        if cr.fetchone():
            left += 1
            continue
        cr.execute(
            "UPDATE account_bank_statement_line SET unique_import_id = %s "
            "WHERE id = %s",
            (new_key, line_id),
        )
        rewritten += 1
    _logger.info(
        "Keys of the lines given by Enable Banking: %s rewritten to the key a pull "
        "writes now, %s left as they were",
        rewritten,
        left,
    )
