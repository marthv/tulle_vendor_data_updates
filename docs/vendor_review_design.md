# Vendor submission review: design (2026-12-01, built locally, nothing deployed)

## In plain English

Des can decide on vendor submissions two ways, and both end in the same Xano call, so they cannot disagree.

1. **Slack buttons.** Tulle Bot posts a review card (summary, links, Approve, Reject) in the thread under Xano's notice in
   #tulle-vendors. Reject opens a small form asking for a reason, because the vendor sees it. The card then shows who
   decided and when, with Undo.
2. **Admin dash tab "Vendor review".** Pending and History, filtered by kind and status. Business fields, pricing, guide
   link, venue-intel answers in their real question wording, proof photo or link. Approve, Reject (note required), Undo.

Approving only records a decision. Copying into live pricing stays manual; `applied` is never offered.

## Why the bot posts its own card

The notices come from a Xano webhook: no buttons, no message id to attach to. Options: the bot posts a card per new
pending row (chosen); the bot parses channel text (fragile); Xano posts through the bot (Xano change plus a token there).
The first matches how the bot already works (cards, signed interactivity URL, one-minute loop, approver list, dry-run flag)
and changes nothing in Xano. It reads ep249 each minute, posts at most 5 cards per poll, only for rows under 72 hours old.

Must be true: Tulle Bot is a member of private #tulle-vendors; `groups:history` scope (only to thread under the notice;
without it cards go top-level); the existing Interactivity Request URL `/slack/interactions`. Clicks are signature-checked,
limited to `VENDOR_REVIEWERS` (default `QA_APPROVERS`), and other workspaces are ignored.

## What a click does

One `POST vendor_admin/submission_update` (ep252): `submission_id`, `status`, `actor` (`slack:Des (U123)` or
`dash:<email>`), `review_note` for rejects. Before writing, the row is re-read; a non-pending row is refused ("already
rejected by ...") and the card redrawn. A per-submission lock makes a double click a no-op. Reject needs a non-blank
reason (form check plus server check). `applied` and `withdrawn` can never be sent.

## Switches and records

- `VENDOR_REVIEW_DRY_RUN` defaults ON, fails closed (only 0/false/no/off turns it off): logs the request with the secret
  as [secret], no network call. Every write goes through one function, `send_update`.
- `VENDOR_REVIEW_ENABLED=0` kills writes. `VENDOR_REVIEW_SLACK` (default off) controls whether cards are posted.
- Every attempt, real or dry, is appended to `vendor_review_decisions.jsonl` (who, when, id, from, to, note, source);
  Xano keeps reviewed_by and reviewed_at.
- **Undo a wrong click:** Undo sets the row back to `pending` via the same endpoint. The vendor may already have seen the note.

## Claim link (design only, no Xano change made)

Which existing Tulle page a business belongs to: store it in `vendor_submission.vendor_id` on the business_profile row
(blank today). Reviewer picks it through the public `vendor/network/businesses?q=` (or `vendor/venues/search`); one account
per page; set by the reviewer, never the vendor. Xano change needed: ep252 gets an optional `vendor_id` input that, on
`approved`, checks the id exists in table 11 and is not held by another account's approved profile, then adds it to the
patch. The picker is in the dash behind `VENDOR_REVIEW_CLAIM_PICKER=1` (default off; search only, cannot save).

## Risks and unknowns

- ep252 has no compare-and-set: two reviewers within the same second could both pass the re-read; the later write wins.
- review_note is vendor-visible; reasons must be written for the vendor.
- Xano MCP was down: ep249/ep252 source is from the 2026-10-28 backup. Unconfirmed live: the current ep249 shape, the
  file base URL for `/vault/...` links, and whether the bot is in #tulle-vendors.
- The decisions log only survives restarts where `STATE_DIR` is a volume (the bot has one; the dash may not).
