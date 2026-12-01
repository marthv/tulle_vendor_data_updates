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

## Claim link (built 2026-12-01; ep252 updated live, owner-approved)

Which existing Tulle page a business belongs to: stored in `vendor_submission.vendor_id` on the business_profile row. Set
only by a reviewer, never the vendor; one business account per page.

**ep252 (Xano) now takes an optional `link_vendor_id`.** Not sent or blank: nothing about the link changes. `"none"`:
clears it (`vendor_id` = ""). `V123`: must be a business_profile row; the id is resolved one merge hop through
"WPTP Updated Mappings" (like ep588 `venue/intel`) and must exist there ("No Tulle page with that id."); the status in the
same call must be `approved`, or the row already approved/applied with the status unchanged ("Link a page only when
approving."); and no OTHER vendor account may already hold that page on an approved/applied business_profile ("That Tulle
page is already linked to another vendor account (#id)."). The link is written in the same patch as the status. Nothing is
appended to `review_note` (the vendor sees that). The secret check is untouched.

**ep252 `review_note` rule (same update).** `pending` always sets `review_note` to "" (an Undo must not leave an old
rejection reason). `approved` with no non-empty note also sets "". Any other status (rejected, applied) stores the note
sent, if one was sent. The client therefore still sends `review_note: ""` on Undo and on Approve-without-note, and a
link-only change re-sends the note already on the row so it is not blanked.

**Dash tab.** In a pending business_profile expander: "Which Tulle page is this business?" with a search box (pre-filled with
the business name), a "Search Tulle pages" button (the search runs only when pressed), and a radio of results as plain
text (name - id - state - category), the vendor's own sign-up pick labelled UNVERIFIED, and "No Tulle page yet". Choosing
nothing leaves the link as it is. Approve sends the chosen link with the approval. In History an approved profile shows
its linked page with "Change link" and "Remove link" (a `link` action: status re-sent as approved, link only). Applied rows
show the link but cannot be changed from here (`applied` is never sent). Off only with `VENDOR_REVIEW_CLAIM_PICKER=0`.
**Slack card:** no picker; business_profile cards say "To link this business to its Tulle page, approve it from the admin
dash." The decisions log records `link_from` / `link_to`.

**Required page choice (owner rule, same day).** Every approval of a business profile must name a Tulle page or say
"no page yet". ep252: a business_profile that is not already approved/applied cannot go to `approved` without
`link_vendor_id` (a V-id or `"none"`): "Choose the Tulle page for this business, or 'no page yet', in the admin dash before
approving." A link target whose Category is "Venue" is refused ("That id is a venue page. A business profile can only be
linked to a vendor page."), and the one-account refusal is now the fixed text "That Tulle page is already linked to another
vendor account." The dash enforces the same before sending anything: nothing is pre-selected; the options are the search
results, "No Tulle page yet" and, when the row already holds a `vendor_id`, "Keep <id> (picked by the vendor at sign-up, not
verified)", which sends that id as the link (so it gets the one-account and venue checks). Slack: business_profile cards have
Reject only plus "Approve this one from the admin dash, where you choose its Tulle page."; an old card's Approve click is
refused with that sentence and sends nothing. venue_intel cards are unchanged. A link-only change ("link" action) still sets
`reviewed_by` / `reviewed_at` to the person who changed the link, because ep252 always writes them.

**How to undo.** Per row: send `link_vendor_id: "none"` (dash "Remove link"). The whole change: restore ep252 from
`.claude/xano_backups/api252_g13_pre_claim_link_2026-12-01.xs` in the tulletogether repo (local only, holds the secret,
never commit it).

## Risks and unknowns

- The vendor's own sign-up pick is already stored in `vendor_id` on a pending business_profile (and ep569 copies the
  previous row's `vendor_id` forward). Since the required-choice rule, approving a business profile always sends a link, so
  that value is either replaced or re-sent as "Keep" and checked. A later vendor edit (ep569) still copies the old
  `vendor_id` onto its new pending row; that is then re-chosen when it is approved.
- ep252 has no compare-and-set: two reviewers within the same second could both pass the re-read; the later write wins.
- review_note is vendor-visible; reasons must be written for the vendor.
- Xano MCP was down: ep249/ep252 source is from the 2026-10-28 backup. Unconfirmed live: the current ep249 shape, the
  file base URL for `/vault/...` links, and whether the bot is in #tulle-vendors.
- The decisions log only survives restarts where `STATE_DIR` is a volume (the bot has one; the dash may not).
