# Copyright 2019 ForgeFlow, S.L.
# Copyright 2020 CorporateHub (https://corporatehub.eu)
# Copyright 2025 Jacques-Etienne Baudoux (BCIM) <je@bcim.be>
# Copyright 2026 Andrii Kompaniiets - Tecnativa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

"""Parse mapped bank statement sheet files into Odoo import values."""

import contextlib
import itertools
import logging
import math
import re
import unicodedata
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from io import StringIO
from os import path

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools.mimetypes import MIMETYPE_HEAD_SIZE, guess_mimetype

_logger = logging.getLogger(__name__)

# One number inside a cell: digits 0-9 with separators, spaces or apostrophes between.
AMOUNT_NUMBER = re.compile(r"[0-9](?:[0-9.,'’ ]*[0-9])?")
# Format characters that show nothing: soft hyphen, zero width and direction marks,
# word joiners, the byte order mark.
AMOUNT_INVISIBLE = re.compile(r"[­​-‏‪-‮⁠-⁤⁦-⁩﻿]")
# The pairs of quotes a value can be wrapped in, opening mark to closing mark.
AMOUNT_QUOTES = {
    '"': '"',
    "'": "'",
    "“": "”",
    "‘": "’",
    "’": "’",
    "«": "»",
}


class AmountCellRefused(Exception):
    """The cell does not show one number in a form the mapping names.

    `unnamed` is set when the reason is a point or a comma the mapping does not name.
    """

    def __init__(self, reason, unnamed=False):
        super().__init__(reason)
        self.reason = reason
        self.unnamed = unnamed


try:
    from csv import reader
except (OSError, ImportError) as err:  # pragma: no cover
    _logger.error(err)

try:
    import chardet
except ImportError:
    _logger.warning(
        "chardet library not found, please install it "
        "from http://pypi.python.org/pypi/chardet"
    )


class AccountStatementImportSheetParser(models.TransientModel):
    _name = "account.statement.import.sheet.parser"
    _description = "Bank Statement Import Sheet Parser"

    @api.model
    def parse_header_csv(self, rows, mapping):
        """Return the CSV header row after applying configured skips and offset."""
        if mapping.no_header:
            return []
        header_line = mapping.header_lines_skip_count
        # prevent negative indexes
        if header_line > 0:
            header_line -= 1
        [next(rows) for _i in range(header_line)]
        header = [value.strip() for value in next(rows)]
        if mapping.offset_column:
            header = header[mapping.offset_column :]
        return header

    def _get_mimetype_sheet_type_map(self):
        """Return supported MIME types and their parser suffixes."""
        return {
            "application/csv": "csv",
            "text/csv": "csv",
            "text/plain": "csv",
        }

    def _get_sheet_type(self, data_file):
        """Detect the sheet parser suffix from the uploaded file content."""
        mimetype = guess_mimetype(data_file)
        if mimetype == "application/octet-stream":
            # Odoo 20 runs libmagic on the whole file; 19 only read its head
            mimetype = guess_mimetype(data_file[:MIMETYPE_HEAD_SIZE])
        return self._get_mimetype_sheet_type_map().get(mimetype)

    @api.model
    def parse(self, data_file, mapping, filename):
        """Parse an uploaded sheet file into account statement import data.

        :param bytes data_file: Uploaded file content.
        :param recordset mapping: Sheet mapping used to read columns and formats.
        :param str filename: Original upload filename
        :return: Tuple with currency code, account number, and statement values.
        :rtype: tuple(str, str, list[dict])
        """
        # Get sheet type to run the correct parse lines method
        sheet_type = self._get_sheet_type(data_file)
        if not hasattr(self, f"_parse_lines_{sheet_type}"):
            raise ValueError(f"Unsupported sheet type: {sheet_type}")
        journal = self.env["account.journal"].browse(self.env.context.get("journal_id"))
        currency_code = (journal.currency_id or journal.company_id.currency_id).name
        account_number = journal.bank_account_id.account_number
        lines = getattr(self, f"_parse_lines_{sheet_type}")(
            mapping, data_file, currency_code
        )
        foreign_codes = [
            line["foreign_currency_code"]
            for line in lines
            if "foreign_currency_code" in line
        ]
        lines = [line for line in lines if "foreign_currency_code" not in line]
        if not lines and foreign_codes:
            raise UserError(
                self.env._(
                    "No row of the file is in the journal currency %(journal)s: "
                    "%(count)d row(s) are in other currencies (%(codes)s). "
                    "Nothing was imported.",
                    journal=currency_code,
                    count=len(foreign_codes),
                    codes=self._foreign_codes_text(foreign_codes),
                )
            )
        if not lines:
            return currency_code, account_number, [{"transactions": []}]
        lines = sorted(lines, key=lambda line: line["timestamp"])
        first_line = lines[0]
        last_line = lines[-1]
        data = {
            "date": first_line["timestamp"].date(),
            "name": self.env._(
                "%(code)s: %(filename)s",
                code=journal.code,
                filename=path.basename(filename),
            ),
        }
        if mapping.balance_column:
            balance_start = first_line["balance"]
            balance_start -= first_line["amount"]
            balance_end = last_line["balance"]
            data.update(
                {
                    "balance_start": balance_start,
                    "balance_end_real": balance_end,
                }
            )
        book = self._book()
        transactions = list(
            itertools.chain.from_iterable(
                self._convert_line_to_transactions(line, book) for line in lines
            )
        )
        data.update({"transactions": transactions})
        if foreign_codes:
            data["foreign_currency_codes"] = foreign_codes
        return currency_code, account_number, [data]

    @api.model
    def _foreign_codes_text(self, codes):
        """The codes with their row counts, e.g. ``USD x2, XXQ x1``."""
        counts = {}
        for code in codes:
            counts[code] = counts.get(code, 0) + 1
        return ", ".join(f"{code} x{count}" for code, count in sorted(counts.items()))

    def _get_column_indexes(self, header, column_name, mapping):
        column_indexes = []
        if (
            mapping[column_name]
            and isinstance(mapping[column_name], Iterable)
            and "," in mapping[column_name]
        ):
            # We have to concatenate the values
            column_names_or_indexes = mapping[column_name].split(",")
        else:
            column_names_or_indexes = [mapping[column_name]]
        for column_name_or_index in column_names_or_indexes:
            if not column_name_or_index:
                continue
            column_index = None
            if mapping.no_header:
                with contextlib.suppress(ValueError):
                    column_index = int(column_name_or_index)
                if column_index is not None:
                    column_indexes.append(column_index)
            else:
                if column_name_or_index:
                    column_indexes.append(header.index(column_name_or_index))
        return column_indexes

    def _get_column_names(self):
        return [
            "timestamp_column",
            "currency_column",
            "amount_column",
            "amount_debit_column",
            "amount_credit_column",
            "balance_column",
            "original_currency_column",
            "original_amount_column",
            "debit_credit_column",
            "transaction_id_column",
            "description_column",
            "notes_column",
            "reference_column",
            "partner_name_column",
            "bank_name_column",
            "bank_account_column",
        ]

    def _parse_lines_csv(self, mapping, data_file, currency_code):
        """Parse CSV content into normalized statement line dictionaries.
        :return: Parsed statement lines ready for transaction conversion.
        """
        columns = {}
        csv_options = {}
        csv_delimiter = mapping._get_column_delimiter_character()
        if csv_delimiter:
            csv_options["delimiter"] = csv_delimiter
        if mapping.quotechar:
            csv_options["quotechar"] = mapping.quotechar
        detected_encoding = chardet.detect(data_file).get("encoding", False)
        if not detected_encoding:
            raise UserError(
                self.env._("No valid encoding was found for the attached file")
            ) from None
        decoded_file = data_file.decode(detected_encoding)
        rows = reader(StringIO(decoded_file), **csv_options)
        header = self.parse_header_csv(rows, mapping)

        # NOTE no seria necesario debit_column y credit_column ya que tenemos los
        # respectivos campos related
        for column_name in self._get_column_names():
            columns[column_name] = self._get_column_indexes(
                header, column_name, mapping
            )
        numrows = len(str(data_file.strip()).split("\\n"))

        label_line = mapping.header_lines_skip_count
        footer_line = numrows - mapping.footer_lines_skip_count
        data = rows, label_line, footer_line
        return self._parse_rows(mapping, currency_code, data, columns)

    def _get_values_from_column(self, values, columns, column_name):
        if not columns[column_name]:
            return None
        indexes = columns[column_name]
        content_l = []
        max_index = len(values) - 1
        for index in indexes:
            if isinstance(index, int):
                if index <= max_index:
                    content_l.append(values[index])
                elif any(values):
                    # A row shorter than the mapping is a cut or malformed
                    # row: reading it would turn the missing cells into an
                    # empty amount or date.
                    raise UserError(
                        self.env._(
                            "A row has fewer columns than the mapping expects "
                            "(column %(column)s is missing): %(row)s",
                            column=index + 1,
                            row=values,
                        )
                    )
            else:
                if index in values:
                    content_l.append(values[index])
        if all(isinstance(content, str) for content in content_l):
            return " ".join(content_l)
        return content_l[0]

    def _parse_one_line(self, mapping, currency_code, values, columns):  # noqa: C901
        # Get all the raw values from the columns processed in one dict, and extract
        # the ones we need to process in order to use less variables in the rest of
        # the method
        raw_values = {}
        for column in self._get_column_names():
            raw_values[column] = self._get_values_from_column(values, columns, column)

        timestamp = raw_values["timestamp_column"]
        currency = str(raw_values["currency_column"] or "").strip().upper()

        if currency and currency != currency_code.upper():
            # The caller counts these rows: they are not lost silently
            return {"foreign_currency_code": currency}

        def _decimal(column_name):
            if columns[column_name]:
                return self._parse_decimal(raw_values[column_name], mapping)
            return None

        amount = _decimal("amount_column")
        if not amount:
            amount = abs(_decimal("amount_debit_column") or 0)
        if not amount:
            amount = -abs(_decimal("amount_credit_column") or 0)

        balance = raw_values["balance_column"]
        original_amount = raw_values["original_amount_column"]
        debit_credit = raw_values["debit_credit_column"]
        debit_column = raw_values["amount_debit_column"]
        credit_column = raw_values["amount_credit_column"]

        if isinstance(timestamp, str):
            timestamp = datetime.strptime(timestamp, mapping.timestamp_format)  # noqa: DTZ007
            if timestamp.year == 1900:
                # No year indicated, so put the current or previous one depending
                # on the current month (i.e. in January, importing December)
                now = fields.Datetime.now()
                year = now.year
                if timestamp.month > now.month:
                    year -= 1
                timestamp = timestamp.replace(year=year)

        if balance is not None:
            balance = self._parse_decimal(balance, mapping)

        if debit_credit is not None:
            amount = abs(amount)
            if debit_credit == mapping.debit_value:
                amount = -amount

        if debit_column and credit_column:
            debit_amount = self._parse_decimal(debit_column, mapping)
            debit_amount = abs(debit_amount)
            credit_amount = self._parse_decimal(credit_column, mapping)
            credit_amount = abs(credit_amount)
            amount = -(credit_amount - debit_amount)

        if original_amount:
            original_amount = math.copysign(
                self._parse_decimal(original_amount, mapping), amount
            )
        else:
            original_amount = 0.0
        if mapping.amount_inverse_sign:
            amount = -amount
            original_amount = -original_amount
            balance = -balance if balance is not None else balance
        line = {
            "timestamp": timestamp,
            "amount": amount,
            "currency": currency or currency_code,
            "original_amount": original_amount,
            "original_currency": raw_values["original_currency_column"],
        }

        def _update_line(column_name, value):
            if value is not None:
                line[column_name] = value

        # Update line with the rest of the values if they are not None
        _update_line("balance", balance)
        _update_line("transaction_id", raw_values["transaction_id_column"])
        _update_line("description", raw_values["description_column"])
        _update_line("notes", raw_values["notes_column"])
        _update_line("reference", raw_values["reference_column"])
        _update_line("partner_name", raw_values["partner_name_column"])
        _update_line("bank_name", raw_values["bank_name_column"])
        _update_line("bank_account", raw_values["bank_account_column"])
        return line

    def _parse_rows(self, mapping, currency_code, data, columns):
        rows, label_line, footer_line = data

        lines = []
        for index, row in enumerate(rows, label_line):
            if index >= footer_line:
                continue
            values = list(row)
            if mapping._skip_row(values, columns):
                continue
            if mapping.skip_empty_lines and not any(values):
                continue
            line = self._parse_one_line(mapping, currency_code, values, columns)
            if line:
                lines.append(line)
        return lines

    @api.model
    def _book(self):
        """Active currencies by code and whether the book works with several: read once per file."""
        return {
            "currencies": {c.name: c.id for c in self.env["res.currency"].search([])},
            "several": self.env.user.has_group("base.group_multi_currency"),
        }

    @api.model
    def _original_pair_values(self, amount, currency, original_amount, original_currency, book):
        """Values of the original currency and amount, or ``{}`` when the pair cannot stay on the line.

        Odoo refuses a line whose pair is incomplete or in a currency it does not work with, and that
        refuses the whole statement; so the pair stays only when the code names an active currency other
        than the currency of the line, the book works with several currencies, and both amounts are
        non-zero. An amount the file does not state is not worked out from a rate.
        """
        code = (original_currency or "").strip().upper()
        if not code or code == (currency or "").strip().upper() or not book["several"]:
            return {}
        try:
            original = float(original_amount)
        except (TypeError, ValueError):
            return {}
        if not (math.isfinite(original) and original and math.isfinite(amount) and amount):
            return {}
        currency_id = {name.upper(): id_ for name, id_ in book["currencies"].items()}.get(code)
        if not currency_id:
            _logger.info(
                "The currency %s of the original amount is unknown or not active: "
                "the line comes without the original currency.",
                code,
            )
            return {}
        return {"foreign_currency_id": currency_id, "amount_currency": str(original_amount)}

    @api.model
    def _convert_line_to_transactions(self, line, book=None):  # noqa: C901
        book = book or self._book()
        timestamp = line["timestamp"]
        amount = line["amount"]
        currency = line["currency"]
        original_amount = line["original_amount"]
        original_currency = line["original_currency"]
        transaction_id = line.get("transaction_id")
        description = line.get("description")
        notes = line.get("notes")
        reference = line.get("reference")
        partner_name = line.get("partner_name")
        bank_name = line.get("bank_name")
        bank_account = line.get("bank_account")

        transaction = {
            "date": timestamp,
            "amount": str(amount),
        }

        if currency and book["currencies"].get(currency):
            transaction["currency_id"] = book["currencies"][currency]
        transaction.update(
            self._original_pair_values(
                amount, currency, original_amount, original_currency, book
            )
        )

        if transaction_id:
            transaction["unique_import_id"] = (
                f"{transaction_id}-{int(timestamp.timestamp())}"
            )

        transaction["payment_ref"] = description or self.env._("N/A")
        if reference:
            transaction["ref"] = reference

        note = ""
        if bank_name:
            note += self.env._("Bank: %s; ", bank_name)
        if bank_account:
            note += self.env._("Account: %s; ", bank_account)
        if transaction_id:
            note += self.env._("Transaction ID: %s; ", transaction_id)
        if note and notes:
            note = f"{notes}\n{note.strip()}"
        elif note:
            note = note.strip()
        elif notes:
            note = notes
        if note:
            transaction["narration"] = note

        if partner_name:
            transaction["partner_name"] = partner_name
        if bank_account:
            transaction["account_number"] = bank_account

        return [transaction]

    @api.model
    def _normalize_amount_cell(self, value):
        """The cell as the eye reads it, written in one way.

        NFKC turns the small and fullwidth forms of a plus, a minus, a comma and
        a point, the no-break and thin spaces and the fullwidth digits into the
        ordinary ones, and the digits of other scripts become 0-9. A character
        that folds into a digit without being one (a superscript, a circled
        number) is refused, not folded: "40,50²" is not 40,502. What shows
        nothing (invisible format characters) goes, blank characters become
        spaces, and what a spreadsheet or an export wraps around a value (a pair
        of quotes, a formula that holds a text, the apostrophe Excel puts before
        a text) is taken off. A wrapper that does not close stays and is refused.
        """
        folded = []
        for char in value:
            part = unicodedata.normalize("NFKC", char)
            if (
                part != char
                and unicodedata.category(char) != "Nd"
                and any(digit in "0123456789" for digit in part)
            ):
                raise AmountCellRefused(self._amount_cell_character_reason())
            folded.append(part)
        cell = "".join(
            str(unicodedata.decimal(char)) if char.isdecimal() else char
            for char in "".join(folded)
        )
        cell = "".join(" " if char.isspace() else char for char in cell)
        cell = AMOUNT_INVISIBLE.sub("", cell).strip()
        return self._unwrap_amount_cell(cell)

    @api.model
    def _unwrap_amount_cell(self, cell):
        """The cell without what is wrapped around its value, once."""
        if cell[:1] == "=":
            inner = cell[1:].strip()
            if AMOUNT_QUOTES.get(inner[:1]) == inner[-1:] and len(inner) > 1:
                cell = inner
        closing = AMOUNT_QUOTES.get(cell[:1])
        if closing and len(cell) > 1 and cell[-1] == closing:
            return cell[1:-1].strip()
        if cell[:1] in ("'", "‘", "’"):
            # The apostrophe Excel puts before a value it keeps as a text.
            return cell[1:].strip()
        return cell

    @api.model
    def _amount_cell_character_reason(self):
        return self.env._(
            "the cell holds a character that is not a digit, a sign, a separator "
            "or a currency mark"
        )

    @api.model
    def _split_amount_cell(self, cell, numbers):
        """(is it negative, the text of the number) of a cell that shows one number.

        What stands around the number is a currency mark (letters, currency signs,
        spaces, a point) and at most one sign before the number. Anything else is
        refused: nothing of the cell is dropped.
        """
        if len(numbers) > 1:
            raise AmountCellRefused(self.env._("the cell holds more than one number"))
        number = numbers[0]
        before = cell[: number.start()]
        after = cell[number.end() :]
        signs = [char for char in before if char in "+-"]
        if len(signs) > 1 or any(char in "+-" for char in after):
            raise AmountCellRefused(
                self.env._("the sign is not a minus or a plus before the number")
            )
        marks = before.replace("+", "").replace("-", "") + after
        if not all(
            char.isalpha() or char in " ." or unicodedata.category(char) == "Sc"
            for char in marks
        ):
            raise AmountCellRefused(self._amount_cell_character_reason())
        return signs == ["-"], number.group()

    @api.model
    def _split_amount_number(self, text, thousands, decimal):
        """(digits of the integer part, digits of the decimals) of the text of a number.

        The separators are the ones the mapping names, between groups of three digits
        (the first group holds one to three), and the decimals separator stands once,
        before digits only.
        """
        unnamed = {".", ","} - {thousands, decimal}
        if any(char in unnamed for char in text):
            raise AmountCellRefused("", unnamed=True)
        integer, fraction = (
            (text.split(decimal, 1) + [""])[:2] if decimal else (text, "")
        )
        if fraction and not fraction.isdigit():
            raise AmountCellRefused(
                self.env._("a separator stands after the decimals separator")
            )
        groups = re.split(r"[^0-9]", integer)
        if len(groups) > 1:
            separators = {char for char in integer if not char.isdigit()}
            if len(separators) > 1 or not all(groups):
                raise AmountCellRefused(
                    self.env._("the groups of digits are not separated alike")
                )
            if len(groups[0]) > 3 or any(len(group) != 3 for group in groups[1:]):
                raise AmountCellRefused(
                    self.env._(
                        "a separator stands where the groups of three digits do not"
                    )
                )
        return "".join(groups), fraction

    @api.model
    def _amount_cell_error(self, value, mapping, refusal):
        if refusal.unnamed:
            return UserError(
                self.env._(
                    "The amount %(value)s has a point or a comma that the "
                    "mapping %(mapping)s does not name (thousands separator: "
                    "%(thousands)s, decimals separator: %(decimal)s). Choose "
                    "the separators the file uses.",
                    value=value,
                    mapping=mapping.name,
                    thousands=mapping.float_thousands_sep,
                    decimal=mapping.float_decimal_sep,
                )
            )
        return UserError(
            self.env._(
                "The amount %(value)s cannot be read with the mapping "
                "%(mapping)s: %(reason)s.",
                value=value,
                mapping=mapping.name,
                reason=refusal.reason,
            )
        )

    @api.model
    def _parse_decimal(self, value, mapping):
        if isinstance(value, Decimal):
            return float(value)
        elif isinstance(value, float):
            return value
        thousands, decimal = mapping._get_float_separators()
        # The number is built only from what the cell shows in a form the mapping
        # names: no character is dropped on the way, so none can change the amount.
        try:
            cell = self._normalize_amount_cell(value)
            numbers = list(AMOUNT_NUMBER.finditer(cell))
            if not numbers:
                # Values without digits (e.g. "-", used in some exports to indicate
                # an empty amount) are not valid numbers: treat them as zero.
                return 0.0
            negative, text = self._split_amount_cell(cell, numbers)
            integer, fraction = self._split_amount_number(text, thousands, decimal)
        except AmountCellRefused as refusal:
            raise self._amount_cell_error(value, mapping, refusal) from None
        if decimal:
            amount = float(f"{integer}.{fraction or '0'}")
        else:
            journal = self.env["account.journal"].browse(
                self.env.context.get("journal_id")
            )
            currency = journal.currency_id or journal.company_id.currency_id
            decimal_places = currency.decimal_places if currency else 2
            digits = integer.rjust(decimal_places + 1, "0")
            cut = len(digits) - decimal_places
            amount = float(f"{digits[:cut]}.{digits[cut:] or '0'}")
        return -amount if negative and amount else amount
