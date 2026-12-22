20.0.1.1.1 (2026-12-22)
An entry of the list of banks that has no usable name is left out with a WARNING in the log and no longer stops the consent, its renewal and the lookup of every other bank. A list that holds entries and names no bank at all is still refused as an answer that cannot be read.
When the bank that is asked for is not found and such an entry was left out, the answer is refused as one that cannot be read: the entry may be that bank. So is a lookup by a BIC that such an entry carries too, and the bank chosen earlier stays.

20.0.1.1.0 (2026-12-16)
For a bank whose reference is the number of the operation (Revolut, found by its BIC REVOLT21, or by its name when the application has no BIC) the key of a line is that number as the CAMT file of the bank writes it (lower case, no dashes), so a line that comes by the API and by the file is one line. For every other bank the key is unchanged: the reference and what the line says.
Two different lines under one number in one answer refuse the whole pull (nothing is taken in) for such a bank; lines without a reference are not counted, they are known by what they say as before.
A pull writes in the log which rule made its keys.
A migration rewrites the key of the lines already pulled: only in journals whose provider is of such a bank, only keys of the old shape of a UUID reference (the account and the journal, the UUID with dashes, a colon and sixteen hex), only a line that is the only one of its UUID in the journal, and not when the new key is held by another line; run again it changes nothing.
A known number that comes with another amount or date than the stored line is named in the log as a WARNING; the line in the books is kept as it is.

20.0.1.0.0 (2026-11-21)
Migration to 20.0 (Odoo 20 has no res.bank, so the application carries the BIC of the bank; access rules in ir.access.csv; ir.config_parameter.get_str).
Lines with a zero amount are skipped and named in the log; pending lines are not taken.
The account of a journal is the one with its IBAN in its currency (banks give one IBAN to several currency accounts).
The key of a line is the reference of the bank and what the line says, so repeated or missing references lose nothing (not so for a bank whose reference is the number of the operation: see 20.0.1.1.0).
The counterparty is the creditor of a debit and the debtor of a credit.
A refusal of the bank or an expired consent is an error, not an empty pull.
The private key of the application is a file named by ENABLEBANKING_KEY_FILE, not a column of the database.
The consent is asked for as long as the bank allows (maximum_consent_validity of GET /aspsps).

19.0.1.0.5 (2026-10-27)
Improve statement line information for better matching
Prefer ref over remittance information for payment reference, and move remittance information to narration.

19.0.1.0.4 (2026-10-23)
Fix message posting on statement fetch error

19.0.1.0.3 (2026-10-02)
Trim leading zeros to allow better reconciliation

19.0.1.0.2 (2026-09-25)
Improve usability and errors

19.0.1.0.1 (2026-09-02)
Don't search for a partner without name

19.0.1.0.0 (2026-08-18)
Migration to 19.0
