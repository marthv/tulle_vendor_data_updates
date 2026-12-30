"""Settings for the recommendation service. Everything tunable is an env var so a cap or the
kill switch can change on Railway without a deploy."""
import os

XANO_BASE = os.environ.get("XANO_BASE", "https://xqtb-2ma7-ijfy.n7e.xano.io")
XANO_META = XANO_BASE + "/api:meta/workspace/" + os.environ.get("XANO_WORKSPACE_ID", "1")
# App endpoint groups (see tulletogether/.claude/xano_backups for the endpoint sources).
API_SEARCH_GROUP = XANO_BASE + "/api:GynP5T1B"   # ep119 search, ep231/230 pricing intelligence, favorites
API_AUTH_GROUP = XANO_BASE + "/api:v1keLQ2a"     # auth/me
# The WeWeb app's own group (Cost tools / Budget read these with the user's token, 2026-10-25): /number_of_guests,
# /admin_location_adjustment, /budget_breakdown_current_budget_breakdown, /packages, /venue_calculator_entries_v1.
API_APP_GROUP = XANO_BASE + "/api:WGW_G49d"
XANO_METADATA_TOKEN = os.environ.get("XANO_METADATA_TOKEN", "")

USAGE_TABLE_ID = int(os.environ.get("REC_USAGE_TABLE_ID", "79"))       # rec_usage, created 2026-10-03
BENCHMARK_TABLE_ID = int(os.environ.get("REC_BENCHMARK_TABLE_ID", "63"))  # venue_benchmarks

# User decision 2026-10-03: Sonnet 5.5.
MODEL = os.environ.get("REC_MODEL", "claude-sonnet-5-5")
EFFORT = os.environ.get("REC_EFFORT", "low")   # v2 speed pass 2026-10-03; was medium
MAX_TOOL_ROUNDS = int(os.environ.get("REC_MAX_TOOL_ROUNDS", "6"))
# Thinking (speed pass 2026-10-16). Empty = API default (unchanged behaviour). "disabled", "adaptive",
# "between_tools", or "budget:N" (N >= 1024, a hard cap on thinking tokens per turn).
THINKING = os.environ.get("REC_THINKING", "").strip()
# Stop as soon as present_recommendations is accepted (skips a throwaway model turn). "0" = old behaviour.
EARLY_STOP = os.environ.get("REC_EARLY_STOP", "1").strip() != "0"


def thinking_kwargs():
    """Extra tool_runner kwargs for REC_THINKING; {} keeps the API default."""
    t = THINKING.lower()
    if not t:
        return {}
    if t.startswith("budget:"):
        return {"thinking": {"type": "enabled", "budget_tokens": max(1024, int(t.split(":", 1)[1]))}}
    if t in ("disabled", "adaptive", "between_tools"):
        return {"thinking": {"type": t}}
    return {}

# User decision 2026-10-03: opening recs free, then 3 free refinements, then the plan paywall.
FREE_REFINES = int(os.environ.get("REC_FREE_REFINES", "1"))   # 2026-10-14: owner set free users to 1 question (was 3 since 10-03). Railway pins REC_FREE_REFINES - set it to 1 at launch.
# Forever: prompts per UTC day, openings + questions combined (user decision 2026-10-03: 40).
PAID_DAILY_REFINES = int(os.environ.get("REC_PAID_DAILY_REFINES", "40"))
# Anyone: max opening generations per UTC day (each profile change regenerates).
DAILY_OPENINGS = int(os.environ.get("REC_DAILY_OPENINGS", "5"))
# FREE MODE (owner decisions 2026-10-14; supersedes the 10-08 "feedback earns 3 more" plan): after the
# FREE_REFINES lifetime questions a free user must leave feedback once (403 feedback_required), and that
# feedback earns NOTHING (bonus 0) - the next question or opening is the plan paywall (402).
# REC_FREE_FEEDBACK_REQUIRED=0 skips the feedback step (straight to the paywall).
FREE_FEEDBACK_REQUIRED = os.environ.get("REC_FREE_FEEDBACK_REQUIRED", "1") == "1"
FREE_FEEDBACK_BONUS = int(os.environ.get("REC_FREE_FEEDBACK_BONUS", "0"))
# Free users' share of the daily budget ($15, user decision 2026-10-08) so free traffic can't use up the
# global cap and lock paying members out -> 503 blocked_free_cap. Counted from rec_usage rows with tier "free"
# or counted_as_free (table 79 has no tier column yet, so each free user's one free opening is NOT counted).
FREE_DAILY_USD = float(os.environ.get("REC_FREE_DAILY_USD", "15"))
# OPEN PLANNER (owner 2026-10-31): anyone signed in gets a DAILY allowance like Forever instead of the lifetime
# free limit, no required feedback (the one-tap check-in stays a suggestion), and "light" pricing - fit, whether each
# line is above or below the state, one broad state average, never a vendor's own figure; every answer points at the
# PDF. Full figures stay a plan feature. "0" restores the 10-14 lifetime rules above. Pools: REC_FREE_DAILY_USD 30,
# REC_GLOBAL_DAILY_USD 60 (owner 2026-10-31).
FREE_DAILY_MODE = os.environ.get("REC_FREE_DAILY_MODE", "1") == "1"
FREE_DAILY_REFINES = int(os.environ.get("REC_FREE_DAILY_REFINES", "40"))   # legacy pin; free couples no longer read it (see below)
# OWNER RULE 2026-11-08: a free couple gets FREE_INITIAL_REFINES questions for life (3); only once those are all used
# do they get FREE_DAILY_AFTER_INITIAL (1) per UTC day. Unused days never accumulate (the daily count is per day).
FREE_INITIAL_REFINES = int(os.environ.get("REC_FREE_INITIAL_REFINES", "3"))
FREE_DAILY_AFTER_INITIAL = int(os.environ.get("REC_FREE_DAILY_AFTER_INITIAL", "1"))
FREE_PRICING = os.environ.get("REC_FREE_PRICING", "light").strip().lower()   # light | none (price-free free_mode)
# LIGHT detail gets one rounded price band per venue (2026-11-07, owner "do all 5", item 3): ~1 in 5 typed Planner
# questions asked about price and LIGHT could only say "below / typical / above average". The band is the FULL
# estimate (or the rental) rounded outward to $5K ($1K under $10K) - exact figures stay in the PDF. 0 = off, and
# LIGHT is then exactly as before.
# The Planner's first message never mentions Forever (2026-11-07, Kate 11-05). 0 = off (openings as before).
OPENING_NO_FOREVER = os.environ.get("REC_OPENING_NO_FOREVER", "1").strip() not in ("0", "false", "no", "")
# Item 5 (2026-11-07), a reason to come back: a returning couple with 2+ saved venues gets an opening built on that
# shortlist; DATE_FLEX = check cheaper (off-peak) dates before calling a venue they like a no (Des, 11-05).
RETURNING_OPENING = os.environ.get("REC_RETURNING_OPENING", "1").strip() not in ("0", "false", "no", "")
DATE_FLEX = os.environ.get("REC_DATE_FLEX", "1").strip() not in ("0", "false", "no", "")
# OPEN-ENDED replies (owner 2026-11-07, closing the open week): answers end on the answer - no trailing question, no
# suggested-reply chips, no profile questions - so we see which direction couples take on their own. A venue-name
# lookup with several matches keeps its name chips (that is the answer). 0 = replies exactly as before.
OPEN_ENDED = os.environ.get("REC_OPEN_ENDED", "1").strip() not in ("0", "false", "no", "")
LIGHT_PRICE_BANDS = os.environ.get("REC_LIGHT_PRICE_BANDS", "1").strip() not in ("0", "false", "no", "")
# Whole service: stop spending above this many USD per UTC day.
GLOBAL_DAILY_USD = float(os.environ.get("REC_GLOBAL_DAILY_USD", "40"))
# Cost tools in the CHAT (2026-10-25): "1" = the model gets the 4 cost tools + the COST TOOLS prompt paragraph and
# answers carry their widgets. Default OFF until the WeWeb widget component is published - the live page can't
# draw widgets, so the model must not say "see the chart below" yet. POST /rec/tool works either way.
COST_TOOLS_IN_CHAT = os.environ.get("REC_COST_TOOLS_IN_CHAT", "0") == "1"
# Thin-profile questions on the opening (owner decision 2026-10-26, profile_questions.py): "0" = the opening is
# exactly as before (starter chips, no `questions`). Works on the current page: the first question's answers are
# the opening's chips.
PROFILE_QUESTIONS = os.environ.get("REC_PROFILE_QUESTIONS", "1") == "1"
# Venue name lookup fast path (owner decision 2026-10-26, lookup.py): "oheka castle" / "Khol mansion" / "is X listed?"
# is answered from table 11 in code, without the model. 0 = off (every message goes to the model, as before).
NAME_LOOKUP = os.environ.get("REC_NAME_LOOKUP", "1") == "1"
# Name match v2 (2026-11-18, #feedback 11-17): 1 = (a) a typed name whose 2+ distinctive words, joined, line up with
# whole words of a stored name resolves to it ("Holly Hedge" -> "HollyHedge Estate", chat 2544; "Holly Hedge" ->
# "Holly Hedge Estate & Gardens"), and the joined words are also searched ("hollyhedge"); (b) an area / location
# constraint ("Stick to the Miami area, no further north than Davie", "The cities include Davie, Miramar, ...",
# chat 2565) is never a venue-name lookup - it goes to the model's area search. 0 = lookup.py exactly as before.
NAME_MATCH_V2 = os.environ.get("REC_NAME_MATCH_V2", "0") == "1"
# Missing venues ("We don't have X in Tulle yet") are posted to the feedback Slack channel for the data team.
VENUE_REQUEST_SLACK = os.environ.get("REC_VENUE_REQUEST_SLACK", "1") == "1"

# ---- Planner venue fixes (2026-11-18, owner's 14-day Planner review 11-04..11-17). Every flag DEFAULT OFF = today. ----
# VENUE LOG (venue_log.py): one row per venue a couple looks for (fast-path lookup, the model's venue search with a
#   name, a vendor-page bubble question) in Xano table venue_lookup_log, written fire-and-forget on the pool.
#   REC_VENUE_LOG_TABLE_ID = that table's id (0 / unset = nothing is written, logged once). With the flag on, the
#   Slack "Venue not in Tulle" notice also needs 2+ name-like words and no question / complaint (lookup.slack_worthy).
VENUE_LOG = os.environ.get("REC_VENUE_LOG", "0").strip() == "1"
try:
    VENUE_LOG_TABLE_ID = max(0, int(os.environ.get("REC_VENUE_LOG_TABLE_ID", "0") or 0))
except ValueError:
    VENUE_LOG_TABLE_ID = 0
# FREE BUDGET FIT: a couple without full figures asking "anything under $10,000?" / "fits my $30k budget" gets a
#   per-venue in-budget / about-at-budget / over-budget verdict (no figure), computed in code from the venue's pricing.
FREE_BUDGET_FIT = os.environ.get("REC_FREE_BUDGET_FIT", "0").strip() == "1"
# DID YOU MEAN: a named lookup that would say "not in Tulle" offers the close candidate(s) instead ("Skylands manor" ->
#   The Skylands Manor at the NJ State Botanical Garden), tries one-letter-dropped spellings ("Rhyland" -> Ryland Inn),
#   and reads a trailing state / city hint ("The Sanctuary RI", "Fox Theatre atl", "in sharon massachusetts").
DID_YOU_MEAN = os.environ.get("REC_DID_YOU_MEAN", "0").strip() == "1"
# LOOKUP GUARD: questions and non-venue text ("Pricing", "im looking for a bar tender", "houston and surrounding
#   areas") never take the named-lookup path; they go to the model.
LOOKUP_GUARD = os.environ.get("REC_LOOKUP_GUARD", "0").strip() == "1"
# Three lookup parts that passed QA on their own (2026-11-25, t4_lookup/QA3.md). Each default off = exactly as before.
# ALL STATES: a venue the MODEL searches by name and doesn't find in the couple's states is looked up in every state ("Villa
#   Woodbine" is in Florida, the profile said Texas).
LOOKUP_ALL_STATES = os.environ.get("REC_LOOKUP_ALL_STATES", "0").strip() == "1"
# EDITS: an edit, a sentence or a need ("Remove dj, I have a personal dj", "dessert") is never answered "We don't have <that>".
LOOKUP_EDITS = os.environ.get("REC_LOOKUP_EDITS", "0").strip() == "1"
# DYM STRICT: "did you mean" needs every word that names the venue ("Amway grand" is not "Far Far Away Ranch").
DYM_STRICT = os.environ.get("REC_DYM_STRICT", "0").strip() == "1"
# LOOKUP V3: the typed-name stating rules on top of all three. NOT passed QA: keep 0.
LOOKUP_V3 = os.environ.get("REC_LOOKUP_V3", "0").strip() == "1"
# OWN-NAME PLACE (2026-11-28, Slack 1795892279): "terrain gardens at delval" found Terrain Gardens at DelVal (score 1.0),
#   then place_fix read "delval" as a place, didn't find it in the address and answered "We don't have one in delval"
#   + posted a false "Venue not in Tulle". On: the v3 guard "the place is part of the venue's own name" runs without
#   the rest of v3 (typed name == venue name -> the place word is not a place). Off = exactly as before.
LOOKUP_OWN_NAME_PLACE = os.environ.get("REC_LOOKUP_OWN_NAME_PLACE", "0").strip() == "1"
# LOOKUP NAME FIXES (2026-12-13, venue-lookup log table 91: visible venues answered "we don't have it"): joined words from 5
#   letters and "le/la/el/il" kept in them ("d vine" = D'Vine, "le force" = LeForce); the tail read as a place that is the
#   venue's own name ("Pleasantdale, Chateau", "Naninas in the park") is not a place; a vendor word at the start ("flower
#   fields", "le force dj") no longer hides a venue; "<name> <town>" with the venue's own town ("flower fields st James");
#   a match resting only on a type word ("Inn at Millrace Pond" -> Olde Mill Inn) is dropped. A candidate that is not
#   word-for-word the venue is OFFERED ("did you mean"), never stated. Implies the joined-words match for these lookups.
#   Off (default) = exactly as before.
LOOKUP_NAME_FIXES = os.environ.get("REC_LOOKUP_NAME_FIXES", "0").strip() == "1"
# The answer changes of spec 2026-12-27 "once they arrive". Each off (default) = exactly as before.
#   ANSWER_NAMED: a last check on a lookup by name (named_venue.py): never a wish or town as a venue, never another
#     state's venue as the one asked for; "similar" venues are labelled so.
ANSWER_NAMED = os.environ.get("REC_ANSWER_NAMED", "0").strip() == "1"
#   (A "number of venues asked for" switch was built and taken out the same day: it could state a false count.)
#   ANSWER_VENUE_FIRST: nothing fits the budget -> the model is told: the venue first, the caveat after.
ANSWER_VENUE_FIRST = os.environ.get("REC_ANSWER_VENUE_FIRST", "0").strip() == "1"
# PAGE VENUE: the bubble's surface "bubble:/vendors/...?v=<vendor_idx>" + "this venue / this one / here" with no named
#   venue -> the message is answered about that vendor (table 11 row id -> its name and place).
PAGE_VENUE = os.environ.get("REC_PAGE_VENUE", "0").strip() == "1"
# LOOKUP NO LIMIT: a named lookup answered by the fast path (no model call, cost 0) is never refused by the free /
#   daily question limits and never spends a question (rows with model "lookup" are not counted while it is on).
LOOKUP_NO_LIMIT = os.environ.get("REC_LOOKUP_NO_LIMIT", "0").strip() == "1"
# Railway search (owner decision 2026-10-26): this % of assistant users (stable per user, see railway_search.arm)
# get their venue searches from the Railway search-api instead of ep119, with ep119 as the fallback. 0 = off (the
# search-api is never called). Start: 10. Set it back to 0 to turn it off without a deploy.
def _pct(v):
    try:
        return max(0, min(100, int(float(v))))
    except (TypeError, ValueError):
        return 0


RAILWAY_SEARCH_PCT = _pct(os.environ.get("REC_RAILWAY_SEARCH_PCT", "0"))
RAILWAY_SEARCH_URL = os.environ.get("REC_RAILWAY_SEARCH_URL",
                                    "https://search-api-production-66bb.up.railway.app/search")
try:
    RAILWAY_SEARCH_TIMEOUT_S = float(os.environ.get("REC_RAILWAY_SEARCH_TIMEOUT_S", "3.0"))
except ValueError:
    RAILWAY_SEARCH_TIMEOUT_S = 3.0
# Users always on Railway search, whatever the pct (owner 2026-10-26: his own account 14998). Comma-separated ids.
RAILWAY_SEARCH_FORCE_IDS = {x.strip() for x in os.environ.get("REC_RAILWAY_SEARCH_FORCE_USER_IDS", "").split(",") if x.strip()}
# "1" = off. One env var flip on Railway, no deploy.
KILL_SWITCH = os.environ.get("REC_KILL_SWITCH", "0") == "1"
# Read-only MCP server at /mcp (mcp_server.py, 2026-11-15): a PRIVATE PROTOTYPE, off by default - with "0" the route is
# not mounted and the `mcp` package is never imported. REC_MCP_USER_IDS = the only user ids that may use it
# (comma-separated ints; empty = nobody). REC_MCP_ALLOWED_HOSTS = the Host headers /mcp answers to (comma-separated,
# e.g. the Railway domain) - REQUIRED: with REC_MCP=1 and no hosts, /mcp is not mounted and the log says why.
MCP_ENABLED = os.environ.get("REC_MCP", "0").strip() == "1"


def _int_set(raw):
    out = set()
    for x in str(raw or "").split(","):
        try:
            out.add(int(x.strip()))
        except ValueError:
            pass
    return frozenset(out)


MCP_USER_IDS = _int_set(os.environ.get("REC_MCP_USER_IDS", ""))
# REC_MCP_USER_IDS=* (the literal star, alone or in the list) = every signed-in couple may use it.
MCP_ALL_USERS = "*" in [x.strip() for x in os.environ.get("REC_MCP_USER_IDS", "").split(",")]
MCP_ALLOWED_HOSTS = [h.strip() for h in os.environ.get("REC_MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
# Anti-scrape cap (owner data policy 2026-11-15): find_vendor calls per account per UTC day, counted from the rec_usage
# rows the calls write (kind "mcp_find_vendor", not-found ones included). 0 = no lookups at all.
try:
    MCP_DAILY_LOOKUPS = max(0, int(os.environ.get("REC_MCP_DAILY_LOOKUPS", "25")))
except ValueError:
    MCP_DAILY_LOOKUPS = 25
# "Sign in with Tulle" (mcp_oauth.py, 2026-11-15): /mcp is an OAuth-protected resource Claude can add as a connector.
# REC_MCP_PUBLIC_URL = the public https origin of this service, no path (e.g. https://mcp.tulletogether.app): the MCP
#   URL is <it>/mcp and the OAuth issuer is <it>. REQUIRED with REC_MCP=1 (empty = nothing is mounted); its host is
#   added to REC_MCP_ALLOWED_HOSTS automatically.
# REC_MCP_TOKEN_KEY = the secret that encrypts every code / token: base64 of at least 32 random bytes. REQUIRED
#   (missing or not such a value = not mounted). Make one with:
#     python -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
#   To rotate: move the current value to REC_MCP_TOKEN_KEY_OLD (tokens under it are still read, never issued) and set
#   a new REC_MCP_TOKEN_KEY; drop the old one after 14 days. Changing the key with no _OLD signs everyone out.
# REC_MCP_CONSENT_URL = the consent page on the Tulle web app that /authorize sends the browser to.
# REC_MCP_CLIENT_IDS = the exact client_id URLs accepted as OAuth clients (default: Claude's two metadata documents).
# REC_MCP_CLIENT_HOSTS = the hosts those URLs must also be on (a second condition, default claude.ai).
# REC_MCP_TRUSTED_PROXY_HOPS = how many proxies in front of this service append to X-Forwarded-For (default 1): the
#   client address for rate limits is read that many entries from the RIGHT of the header. 0 = use the socket peer.
# REC_MCP_ALLOWED_ORIGINS = Origin header values /mcp, /authorize and /token accept (default none: a request with any
#   Origin is refused; the consent page's two routes have their own rule).
# REC_MCP_DEV_RAW_TOKEN=1 = /mcp also takes the couple's raw Xano token as the bearer. Local testing only.
MCP_PUBLIC_URL = os.environ.get("REC_MCP_PUBLIC_URL", "").strip().rstrip("/")
MCP_TOKEN_KEY = os.environ.get("REC_MCP_TOKEN_KEY", "")
MCP_TOKEN_KEY_OLD = os.environ.get("REC_MCP_TOKEN_KEY_OLD", "")
MCP_CONSENT_URL = os.environ.get("REC_MCP_CONSENT_URL", "https://www.tulletogether.app/connect-claude").strip()
MCP_CLIENT_HOSTS = [h.strip().lower() for h in os.environ.get("REC_MCP_CLIENT_HOSTS", "claude.ai").split(",") if h.strip()]
MCP_CLIENT_IDS = [u.strip() for u in os.environ.get(
    "REC_MCP_CLIENT_IDS", "https://claude.ai/oauth/mcp-oauth-client-metadata,"
                          "https://claude.ai/oauth/claude-code-client-metadata").split(",") if u.strip()]
# REC_MCP_REFRESH_GRACE_S = for this long after a refresh token's FIRST use, the same token is answered again with a
#   fresh pair (a retry after a lost response, or two tabs refreshing at once, must not sign the couple out). 0 = strict.
# REC_MCP_GLOBAL_RPM = requests a minute each OAuth endpoint takes from everyone together (the per-address limits stay).
def _int_env(name, default):
    try:
        return max(0, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


MCP_REFRESH_GRACE_S = _int_env("REC_MCP_REFRESH_GRACE_S", 60)
MCP_GLOBAL_RPM = _int_env("REC_MCP_GLOBAL_RPM", 600)
try:
    MCP_TRUSTED_PROXY_HOPS = max(0, int(os.environ.get("REC_MCP_TRUSTED_PROXY_HOPS", "1")))
except ValueError:
    MCP_TRUSTED_PROXY_HOPS = 1
MCP_ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("REC_MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()]
MCP_DEV_RAW_TOKEN = os.environ.get("REC_MCP_DEV_RAW_TOKEN", "0").strip() == "1"
# Streamed answer text (owner 2026-10-31, Claude-style Planner chat): the final model turn is streamed and the answer
# text written so far is published on GET /rec/progress/{request_id} as `text`, so the page shows it while the model is
# still writing. Never for a couple with no plan (free mode redacts prices only on the finished answer). "0" = off: the
# model is called exactly as before and `text` stays "".
STREAM_TEXT = os.environ.get("REC_STREAM_TEXT", "1") == "1"
# REC_FULL_ANSWERS (owner 2026-12-29, full_answers.py): a member's typed question gets the model's words, short by default and
# fuller when asked, instead of photo-first's one line. Default OFF = today's answers exactly.
FULL_ANSWERS = os.environ.get("REC_FULL_ANSWERS", "0").strip() == "1"
# Staging and production share this server, so a switch is live the moment it is set. These comma-separated account ids get the
# feature while the switch for everyone stays off (empty = nobody).
FULL_ANSWERS_PREVIEW_IDS = _int_set(os.environ.get("REC_FULL_ANSWERS_PREVIEW_IDS", ""))
FIRST_WORDS_PREVIEW_IDS = _int_set(os.environ.get("REC_FIRST_WORDS_PREVIEW_IDS", ""))

# Assistant value (owner 2026-12-29, value.py, guard_model.py). Each switch is off by default; its _PREVIEW_IDS list gives the
# piece to those account ids only while the switch for everyone stays off.
FREE_VALUE = os.environ.get("REC_FREE_VALUE", "0").strip() == "1"                  # free account: answer + Tulle fact + Forever line
FREE_VALUE_PREVIEW_IDS = _int_set(os.environ.get("REC_FREE_VALUE_PREVIEW_IDS", ""))
PAGE_SURFACE = os.environ.get("REC_PAGE_SURFACE", "0").strip() == "1"              # surface / vendor_id / compare_ids on /rec/refine
PAGE_SURFACE_PREVIEW_IDS = _int_set(os.environ.get("REC_PAGE_SURFACE_PREVIEW_IDS", ""))
FOREVER_SHAPE = os.environ.get("REC_FOREVER_SHAPE", "0").strip() == "1"            # even comparison lines; budget as two numbers
FOREVER_SHAPE_PREVIEW_IDS = _int_set(os.environ.get("REC_FOREVER_SHAPE_PREVIEW_IDS", ""))
NUDGE = os.environ.get("REC_NUDGE", "0").strip() == "1"                            # one line per chat to Saved / Build my Wedding
NUDGE_PREVIEW_IDS = _int_set(os.environ.get("REC_NUDGE_PREVIEW_IDS", ""))
FAST_START = os.environ.get("REC_FAST_START", "0").strip() == "1"                  # named venue looked up before the first model turn
FAST_START_PREVIEW_IDS = _int_set(os.environ.get("REC_FAST_START_PREVIEW_IDS", ""))
GUARD_MODEL = os.environ.get("REC_GUARD_MODEL", "0").strip() == "1"                # small model reads the sentences for price verdicts
GUARD_MODEL_PREVIEW_IDS = _int_set(os.environ.get("REC_GUARD_MODEL_PREVIEW_IDS", ""))

ALLOWED_ORIGINS = [o.strip() for o in os.environ.get(
    "REC_ALLOWED_ORIGINS", "https://www.tulletogether.app,https://tulletogether.app").split(",") if o.strip()]

# USD per million tokens. claude-api skill table, cached 2026-09-25. Cache writes bill at 1.25x input
# (5-minute TTL), cache reads at the listed rate.
PRICES = {
    "claude-sonnet-5-5": {"in": 2.00, "out": 10.00, "cache_read": 0.20},
    "claude-opus-5-5": {"in": 4.00, "out": 20.00, "cache_read": 0.20},
    "claude-haiku-4-5": {"in": 1.00, "out": 5.00, "cache_read": 0.10},
    # Haiku 5.5 (prompts <= 100K tokens). Cache-read rate not in our reference: charged at the input rate (high side).
    "claude-haiku-5-5": {"in": 0.10, "out": 0.50, "cache_read": 0.10},
}

# Server-side Mixpanel event per AI request (rec_server_request). Public project token (Tulle - WeWeb,
# 3963130) - the same value the client snippet and ep30 use. Empty string disables.
MIXPANEL_TOKEN = os.environ.get("REC_MIXPANEL_TOKEN", "41be4c76431ca31c2a389e0f4bd1a290")

# Forever: quiet monthly ceiling per user (calendar month, UTC), on top of the 40/day visible limit.
# User decision 2026-10-03: 300/month caps worst-case AI cost at ~$10/user/month.
# Beta is FOREVER-ONLY end to end (user 2026-10-03 late): everyone else is refused with forever_only (402,
# upsell). The free-tier rules below stay in code for when the assistant opens up. "0" restores them.
FOREVER_ONLY = os.environ.get("REC_FOREVER_ONLY", "1") == "1"
# Who counts as a full beta member (unlimited-tier caps, full figures, feedback check-in). User 2026-10-08:
# "paid" = every buyer with active access (1 week / 4 weeks too), same experience as Forever. "forever" =
# the 10-03 rule. Free users stay refused while FOREVER_ONLY is on.
BETA_AUDIENCE = os.environ.get("REC_BETA_AUDIENCE", "forever").strip().lower()
# AI Assistant on the Forever plan only, for NEW buyers (owner 2026-12-13; assistant_access.py). NOT the same as
# REC_FOREVER_ONLY above (the 10-03 beta rule for people with no plan). REC_ASSISTANT_FOREVER_ONLY=1 AND a valid
# REC_ASSISTANT_FOREVER_ONLY_FROM (ISO time, MUST carry an offset, e.g. 2027-01-05T00:00:00-05:00 or ...Z; a bare date is rejected = off; the owner's switch date, not before 2027-01-04) turn it on.
# Either one missing = off = today's behaviour exactly. Forever holders always keep the Assistant; a 1 / 4 week plan
# paid for BEFORE the cutoff keeps it until that paid time ends; a short plan gained at or after the cutoff does not.
ASSISTANT_FOREVER_ONLY = os.environ.get("REC_ASSISTANT_FOREVER_ONLY", "0") == "1"
ASSISTANT_FOREVER_ONLY_FROM = os.environ.get("REC_ASSISTANT_FOREVER_ONLY_FROM", "").strip()
# Active access with NO purchase on file (legacy / December 2025 accounts, free weeks for submitting a PDF): owner
# 2026-12-13: "refuse" (default) = no Assistant once the Forever-only switch is on, whatever the creation date; "keep" reverses it.
ASSISTANT_UNPAID_ACCESS = os.environ.get("REC_ASSISTANT_UNPAID_ACCESS", "refuse").strip().lower()
# Second, independent switch (owner 2026-12-13): a couple with no active access gets NOTHING from the Assistant (a locked
# card, reason assistant_members_only). Needs no cutoff. Default 0 = today's free limited Assistant (its code stays).
ASSISTANT_MEMBERS_ONLY = os.environ.get("REC_ASSISTANT_MEMBERS_ONLY", "0") == "1"
# REC_VENDOR_YEAR_ASSISTANT=1 (owner 2026-12-14): a vendor-year holder (Wedding_Vendor true, access in the future, latest payment-log
# row Type "52 weeks") counts as entitled to Tulle Assistant under the Forever-only switch. Default off = no change.
VENDOR_YEAR_ASSISTANT = os.environ.get("REC_VENDOR_YEAR_ASSISTANT", "0") == "1"
# Accounts that always keep the Assistant (internal / test accounts), comma-separated Xano user ids.
ASSISTANT_ALWAYS_USER_IDS = _int_set(os.environ.get("REC_ASSISTANT_ALWAYS_USER_IDS", ""))
# Who can upload a quote / contract / screenshot and ask about it. Owner 2026-11-14: open to EVERYONE for now to
# drive adoption ("later we can move to forever only") - set REC_QUOTE_AUDIENCE=forever to put the 11-08 rule back.
# A free couple's quote question still spends a free question like any other.
QUOTE_AUDIENCE = os.environ.get("REC_QUOTE_AUDIENCE", "all").strip().lower()
# Forever beta check-in (Kate 2026-10-03, user: "the point is for beta testing"): after this many questions
# a Forever user must leave feedback once to keep going. Whether they bother is the stickiness signal.
# 0 turns it off. Feedback rows: Xano table 81 rec_feedback.
BETA_FEEDBACK_AFTER = int(os.environ.get("REC_BETA_FEEDBACK_AFTER", "5"))
# Beta feedback is also posted to Slack #feedback (private; Tulle Bot must be a member). Railway sets
# REC_SLACK_BOT_TOKEN as a reference to health-report-cron's HEALTH_SLACK_BOT_TOKEN.
SLACK_BOT_TOKEN = os.environ.get("REC_SLACK_BOT_TOKEN", "")
FEEDBACK_SLACK_WEBHOOK = os.environ.get("REC_FEEDBACK_SLACK_WEBHOOK", "")   # Tulle Bot, preferred
FEEDBACK_SLACK_CHANNEL = os.environ.get("REC_FEEDBACK_SLACK_CHANNEL", "C07JML6NMLM")
FEEDBACK_TABLE_ID = int(os.environ.get("REC_FEEDBACK_TABLE_ID", "81"))
FOREVER_MONTHLY_CAP = int(os.environ.get("REC_FOREVER_MONTHLY_CAP", "300"))

# In-process cache of venue pricing panels (2026-10-26 speed pass; xano.cached_venue_pricing). Pricing was 3.45 s of
# the 14.65 s average opening. Keyed ONLY by what ep230/ep231 depend on (vendor + endpoint + ep230 entitlement), so
# a paid payload never reaches a free or locked user. 0 disables. Prices edited in Xano show up within this long.
# 2026-11-02: 1 h -> 12 h and 5,000 -> 12,000 entries. Measured: 74% of openings fetched uncached pricing (median
# 2.7 s of the request); all-cached requests were 3-4 s faster. The process used 0.14 GB of its 8 GB. A corrected
# price can take up to 12 h to reach the Planner (the venue page itself is always live).
PRICING_CACHE_S = max(0, int(os.environ.get("REC_PRICING_CACHE_S", str(12 * 3600)) or 0))
PRICING_CACHE_MAX = max(1, int(os.environ.get("REC_PRICING_CACHE_MAX", "12000") or 12000))
# Background warmer (pricing_warm.py): the free-tier panel of the top venues per state, at start-up and every
# PRICING_WARM_EVERY_S. REC_PRICING_WARM=0 turns it off.
PRICING_WARM = os.environ.get("REC_PRICING_WARM", "1").strip() != "0"
PRICING_WARM_PER_STATE = int(os.environ.get("REC_PRICING_WARM_PER_STATE", "40") or 40)
PRICING_WARM_PARALLEL = int(os.environ.get("REC_PRICING_WARM_PARALLEL", "4") or 4)
PRICING_WARM_EVERY_S = int(os.environ.get("REC_PRICING_WARM_EVERY_S", str(6 * 3600)) or 21600)
PRICING_WARM_DELAY_S = int(os.environ.get("REC_PRICING_WARM_DELAY_S", "20") or 20)
# Prefetch caches (2026-10-27, xano.BENCH_CACHE / CARD_CACHE): table 63 state benchmarks (rebuilt by a batch job, not
# per edit) and table-11 vendor cards for the couple's Saved list. 0 disables either one.
BENCH_CACHE_S = max(0, int(os.environ.get("REC_BENCH_CACHE_S", str(6 * 3600)) or 0))
CARD_CACHE_S = max(0, int(os.environ.get("REC_CARD_CACHE_S", "3600") or 0))
# Reuse today's opening (2026-10-27, owner OK #5; opening_reuse.py): the same couple opening the Planner again the
# same ET day with nothing that shapes the answer changed gets the stored answer (~0.5 s, no model call, no usage
# row). "0" = off (every visit generates, as before). Max age caps how old the reused cards' prices can be.
OPENING_REUSE = os.environ.get("REC_OPENING_REUSE", "1") == "1"
# Pre-search (2026-11-01 speed pass): the opening's first search_venues call is run from the profile BEFORE the
# first model call and handed to the model as a finished tool call, so the model starts on what used to be
# turn 2 (turn 1 only picked search arguments: median 1.8 s of a 10.3 s opening). REC_PRESEARCH=0 restores
# the two-turn opening.
PRESEARCH = os.environ.get("REC_PRESEARCH", "1") == "1"
# REFINE ROUTER (2026-11-07 speed pass B1): on a follow-up question a small model picks the search_venues arguments
# from the couple's words + the chat, the server runs that search, and Sonnet gets it as a finished tool call - one
# Sonnet turn instead of two (turn 1 only picked arguments: median 1.9 s of a 7.7 s answer, 11-01..11-07). The router
# may decide no search is needed; then Sonnet runs exactly as before. 0 = off (the default until the eval set agrees).
REFINE_ROUTER = os.environ.get("REC_REFINE_ROUTER", "0") == "1"
# "Next for your wedding" suggestion under answers (2026-11-07): OFF - it repeated what the couple had just asked for.
PLAN_NEXT_STEP = os.environ.get("REC_PLAN_NEXT_STEP", "0") == "1"
# 2026-11-22 (owner yes): with the flag on, plan.next_step skips the slot(s) this answer just covered (the 11-07 reason
# it was turned off: "I asked for a photographer, then it says find a photographer again").
# PACKAGE TOTALS (owner yes 2026-11-22): the Planner's all-in matches the venue card for fn56's hand-reviewed PACKAGES
#   (v29, 25 spaces): an all-inclusive package price is not topped up with food, a market ceremony or a market service
#   charge; food = extra-guest rate x guests above the included count. Also: a ceremony the PDF marks 'included' is $0
#   (it fell back to the market estimate). "0" = the pre-2026-11-22 formula exactly.
PACKAGE_TOTALS = os.environ.get("REC_PACKAGE_TOTALS", "0") == "1"
# PER-PERSON CEREMONY (2026-11-22): a ceremony fee the PDF states per guest is multiplied by the guests, as the venue page
# does (Tavern on the Green $20 a head was added once: totals $1,188-$2,119 low on 4 of 40 sampled venues). 0 = as before.
CEREMONY_PER_PERSON = os.environ.get("REC_CEREMONY_PER_PERSON", "0").strip() == "1"
# ONBOARDING (owner 2026-11-23): the new sign-up flow asks the Planner one real question; that first question is not counted
# against the free ones (once per account: only while the couple has no question on record). "0" = counted like any other.
ONBOARDING = os.environ.get("REC_ONBOARDING", "0").strip() == "1"
# FOOD MINIMUM ONLY (2026-11-22): a PDF that states a food-and-drink minimum and no per-guest price. "1" = the venue page's
# rule (count the minimum alone, said as such); "0" = as before (the state's per-guest average on top, 9% of 159 venues off
# the page at 100 guests). OWNER DECISION - ships off.
MIN_FOOD_ONLY = os.environ.get("REC_MIN_FOOD_ONLY", "0").strip() == "1"
# SIDE-BY-SIDE COMPARE (owner 2026-11-22, compare.py): 2-3 venues the couple picked, in the chat. OFF by default: the tool
# answers unknown_tool and /rec/status says compare "off". COMPARE_AB_PCT = share of accounts (sha256(salt:user_id));
# 0 = only COMPARE_USER_IDS (testers). COMPARE_VENUES_PER_DAY = distinct venues per couple per day.
COMPARE_PICK = os.environ.get("REC_COMPARE_PICK", "0").strip() == "1"
COMPARE_AB_PCT = _pct(os.environ.get("REC_COMPARE_AB_PCT", "0"))
COMPARE_AB_SALT = os.environ.get("REC_COMPARE_AB_SALT", "compare-2026-11")
COMPARE_USER_IDS = _int_set(os.environ.get("REC_COMPARE_USER_IDS", ""))
# COMPARE DECIDE (2026-11-25): the couple can mark one compared venue as their pick (table 90 rec_wedding_plan, source
# "pick"); /rec/status carries it. NAMED VENUE: a venue found by name comes back with up to two venues near it to compare
# with (names and photos only). Both need the compare arm; 0 = off.
COMPARE_DECIDE = os.environ.get("REC_COMPARE_DECIDE", "0").strip() == "1"
NAMED_VENUE = os.environ.get("REC_NAMED_VENUE", "0").strip() == "1"
# CARD FACTS: one line on a venue card, "Seats 150" (or "Seats 100, you have 120"). CARD TOTALS: members also see the
# total for their guests (owner decision pending). "0" off | "test" COMPARE_USER_IDS only | "1" everyone.
CARD_FACTS = os.environ.get("REC_CARD_FACTS", "0").strip().lower()
CARD_TOTALS = os.environ.get("REC_CARD_TOTALS", "0").strip().lower()


def on_for(flag, user_id):
    """'1' = everyone, 'test' = the compare testers, anything else = off."""
    try:
        return flag == "1" or (flag == "test" and int(user_id or 0) in COMPARE_USER_IDS)
    except (TypeError, ValueError):
        return False
COMPARE_VENUES_PER_DAY = max(3, int(os.environ.get("REC_COMPARE_VENUES_PER_DAY", "30") or 30))
# COMPARE ASKS FIRST (owner 2026-11-27: "it should ask you which venues you want to compare, then show the version we just
# developed"): for a couple in the compare arm, "compare venues" typed / the "Compare my saved venues" chip / the Tools
# compare item / the model's compare_venues tool answer with a picker (compare.picker) whose Compare button runs
# compare_picked - never the old ranked "Your venues, compared" table. ON by default (owner instruction); "0" = as before.
COMPARE_ASK = os.environ.get("REC_COMPARE_ASK", "1").strip() != "0"
# PHOTO-FIRST ASSISTANT (owner 2026-11-26, "more pictures, less wording"; photo_first.py): the answer text becomes one
# short line, each card carries icon facts (seats, setting tags held for the WHOLE venue) and, for members, one price line
# naming its source; the response also says what was understood (place, guests, date). Adds the "cost_lines" quick action.
# OFF by default: with REC_PHOTO_FIRST=0 every response is exactly as before and the tool answers unknown_tool.
PHOTO_FIRST = os.environ.get("REC_PHOTO_FIRST", "0").strip() == "1"
# STATED GUEST COUNT (2026-12-08, staging 12-07: profile 100, couple typed "under $40,000 for 120 guests", chose "Just for
# this search", and the cards still priced and labelled 100 guests, one over the $40,000): a guest count (and a maximum
# budget) the couple states in the message is used for the search filter, every card's total and label, the budget check
# and later turns of the chat (via the carried filters), instead of the saved profile's. Venues whose total at that count is
# over a stated maximum are left out of a member's results (a venue named by the couple is kept and flagged). OFF by
# default: with REC_STATED_GUESTS=0 every response is exactly as before.
STATED_GUESTS = os.environ.get("REC_STATED_GUESTS", "0").strip() == "1"
# GUEST COUNT TO THE QUICK TOOLS (2026-12-08): with REC_GUESTS_TO_TOOLS=1 (and REC_STATED_GUESTS=1, which finds the count)
# a reply carries ONE extra field, "stated_guests" (int), ONLY when the couple stated a guest count in this chat, so the
# page can open Compare and Cost at that count. OFF by default: the field is never added and nothing is stored differently.
GUESTS_TO_TOOLS = os.environ.get("REC_GUESTS_TO_TOOLS", "0").strip() == "1"
# BUDGET SHARE (2026-12-17, owner-approved after a review of the Tulle Assistant): a stated TOTAL wedding budget is not the venue
# budget. With REC_BUDGET_SHARE=1 AND REC_STATED_GUESTS=1 search_venues takes two more inputs - budget_amount and budget_covers,
# read from the couple's words BY THE MODEL - and the code does the arithmetic: a whole-wedding amount is searched at about
# half of it (a starting point, a rule of thumb, never a measured figure), a venue-plus-food amount as stated, a venue-fee
# amount as the venue-fee limit; an unclear one applies no limit and returns one question to ask. A venue's food and drink
# minimum is explained in one line when it decides the total. A keyword that is only a venue type (semi-inclusive, raw space)
# filters instead of being looked up or logged as a missing venue. Never says a budget is impossible. With either flag off
# nothing of this exists: no tool input, no prompt text, no result field - every response is exactly as before.
BUDGET_SHARE = os.environ.get("REC_BUDGET_SHARE", "0").strip() == "1"


# REC_CONTEXT_QUESTIONS (2026-12-19, default OFF): the reply ends with ONE code-added question when context is missing - which part of the
# state (state-only location), then the feel of the day (context_questions.py). Order with the unclear-budget question: budget, area, style.
CONTEXT_QUESTIONS = os.environ.get("REC_CONTEXT_QUESTIONS", "0").strip() == "1"


# REC_REPLY_REWRITES (2026-12-19, default OFF, separate from the three switches above): the after-the-fact rewriters that edit the model's reply
# (price-order fixer, card-reason blanker, state-comparison remover, neutral lead, chip neutraliser, judgement-label blanker, damaged fallback, the
# code-attached minimum note). Off: the model's text, card reasons, labels and chips pass through untouched; the checks still run and only
# record what they WOULD have changed (usage "rewrite_would_change"). Review 2 of 06166ea found these rewriters damage true content.
REPLY_REWRITES = os.environ.get("REC_REPLY_REWRITES", "0").strip() == "1"


def budget_share_on():
    """The feature is live only with BOTH flags: it reads the guest count / budget the couple states (REC_STATED_GUESTS)."""
    return bool(BUDGET_SHARE and STATED_GUESTS)


# FREE "WHAT SHOULD WE STILL BUDGET FOR?" (owner 2026-12-05, "at least answer their question, THEN throw up a paywall"): on a
# photo-first answer a free couple who asks it gets a line naming the categories not booked yet (no figure: T0-53 holds)
# above the upgrade card, instead of the upgrade line alone. Members and every other question are untouched. OFF by default.
FREE_STILL_BUDGET = os.environ.get("REC_FREE_STILL_BUDGET", "0").strip() == "1"
# PHOTO-FIRST 50/50 BY ACCOUNT (owner 2026-11-27; photo_first.arm, same shape as compare.arm): with PCT > 0 the SERVER
# decides - a page asking (?photo_first=1) gets photo-first only for an account in the 'photo_first' arm; a 'control'
# account gets exactly what a page not asking gets. PCT 0 (default) = today: a page asking gets it. Testers always in.
PHOTO_FIRST_AB_PCT = _pct(os.environ.get("REC_PHOTO_FIRST_AB_PCT", "0"))
PHOTO_FIRST_AB_SALT = os.environ.get("REC_PHOTO_FIRST_AB_SALT", "photo-first-2026-11")
PHOTO_FIRST_USER_IDS = _int_set(os.environ.get("REC_PHOTO_FIRST_USER_IDS", ""))
# COMPARE ANY CATEGORY (owner 2026-11-26): Compare and Our pick work within ANY one category (photographers with
# photographers, florists with florists...), never mixed. Needs the compare arm like the rest. 0 = venues only, as before.
COMPARE_ANY_CATEGORY = os.environ.get("REC_COMPARE_ANY_CATEGORY", "0").strip() == "1"
# COMPARE MEMORY (2026-12-08): a typed question after a Compare lost the comparison (a tester, prod 12-08: Compare ran with no
# chat, so nothing was saved, then the question started a NEW chat and answered about other venues; and even when a Compare
# IS saved the model read back only "Here are A and B side by side"). With REC_COMPARE_MEMORY=1: (1) POST /rec/tool
# compare_picked with no chat_id starts a chat, saves the two turns and returns its chat_id; (2) the model reads a compact
# block of the compared venues (vendor_ids + the widget's own figures, words only for a couple with no exact prices) and
# those ids count as venues "returned by a tool in this conversation"; (3) one prompt line keeps follow-ups on them.
# OFF by default: every response and model input is exactly as before.
COMPARE_MEMORY = os.environ.get("REC_COMPARE_MEMORY", "0").strip() == "1"
# Guard rails for the chat a Compare tap starts (QA 2026-12-08): at most this many chats per couple per UTC day are started from
# /rec/tool (past it the Compare still works, with no chat, as today); and the chat create gets a short Xano timeout so a slow
# Xano can never push a working Compare past the page's own 15-20 s limit (it falls back to today's response).
COMPARE_CHATS_PER_DAY = max(1, int(os.environ.get("REC_COMPARE_CHATS_PER_DAY", "20") or 20))
COMPARE_CHAT_TIMEOUT_S = max(1.0, float(os.environ.get("REC_COMPARE_CHAT_TIMEOUT_S", "4") or 4))
# COMPARE WHAT-IFS (2026-12-10, Des's screen-share of Compare, 12-09). With REC_COMPARE_WHATIF=1 a full-level side by side also
# carries: per venue the months its PDF ties to the peak and the lowest Saturday price (`dates`) and what a requested month /
# day means for it (`scenario`); a `what_changed` block when the page sends the previous inputs (`prev`) with a changed guest
# count, month or day; and `followups` (continuation prompts chosen only from what the two venues' data can answer). POST
# /rec/tool compare_picked accepts args.when {month, day | date} and args.prev {guests, when}. Words-level (no plan) widgets are
# unchanged. OFF by default: every response is exactly as before. The page needs its own compareWhatIf prop to draw any of it.
COMPARE_WHATIF = os.environ.get("REC_COMPARE_WHATIF", "0").strip() == "1"
# SOURCED ANSWERS (owner 2026-11-07: "I really really don't want to hallucinate, so I want very clear sources"): venue
# questions beyond price are answered from venue_details (PDF facts, vibes, description, Google reviews) and, for full
# members, the web; every answer lists its sources and a web source must be a URL the search returned this request.
SOURCED_ANSWERS = os.environ.get("REC_SOURCED_ANSWERS", "1") == "1"
# DIRECT ANSWER (2026-12-07, owner: "make sure it directly answers questions"; study in tulletogether/.claude/decisions_2026-12-07/
# assistant_usage/): appends DIRECT_ANSWER_RULES (answer in the first sentence; a stated limit or correction is a search
# edit, never a venue name; no questions back for facts already known). "0" (default) = the prompt is exactly as before.
DIRECT_ANSWER = os.environ.get("REC_DIRECT_ANSWER", "0").strip() == "1"
# DEAD-END FIXES (2026-12-08; study: tulletogether/.claude/decisions_2026-12-07/assistant_usage/): ONE flag for three fixes (dead_ends.py).
# (1) a request for the SOURCE document ("the actual pdf, not the AI summary", "where does this number come from") is answered
# with the venue's card and its Open pricing PDF control (venue named, else the vendor page's, else the last one discussed; a
# page venue id that is "undefined" counts as none); (2) "nevermind", "start over", "exclude New York City" are never sent to
# the venue-name lookup; (3) DEAD_END_RULES in the prompt: no bare refusals (what I cannot do, what I can, one next step).
# "0" (default) = prompts, tool lists and responses are exactly as before.
DEAD_END_FIXES = os.environ.get("REC_DEAD_END_FIXES", "0").strip() == "1"
# SPEED FLAGS (2026-12-07, study: tulletogether/.claude/decisions_2026-12-07/speed/plan/ASSISTANT_FINDINGS.md). All default to
# today's behaviour; each is switched on separately by a Railway variable after its own check.
# REC_CACHE_TTL=1h: the prompt-cache entry (tools + system, ~17k tokens) lives 1 hour instead of 5 minutes. Production traffic
# has a median 6-minute gap between questions, so 51-58% of questions paid a cache WRITE (+1.1 to +2.4 s, 2.5x the cost).
# Cache writes cost 2x instead of 1.25x at 1h; reads refresh the timer for free.
CACHE_TTL = os.environ.get("REC_CACHE_TTL", "").strip().lower()
# REC_PARALLEL_TOOLS=1: read-only tools the model asks for in ONE turn (e.g. six search_venues calls) run at the same time
# instead of one after another. Results, cards and their order are unchanged (agent._OrderedAppend).
PARALLEL_TOOLS = os.environ.get("REC_PARALLEL_TOOLS", "0").strip() == "1"
# REC_EAGER_STREAM=1: present_recommendations streams its arguments token by token (eager_input_streaming) so the
# answer text reaches /rec/progress as it is written, not after the whole tool input is buffered. Streaming turns only.
EAGER_STREAM = os.environ.get("REC_EAGER_STREAM", "0").strip() == "1"
# REC_HTTP_SESSION=1: Xano calls and the Claude client reuse open connections (keep-alive) instead of a new TCP+TLS
# handshake per call.
HTTP_SESSION = os.environ.get("REC_HTTP_SESSION", "0").strip() == "1"
# REC_FIRST_WORDS=1 (2026-12-12, study: tulletogether/.claude/decisions_2026-12-12/ASSISTANT_FIRST_WORDS.md): show the first words
# of an answer sooner. One switch, three effects, all on the polled-progress path only: (1) present_recommendations streams
# eagerly (same as REC_EAGER_STREAM) on streaming turns; (2) the system prompt asks the model to write `message` FIRST in that
# tool call, so text reaches /rec/progress before the cards' fields; (3) GET /rec/progress caches the login check for
# REC_FIRST_WORDS_AUTH_TTL_S seconds per (token, request id), so faster polling does not multiply Xano auth calls.
# Off (default) = every line of behaviour is unchanged. The component prop that polls faster is separate (default off too).
FIRST_WORDS = os.environ.get("REC_FIRST_WORDS", "0").strip() == "1"
try:
    FIRST_WORDS_AUTH_TTL_S = max(1.0, min(59.0, float(os.environ.get("REC_FIRST_WORDS_AUTH_TTL_S", "30"))))   # hard cap under 60 s
except ValueError:
    FIRST_WORDS_AUTH_TTL_S = 30.0
WEB_SEARCH = os.environ.get("REC_WEB_SEARCH", "0") == "1"   # OFF (owner 2026-11-07: 19 s with a search is too long); full members only when on
WEB_SEARCH_MAX_USES = int(os.environ.get("REC_WEB_SEARCH_MAX_USES", "3"))
# Per web search, added to the request cost so the spend caps see it. Our reference holds no price for the web search
# tool: this is an ASSUMED figure, to be replaced by the invoice rate.
WEB_SEARCH_USD = float(os.environ.get("REC_WEB_SEARCH_USD", "0.01"))
ROUTER_MODEL = os.environ.get("REC_ROUTER_MODEL", "claude-haiku-5-5")
OPENING_REUSE_MAX_AGE_S = max(0, int(os.environ.get("REC_OPENING_REUSE_MAX_AGE_S", str(6 * 3600)) or 0))
# Prewarm (owner 2026-11-02, "time-to-value needs to decrease a lot"): POST /rec/prewarm generates the couple's
# opening in the background (e.g. the moment onboarding finishes) into the reuse store, so the Planner page gets it
# without waiting on the model. Needs OPENING_REUSE. "0" = the endpoint answers {"status": "off"} and does nothing.
PREWARM = os.environ.get("REC_PREWARM", "1") == "1"
# At most this many prewarm model runs per couple per ET day (a page that calls it on every load can't run up cost).
PREWARM_MAX_PER_DAY = max(0, int(os.environ.get("REC_PREWARM_MAX_PER_DAY", "3") or 0))
# An opening that finds a same-inputs opening already being generated (a prewarm, or the page's double mount) waits
# this long for it before generating its own (then runs its own: a stuck prewarm costs at most this much extra).
PREWARM_JOIN_S = max(0.0, float(os.environ.get("REC_PREWARM_JOIN_S", "15") or 0))   # openings p90 7.4 s (11-02); a stuck run gives up the wait
# Railway search circuit breaker (2026-10-27, owner OK #2): after a timeout / connection error / 5xx the Planner
# skips the search-api for this many seconds and goes straight to ep119. 0 = no breaker (old behaviour).
RAILWAY_BREAKER_S = max(0, int(os.environ.get("REC_RAILWAY_BREAKER_S", "60") or 0))
# Listings-only vendor types in the assistant (owner 2026-10-26: "roll in other vendors into the planner now"):
# search_vendors (florists, hair and makeup, caterers, planners - no pricing held) + the prompt scope that offers
# them. Default ON; REC_LISTINGS_IN_CHAT=0 = the tool list and SYSTEM prompt exactly as before.
LISTINGS_IN_CHAT = os.environ.get("REC_LISTINGS_IN_CHAT", "1") == "1"
# Florists stop being listings-only (2026-11-07, item 4): table 11's flt_fl_* (tier, typical total, starting prices,
# minimum spend - from the florists' PDFs, florals work 2026-10-27) go to the Planner. FULL sees figures, LIGHT the
# tier + a rounded band, free mode nothing. 0 = florists exactly as before (no pricing).
FLORIST_PRICING = os.environ.get("REC_FLORIST_PRICING", "1").strip() not in ("0", "false", "no", "")
# WHOLE-WEDDING PROPOSAL (owner 2026-11-15, whole_wedding.py): "Plan my wedding" - the Planner proposes a venue and a
# pick or a clearly labelled estimate for every category, a total against the budget, and writes what the couple adds
# to My wedding (table 33, as "considering"). OFF by default: with REC_WHOLE_WEDDING=0 nothing below is read, no request
# is routed to it and /rec/status says whole_wedding false.
# REC_WHOLE_WEDDING_PCT = share of accounts assigned (stable per account: sha256("wholewedding:" + user_id) % 100 < pct;
#   0 = nobody, 100 = everyone). REC_WHOLE_WEDDING_USER_IDS = accounts always assigned (internal testing; arm "forced").
# REC_WHOLE_WEDDING_STEP_PCT = how far "Make it cheaper" / "Make it nicer" move the target (a product dial, not data).
WHOLE_WEDDING = os.environ.get("REC_WHOLE_WEDDING", "0").strip() == "1"
WHOLE_WEDDING_PCT = _pct(os.environ.get("REC_WHOLE_WEDDING_PCT", "0"))
WHOLE_WEDDING_USER_IDS = _int_set(os.environ.get("REC_WHOLE_WEDDING_USER_IDS", ""))
WHOLE_WEDDING_STEP_PCT = max(1, min(50, _pct(os.environ.get("REC_WHOLE_WEDDING_STEP_PCT", "15")) or 15))
# Catering / hair & makeup / planner prices in "Plan my wedding" from the vendors' own PDFs (owner 2026-11-18;
# service_prices.py, Xano tables 92/93 via GET pdfdata/vendor_prices). OFF by default: with REC_WW_SERVICE_PRICES=0
# those rows stay a listing + Tulle's budget-split estimate, exactly as before. REC_VENDOR_PRICES_SECRET = the
# endpoint's read-only secret (never the pdfdata write secret); unset = off.
WW_SERVICE_PRICES = os.environ.get("REC_WW_SERVICE_PRICES", "0").strip() == "1"
VENDOR_PRICES_SECRET = os.environ.get("REC_VENDOR_PRICES_SECRET", "").strip()
VENDOR_PRICES_URL = API_SEARCH_GROUP + "/pdfdata/vendor_prices"

# PICK UP WHERE YOU LEFT OFF (owner goal 2026-12-08, pickup.py): GET /rec/pickup returns what the Assistant is working
# from (the member's own place, guests, budget, saved venues, last chat), no model call. OFF by default: with
# REC_PICKUP=0 the route answers 404 and nothing else changes.
PICKUP = os.environ.get("REC_PICKUP", "0").strip() == "1"

# NEUTRAL PRICE WORDING (2026-12-08, owner rule: price is never framed as good or bad). A venue answer said "This sits at the
# expensive end for New York" (Xano's pricing-panel band sentence, passed through) and "(955% of your budget)" (estimate.label).
# 1 = the band sentence is rebuilt from its own numbers ("above the typical New York range ($221 to $661 a guest ...)") and a
# total far above the budget is stated as "about 9.6 times your budget of $X" instead of a giant percentage. 0 = as before.
NEUTRAL_PRICE_WORDING = os.environ.get("REC_NEUTRAL_PRICE_WORDING", "0").strip() == "1"
# GAP FIXES (2026-12-09, decisions_2026-12-09/today/ASSISTANT_WORK.md). Each OFF by default = exactly as before.
# KIND GUARD: a vendor-type word alone ("videographer in philadelphia") is a search, not a name; a typed venue-type word
#   ("sapphire estate") the matched vendor's name lacks is not a match (it was answered with two entertainers).
GAP_KIND_GUARD = os.environ.get("REC_GAP_KIND_GUARD", "0").strip() == "1"
# DC: "Washington" / "DMV" with Washington DC, Maryland or Virginia in the couple's states is Washington DC (the geocoder
#   dropped it, then centred the search on Washington, Virginia, population 128).
GAP_GEO_DC = os.environ.get("REC_GAP_GEO_DC", "0").strip() == "1"


# REC_CORE_V2 (2026-12-10, default off = today's behaviour exactly): the Assistant's core behaviour in the owner's order - answer
# what was asked (Tulle data, else marked general knowledge), a card or comparison only when the data supports it, ONE next step
# chosen by the server (core_v2.py) and worded by the model. Replaces OPEN_ENDED / DIRECT_ANSWER while on.
CORE_V2 = os.environ.get("REC_CORE_V2", "0").strip() == "1"
# REC_SUPPORT_CONTACT (2026-12-12): how a couple reaches the Tulle team, as the AI Assistant words it ("You can also reach the Tulle team through <this>").
# Empty = exactly "Contact Us" (owner decision 2026-12-12). The thumbs-down box is never named as a contact route (it is one-way feedback). Set an
# email or a link here to override.
SUPPORT_CONTACT = os.environ.get("REC_SUPPORT_CONTACT", "").strip()

# Free Assistant questions for accounts without Forever (owner 2026-12-27), free_trial.py. 0 = off (the default).
ASSISTANT_FREE_QUESTIONS = int(os.environ.get("REC_ASSISTANT_FREE_QUESTIONS", "0") or 0)
ASSISTANT_FREE_QUESTIONS_PCT = int(os.environ.get("REC_ASSISTANT_FREE_QUESTIONS_PCT", "50") or 0)   # share of accounts, by id hash
# Listed test accounts (comma-separated user ids): they get 3 free questions while the switch above is 0, forced into the
# test half and labelled "preview" so reports leave them out. Empty (the default) = nobody. Never list a vendor account.
ASSISTANT_FREE_PREVIEW_IDS = _int_set(os.environ.get("REC_ASSISTANT_FREE_PREVIEW_IDS", ""))
# RESERVED, not wired: "real prices" in free answers waits for the owner's ruling (it also needs a Xano change).
ASSISTANT_FREE_REAL_PRICES = os.environ.get("REC_ASSISTANT_FREE_REAL_PRICES", "0") == "1"
