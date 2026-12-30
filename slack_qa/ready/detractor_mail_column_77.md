# READY, NOT APPLIED: column `reply_sent_at` on table 77 (nps_response)

A live Xano schema write, separate from the endpoint in `detractor_mail_endpoint.xs`: **its own yes**, before that one.
The endpoint claims this column before it calls Brevo, so one rating gets one email even if the bot's record is lost.

## The column
`reply_sent_at`: timestamp, nullable, not required, no default. Nothing else reads it.

## Do not use updateTableSchema
`updateTableSchema` replaces the whole schema and strips the validators on the other columns. Add the one column by hand
in the Xano dashboard (Database > nps_response > add column). The connector has no one-column add.

## Before-copy plan
1. Read the table 77 schema (getTableSchema) and save it to
   `tulletogether/.claude/xano_backups/table77_schema_pre_reply_sent_at_<date>.json`. Re-open the file and compare.
2. Add the column.
3. Read the schema again. The only difference must be the new column (every other column's type, required and filters
   unchanged). Read one row count before and after: equal.
4. Undo: delete that one column in the dashboard. Do this only if no reply has been sent (its values are the record).
