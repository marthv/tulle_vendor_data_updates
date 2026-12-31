# Tulle Bot - Slack Q&A (`slack_qa/`)

An always-on FastAPI service that answers questions about **recent changes** (deploys, WeWeb publishes,
experiments, commits, what is on/off) in the Slack channels Tulle Bot is invited to. It is **read-only**:
it posts replies in threads and never changes code, settings or data.

## How it behaves

| Situation | What it does |
|---|---|
| `@Tulle Bot <question>` | Always replies in thread. If the knowledge doesn't cover it: "I don't have that ... Vivek can confirm." |
| `@Tulle Bot mute` / `unmute` / `status` / `help` | Per-channel setting, saved on the volume. |
| Channel **muted** (default) | Only @-mentions are answered. |
| Channel **unmuted** | Every human message is screened: rules (looks like a question, not interpersonal) -> Haiku triage (category + confidence) -> Sonnet answer. It replies only if triage confidence >= `QA_SCAN_THRESHOLD` (0.75) **and** the answer call says the knowledge answers it with the same confidence. Otherwise silent. |
| Message from Vivek (`U05UJMCHUV6`) | Never auto-answered in scan mode; answered when he @-mentions the bot. |
| Bot posts (incl. the #deployment notifier), edits, deletes, joins, DMs | Ignored. |
| Interpersonal questions (opinions about people, blame, motives, team disagreements) or owner decisions | Silent in scan mode; on @-mention: "I only cover product changes, experiments and their outcomes ...". Facts from the notes - including customer names, emails, account ids and who said what - are allowed. |

Every answer ends with an "Automated answer from Tulle Bot ... Vivek can confirm" footer and a Sources line
(registry id, #deployment post time, commit hash, note title). Replies are capped at ~160 words and passed through
`scrub.scrub_output` (tokens, keys, passwords, webhook URLs, Stripe ids, phone numbers; Slack @-mentions are neutralised so answers never ping anyone) before posting.

## Xano reports + CSV exports (@-mention only)

`@Tulle Bot <data request>` routes (Haiku, structured output) to one named report, reads Xano **read-only**, and
posts a short summary + the CSV in the thread. Never from scan mode. Ambiguous request -> one-line question.

| Report | Data | Params |
|---|---|---|
| `payments` | table 16 (Amount = dollars, Type 1 week / 4 weeks / forever) | dates, `group_by` day/week/plan, `plan` |
| `signups_and_pay_rate` | table 1 sign-ups by week + share with a first table-16 payment within 7 days | dates |
| `planner_usage` | table 79: couples, questions (opening/refine, status ok), per couple, `counted_as_free`, kinds | dates, `group_by` day/week/surface |
| `venue_requests` | `venue_lookup_log` (looked up by name; "not available yet" if missing) | dates |
| `save_offer` | table 1 TT60-/TT20- codes + table 16 purchases after the offer (offer time = expiry - 12 h) | dates |
| `nps` | table 77 ratings: count, average, 1-5 distribution, rows with comments | dates |
| `export` | raw rows of an allowlisted table: users (1), payment_log (16), nps_response (77), rec_usage (79), venue_lookup_log | `table`, dates, `columns` |

* Internal/test accounts are excluded by default (ids 14998, 30614, 32636, 31619, 118, 5622, 35757, 2333, 34429,
  36173, 35866, 34249, 33167, 185 + `QA_INTERNAL_IDS`; emails `vivek.marthi*` and `@tulletogether.com`); say
  "include internal" to keep them. The reply says how many rows were excluded.
* Never exported or shown: `password`, `token_session`, `token_session_axpires`, `magic_link`, `google_oauth` and any
  column whose name contains token / secret / password / oauth / hash (even if asked for). Customer names and emails are
  allowed. CSV string cells also pass through the secret scrubber.
* Read-only by construction: `xano_ro.py` only calls `session.get`, and only on `/table`, `/table/{id}/schema`,
  `/table/{id}/content` (anything else raises before a request). Rows are read 500/page and cached 10 min.
* CSV capped at `QA_REPORT_MAX_ROWS` (50,000) - the reply says so if truncated. "Working on it" is posted if a report
  takes more than 5 s. `QA_DAILY_REPORTS` (30) runs per UTC day; the routing call counts toward `QA_DAILY_USD`.

**Listing questions** (listings.py): venues / vendors, pricing PDFs, price on file, typical venue fee (US only, one figure
per venue), by state, city, category, DJ or band, as couples see them now (tables 11, 10, 61). Code reads and counts, no
model, so the report router above is untouched by them. A word it can't apply gets "I can't count that yet" and a
suggestion; words that can change a question ("same", "one", "states") count only inside a phrase the code applies; a
place that only looks like a known one is asked about ("Did you mean Indiana?"). Follow-ups in a thread ("and in ohio?")
carry the earlier question, and a question that names no place keeps the earlier one and says so ("Still in Denver"),
unless it says "overall" or "in total". States and cities themselves are not counted.

A reply never repeats a name or email a person typed (privacy.py): the small model says which typed words are people,
code removes them however they are written; business names stay whole. If that check can't run, a reply that repeats
typed words is held and a fixed line is sent. A hide card drops typed names; an edit whose new value holds one gets no
card, in any field, unless the name is already part of the listing's name (check down: no edit cards at all).

Example requests:
* `@Tulle Bot payments by day for the last 2 weeks`
* `@Tulle Bot revenue by plan since Nov 1, include internal`
* `@Tulle Bot sign-ups and 7-day pay rate by week for October`
* `@Tulle Bot planner usage by surface last week`
* `@Tulle Bot how did the TT60 save offer do?`
* `@Tulle Bot export nps responses since 11-01 as csv`
* `@Tulle Bot export rec_usage for yesterday, columns user_id, kind, status, surface`

## Knowledge

* `experiments/experiment_log.json` - the registry, whole, in the prompt-cached static block (with MEMORY.md's
  "PICK UP HERE" section). Railway watch paths include it, so a registry push redeploys the bot.
* Slack, live (cached 3 min): the thread or channel being answered, #deployment's last 30 posts, and the last 15
  messages (7 days) of every other channel the bot is in.
* GitHub, live when `GITHUB_TOKEN` is set (cached 5 min): last 14 days of commits on the default branch of
  `marthv/tulle_vendor_data_updates`, `marthv/ww-price-report`, `marthv/ww-planner-chat`, plus the file list/stat of
  up to 3 commits the question names or clearly matches. Without the token: the synced commit logs.
* `slack_qa/knowledge/` (synced, committed): scrubbed Claude Code memory notes (`memory/*.md`) and 60-day commit
  logs (`commits_*.md`). The notes are ~1.4 MB, so each question gets the best-matching chunks by BM25 (~24 KB).

### Refreshing the synced knowledge (local machine)

```
python slack_qa/sync_knowledge.py
git add slack_qa/knowledge && git commit -m "chore(slack-qa): refresh knowledge" && git push
```

The script scrubs SECRETS only (tokens, keys, passwords, webhook URLs, Stripe ids, private keys, long random strings; also phone numbers) - customer names, emails, ids and anecdotes are kept (owner 2026-11-18). It re-checks every file and refuses to replace
anything if a secret-looking string survives (exit 1). Check before committing:

```
grep -rEn 'eyJ[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9]|xox[abposr]-|ghp_|hooks\.slack\.com/' slack_qa/knowledge
```

## Environment variables

| Var | Default | Meaning |
|---|---|---|
| `SLACK_SIGNING_SECRET` | - (required) | Verifies every request; bad/old (>5 min) signatures get 401. |
| `SLACK_BOT_TOKEN` | - (required) | `xoxb-` token for chat.postMessage and history reads. |
| `ANTHROPIC_API_KEY` | - (required) | Claude key (a separate key makes the spend visible). |
| `STATE_DIR` | `/data`, else `slack_qa/.state` | Where `slack_qa_state.json` (mute settings, spend ledger) lives. |
| `QA_ENABLED` | `1` | `0` = kill switch: Slack is acked, nothing else happens. |
| `QA_DEFAULT_MUTED` | `1` | Channels with no explicit setting answer @-mentions only. |
| `QA_DAILY_USD` | `2` | Estimated Claude spend cap per UTC day (scan goes silent; mentions get a "cap reached" note). |
| `QA_SCAN_THRESHOLD` | `0.75` | Minimum confidence to answer unprompted. |
| `QA_CHANNEL_HOURLY` | `6` | Max replies per channel per rolling hour. |
| `QA_MODEL` / `QA_TRIAGE_MODEL` / `QA_EFFORT` | `claude-sonnet-5-5` / `claude-haiku-5-5` / `low` | Models and answer effort. |
| `GITHUB_TOKEN` | unset | Fine-grained, read-only (Contents: read, Metadata: read) on the 3 repos. |
| `QA_GITHUB_REPOS` | the 3 repos above | Comma list `owner/repo`. |
| `QA_USER_NAMES` | `U05UJMCHUV6=Vivek` | `Uxxx=Name,...` fallback if `users:read` is not granted. |
| `XANO_METADATA_TOKEN` | unset (reports off) | Xano metadata token (`${{Tulle Admin Dash.XANO_METADATA_TOKEN}}`); used GET-only. |
| `XANO_META_BASE` / `XANO_WORKSPACE_ID` | Tulle `api:meta` / `1` | Only if Xano moves. |
| `QA_DAILY_REPORTS` | `30` | Report runs per UTC day. |
| `QA_REPORT_MAX_ROWS` | `50000` | CSV row cap. |
| `QA_INTERNAL_IDS` | (none) | Extra internal user ids to exclude, comma separated. |
| `QA_DEPLOY_CHANNEL` / `QA_OWNER_USER_ID` / `SLACK_BOT_USER_ID` | `C0AML8KKF4Z` / `U05UJMCHUV6` / from event | Overrides. |

## Slack app setup (owner, by hand)

The existing **Tulle Bot** app (`A098KE08YTY`) has incoming webhooks; check whether it already has a **Bot User
OAuth Token** (OAuth & Permissions page). If not, adding the scopes below and reinstalling creates one.

1. api.slack.com/apps -> Tulle Bot -> **OAuth & Permissions** -> Bot Token Scopes: `app_mentions:read`,
   `channels:history`, `groups:history`, `chat:write`, `channels:read`, `groups:read` (list the channels the bot is
   in), `files:write` (CSV attachments for reports), `users:read` (first names in conversation context; optional).
2. **Event Subscriptions** -> ON. Request URL `https://<railway domain>/slack/events` (the service must be deployed
   with `SLACK_SIGNING_SECRET` set first, so the url_verification challenge passes). Subscribe to bot events:
   `message.channels`, `message.groups`, `app_mention`. Save.
3. **Reinstall to Workspace** (Slack prompts after scope changes). Incoming webhooks keep working.
4. Copy **Basic Information -> Signing Secret** -> Railway `SLACK_SIGNING_SECRET`; **Bot User OAuth Token** ->
   `SLACK_BOT_TOKEN`.
5. In Slack: `/invite @Tulle Bot` in #deployment and #product-development (and any other channel to cover).
6. Optional: create a fine-grained GitHub token (read-only, the 3 repos) -> Railway `GITHUB_TOKEN`.
   For reports: Railway `XANO_METADATA_TOKEN = ${{Tulle Admin Dash.XANO_METADATA_TOKEN}}`.
7. Test: `@Tulle Bot status`, then `@Tulle Bot what shipped yesterday?`. `@Tulle Bot unmute` to start scanning.

## v2 (2026-11-20): approve/reject cards, duplicate vendors, #feedback fixes, engine answers

Everything below is OFF until its variable is set, and every "apply" is a DRY RUN until its `*_DRY_RUN` is `0`.
Dry-run flags fail closed (only `0`/`false`/`no`/`off` turn them off), and a card posted under dry run stays a dry
run even if the flag changes later. A timeout or 5xx on apply is shown as "couldn't confirm" with a **Re-check**
button (never "nothing changed"); applies interrupted by a restart become the same at start-up.

| Capability | Turn on with | What it does |
|---|---|---|
| Approve / Reject cards | Slack Interactivity URL (below) + `QA_APPROVERS` | "Proposed change" cards (what / why / what it touches / next steps), green **Approve and apply**, red **Reject**; only approvers can press them (others get an ephemeral note); double clicks are no-ops; the card then shows who approved and the outcome. State: `proposals.json` + `decisions.jsonl` on the volume. |
| Duplicate vendors | `DEDUPE_CHANNEL`, `QA_SCHEDULER=1` | Daily at `DEDUPE_HOUR_UTC` (08): full scan on `DEDUPE_WEEKLY_DOW` (Mon), else only vendors added since the last scan. Up to 10 merge cards per run, threaded under one header. `@Tulle Bot scan duplicates` (approvers) runs it now; `full` for the weekly scan. Approve -> `XANO_MERGE_URL` (not built: see `XANO_MERGE_PROPOSAL.md`). |
| #feedback fixes | `FEEDBACK_CHANNEL`, `FEEDBACK_WATCH=1` | Each new #feedback post: if it maps to one concrete fix (vendor field correction via the existing staged-edit eps 280/281, a duplicate -> merge card, or a GitHub task) a card is posted in its thread. Max `FEEDBACK_DAILY_CAP` (15) a day. |
| Wrong-PDF card (OFF) | `FEEDBACK_WRONG_PDF=1` (default off), `WRONG_PDF_DRY_RUN` (unset = dry), `PDF_REPORT_SECRET` (live writes only) | A couple report that a PDF is for another venue, is not a price sheet, will not open or is cropped: the bot reads the files on that venue ID and posts a card with before and after; Approve / Reject / Edit, then Undo. No model call. Needs `GOOGLE_SERVICE_ACCOUNT_JSON` to read the files (without it an approver picks the file) and Xano `POST /pdf/report_hide` for a live write (not created). Separately, and with no switch: a clicked listing edit or venue hide that changed something now has Undo. |
| Location card (OFF) | `FEEDBACK_LOCATION_FIX=1`, `LOCATION_FIX_DRY_RUN` (unset = dry; `VENDOR_EDIT_DRY_RUN=0` also needed) | A wrong state / city / address report: before and after from the venue's own PDF, Approve writes State and Address through eps 280/281, read-back, Undo. The map pin is not changed. |
| Price card (OFF) | `FEEDBACK_PRICE_CARD=1` | Propose only: stored figure against the PDF line, everything a correction would touch. No write. |
| "Venue not in Tulle" triage | on with `FEEDBACK_WATCH=1` (`FEEDBACK_VENUE_REQUESTS=0` turns it off) | No model call. Not a venue name -> nothing; listed under another spelling -> one-line note in the thread; really missing -> one add-vendor card per vendor (a GitHub task, dry run until `TASK_DRY_RUN=0`); later requests -> "asked again" note with the count. Internal/test accounts ignored. |
| Internal-account email prefixes | `INTERNAL_EMAIL_PREFIXES` (comma-separated; empty default) | Extra team/test email prefixes left out of reports, the digest and venue-request cards (also read by daily_brief, experiments_brief and the experiments engine). Kept out of code: this repo is public. vivek.marthi* and @tulletogether.com stay built in. |
| Asked-for venues list | `ASKED_FOR_LIST=1` (off) + the digest below | The digest's top-requested section becomes the asked-for list: misses from `venue_lookup_log` and the #feedback notices, newly added ones taken off. Read first: the digest channel gets counts plus only names that read as a venue name and were asked for by two or more accounts or are a listing's name; every other name goes to the owner's DM (`QA_OWNER_USER_ID`) with Show / Keep private (Show = on the next list); sentences, emails, phones, links and numbers are only counted. A name the list refuses keeps the old card path; the rest make no add-vendor card (only while the digest will really post: `QA_SCHEDULER=1`, both channels, a valid day and hour). |
| Weekly #feedback trend digest | `TREND_DIGEST_CHANNEL`, `FEEDBACK_CHANNEL`, `QA_SCHEDULER=1` | Read-only. `TREND_DIGEST_DOW` (0 = Monday) at `TREND_DIGEST_HOUR_UTC` (14): categories this week vs last, top requested vendors we don't list, venues reported more than once (28 days). Reads up to `TREND_DIGEST_MAX_PAGES` (10) history pages. |
| Daily #feedback roll-up | `ROLLUP_ENABLED=1`, `FEEDBACK_CHANNEL`, `QA_SCHEDULER=1` | Grouped by venue, at `ROLLUP_HOUR_UTC` (13). Goes to the owner's DM as a draft unless `ROLLUP_CHANNEL` is set. |
| "How's experiment X doing?" | `EXP_ENGINE_URL`, `EXP_API_KEY` | Quotes the engine's live verdict (TL;DR, recommended call, how we'll call it). Falls back to the registry answer. |
| "What changed in the last WeWeb publish?" | same | Engine-detected publishes joined with the nearest #deployment note. |

New variables: `QA_APPROVERS` (default owner), `QA_SCHEDULER`, `DEDUPE_CHANNEL`, `DEDUPE_DRY_RUN` (1),
`DEDUPE_MAX_CARDS` (10), `DEDUPE_MAX_PAGES` (300), `DEDUPE_PAGE_DELAY` (0.3), `DEDUPE_HOUR_UTC` (8),
`DEDUPE_WEEKLY_DOW` (0), `XANO_MERGE_URL`, `XANO_MERGE_SECRET`, `FEEDBACK_CHANNEL`, `FEEDBACK_WATCH`,
`FEEDBACK_DAILY_CAP`, `VENDOR_EDIT_DRY_RUN` (1), `VENDOR_EDIT_SECRET`, `VENDOR_EDIT_BASE`, `TASK_DRY_RUN` (1),
`TASK_REPO`, `TASK_GITHUB_TOKEN` (issues:write only, separate from the read-only `GITHUB_TOKEN`), `ROLLUP_ENABLED`,
`ROLLUP_CHANNEL`, `ROLLUP_HOUR_UTC`, `EXP_ENGINE_URL`, `EXP_API_KEY`, `FEEDBACK_DAILY_USD` (0.5, the
#feedback fixes' own slice of `QA_DAILY_USD`), `FEEDBACK_PAGE_BUDGET` (60), `DEDUPE_ONDEMAND_COOLDOWN_MIN` (30),
`QA_STALE_APPLY_MIN` (15), `XANO_MERGE_TIMEOUT` (120).

Slack app changes (owner, by hand):
1. **Interactivity & Shortcuts** -> ON, Request URL `https://<railway domain>/slack/interactions`. Save.
   No new scopes: `chat:write` covers `chat.update` and `chat.postEphemeral`; `message.groups` is already subscribed.
2. `/invite @Tulle Bot` in **#feedback** (the incoming webhook posts there without making the bot a member).
3. **App Home** -> Messages Tab ON (so the roll-up draft can land in the owner's DM with the bot).

## Merge from a screenshot (2026-12-05)

`@Tulle Bot these two look the same` with a picture of the two cards (also "merge these", "are these duplicates?").
The bot reads the vendor names off the picture (one Sonnet vision call, counted in `QA_DAILY_USD`), resolves them like
a typed request and posts the normal merge card; nothing moves until an approver presses Approve. Anything unclear
(a name that isn't a listing, more than 4 names, several matches) gets a plain reply asking for names or V-numbers,
never a guess. Typed names or V-numbers still take the old path with no model call. Code: `merge_image.py`,
`Bot.merge_from_image`, `Slack.download`.

**Slack app change (owner, by hand):** OAuth & Permissions -> Bot Token Scopes -> add `files:read`, then Reinstall to
Workspace. Until then the bot answers "I can't open pictures yet ... needs the files:read scope".

## Tests

```
cd slack_qa && python -m pytest tests -q
```

### Typing commands in the bot's own DM (BOT_DM_COMMANDS=1)
Needs the scope `im:history` and the bot event `message.im` (Event Subscriptions), then a reinstall. The repo does not show that
either is set (README lists only `message.channels`, `message.groups`, `app_mention`). Only approvers' one-to-one DMs are handled.

## Replies to low ratings (detractor.py, spec 2026-12-29, OFF by default)

In the thread of a "Rating 1-3/5 - detractor" alert in #feedback, "draft a reply" posts a draft with Send to couple / Send test to us / Change / Reject.
Send to couple sends one plain-text email per rating through a Xano endpoint (not Brevo directly). Needs `FEEDBACK_CHANNEL`,
`XANO_METADATA_TOKEN` and a volume.

| Variable | Default | Meaning |
|---|---|---|
| `DETRACTOR_REPLY` | off | `1` turns the feature on |
| `DETRACTOR_REPLY_SEND` | couple button off | only `live` lets Send to couple work (copy to hello@). Send test to us goes to the test address whatever this says. A draft keeps the mode it was written in: one written before `live` must be drafted again |
| `DETRACTOR_REPLY_TEST_TO` | empty | the test address |
| `REPLY_APPROVERS` | empty = nobody | Slack user ids who may press either send button or Change |
| `DETRACTOR_MAIL_URL` | empty | the Xano endpoint that sends |
| `DETRACTOR_MAIL_SECRET` | empty | the shared machine secret it checks (Xano setting `DETRACTOR_MAIL_SECRET`, 32+ characters, not the export secret) |

Each card shows the page the rating was given on (page_link.py): the address saved on the rating row if Xano ever saves one (`page_url`, `vendor_id`), else the account's last page in Mixpanel before the rating ("likely page"; needs `MIXPANEL_SA_USER` / `MIXPANEL_SA_SECRET`). A couple whose account says they turned our email off is refused. Before Send to couple the bot also asks the send endpoint (mode `check`, ready/detractor_mail_endpoint.xs) what Brevo holds: blocked or unsubscribed is refused; no clear answer sends nothing. Each send press is listed on the card.

Outcomes: `detractor_replies.json` and `detractor_claims/` on the state volume. The claim files are the only
once-per-rating guard: the endpoint does not check it.

### Every low rating, without asking (DETRACTOR_AUTO=1, default off; low_ratings.py)

Needs `DETRACTOR_REPLY=1`, `QA_SCHEDULER=1`, `FEEDBACK_CHANNEL` and a volume. On each scheduler tick (5 minutes) it
reads table 77 and, for every 1 to 3 star rating since the start date (never older than 7 days): drafts under Xano's
alert, or, when there is none after the wait, posts its own alert (no address, phone or name) and drafts under that. A
card completed afterwards still raises Xano's alert; the bot adds one line there pointing at the one draft. With
`DETRACTOR_REPLY_SEND` unset it posts alerts only. Drafts waiting more than one working day ride on the daily roll-up
(`ROLLUP_ENABLED=1`). With the switch on, drafts only ask (no promises), refuse phone numbers, and typed wording that
promises something shows a "Promised:" line.
A comment written after a draft is shown on the card and the draft is rewritten before it can be sent. When the model
does not answer, the bot retries with a growing wait for about a day and a half.

| Variable | Default | Meaning |
|---|---|---|
| `DETRACTOR_AUTO` | off | `1` turns it on |
| `DETRACTOR_AUTO_SINCE` | empty = nothing | date or time (UTC): older ratings get nothing |
| `DETRACTOR_AUTO_GRACE_MIN` | 15 | minutes to wait for Xano's own alert |
| `DETRACTOR_AUTO_DAILY_CAP` | 10 | most drafts, and most own alerts, per UTC day |

## The open bot (BOT_OPEN=1, default off)

Code: `open_asks.py`, `couple_email.py`. Unset = the bot as before. Kinds: look up a user (LOOKUP_USER_IDS), report on a
test (split tests are not read before their date), record a call (card; REPLY_APPROVERS; files a Decision note on the
experiments engine), Mixpanel / Brevo results, email a couple (card; REPLY_APPROVERS; COUPLE_EMAIL_SEND=test|live,
COUPLE_MAIL_URL / COUPLE_MAIL_SECRET), listing changes (cards say what they touch; no price or account writes).
Ready, not applied: `ready/couple_email_endpoint.xs`, `ready/brevo_stats_endpoint.xs` (BREVO_STATS_URL / _SECRET).

## Count and Mixpanel questions (2026-12-30) - `BOT_ASK=1`, default OFF

Off = the bot behaves as before, except contact protection below.

On: a "how many / number of / share of" question about accounts or a Mixpanel event is read by the router's model
(effort `QA_ASK_EFFORT`, default medium) into a
fixed form (`ask.py`). The model sees no data and gives no number. Code checks the form against the allowed list and the
words (dates, plans, places, numbers, filters, "not", "or", "per"), runs the read and states what was counted. Anything
it can't place = no number. A plain sign-up count, payments and every other report are unchanged. "Just the number" or
"summary" posts no file. Mixpanel needs `MIXPANEL_SA_USER` / `MIXPANEL_SA_SECRET`.

`python ask_real_model.py --spend-approved` sends made-up questions to the real model and prints each form, what the
bot would have done and whether that is right (hard cap $1 a run; costs money, needs the owner's yes).

## Contact protection - always on

No phone or email, as a column or inside text, in any file posted outside the owner's private chat with the bot
(reports, exports, the listings file). It errs on the side of removing: some other long numbers in free text go too.
It does not catch a number without an area code (555-0134) or one spelled in words.
