"""
extract_core.py — Tulle PDF Extraction Core
--------------------------------------------
Extraction logic shared by the dashboard and CLI.
All config comes from environment variables — no hardcoded keys or file paths.

Required env vars:
    ANTHROPIC_API_KEY
    GOOGLE_SERVICE_ACCOUNT_JSON   (full JSON string of service account key)
    XANO_SUMMARY_ENDPOINT
    XANO_PRICING_ENDPOINT
    XANO_GET_ENDPOINT
"""

import re
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import collections
import base64
import time
import random
import requests
import anthropic
from datetime import datetime, timezone
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
import io

import reader_fixes  # TULLE_READER_FIXES (default off): deterministic post-processing
import reader_r3  # TULLE_READER_VERIFY / _ROOMS_PLUS (default off)
import reader_r2  # TULLE_READER_EXTRAS_SEPARATE / _QUOTES / _IMAGE_WRAP (default off)

# Job progress tracking helper
def _post_extraction_progress(job_type: str = "extraction", current_pdf: str = "", ok: int = 0,
                              failed: int = 0, pending: int = 0, total: int = 0,
                              start_row: int = 0, end_row: int = 0, pdf_ids: list = None,
                              vendor_ids: list = None) -> dict:
    """
    Post extraction progress to the job status endpoint.
    Returns the result summary dict for dashboard display.
    Called periodically from the extraction loop to show live progress.
    """
    result_summary = {
        "current_pdf": current_pdf,
        "ok": ok,
        "failed": failed,
        "pending": pending,
        "total": total,
        "start_row": start_row,
        "end_row": end_row,
        "pdf_count": len(pdf_ids) if pdf_ids else 0,
        "vendor_sample": pdf_ids[:3] if pdf_ids else [],  # First 3 PDFs in job
        "vendor_ids": vendor_ids[:5] if vendor_ids else [],  # First 5 vendors
    }
    return result_summary

MONTHS = ["January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December"]
DAYS   = ["Weekday", "Everyday", "Friday", "Saturday", "Sunday"]

# ── VENDOR CATEGORIES ─────────────────────────────────────────────────────────
# Values as they appear in table 11's Category column (exact spelling matters:
# it is "Photography" and "Entertainment", NOT "Photographer"/"DJ"/"Band").
# Anything not listed here is skipped before download — see _resolve_category.
# DJ vs Band is NOT a category: table 11 keeps that split in Type_of_Entertainment,
# and it surfaces as the Service_Type facet instead. That avoids migrating 195
# vendor rows and correctly handles vendors who are genuinely both.
CAT_VENUE         = "Venue"
CAT_PHOTOGRAPHY   = "Photography"
CAT_ENTERTAINMENT = "Entertainment"
SUPPORTED_CATEGORIES = (CAT_VENUE, CAT_PHOTOGRAPHY, CAT_ENTERTAINMENT)
# Flowers is NOT in SUPPORTED_CATEGORIES on purpose: florist PDFs must never take the
# venue merged path (__m) or the P/E package path (__k), both of which write table 36.
# They are extracted only by the separate florals job (extract_extras.py, pass tag __f),
# which writes floral_quotes / floral_items. Same for the venue facts job (__v).
CAT_FLOWERS       = "Flowers"
EXTRA_JOBS        = ("florals", "facts")

# Statuses that `rerun_failed` re-picks up. 'skipped_non_venue' is included as of
# 2026-07-27: ~484 Photography/Entertainment PDFs were parked under that status by
# the old venue-only gate and are now in scope. 'skipped_unsupported_category' is
# deliberately NOT here — those really are out of scope (Flowers, Beauty, ...).
RERUNNABLE_STATUSES = ('failed', 'batch_submitted', 'skipped_non_venue')

# ── CONTROLLED VOCABULARIES (non-venue) ───────────────────────────────────────
# These are enforced IN CODE after parsing, not just described in the prompt —
# see _normalize_vocab / _normalize_multi. The venue vocabularies (venue_type,
# venue_offering, venue_attributes, category) have never had a code-level guard,
# so any hallucinated string lands straight in Xano and then in a WeWeb filter
# dropdown. Don't repeat that for the new categories.

# PHOTOGRAPHY ONLY as of 2026-07-30. Derived in code from Hours_Included so the model
# never picks the bucket itself. Entertainment leaves Coverage_Band empty — coverage-time
# filtering was dropped for that category (product decision, not a data problem).
# Buckets changed: the old set was ["Up to 6 hours", "8 hours", "10+ hours",
# "Full day / Unlimited"], which had a dead zone (6 < h < 7 fell into "Up to 6 hours")
# and a literal "8 hours" bucket that actually held everything from 7 to 10.
PHOTO_HOUR_BANDS = ["6 Hours or Less", "7-10 Hours", "11+ Hours"]

# Photography package kind. Orthogonal to hours — an elopement package can be 4 hours —
# so this stays its own column, and Timing_List (below) is what merges the two for the UI.
PHOTO_PACKAGE_TYPES = ["Wedding Day", "Engagement", "Elopement", "Other"]

# The subset of PHOTO_PACKAGE_TYPES that also appears in the WeWeb "Package Timing" panel
# alongside the hour bands, and therefore gets copied into Timing_List. "Wedding Day" and
# "Other" are deliberately excluded: the panel offers no such checkbox, so tagging them
# would inflate the ep119 facet tally with options the UI can never present.
# Added 2026-08-02 — before this, Engagement/Elopement were bound to the same WeWeb
# variable as the hour bands but only ever existed in Package_Type, so both checkboxes
# filtered a column that structurally could not contain them and always returned zero.
_TIMING_PACKAGE_TYPES = ("Engagement", "Elopement")

# What a photography package includes, or offers for a fee. One vocabulary, two slots:
# included_services (in the price) and addon_services (costs extra). The UI panel is
# labelled "also offers (for a fee)" and matches either.
# Changed 2026-07-30: dropped "Travel Included", added "Content Creation".
PHOTO_OFFERS = [
    "Second Shooter", "Engagement Session", "Album", "Prints",
    "Full Gallery Rights", "Videography", "Drone", "Rehearsal Dinner",
    "Content Creation",
]

# Act style. Collapsed 2026-07-30 from 7 values to 5: the four "Band - N piece" buckets
# became a single "Live Band" (performer count already lives in Team_Size, so nothing is
# lost), "Soloist" was renamed "Solo Performer", and "Other Entertainment" was added for
# acts that are not musicians — photo-booth-only vendors, caricaturists, dancers.
ENT_SERVICE_TYPES = [
    "DJ", "Solo Performer", "Ensemble", "Live Band", "Other Entertainment",
]

# Narrowed 2026-07-30 from 13 values to 5. Dropped: MC / Host, Ceremony Musicians,
# Cocktail Hour Set, DJ Between Sets, Uplighting, Dance Floor Lighting, Travel Included,
# Vendor Meals Required. "Special Effects" replaces the old "Cold Sparks / FX".
ENT_INCLUSIONS = [
    "Ceremony Sound", "Photo Booth", "Monogram / Projection",
    "Sound & Lighting Provided", "Special Effects",
]

SERVICE_TYPES_BY_CATEGORY = {
    # Photography no longer has a service_type at all — the style facet was dropped
    # (17% fill, ~8% vendor coverage, and the model was inferring it from vendor names).
    CAT_ENTERTAINMENT: ENT_SERVICE_TYPES,
}
INCLUSIONS_BY_CATEGORY = {
    CAT_PHOTOGRAPHY:   PHOTO_OFFERS,
    CAT_ENTERTAINMENT: ENT_INCLUSIONS,
}

# Claude Sonnet 4 pricing (per token)
_COST_INPUT       = 3.00  / 1_000_000
_COST_OUTPUT      = 15.00 / 1_000_000
_COST_CACHE_WRITE = 3.75  / 1_000_000
_COST_CACHE_READ  = 0.30  / 1_000_000
# Anthropic Batch API bills at 50% of the sequential rate.
_BATCH_DISCOUNT   = 0.5


class CreditExhausted(Exception):
    """Raised when Anthropic reports the credit balance is too low. Signals the
    run to HALT immediately rather than marking every remaining PDF 'failed'
    (which is what torched the 2026-06-04 run — ~761 false failures)."""
    pass


# Substrings that mark a transient API error worth retrying with backoff.
_TRANSIENT_HINTS = (
    "overloaded", "rate_limit", "rate limit", "429", "529", "500", "502", "503",
    "timeout", "timed out", "connection", "temporarily", "getaddrinfo",
    "unable to find the server", "service unavailable",
)


def _slack_alert(text):
    """Best-effort Slack post (run-level alerts like credit-halt). Never raises.
    Uses SLACK_WEBHOOK_URL / slack_webhook_url env var if present; else no-ops."""
    url = os.environ.get("SLACK_WEBHOOK_URL") or os.environ.get("slack_webhook_url") or ""
    if not url:
        return
    try:
        requests.post(url, json={"text": text}, timeout=10)
    except Exception:
        pass


# ── PROMPTS ───────────────────────────────────────────────────────────────────

SUMMARY_PROMPT = """You are an expert at extracting wedding venue pricing data from PDF brochures. Extract exactly the fields listed below and return ONLY a valid JSON object. No markdown, no explanation, just the JSON.

EXTRACTION RULES:

VENDOR TYPE — determine this FIRST, before extracting any other field:
- "venue": the business rents PHYSICAL EVENT SPACE the couple occupies for their wedding (mansion, hotel, restaurant private room, garden, museum, ballroom, barn, vineyard, club, catering hall, estate, etc.). The pricing in the PDF is for renting a space and/or hosting an event there (room fees, F&B minimums, per-person dinner pricing, seasonal Saturday rates, capacity-based pricing).
- "non-venue": the business provides a SERVICE OR PRODUCT, not space. Categories include: planner, photographer, videographer, florist, DJ, band, musician, caterer (mobile/off-site), baker, stationery, transportation, hair/makeup, officiant, rentals, lighting, calligraphy, etc. The pricing is for service packages, hourly rates, package tiers, or per-product fees — NOT room rental or per-person dinner.

Boundary rules:
- Hotels and restaurants that rent rooms/private dining for weddings → "venue".
- A catering company that operates only off-site (no venue space of its own) → "non-venue".
- An all-inclusive estate or planning service tied to a specific physical property → "venue".
- A wedding planner with no physical venue → "non-venue".
- If the PDF shows package tiers like "Day-Of Coordination $2,800" or "Full Planning $8,500" with NO room rental fees and NO F&B minimums → "non-venue" (planner).

IF "non-venue": return ONLY this JSON and STOP. Do NOT extract any other fields:
{"vendor_type":{"value":"non-venue","confidence":"high"},"non_venue_category":{"value":"<one-word category like planner/photographer/florist/dj/band/caterer/baker/stationery/transportation/hair-makeup/officiant/rentals/other>","confidence":"high"}}

IF "venue": include "vendor_type":{"value":"venue","confidence":"high"} at the top of the response and continue with ALL the rules and fields below.

PRICING YEAR:
- Search the entire document — title, header, footer, copyright line,
  any pricing list heading — for the year the pricing applies to.
- Also look for phrases like "2026 Pricing", "Effective January 2027",
  copyright years, or date stamps.
- Return just the 4-digit integer e.g. 2027. If not found, return "".

VENUE TYPE — assign exactly one:
  "Dedicated Event Venue" — Fallback only. Use ONLY if no other type fits.
  "Hotel / Resort" — Lodging-first: guest rooms, accommodations, or spa.
  "Restaurant / Bar" — Food-first. Dining is the core offering.
  "Estate / Mansion" — Residential-style or mansion property.
  "Performing Arts Venue" — Stage, audience seating, productions.
  "Museum / Gallery" — Exhibition-based.
  "Zoo / Aquarium" — Animals or marine exhibits are a core feature.
  "Garden / Botanical Garden" — Plant-focused institution.
  "Barn / Ranch" — Barn as primary structure or ranch/agricultural setting.
  "Winery / Brewery / Distillery" — Beverage production is core identity.
  "Country Club / Private Club" — Membership-based.
  "University / College" — Academic institution or on campus.
  "Religious" — Place of worship.
  "Civic / Public" — Publicly owned or government-operated.

PRICING MODEL — determine this first, it affects which fields apply:
  ROOM RENTAL MODEL: Venue charges a separate room/space rental fee.
  F&B MINIMUM MODEL: No separate room rental. Revenue from food &
    beverage minimum spend only.
  HYBRID: Both a venue fee AND a F&B minimum exist.
  If F&B MINIMUM MODEL with no room rental: set venue_fee_high_sat
    and venue_fee_low_sat to "" — do NOT leave them blank.

NUMERIC FIELD RULES — CRITICAL:
All dollar amounts, percentages, guest counts, and years must be
returned as plain numbers only. No exceptions.
- No $ signs, commas, % signs, currency symbols (€ £), or text
- 55000 not $55,000 — 24.5 not 24.5% — 2027 not "2027 pricing year"
- For ranges like "$2,500–$5,000": return the higher value for peak,
  lower for off-peak
- If a numeric field is not present anywhere in the document: return ""
- Never return "Not listed", "N/A", or any text for a numeric field

PRICING FIELDS:
Search the ENTIRE document for each value — it may appear in a table,
list, header, footnote, image caption, or inline sentence. Do not
assume a grid layout exists.

- Admin/Service Fee %: Look everywhere including fine print, footnotes,
  bottom of pages. May appear as "administrative fee", "service charge",
  or "gratuity". Return the NUMBER ONLY e.g. 22 or 24.5. Return "" if
  not found.

- Ceremony Fee: Dollar amount for a ceremony add-on. Search the full
  document. Return NUMBER ONLY e.g. 4000. Return "" if not found.

- Ceremony Fee Type: "Flat rate" or "Per person". Return "" if no
  ceremony fee.

- Venue Space: Named room/space. Multiple spaces separated by |

- Max Capacity Seated: Maximum seated dinner guests for the largest
  space. Return INTEGER ONLY e.g. 230. Look for "seated", "banquet",
  or "dinner" capacity. Return "" if not found.

- Venue Fee Highest Saturday: The highest Saturday room rental fee
  in the document. Search everywhere — tables, prose, headers.
  "Highest" means the most expensive Saturday season or time of year.
  If only one fee exists, use it for both highest and lowest.
  Return NUMBER ONLY e.g. 12000. Return "" if venue uses F&B model only.

- Venue Fee Lowest Saturday: The lowest Saturday room rental fee.
  Return NUMBER ONLY. Return "" if no seasonal variation or F&B model.

- F&B Min Highest Saturday: The highest Saturday food & beverage
  minimum in the document. Search everywhere. Return NUMBER ONLY
  e.g. 55000. Return "" if no F&B minimum exists.

- F&B Min Lowest Saturday: The lowest Saturday F&B minimum.
  Return NUMBER ONLY. Return "" if no F&B minimum or no variation.

- Guest Min Highest Saturday: Minimum guest count required for the
  highest Saturday pricing. Return INTEGER ONLY. Return "" if not
  specified.

- Guest Min Lowest Saturday: Minimum guest count for lowest Saturday
  pricing. Return INTEGER ONLY. Return "" if not specified.

- Per Person F&B Highest Saturday: Combined food + bar per person
  cost for the highest Saturday season. Return NUMBER ONLY e.g. 225.
  Return "" if not applicable.

- Per Person F&B Lowest Saturday: Per person F&B for lowest Saturday.
  Return NUMBER ONLY. Return "" if not applicable.

- Months Highest Pricing: Which months correspond to the HIGHEST
  Saturday pricing.
  * If only one pricing tier: list all 12 months individually.
  * If document labels low season but not high: infer high = remaining
    months.
  * If document labels high season explicitly: use those months.
  * Always list each month individually, comma-separated e.g.
    "April, May, June, September, October, November"
  * NEVER use ranges like "April to November". NEVER return "".

- Months Lowest Pricing: Months for the LOWEST Saturday pricing tier.
  * Return "" if only one pricing tier exists.
  * List each month individually, comma-separated. No ranges.

- F&B Spend Min Type: describes THE NUMBER YOU PUT IN "F&B Min Highest
  Saturday" — not how the venue quotes its menu. Two values only:
  * "Per Person Min" — the minimum is itself a per-head rate, i.e. it
    gets multiplied by the guest count.
  * "Overall Min Spend" — the minimum is one whole-wedding total.
  A per-person MENU PRICE combined with a guest minimum is an
  "Overall Min Spend". "$240pp with a 100 guest minimum" means the
  binding floor is 240 x 100 = 24,000 TOTAL, so F&B Min = 24000 and
  the type is "Overall Min Spend" — the 240 belongs in Per Person F&B.
  Typing that as "Per Person Min" makes downstream math multiply the
  24,000 by the guest count a second time.
  Sanity check before answering: if your F&B Min divided by your
  Per Person F&B is roughly the guest minimum, it is an Overall Min
  Spend. A genuine "Per Person Min" is a small number — a per-head
  figure, rarely above a few hundred dollars.
  Return "" if no F&B minimum applies.

- Base Menu Per Person: The lowest-tier plated/buffet food package
  per person. Return NUMBER ONLY. Return "" if venue uses overall
  min-spend model or no per-person menu pricing exists.

- Base Bar Per Person: Standard/premium open bar with spirits per
  person. Return NUMBER ONLY. Return "" if no per-person bar package.

- Additional_Fees: Short labels for MANDATORY fees only (fees the
  client MUST pay regardless of choices), semicolon-separated.
  ALWAYS populate this field if mandatory fees exist — even if those
  fees are also captured as numeric values in admin_fee_pct or other
  fields above. This field provides human-readable display labels
  (e.g. 'Administrative Fee; Sales Tax; Security Fee'), not numeric
  amounts. Common examples: administrative fees, service charges,
  gratuity, state tax, mandatory valet, required security. If truly
  no mandatory fees exist anywhere in the document, return empty string.

- Additional_Fees_Description: Full descriptions, semicolon-separated,
  matching order of Additional_Fees.

- Outside Ceremony Space: "yes" if the PDF describes a named bookable
  outdoor area (garden, terrace, lawn, rooftop, beach, courtyard, patio,
  veranda, pergola, etc.) that supports a wedding ceremony — either
  explicitly priced as a ceremony space or explicitly mentioned as
  available for ceremonies.
  "no" if the PDF says ceremonies are indoor-only or makes clear that no
  outdoor space exists at the property.
  "" (empty string) if the PDF does not address outdoor ceremony space
  at all.
  Lowercase only — return exactly "yes", "no", or "".

- Contact Information: The VENUE BUSINESS's own official email address that a
  couple would use to inquire about booking an event (typically an events,
  sales, catering, or info inbox on the venue's OWN company domain, e.g.
  events@thevenuename.com).
  CRITICAL — this is a couples-facing contact, so be extremely conservative:
  * Return an email ONLY if it clearly belongs to the venue itself, on the
    venue's own business/company domain.
  * NEVER return a personal or free-provider email. If the only email in the
    PDF is on a consumer provider — gmail, googlemail, yahoo (any country),
    hotmail/outlook/live/msn, aol, icloud/me/mac, proton/protonmail/pm.me,
    gmx, mail.com, yandex, or any ISP domain (comcast, verizon, att,
    sbcglobal, cox, btinternet, orange.fr, etc.) — return "". A personal
    address is worse than no address.
  * NEVER return an email belonging to a couple/client, a testimonial, a
    photographer/designer credit, or any third-party / preferred vendor —
    only the venue's own inquiry contact.
  * If several venue emails exist, prefer a general events/sales/info inbox
    over a specific person's address.
  * Lowercase the address. Return "" if no suitable venue business email is
    found anywhere in the document.

- Confidentiality / Sharing Restrictions: Scan the ENTIRE document — cover,
  headers, footers, fine print, watermarks, and back matter — for any language
  indicating the PDF is confidential or not meant to be shared publicly.
  Triggers include: "confidential", "proprietary and confidential",
  "do not distribute", "not for distribution", "not for public release",
  "for internal use only", "private and confidential", "do not reproduce/share",
  an explicit NDA / non-disclosure reference, or a stated prohibition on sharing
  pricing with third parties.
  * If ANY such language exists: set confidentiality_risk to "yes" and copy the
    exact triggering phrase (verbatim, trimmed to ~200 chars) into
    confidentiality_evidence.
  * If NONE exists: set confidentiality_risk to "no" and
    confidentiality_evidence to "".
  * A generic copyright line alone (e.g. "© 2026 Venue Name") is NOT a
    confidentiality restriction — do not flag on copyright by itself.
  * Lowercase exactly "yes" or "no" for confidentiality_risk.

- MULTIPLE SPACES: Before returning, count every distinct bookable event
  space in this document. A bookable space is any named room, hall,
  garden, terrace, or area that can be reserved independently and has
  its own pricing listed.
  * If exactly 1 bookable space exists: return a single JSON object.
  * If 2 or more bookable spaces exist: you MUST return a JSON array
    with one entry per space. Returning a single object when multiple
    spaces exist is an error — each space is a separate bookable unit
    with its own pricing and must have its own entry in the array.
  * Never consolidate multiple spaces into one by picking the largest
    or most prominent space.
  * Each entry gets its own Venue_Space_Name, capacity, venue fees,
    and F&B mins specific to that space.
  * Duplicate all shared fields (admin_fee_pct, ceremony_fee,
    additional_fees, pricing_year, venue_type, contact_information)
    across every entry.

- NEVER leave any field blank. Numeric fields get "" if absent.
  Text fields get "" if absent.

Return this JSON for VENUES (or array of these for multiple spaces). For non-venues, return only the 2-field short-circuit shape described above.
{"vendor_type":{"value":"venue","confidence":"high"},"venue_name":{"value":"","confidence":"high"},"pricing_year":{"value":"","confidence":"high"},"venue_type":{"value":"","confidence":"high"},"admin_fee_pct":{"value":"","confidence":"high"},"ceremony_fee":{"value":"","confidence":"high"},"ceremony_fee_type":{"value":"","confidence":"high"},"venue_space":{"value":"","confidence":"high"},"max_capacity_seated":{"value":"","confidence":"high"},"venue_fee_high_sat":{"value":"","confidence":"high"},"fb_min_high_sat":{"value":"","confidence":"high"},"guest_min_high_sat":{"value":"","confidence":"high"},"per_person_fb_high_sat":{"value":"","confidence":"high"},"months_highest_pricing":{"value":"","confidence":"high"},"venue_fee_low_sat":{"value":"","confidence":"high"},"fb_min_low_sat":{"value":"","confidence":"high"},"guest_min_low_sat":{"value":"","confidence":"high"},"per_person_fb_low_sat":{"value":"","confidence":"high"},"months_lowest_pricing":{"value":"","confidence":"high"},"fb_spend_min_type":{"value":"","confidence":"high"},"base_menu_per_person":{"value":"","confidence":"high"},"base_bar_per_person":{"value":"","confidence":"high"},"additional_fees":{"value":"","confidence":"high"},"additional_fees_description":{"value":"","confidence":"high"},"outside_ceremony_space":{"value":"","confidence":"high"},"contact_information":{"value":"","confidence":"high"},"confidentiality_risk":{"value":"no","confidence":"high"},"confidentiality_evidence":{"value":"","confidence":"high"}}"""

STRUCTURE_PROMPT = """You are reading a wedding venue PDF brochure. Your ONLY job is to map out the pricing grid structure — do not extract any dollar amounts.

Find every pricing table in the document and return ONLY a valid JSON object. No markdown, no explanation, just the JSON.

For each distinct bookable space identify:
1. Exact space name
2. Every season/date column in the pricing table, IN EXACT LEFT-TO-RIGHT ORDER as they appear on the page
3. Which months each column covers
4. Which days of the week have rows (Friday, Saturday, Sunday, Weekday)
5. What row types exist — e.g. "Room Rental", "F&B Minimum", "Per Person F&B"

Return this exact structure:
{
  "spaces": [
    {
      "name": "exact space name",
      "capacity": "max seated guests",
      "pricing_row_types": ["Room Rental", "F&B Minimum"],
      "days": ["Friday", "Saturday", "Sunday"],
      "season_columns": [
        {"column_index": 1, "label": "exact label from PDF", "months": ["July", "August"]},
        {"column_index": 2, "label": "exact label from PDF", "months": ["May", "June", "September", "October"]}
      ]
    }
  ]
}

CRITICAL: column_index must reflect the true left-to-right visual order of columns as printed in the PDF."""

PRICING_PROMPT = """You are an expert at extracting wedding venue pricing data from PDF brochures.

You have been given a JSON structure map describing every pricing table in this document. Extract all dollar values following the structure map exactly. Return ONLY a valid JSON array. No markdown, no explanation, just the JSON array.

EXTRACTION METHOD:
PASS 1 — VENUE FEES: For each space → each season column → each day: record Venue_Fee. Complete ALL before Pass 2.
PASS 2 — F&B MINIMUMS: Same order. Record FB_Min. Do not mix with Pass 1.
PASS 3 — PER PERSON (if present): Same order.

After all passes, combine into one row per space + day + month. Expand season groups into individual months.

MULTI-YEAR PRICING RULE: If multiple years shown for same months, extract ONLY the most future/recent year.

OUTPUT FIELD RULES:
- Day_of_Week: exactly one of "Weekday", "Friday", "Saturday", "Sunday"
- Month: full month name e.g. "January"
- Meal_Type: "Dinner" unless explicitly stated. Ignore breakfast.
- Venue_Fee / FB_Min / Per_Person_FB: "Not listed" if absent.
- Venue_Fee_Type: "Flat" or "Per Person"
- FB_Min_Type: describes the number in FB_Min, not how the menu is quoted.
  "Per Person Min" = the minimum is a per-head rate (multiplied by guests).
  "Overall Min Spend" = the minimum is one whole-wedding total.
  A per-person menu price plus a guest minimum is an Overall Min Spend:
  "$240pp, 100 guest minimum" -> FB_Min 24000, "Overall Min Spend",
  Per_Person_FB 240. If FB_Min / Per_Person_FB is about the guest minimum,
  it is an Overall Min Spend.
- Admin_Fee_Pct / Tax_Pct / Service_Fee_Pct: number only. "Not listed" if absent.
- All repeated fields (fees, ceremony, admin): same value on every row.
- Use "Not listed" for any absent value.

Return array with these exact keys:
[{"Venue_Space_Name":"","Max_Capacity_Seated":"","Day_of_Week":"","Month":"","Meal_Type":"","Guest_Min":"","Guest_Max":"","Venue_Fee":"","Venue_Fee_Type":"","FB_Min":"","FB_Min_Type":"","Per_Person_FB":"","Base_Menu_Per_Person":"","Base_Bar_Per_Person":"","Ceremony_Fee":"","Ceremony_Fee_Type":"","Admin_Fee_Pct":"","Tax_Pct":"","Service_Fee_Pct":"","Additional_Fees":"","Additional_Fees_Description":"","Notes":""}]"""

PRICING_PROMPT_DIRECT = """You are an expert at extracting wedding venue pricing data from PDF brochures.

No structure map has been provided. Find ALL core pricing data in this document and return ONLY a valid JSON array. No markdown, no explanation, just the JSON array.

THE ONLY REASON TO CREATE A NEW ROW:
A new row is created ONLY when at least one of these four dimensions
differs from an existing row:
  1. Venue Space (which room/area)
  2. Day of Week
  3. Month / Season
  4. Meal Type (Dinner / Lunch / Brunch)

If the only thing that differs between two items is the Notes field,
they are NOT separate rows — they are the same row. Do not create
duplicate rows that share the same Space + Day + Month + Meal Type.

A SINGLE-SPACE VENUE with no seasonal variation and no day-of-week
variation should produce AT MOST 3-5 rows (one per named package
tier if tiered packages exist, otherwise just 1 row). If you are
producing 10+ rows for a single space, you are extracting menu
items — stop and reconsider.

WHAT COUNTS AS A ROW:
✓ A named wedding package at a specific price point (e.g. Sprouting
  Love Package at $450/pp = 1 row)
✓ A room rental fee that varies by day (Saturday vs Friday = 2 rows)
✓ A room rental fee that varies by season (peak vs off-peak = 2 rows)
✓ A F&B minimum that varies by day or month
✓ A per-person price that varies by guest count tier

WHAT DOES NOT COUNT AS A ROW — ignore these entirely:
✗ Menu upgrades (lobster upgrade, premium entrée selection)
✗ Add-on food stations (taco bar, flatbread, gyro bar, bao-bun bar)
✗ Late night stations or snacks (sliders, NY stop, cookie shop)
✗ Bar add-ons or extra bar hours (wine & beer bar, kids bar)
✗ Display items or décor add-ons
✗ Staffing fees (chef attendant, bartender fee)
✗ Anything described as "additional", "optional", "upgrade", or
  "enhancement"
✗ Any item where the only unique information would go in Notes

FIELDS TO EXTRACT per row:
- Venue_Space_Name: exact name of the bookable space
- Max_Capacity_Seated: max seated guests for this space
- Day_of_Week: exactly one of "Weekday", "Friday", "Saturday",
  "Sunday", "Everyday". Use "Everyday" if the PDF does not specify
  a particular day or the price applies to all days equally.
- Month: full month name e.g. "January", or "All" only if pricing
  truly does not vary by month at all
- Meal_Type: "Dinner" unless explicitly stated otherwise
- Guest_Min / Guest_Max: minimum and maximum guest counts if specified
- Venue_Fee: room rental fee if applicable
- Venue_Fee_Type: "Flat" or "Per Person"
- FB_Min: food & beverage minimum spend if applicable
- FB_Min_Type: describes the number in FB_Min, not how the menu is quoted.
  "Per Person Min" = the minimum is a per-head rate (multiplied by guests).
  "Overall Min Spend" = the minimum is one whole-wedding total.
  A per-person menu price plus a guest minimum is an Overall Min Spend:
  "$240pp, 100 guest minimum" -> FB_Min 24000, "Overall Min Spend",
  Per_Person_FB 240. If FB_Min / Per_Person_FB is about the guest minimum,
  it is an Overall Min Spend.
- Per_Person_FB: combined per-person food + bar cost if applicable
- Base_Menu_Per_Person: lowest-tier food package per person
- Base_Bar_Per_Person: standard open bar per person
- Ceremony_Fee: ceremony add-on fee
- Ceremony_Fee_Type: "Flat" or "Per person"
- Admin_Fee_Pct: administrative/service fee percentage (number only)
- Tax_Pct: tax percentage (number only)
- Service_Fee_Pct: service charge percentage (number only)
- Additional_Fees: mandatory fee labels, semicolon-separated
- Additional_Fees_Description: full descriptions, semicolon-separated
- Notes: brief note about what this package/tier includes

Return array with these exact keys:
[{"Venue_Space_Name":"","Max_Capacity_Seated":"","Day_of_Week":"","Month":"","Meal_Type":"","Guest_Min":"","Guest_Max":"","Venue_Fee":"","Venue_Fee_Type":"","FB_Min":"","FB_Min_Type":"","Per_Person_FB":"","Base_Menu_Per_Person":"","Base_Bar_Per_Person":"","Ceremony_Fee":"","Ceremony_Fee_Type":"","Admin_Fee_Pct":"","Tax_Pct":"","Service_Fee_Pct":"","Additional_Fees":"","Additional_Fees_Description":"","Notes":""}]"""

CLASSIFICATION_PROMPT = """You are classifying a wedding venue PDF brochure. Assign exactly one Venue Offering, one or more Venue Attributes, one Category, a brief Description, and any Preferred Vendors listed. Return ONLY a valid JSON object. No markdown, no explanation, just the JSON.

VENUE OFFERING — assign exactly one. This field is used as the proxy for "outside catering allowed" on the consumer front-end, so the test below MUST be applied rigorously.
"Raw Space" — venue provides just space, zero included services. Negative test: if the venue includes ANY of tables, chairs, bar, catering, then it is NOT Raw Space.
"Semi-Inclusive" — some services included AND the couple CAN bring outside catering or outside vendors (possibly subject to a fee, an approved-vendor / preferred-vendor list, or a licensed-caterer requirement). DEFAULT when the PDF allows outside vendors OR is silent on whether outside catering is permitted.
"All-Inclusive" — all food and beverage MUST go through the venue. Key test: outside catering is EXPLICITLY prohibited, OR the PDF makes clear that food and beverage cannot be brought in from outside. If you cannot confirm this restriction from the PDF text, choose Semi-Inclusive instead (do not default to All-Inclusive just because the venue offers in-house catering).

VENUE ATTRIBUTES — assign ALL that apply, semicolon-separated. These describe aesthetic / architectural FEATURES only — never the venue's structural identity, which is already captured by VENUE TYPE above. Do NOT emit an attribute that merely restates the venue type: an estate/mansion, a garden/botanical venue, a vineyard/winery, or a barn must NOT be tagged here (use VENUE TYPE for those). Choose only from this list:
"Historic Architecture", "Rooftop / Skyline Views", "Scenic / Nature Views",
"Waterfront", "Ballroom", "Industrial / Warehouse", "Greenhouse",
"Natural Light / Large Windows", "Tall / Vaulted Ceilings", "Tented"

CATEGORY — assign exactly one from this list ONLY if you are at least 90% confident. If not, return "":
"Museum" — primary identity is a museum or cultural institution.
"Forest" — primary setting is forested, woodland, or heavily treed natural landscape.
"Barn & Rustic" — primary structure is a barn, or venue has a distinctly rustic/farm aesthetic.
"Mansions & Estates" — residential-scale mansion, historic estate, villa, or private manor.
"Botanic Gardens" — primary identity is a botanical garden, arboretum, or conservatory.
"Coastal" — venue is directly on the ocean, bay, beach, or waterfront with water as the primary setting.
"Restaurants" — venue is primarily a restaurant or food-service business.
"Hotel" — venue is primarily a hotel, resort, or lodging property.
"Vineyards & Wineries" — venue is a winery, vineyard, or beverage-production estate.
"Iconic & Expensive" — recognizable landmark venue with pricing at the extreme high end (top 5% nationally).
"Country Club" — membership-based country club, golf club, or private social club.
Leave blank ("") if no category fits at 90%+ confidence, or if multiple categories apply equally.

DESCRIPTION — one sentence (~25 words max) describing the venue for a couple shopping for wedding vendors.
- Focus on: style + setting + 1 distinguishing feature (e.g. all-inclusive vs flexible, an unusual restriction, a signature offering).
- NEVER mention guest count, capacity, or how many guests the venue hosts/seats/accommodates. Do not include any number of guests, even if the PDF states it.
- Plain factual prose. No marketing fluff, no exclamation points, no "perfect" / "stunning" / "dream".
- Do not repeat the venue name in the sentence.
- Example: "Waterfront mansion in Newport with sweeping ocean views, indoor ballroom, and manicured gardens, with required in-house catering."
- Return "" if the PDF lacks enough information to describe the venue.

PREFERRED VENDORS — extract EVERY third-party business name that the venue partners with, recommends, requires, or includes as part of a package. Be EXHAUSTIVE, not conservative — for a couples-facing filter, capturing every named vendor matters more than being selective.

SCAN EVERY PAGE of the PDF, including the cover, body, appendix/back matter, fine print, captions, and any list-style sections. Wedding venue PDFs frequently bury vendor names in non-obvious places.

INCLUDE business names that appear in ANY of the following contexts:

1. **Dedicated vendor-list sections**, regardless of exact section title:
   "Preferred Vendors", "Recommended Vendors", "Approved Vendors", "Our Partners",
   "Vendor List", "Vendors We Love", "Trusted Partners", "Vendor Directory",
   "Preferred Partners", "Vendors We Recommend", "Approved Vendor List",
   "Frequently Used Vendors", "Our Curated Vendors", "Suggested Vendors",
   "Partner Network", and any synonymous heading.

2. **Package-inclusion lines** that name a vendor delivering the service:
   "Wedding cake by [X]", "Floral arrangements by [Y]", "Bar service provided by [Z]",
   "Photography included from [W]", "DJ services by [V]". The vendor is named because
   they ARE the vendor for that included service — capture them.

3. **Required / in-house / sole-source vendors** that the venue mandates:
   "Use of [X] catering required", "All food must come from our partner [Y]",
   "[Z] is our exclusive caterer", "Bar service through [W]". Even though these
   are required rather than "preferred", they are still named venue partners
   that couples filtering on "venue requires Catering X" would want to find.

4. **"We work with" / "frequently work with" / "have worked with" mentions** that name specific businesses, even outside a formal list.

5. **Photo captions and styled-shoot credits** that name vendors:
   "Photo: [Studio Name]", "Florals: [Florist Name]", "Cake: [Bakery Name]".
   These are typically the venue's go-to vendors for marketing material and are
   reliable indicators of partnership.

EXCLUDE:
- The venue itself, its parent hotel/restaurant chain, its in-house event team, or any name that is clearly the venue's own brand.
- Generic category labels without a business name ("our florist", "the DJ", "the bakery").
- Pricing-PDF design credits (e.g. "Designed by Studio X" at the bottom of a layout-design page — that's the graphic designer, not a wedding vendor).
- Couples / clients named in testimonials or "Mr. & Mrs. Smith" wedding stories.

FORMATTING:
- Return as a single comma-separated string of business names EXACTLY as written in the PDF (preserve capitalization, punctuation, ampersands, "&", "LLC", "Inc.", etc.).
  Example: "Stems Florist, DJ Mike Events, Sweet Cakes Bakery, Le Basque Catering, Ron Ben-Israel Cakes"
- Deduplicate — if the same business name appears multiple times, include it only once.
- Do NOT include vendor category labels in the string — just the business names.
- Do NOT invent, guess, or hallucinate vendors. Only list what is literally named in the PDF.
- If you find 0-2 vendors in a multi-page PDF for a major venue (hotel, mansion, country club), pause and re-scan the entire document including the appendix and back pages — luxury venues almost always partner with multiple vendors. Missing them is a more common error than over-including.

Return "" only if the PDF truly names no third-party vendors anywhere in any of the contexts above.

Return: {"venue_offering":{"value":"","confidence":"high"},"venue_attributes":{"value":"","confidence":"high"},"category":{"value":"","confidence":"high"},"description":{"value":"","confidence":"high"},"preferred_vendors":{"value":"","confidence":"high"}}
venue_attributes: semicolon-separated list, or "Not listed" if none match.
category: one of the listed values, or "" if not confident.
description: one sentence, or "" if insufficient info.
preferred_vendors: comma-separated business names, or "" if none listed."""


# ── NON-VENUE PROMPTS (Photography / Entertainment) ───────────────────────────
# One merged call per PDF: these are short package sheets, not multi-page pricing
# grids, so there is no separate structure pass and no separate pricing pass.
# Shape mirrors SUMMARY_PROMPT's {value, confidence} envelope so _clean /
# _to_number / _is_yes / NUMERIC_FIELDS all apply downstream unchanged.
#
# Note the deliberate asymmetry with the venue prompts: every controlled
# vocabulary below is ALSO enforced in code (_normalize_vocab / _normalize_multi)
# after parsing. The prompt text is a hint, not the guarantee.

_NON_VENUE_COMMON_RULES = """
NUMERIC FIELD RULES — CRITICAL:
All dollar amounts, hours, and counts must be plain numbers only.
- No $ signs, commas, % signs, or text. 2500 not $2,500. 8 not "8 hours".
- For a range like "$2,500-$3,500" return the LOWER number (the starting price).
- If a numeric field is not present in the document: return "".
- Never return "Not listed", "N/A", or any text in a numeric field.

PACKAGES — return ONE ARRAY ENTRY PER NAMED PACKAGE / TIER.
- If the PDF lists Silver / Gold / Platinum, return three entries.
- If the PDF gives only a single "starting at" price, return ONE entry with
  package_name "Starting Package".
- If the PDF gives ONLY an hourly rate and no package price, still return one
  entry: set package_price "" and hourly_rate to the rate.
- Do NOT invent packages that are not in the document.
- Do NOT return à-la-carte add-on line items as packages. An add-on is not a tier —
  but DO record it, in addon_services / addons_detail, not in included_services.

INCLUDED vs ADD-ON — this distinction matters, get it right per package:
- included_services: in that package's price already. The couple pays nothing more.
- addon_services: the vendor offers it FOR AN EXTRA FEE. Available, not bundled.
- If a package includes something AND a higher quantity of it costs extra, list it
  in included_services only.
- If the PDF shows an add-on menu that applies to every package, list those items in
  addon_services on every package.
- Both draw from the SAME vocabulary list. Both default to "".

ADDONS_DETAIL — the à-la-carte menu with prices, as "name:price;name:price",
using the PDF's own wording for the name and a plain number for the price.
Example: "Extra hour:500;Second shooter:800;Engagement session:600".
Include ONLY items with a stated price. "" if the PDF prices no add-ons.

PACKAGE_NOTES — one short factual sentence on what this specific tier gets you,
only where the PDF says something the structured fields do not capture (deliverable
counts, album sizes, page counts, coverage caveats). Plain prose, no marketing
adjectives. "" when the tier is fully described by the other fields.

CURRENCY — the ISO code of the currency the prices are printed in: "USD", "MXN",
"EUR", "GBP", "CAD", "AUD". Default "USD" when there is no indication otherwise.
Look for explicit codes, currency words, non-$ symbols, or a non-English price sheet.
This matters: a foreign price ingested as dollars corrupts the price filter, so say
so when you see it.

HOURS_INCLUDED:
- Numeric hours of coverage/performance included in that package's price.
- "All day", "unlimited", "full day" -> return 16.
- If the PDF never states hours for the package, return "".

CONFIDENTIALITY:
- confidentiality_risk "yes" only if the PDF states its pricing is confidential,
  proprietary, not to be shared, or under NDA. Otherwise "no". Lowercase only.
- confidentiality_evidence: the verbatim sentence, max 200 chars, else "".

CONTACT_INFORMATION: the vendor's own business email if present, else "".
PRICING_YEAR: 4-digit year the pricing applies to, else "".
DESCRIPTION: ONE sentence, ~25 words max, describing the vendor for a couple
shopping for this service. Plain factual prose. No marketing adjectives, no
exclamation points, no "perfect"/"stunning"/"dream". Do not repeat the vendor
name. Return "" if the PDF lacks enough information.
VENDOR_BLURB: 2-3 sentences, ~60 words max, for a couple deciding whether to
enquire. Cover what they do, the area they serve, the team, and how the tiers differ
from one another. Same tone rules as DESCRIPTION — plain factual prose, no marketing
adjectives. This is a longer companion to DESCRIPTION, not a replacement: do not
simply restate it. Return "" if the PDF lacks enough information.
"""

PHOTO_PROMPT = """You are an expert at extracting WEDDING PHOTOGRAPHY pricing from PDF price sheets and brochures. Return ONLY a valid JSON object. No markdown, no explanation, just the JSON.

VENDOR TYPE — determine this FIRST:
- "photography": the business sells photography (and/or videography) coverage — packages priced by hours of coverage, deliverables like galleries/albums/prints, second shooters, engagement sessions.
- "other": anything else (a venue renting space, a florist, a DJ/band, a planner, a caterer).

IF "other": return ONLY this JSON and STOP:
{"vendor_type":{"value":"other","confidence":"high"},"actual_category":{"value":"<one word: venue/planner/florist/dj/band/caterer/baker/stationery/transportation/hair-makeup/officiant/rentals/other>","confidence":"high"}}

IF "photography": continue with everything below.

PACKAGE_TYPE — for EACH package, exactly one of:
  "Wedding Day" — coverage of the wedding day itself. This is the DEFAULT: use it for
    any normal hours-based wedding tier.
  "Engagement" — an engagement or couples session sold on its own, not as an inclusion.
  "Elopement" — an elopement, micro-wedding or courthouse package, usually short and
    explicitly named as such.
  "Other" — anything genuinely not the above (boudoir, day-after session, Super 8 reel,
    print or album product sold alone).
Judge by what the package IS, not by its length. An elopement package is still
"Elopement" at 8 hours; a short wedding-day tier is still "Wedding Day" at 4 hours.

INCLUDED_SERVICES / ADDON_SERVICES — for EACH package, semicolon-separated, choosing ONLY from this list:
  "Second Shooter", "Engagement Session", "Album", "Prints",
  "Full Gallery Rights", "Videography", "Drone", "Rehearsal Dinner",
  "Content Creation"
Rules:
- "Full Gallery Rights" only when the PDF grants digital files / print release / full resolution images to the couple.
- "Content Creation" for social-media / short-form vertical video or same-day content deliverables.
- included_services = in that package's price. addon_services = offered for an extra fee.
- Return "" for either if nothing in the list applies.

TEAM_SIZE — number of photographers shooting that package (1 for solo, 2 when a second shooter is included). "" if not stated.
HOURLY_RATE — the vendor's stated hourly rate, if any. "" otherwise.
OVERTIME_HOURLY_RATE — cost per additional/overtime hour. "" otherwise.

Do NOT return a shooting style / aesthetic (documentary, light and airy, fine art, ...).
That field was removed: pricing sheets almost never state one, and guessing it from a
vendor's name or sample images produced wrong data.
""" + _NON_VENUE_COMMON_RULES + """
Return EXACTLY this shape:
{"vendor_type":{"value":"photography","confidence":"high"},"vendor_name":{"value":"","confidence":"high"},"pricing_year":{"value":"","confidence":"high"},"description":{"value":"","confidence":"high"},"vendor_blurb":{"value":"","confidence":"high"},"contact_information":{"value":"","confidence":"high"},"confidentiality_risk":{"value":"no","confidence":"high"},"confidentiality_evidence":{"value":"","confidence":"high"},"packages":[{"package_name":{"value":"","confidence":"high"},"package_price":{"value":"","confidence":"high"},"currency":{"value":"USD","confidence":"high"},"package_type":{"value":"Wedding Day","confidence":"high"},"hours_included":{"value":"","confidence":"high"},"hourly_rate":{"value":"","confidence":"high"},"overtime_hourly_rate":{"value":"","confidence":"high"},"team_size":{"value":"","confidence":"high"},"included_services":{"value":"","confidence":"high"},"addon_services":{"value":"","confidence":"high"},"addons_detail":{"value":"","confidence":"high"},"package_notes":{"value":"","confidence":"high"}}]}

package_type: exactly one value from the PACKAGE_TYPE list, on EVERY package.
packages: one entry per named tier. Never an empty array if any price appears in the PDF."""


ENTERTAINMENT_PROMPT = """You are an expert at extracting WEDDING ENTERTAINMENT pricing (DJs, bands, ensembles, soloists) from PDF price sheets and brochures. Return ONLY a valid JSON object. No markdown, no explanation, just the JSON.

VENDOR TYPE — determine this FIRST:
- "entertainment": the business provides music/entertainment for the event — a DJ, a live band, a string ensemble, a solo musician, or a combination. Pricing is for performance packages, sets, or hours of performance.
- "other": anything else (a venue renting space, a photographer, a florist, a planner, a caterer).

IF "other": return ONLY this JSON and STOP:
{"vendor_type":{"value":"other","confidence":"high"},"actual_category":{"value":"<one word: venue/planner/florist/photographer/caterer/baker/stationery/transportation/hair-makeup/officiant/rentals/other>","confidence":"high"}}

IF "entertainment": continue with everything below.

SERVICE_TYPE — assign one PER PACKAGE, based on what performs in THAT package.
Many agencies price several different acts on one sheet (a string quartet for the
ceremony, a soloist for cocktails, a DJ for the reception): each package gets the
value for its OWN act, NOT one value for the whole PDF. Also return a top-level
service_type = the act this sheet is mostly about, used only as a fallback.
Choose EXACTLY ONE per package from:
  "DJ" — a DJ, with or without an MC.
  "Solo Performer" — a single musician or vocalist (harpist, guitarist, singer,
      organist, solo pianist, solo cellist).
  "Ensemble" — a small classical/jazz group hired for ceremony or cocktail hour
      (string quartet, trio, jazz combo) rather than a reception dance band.
  "Live Band" — a live band playing the reception, ANY size from a duo upward.
      USE THIS whenever the PDF says "band", regardless of stated size.
  "Other Entertainment" — an act that is not a musical performance: photo-booth-only
      vendors, caricaturists, dancers, fire performers, magicians.
Do NOT encode band size here — the performer count goes in TEAM_SIZE. A 4-piece and a
12-piece tier on the same sheet are both "Live Band".
A single performer is "Solo Performer", not an "Ensemble" of one.
For the TOP-LEVEL fallback only: if the vendor offers both a DJ and a band, pick the
one this PDF's pricing is mostly for; if it prices both equally, pick "Live Band".

INCLUDED_SERVICES / ADDON_SERVICES — for EACH package, semicolon-separated, choosing ONLY from this list:
  "Ceremony Sound", "Photo Booth", "Monogram / Projection",
  "Sound & Lighting Provided", "Special Effects"
Rules:
- "Ceremony Sound" when the package covers amplification for the ceremony itself.
- "Sound & Lighting Provided" when the act supplies its own PA / basic stage lighting.
- "Special Effects" for cold sparks, pyro, haze, confetti, dancing-on-a-cloud and similar.
- included_services = in that package's price. addon_services = offered for an extra fee.
- Return "" for either if nothing in the list applies.

TEAM_SIZE — number of performers in that package (1 for a solo DJ or solo musician).
Count performers, not crew — sound engineers, lighting techs and roadies do not count.
"" if not stated.
HOURLY_RATE — stated hourly rate, if any. "" otherwise.
OVERTIME_HOURLY_RATE — cost per additional/overtime hour. "" otherwise.
""" + _NON_VENUE_COMMON_RULES + """
Return EXACTLY this shape:
{"vendor_type":{"value":"entertainment","confidence":"high"},"vendor_name":{"value":"","confidence":"high"},"pricing_year":{"value":"","confidence":"high"},"service_type":{"value":"","confidence":"high"},"description":{"value":"","confidence":"high"},"vendor_blurb":{"value":"","confidence":"high"},"contact_information":{"value":"","confidence":"high"},"confidentiality_risk":{"value":"no","confidence":"high"},"confidentiality_evidence":{"value":"","confidence":"high"},"packages":[{"package_name":{"value":"","confidence":"high"},"package_price":{"value":"","confidence":"high"},"currency":{"value":"USD","confidence":"high"},"hours_included":{"value":"","confidence":"high"},"hourly_rate":{"value":"","confidence":"high"},"overtime_hourly_rate":{"value":"","confidence":"high"},"team_size":{"value":"","confidence":"high"},"service_type":{"value":"","confidence":"high"},"included_services":{"value":"","confidence":"high"},"addon_services":{"value":"","confidence":"high"},"addons_detail":{"value":"","confidence":"high"},"package_notes":{"value":"","confidence":"high"}}]}

service_type: exactly one value from the SERVICE_TYPE list, on EVERY package, plus the
top-level fallback value. Never omit the per-package one.
packages: one entry per named tier. Never an empty array if any price appears in the PDF."""


PROMPT_BY_CATEGORY = {
    CAT_PHOTOGRAPHY:   PHOTO_PROMPT,
    CAT_ENTERTAINMENT: ENTERTAINMENT_PROMPT,
}


# ── MERGED PROMPT (cost-saving: 1 PDF send instead of 3) ──────────────────────
# Composes the three prompts above VERBATIM into one request so the PDF is sent
# once, not three times — the dominant input-token cost. The model performs all
# three tasks reading the PDF once and returns one object {summary, pricing,
# classification}, whose values are byte-for-byte the same shapes the separate
# p1/p3/p4 passes return, so all downstream parsing/posting is unchanged.
# TULLE_READER_FIXES (default off): minimal flag-on additions - a currency field and a
# "Per hour" fee type. Flag off returns the three prompts unchanged, so MERGED_PROMPT below
# is byte-identical to before.
SUMMARY_PROMPT, PRICING_PROMPT, PRICING_PROMPT_DIRECT = reader_fixes.apply_prompt_additions(
    SUMMARY_PROMPT, PRICING_PROMPT, PRICING_PROMPT_DIRECT)
# TULLE_READER_ROOMS_PLUS (separate flag, default off): one room per entry, no "|" joining.
SUMMARY_PROMPT = reader_r3.apply_rooms_plus(SUMMARY_PROMPT)

_MERGE_INTRO = (
    "You will perform THREE extraction tasks on the SAME wedding-venue PDF, reading "
    "it only ONCE. Return ONE valid JSON object and nothing else (no markdown, no "
    "explanation). It MUST have exactly these three top-level keys:\n"
    '  "summary"        -> the result of TASK A (a JSON object), per TASK A\'s spec\n'
    '  "pricing"        -> the result of TASK B (a JSON array),  per TASK B\'s spec\n'
    '  "classification" -> the result of TASK C (a JSON object), per TASK C\'s spec\n'
    "\n"
    "Each task below says 'return ONLY a JSON object/array'. For THIS combined "
    "request, do NOT return them separately — place each task's JSON as the value of "
    "its key above, all inside one object. Perform all three; never omit one. Apply "
    "every rule in each task's spec exactly as written.\n"
    "\n"
    "If TASK A determines the vendor is NON-VENUE, set \"summary\" to the exact "
    "non-venue JSON TASK A specifies, set \"pricing\" to [], and \"classification\" to {}.\n"
    "\n"
    "================= TASK A — SUMMARY =================\n"
)
MERGED_PROMPT = (
    _MERGE_INTRO
    + SUMMARY_PROMPT
    + "\n\n================= TASK B — PRICING GRID =================\n"
    + PRICING_PROMPT_DIRECT
    + "\n\n================= TASK C — CLASSIFICATION =================\n"
    + CLASSIFICATION_PROMPT
)


# ── GOOGLE DRIVE ──────────────────────────────────────────────────────────────

def get_drive_service():
    """Build Drive service using service account credentials from env var."""
    creds_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not creds_json:
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON env var is not set")
    creds_info = json.loads(creds_json)
    creds = service_account.Credentials.from_service_account_info(
        creds_info,
        scopes=["https://www.googleapis.com/auth/drive.readonly"]
    )
    return build("drive", "v3", credentials=creds)


def extract_drive_id(url):
    for pattern in [r'/file/d/([a-zA-Z0-9_-]+)', r'id=([a-zA-Z0-9_-]+)', r'/d/([a-zA-Z0-9_-]+)']:
        m = re.search(pattern, url)
        if m:
            return m.group(1)
    return None


def download_pdf(url, drive_service):
    file_id = extract_drive_id(url)
    if not file_id:
        return None, "Could not parse Drive URL"
    try:
        request = drive_service.files().get_media(fileId=file_id)
        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        data = buffer.getvalue()
        if len(data) < 1000:
            return None, f"File too small ({len(data)} bytes)"
        if data[:4] != b'%PDF':
            if reader_r2.image_wrap_enabled() and reader_r2.image_kind(data):
                # TULLE_READER_IMAGE_WRAP: JPG/PNG/HEIC (magic bytes) -> one-page PDF so the
                # same pipeline applies. Unreadable -> the failure reason, never a guess.
                wrapped, werr = reader_r2.wrap_images_to_pdf(data)
                if wrapped is None:
                    return None, "Image submission could not be read: " + werr
                return wrapped, None
            return None, "Not a valid PDF"
        return data, None
    except Exception as e:
        return None, str(e)


def _downsample_pdf(pdf_bytes, target_b64_mb=25):
    """Shrink an oversized PDF under Anthropic's ~32MB inline limit by rasterizing
    each page to a JPEG at progressively lower DPI. Lossy (text → image) so only
    used when a PDF is otherwise too large to send. Returns smaller bytes, or
    None if PyMuPDF is unavailable / it can't be shrunk."""
    try:
        import fitz  # PyMuPDF
    except Exception:
        return None
    target_raw = int(target_b64_mb * 1024 * 1024 * 0.74)  # raw ≈ 74% of its base64
    best = None
    # Lower DPI + free each pixmap immediately to bound memory — at 120 DPI with
    # many concurrent workers this OOM-killed the container (exit -9).
    with reader_r2.FITZ_LOCK:
        return _downsample_pdf_locked(fitz, pdf_bytes, target_raw)


def _downsample_pdf_locked(fitz, pdf_bytes, target_raw):
    best = None
    for dpi in (72, 60, 50):
        src = out = None
        try:
            src = fitz.open(stream=pdf_bytes, filetype="pdf")
            out = fitz.open()
            for page in src:
                pix = page.get_pixmap(dpi=dpi)
                img = pix.tobytes(output="jpeg", jpg_quality=60)
                pix = None  # release the raster immediately
                newp = out.new_page(width=page.rect.width, height=page.rect.height)
                newp.insert_image(newp.rect, stream=img)
            data = out.tobytes(deflate=True, garbage=4)
            best = data
            if len(data) <= target_raw:
                return data
        except Exception:
            return best
        finally:
            if src is not None: src.close()
            if out is not None: out.close()
    return best


# ── CLAUDE ────────────────────────────────────────────────────────────────────

# Sonnet 4.6 — same price as Sonnet 4 ($3/$15), better quality, and (unlike the
# older claude-sonnet-4-20250514) supports Files-API file_id document references,
# which is what big batches require. The older model errored on file_id passes.
_MODEL_SONNET = "claude-sonnet-4-6"
_MODEL_HAIKU  = "claude-haiku-4-5-20251001"

# Output ceiling for the Photography/Entertainment package prompt, shared by the
# sequential and batch paths so they cannot drift. Raised from 8000 on 2026-07-31:
# P2088 (50 packages) came back `parse_failed (truncated?)` because each package now
# carries roughly twice the fields it did before. Output tokens bill as used, not as
# reserved, so this is free on ordinary sheets.
_PACKAGE_MAX_TOKENS = 16000


def _call_claude_messages(client, content_blocks, system_prompt, max_tokens=6000,
                          model=None):
    """Content-agnostic core of the Claude call. `content_blocks` is the full
    messages[0]['content'] list — the caller decides whether it holds a PDF
    `document` block (call_claude) or a `text` block (call_claude_text).
    Pass `model` to override the default (e.g. _MODEL_HAIKU for classification).

    Returns (parsed_json, cache_note, usage_dict). usage_dict keys: input, output,
    cache_read, cache_create. On error parsed_json is None and usage_dict is {}.
    Retries transient API errors (overload / rate-limit / 5xx / network) and
    empty/garbled JSON with jittered backoff. Raises CreditExhausted on an
    out-of-credits error so the caller can halt the whole run.
    """
    model = model or _MODEL_SONNET
    last_err = ""
    for attempt in range(5):
        try:
            _kw = {}
            _to = reader_fixes.call_timeout_for(max_tokens)   # None unless flag on AND ceiling > SDK non-stream limit
            if _to:
                _kw["timeout"] = _to
            msg = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system_prompt,
                messages=[{"role": "user", "content": content_blocks}],
                **_kw
            )
            usage        = msg.usage
            input_tok    = getattr(usage, 'input_tokens',                0) or 0
            output_tok   = getattr(usage, 'output_tokens',               0) or 0
            cache_read   = getattr(usage, 'cache_read_input_tokens',     0) or 0
            cache_create = getattr(usage, 'cache_creation_input_tokens', 0) or 0
            cache_note = ""
            if cache_read:
                cache_note = f" (💾 cache hit {cache_read:,} tokens)"
            elif cache_create:
                cache_note = f" (💾 cache miss {cache_create:,} tokens written)"

            usage_dict = {
                "input":        input_tok,
                "output":       output_tok,
                "cache_read":   cache_read,
                "cache_create": cache_create,
            }
            if reader_fixes.ceiling_enabled() and getattr(msg, "stop_reason", None) == "max_tokens":
                # Reply cut off at the ceiling: a retry at the same ceiling is cut off again
                # (and billed again), so stop now and say why.
                return None, f"output cut off at max_tokens={max_tokens}", usage_dict
            raw   = msg.content[0].text.strip()
            clean = re.sub(r'```json|```', '', raw).strip()
            return reader_fixes.parse_model_json(clean), cache_note, usage_dict
        except json.JSONDecodeError as e:
            # Empty/garbled response — often transient; retry a couple times.
            last_err = f"JSON parse error: {e}"
            if attempt < 2:
                time.sleep(2 + random.uniform(0, 1.5))
                continue
            return None, last_err, {}
        except Exception as e:
            last_err = str(e)
            low = last_err.lower()
            if "credit balance is too low" in low:
                raise CreditExhausted(last_err)
            if attempt < 4 and any(h in low for h in _TRANSIENT_HINTS):
                time.sleep(min(30, 4 * (attempt + 1)) + random.uniform(0, 2))
                continue
            return None, f"Claude error: {e}", {}
    return None, f"Claude error: {last_err}", {}


def call_claude(client, pdf_b64, system_prompt, user_text, max_tokens=6000, model=None):
    """PDF extraction call. Sends a cached PDF document block + the instruction text.
    Pass model=_MODEL_HAIKU for cheaper passes (e.g. classification)."""
    blocks = [
        {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_b64},
            "cache_control": {"type": "ephemeral"}
        },
        {"type": "text", "text": user_text}
    ]
    return _call_claude_messages(client, blocks, system_prompt, max_tokens, model=model)


def call_claude_text(client, source_text, system_prompt, user_text, max_tokens=6000, model=None):
    """Text variant for scraped web pages / Reddit threads. Same retry / credit /
    return contract as call_claude."""
    blocks = [
        {"type": "text", "text": source_text, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": user_text}
    ]
    return _call_claude_messages(client, blocks, system_prompt, max_tokens, model=model)


# ── EXTRACTION ────────────────────────────────────────────────────────────────

def _non_venue_sentinel(parsed):
    """Return {"__non_venue__": True, "category": ...} if `parsed` is TASK A's
    2-field non-venue short-circuit, else None.

    Shared by the sequential path and the merged-batch (__m) split. The split had
    NO non-venue detection: it did p1[pdf] = parsed["summary"], so a short-circuit
    summary reached _post_summary, which maps neither vendor_type nor
    non_venue_category and POSTed a row carrying only PDF_ID / VENDOR_ID /
    VENUE_NAME / last_extracted_at — 448 blank table-36 rows marked "extracted"
    on 2026-07-28. This affects ordinary VENUE merged runs too.
    """
    first = parsed
    if isinstance(first, list):
        first = first[0] if first else {}
    if not isinstance(first, dict):
        return None
    vt = first.get('vendor_type', {})
    vt = vt.get('value', '') if isinstance(vt, dict) else str(vt or '')
    if vt.strip().lower() != 'non-venue':
        return None
    cat = first.get('non_venue_category', {})
    cat = cat.get('value', '') if isinstance(cat, dict) else str(cat or '')
    return {"__non_venue__": True, "category": cat.strip() or 'unknown'}


def _summary_max_tokens():
    """Owner 2026-11-29: Powell Gardens and Caesars Palace failed with 'summary cut off at max_tokens=4000'. With
    TULLE_READER_FIXES_TOKENS on, the summary step gets 8000 (only the ceiling changes; prompts are unchanged)."""
    return 8000 if reader_fixes.tokens_enabled() else 4000


def _extract_summary(client, pdf_b64, pdf_id, vendor_id, venue_name):
    parsed, note, usage = call_claude(
        client, pdf_b64, SUMMARY_PROMPT,
        f'First determine vendor_type (venue vs non-venue). If non-venue, return only the 2-field short-circuit. If venue, extract all pricing fields. PDF_ID="{pdf_id}", Vendor_ID="{vendor_id}", venue="{venue_name}". Return only JSON.',
        max_tokens=_summary_max_tokens()
    )
    if not parsed:
        return None, note, usage
    if isinstance(parsed, dict):
        parsed = [parsed]

    sentinel = _non_venue_sentinel(parsed)
    if sentinel:
        return sentinel, note, usage

    for e in parsed:
        e['pdf_id']     = {"value": pdf_id,     "confidence": "high"}
        e['vendor_id']  = {"value": vendor_id,  "confidence": "high"}
        e['venue_name'] = {"value": venue_name, "confidence": "high"}
    return parsed, note, usage


def _extract_packages(client, pdf_b64, pdf_id, vendor_id, vendor_name, category,
                      service_type_hint=None):
    """Single merged call for a Photography / Entertainment PDF.

    Returns (entries, note, usage) where `entries` is a list of per-package dicts
    in the same {value, confidence} envelope the venue path uses, each already
    stamped with pdf_id / vendor_id / vendor_name and with vocabulary normalized
    against the code-level lists.

    Mirrors _extract_summary's mismatch contract: if the model decides this PDF
    is not actually the category table 11 claims, returns
    {"__wrong_category__": True, "category": <guess>} so the caller can record it
    instead of writing junk rows (which is what produced the "Levi Stolove
    Photography" venue row with Venue_Space_Name "Not applicable").
    """
    prompt = PROMPT_BY_CATEGORY[category]
    expected = "photography" if category == CAT_PHOTOGRAPHY else "entertainment"
    parsed, note, usage = call_claude(
        client, pdf_b64, prompt,
        f'PDF_ID="{pdf_id}", Vendor_ID="{vendor_id}", vendor="{vendor_name}". '
        f'First confirm vendor_type is "{expected}". If it is not, return only the '
        f'2-field short-circuit. Return only JSON.',
        # 16000, not 8000: the 2026-07-30 run lost P2088 (Natalie + Kate Studio, 50
        # packages) to `parse_failed (truncated?)`. Each package now carries roughly
        # twice the fields it used to — addon_services, addons_detail, package_notes,
        # package_type, currency — so a large sheet overruns 8000 output tokens and the
        # JSON is cut mid-object. Matches MERGED_PROMPT's ceiling. Only large sheets get
        # near it, so this costs nothing on a typical PDF (output tokens are billed as
        # used, not as reserved).
        max_tokens=(reader_fixes.scaled_max_tokens(
            reader_fixes.pdf_page_count(base64.b64decode(pdf_b64)), _PACKAGE_MAX_TOKENS)
            if reader_fixes.tokens_enabled() else _PACKAGE_MAX_TOKENS)
    )
    entries, extra_note = _build_package_entries(
        parsed, pdf_id, vendor_id, vendor_name, category, service_type_hint)
    return entries, (note or "") + extra_note, usage


def _build_package_entries(parsed, pdf_id, vendor_id, vendor_name, category,
                           service_type_hint=None):
    """Turn one parsed category-prompt response into table-36-ready entries.

    Shared by the sequential path (_extract_packages) and the batch ingest so the
    two cannot drift — that drift is exactly what left the batch path on a
    different pricing prompt from the sequential one for venues.
    Returns (entries_or_sentinel, note).
    """
    if not parsed:
        return None, ""
    if isinstance(parsed, list):
        parsed = parsed[0] if parsed else {}
    if not isinstance(parsed, dict):
        return None, " (unexpected response shape)"

    def val(field, src=None):
        f = (src or parsed).get(field, {})
        return f.get('value', '') if isinstance(f, dict) else str(f or '')

    expected = "photography" if category == CAT_PHOTOGRAPHY else "entertainment"
    vtype = val('vendor_type').strip().lower()
    if vtype and vtype != expected:
        return ({"__wrong_category__": True,
                 "category": val('actual_category').strip() or 'unknown'}, "")

    packages = parsed.get('packages') or []
    if isinstance(packages, dict):
        packages = [packages]
    if not packages:
        return None, " (no packages found)"

    # Photography has no service_type at all as of 2026-07-30 (the style facet was
    # dropped), so the vocab lookup must not assume every category has one.
    service_vocab   = SERVICE_TYPES_BY_CATEGORY.get(category, [])
    inclusion_vocab = INCLUSIONS_BY_CATEGORY[category]
    # PDF-level service_type — Entertainment only, and only as the per-package fallback.
    service_type = _normalize_vocab(val('service_type'), service_vocab) if service_vocab else ""
    # Fall back to the vendor's submitted Type_of_Entertainment ONLY when the PDF states
    # nothing, and only when it maps unambiguously. Extracted always wins.
    if not service_type and service_type_hint and service_vocab:
        hints = [h for h in service_type_hint if h in service_vocab]
        if len(hints) == 1:
            service_type = hints[0]

    pricing_year = val('pricing_year')
    uids_used = set()

    entries = []
    for p in packages:
        if not isinstance(p, dict):
            continue
        hours = _clean(val('hours_included', p))
        # service_type is resolved PER PACKAGE. An agency sheet can price a string
        # quartet, a soloist and a DJ side by side (P3876 Villa Regina, 2026-07-28,
        # tagged all 30 rows "Ensemble" including its DJ and solo-piano tiers), so a
        # single PDF-level value is wrong by construction. Precedence:
        #   1. the package's own service_type (Entertainment prompt asks for it)
        #   2. the PDF-level value / Type_of_Entertainment seed
        # The old band-size re-derivation and the Ensemble-of-1 -> Soloist coercion are
        # both gone: the four "Band - N piece" values collapsed into one "Live Band", so
        # there is no size to re-derive. Performer count still lives in Team_Size.
        row_service_type = (_normalize_vocab(val('service_type', p), service_vocab)
                            or service_type) if service_vocab else ""

        # Two lists from one vocabulary: what the price includes, and what costs extra.
        included = _normalize_multi(val('included_services', p), inclusion_vocab)
        addons   = _normalize_multi(val('addon_services', p),    inclusion_vocab)
        # Offers_List is the union and is THE ONLY column ep119 filters on — one
        # `overlaps?` instead of an OR across two columns. Computed here, never asked
        # of the model. Order-preserving: included first, then add-ons not already in it.
        inc_parts = [x for x in included.split(';') if x]
        add_parts = [x for x in addons.split(';') if x]
        offers = inc_parts + [x for x in add_parts if x not in inc_parts]

        # Coverage_Band is PHOTOGRAPHY ONLY now — Entertainment dropped coverage-time
        # filtering, so leave it empty there rather than writing a value nothing reads.
        row_band = _hours_band(hours) if category == CAT_PHOTOGRAPHY else ""
        row_pkg_type = (_normalize_vocab(val('package_type', p), PHOTO_PACKAGE_TYPES)
                        if category == CAT_PHOTOGRAPHY else "")

        # Timing_List is what ep119's pricing_models filters (v16+). The WeWeb "Package
        # Timing" panel mixes hour bands with Engagement/Elopement in ONE checkbox group,
        # but those live in two orthogonal columns — so a package carries BOTH tags and a
        # 5-hour elopement matches "Elopement" AND "6 Hours or Less". Wedding Day / Other
        # are never tagged: neither appears in the panel, and tagging them would make the
        # facet counts claim options the UI cannot offer. Derived here from values already
        # computed above, never asked of the model.
        timing = ([row_pkg_type] if row_pkg_type in _TIMING_PACKAGE_TYPES else [])
        if row_band:
            timing.append(row_band)

        pkg_name = _clean(val('package_name', p))
        entries.append({
            'pdf_id':                   {"value": pdf_id,        "confidence": "high"},
            'vendor_id':                {"value": vendor_id,     "confidence": "high"},
            'vendor_name':              {"value": vendor_name,   "confidence": "high"},
            'vendor_category':          {"value": category,      "confidence": "high"},
            'pricing_year':             {"value": pricing_year,               "confidence": "high"},
            'description':              {"value": val('description'),         "confidence": "high"},
            'vendor_blurb':             {"value": val('vendor_blurb'),        "confidence": "high"},
            'contact_information':      {"value": val('contact_information'), "confidence": "high"},
            'confidentiality_risk':     {"value": val('confidentiality_risk'),     "confidence": "high"},
            'confidentiality_evidence': {"value": val('confidentiality_evidence'), "confidence": "high"},
            'service_type':             {"value": row_service_type, "confidence": "high"},
            'package_uid':              {"value": _package_uid(
                                             vendor_id, pkg_name, uids_used,
                                             pricing_year=pricing_year, pdf_id=pdf_id),
                                         "confidence": "high"},
            'package_name':             {"value": pkg_name,                       "confidence": "high"},
            'package_price':            {"value": val('package_price', p),        "confidence": "high"},
            'currency':                 {"value": _clean(val('currency', p)).upper() or "USD",
                                         "confidence": "high"},
            'hours_included':           {"value": hours,                          "confidence": "high"},
            'coverage_band':            {"value": row_band,     "confidence": "high"},
            'package_type':             {"value": row_pkg_type, "confidence": "high"},
            'timing_list':              {"value": ";".join(timing), "confidence": "high"},
            'hourly_rate':              {"value": val('hourly_rate', p),          "confidence": "high"},
            'overtime_hourly_rate':     {"value": val('overtime_hourly_rate', p), "confidence": "high"},
            'team_size':                {"value": val('team_size', p),            "confidence": "high"},
            'included_services':        {"value": included, "confidence": "high"},
            'addon_services':           {"value": addons,   "confidence": "high"},
            'offers_list':              {"value": ";".join(offers), "confidence": "high"},
            'addons_detail':            {"value": _clean(val('addons_detail', p)),  "confidence": "high"},
            'package_notes':            {"value": _clean(val('package_notes', p)),  "confidence": "high"},
        })
    if not entries:
        return None, " (no usable package entries)"
    return entries, ""


def _extract_grid_structure(client, pdf_b64, venue_name):
    parsed, note, usage = call_claude(
        client, pdf_b64, STRUCTURE_PROMPT,
        f'Map the pricing grid structure for "{venue_name}". Return only JSON.',
        max_tokens=2000
    )
    return parsed, note, usage


def _pricing_step_max_tokens(pdf_b64):
    """The pricing step has always used a fixed 8,000 output tokens (about 25,000 characters),
    which is NOT covered by the old TOKENS switch: a long grid is cut mid-string. With TOKENS
    or QUOTES on, scale it by page count like the merged call. Flags off: 8000, as before."""
    if not reader_fixes.ceiling_enabled():
        return 8000
    try:
        pages = reader_fixes.pdf_page_count(base64.b64decode(pdf_b64))
    except Exception:
        pages = None
    return reader_fixes.scaled_max_tokens(pages, 8000, pricing=True)


def _extract_pricing_grid(client, pdf_b64, pdf_id, venue_name, structure):
    structure_context = ""
    if structure:
        structure_context = f"\n\nPricing grid structure map:\n{json.dumps(structure, indent=2)}\n"
    parsed, note, usage = call_claude(
        client, pdf_b64, PRICING_PROMPT,
        f'Extract all pricing. Venue="{venue_name}", PDF_ID="{pdf_id}".{structure_context}Return only the JSON array.',
        max_tokens=_pricing_step_max_tokens(pdf_b64)
    )
    if parsed and isinstance(parsed, dict):
        parsed = [parsed]
    return parsed, note, usage


def _extract_classification(client, pdf_b64, venue_name):
    # Classification is 4 categorical fields — Haiku handles this reliably at 3x lower cost.
    parsed, note, usage = call_claude(
        client, pdf_b64, CLASSIFICATION_PROMPT,
        f'Classify venue offering and attributes for "{venue_name}". Return only JSON.',
        max_tokens=1000, model=_MODEL_HAIKU
    )
    return parsed, note, usage


# ── HELPERS ───────────────────────────────────────────────────────────────────

_NOT_LISTED = {"not listed", "n/a", "na", "none", "null", "-"}

def _clean(value):
    """Return empty string for any 'not listed' / absent sentinel values."""
    if value is None:
        return ""
    s = str(value).strip()
    return "" if s.lower() in _NOT_LISTED else s


def _is_yes(value):
    """True only for an explicit affirmative ('yes'/'true'/'1'/'y'); else False.
    Used for the confidentiality_risk flag — anything ambiguous defaults to False
    so we never flag a venue on a malformed value."""
    return str(value or "").strip().lower() in {"yes", "true", "1", "y"}


def _split_multi(joined):
    """";"-joined vocabulary string -> list, for Xano's style="list" text columns.

    _normalize_multi produces the ";"-joined form (kept, because raw consumers and the
    dashboard already read it). The list columns Included_List / Addons_List /
    Offers_List are what ep119 filters with `overlaps?`, and Xano needs a real array
    for that. Empty in -> [] out, never [""], which would otherwise show up as a
    blank option in a facet tally.
    """
    return [p for p in (x.strip() for x in str(joined or '').split(';')) if p]


def _normalize_vocab(value, vocab):
    """Snap a model-produced string to an exact member of `vocab`, else "".

    Matching is case/punctuation-insensitive so "documentary", "Documentary" and
    "DOCUMENTARY" all resolve to the canonical form. Anything that does not match is
    DROPPED rather than stored — a hallucinated value would otherwise become a
    permanent orphan option in a WeWeb filter dropdown.
    """
    s = _clean(value)
    if not s:
        return ""
    key = re.sub(r'[^a-z0-9]', '', s.lower())
    if not key:
        return ""
    for canon in vocab:
        if re.sub(r'[^a-z0-9]', '', canon.lower()) == key:
            return canon
    # tolerate "and" vs "&" and singular/plural drift
    alt = key.replace('and', '')
    for canon in vocab:
        ck = re.sub(r'[^a-z0-9]', '', canon.lower()).replace('and', '')
        if ck == alt:
            return canon
    return ""


def _normalize_multi(value, vocab):
    """Normalize a ';'-separated multi-select against `vocab`.

    Returns a ';'-joined string of canonical values, deduped, order preserved.
    Off-vocabulary tokens are dropped silently. Accepts ';' or ',' separators
    because models drift between the two.
    """
    s = _clean(value)
    if not s:
        return ""
    parts = re.split(r'[;,]', s)
    out = []
    for p in parts:
        c = _normalize_vocab(p, vocab)
        if c and c not in out:
            out.append(c)
    return ";".join(out)


def _hours_band(hours):
    """Bucket an hours-of-coverage number into one of PHOTO_HOUR_BANDS, or "".

    Derived in code rather than asked of the model: the band is what the filter
    dropdown uses, and a model picking its own bucket boundaries is a reliable
    source of off-vocabulary values. "Unlimited"/"full day" text is mapped by
    the caller to a large hours value (16) before this is called, which lands in
    "11+ Hours".

    PHOTOGRAPHY ONLY — Entertainment leaves Coverage_Band empty as of 2026-07-30.

    Replaces _coverage_band, whose buckets were ["Up to 6 hours", "8 hours",
    "10+ hours", "Full day / Unlimited"]. Two defects are fixed here: 6 < h < 7
    used to fall through to "Up to 6 hours", and the bucket literally labelled
    "8 hours" actually held everything from 7 up to 10.
    """
    n = _to_number(hours)
    if n is None:
        return ""
    try:
        h = float(n)
    except (TypeError, ValueError):
        return ""
    if h <= 0:
        return ""
    # Indexed off PHOTO_HOUR_BANDS rather than repeating the literals: until 2026-08-02
    # the constant was declared and never referenced, so editing it changed nothing and
    # the real buckets lived only here. Xano's Timing_List backfill mirrors these same
    # thresholds — keep the two in step.
    small, mid, large = PHOTO_HOUR_BANDS
    if h >= 11:
        return large
    if h >= 7:
        return mid
    return small


# Table 11's Type_of_Entertainment is user-submitted at upload time and drifts in
# spacing ("Band, DJ" vs "Band,DJ"). It is the ONLY act signal that exists before
# any PDF is extracted, so it seeds the Service_Type facet.
# Remapped 2026-07-30 onto the collapsed 5-value ENT_SERVICE_TYPES.
_ENT_TYPE_SEED_MAP = {
    "dj": "DJ",
    "band": "Live Band",
    "ensemble": "Ensemble",
    "soloist": "Solo Performer",
}


def _team_int(team_size_raw):
    """Per-package team_size as an int, or 0 if absent/unparseable.
    NOTE _to_number returns a numeric STRING (for Xano posting), not a number — so it
    must be int()-ed before any comparison."""
    n = _to_number(_clean(str(team_size_raw or '')))
    try:
        return int(float(n or 0))
    except (TypeError, ValueError):
        return 0


def _seed_service_types_from_entertainment(raw):
    """Map a raw Type_of_Entertainment cell to canonical ENT_SERVICE_TYPES values."""
    out = []
    for part in re.split(r'[;,/]', str(raw or '')):
        key = part.strip().lower()
        canon = _ENT_TYPE_SEED_MAP.get(key)
        if canon and canon not in out:
            out.append(canon)
    return out


def _package_uid(vendor_id, package_name, used, pricing_year=None, pdf_id=None):
    """Stable per-package identity: {vendor_id}-{slug(package_name)}, <=60 chars.

    `used` is a mutable set of UIDs already minted for THIS pdf; it both dedupes
    within a sheet and disambiguates. Uniqueness is enforced here rather than by a
    unique DB index: a `text Foo?` column in Xano stores "" (verified 2026-07-30),
    not NULL, so a unique index would collide across all ~24k venue rows. And
    _post_row returns False without retry on a non-429 4xx, so a rejected insert
    would vanish silently.

    Caveat: derived from an LLM-produced package_name, so it is stable only as long
    as the source PDF is. Not a permanent key across prompt revisions — nothing
    irreversible should be keyed on it.
    """
    vid = _clean(str(vendor_id or '')).lower()
    slug = re.sub(r'[^a-z0-9]+', '-', _clean(str(package_name or '')).lower()).strip('-')
    if not slug:
        slug = "package"
    base = f"{vid}-{slug}"[:60].rstrip('-')

    if base not in used:
        used.add(base)
        return base

    # Same vendor + same package name from a DIFFERENT sheet (e.g. a 2025 and a 2026
    # price list both listing "Gold Package") — genuinely different rows, so qualify
    # rather than collapse.
    for suffix in ([f"-{_clean(str(pricing_year))}"] if pricing_year else []) + \
                  ([f"-p{re.sub(r'[^0-9]', '', str(pdf_id or ''))}"] if pdf_id else []):
        cand = f"{base}{suffix}"[:60].rstrip('-')
        if cand and cand not in used:
            used.add(cand)
            return cand

    # Two identically-named tiers inside one sheet.
    for n in range(2, 100):
        cand = f"{base}-{n}"[:60].rstrip('-')
        if cand not in used:
            used.add(cand)
            return cand
    return base


NUMERIC_FIELDS = {
    "admin_fee_pct",
    "ceremony_fee",
    "max_capacity_seated",
    "venue_fee_high_sat",
    "fb_min_high_sat",
    "guest_min_high_sat",
    "per_person_fb_high_sat",
    "venue_fee_low_sat",
    "fb_min_low_sat",
    "guest_min_low_sat",
    "per_person_fb_low_sat",
    "base_menu_per_person",
    "base_bar_per_person",
    "pricing_year",
    # non-venue package fields
    "package_price",
    "hours_included",
    "hourly_rate",
    "overtime_hourly_rate",
    "team_size",
}

def _to_number(value):
    """
    Strip currency symbols, commas, percent signs and return a clean
    numeric string suitable for posting to Xano integer/decimal fields.
    Returns None if the value cannot be parsed as a number, so Xano
    stores NULL instead of coercing "" → 0.
    """
    if not value:
        return None
    s = str(value).strip()
    if s.lower() in {"not listed", "n/a", "na", "none", "null", "-", ""}:
        return None
    s = re.sub(r'[$€£¥%\s]', '', s)
    s = s.replace(',', '')
    s = re.split(r'[-–—]', s)[0].strip()
    m = re.search(r'\d+(?:\.\d+)?', s)
    if not m:
        return None
    try:
        float(m.group())
        return m.group()
    except ValueError:
        return None


# ── VENDOR EMAIL GATE ─────────────────────────────────────────────────────────
# A vendor contact on a free / personal provider is almost certainly an
# individual's address, not the business — we must never store or surface those.
# This denylist is a hard safety net behind the prompt: even if Claude returns a
# personal address, _to_vendor_email() drops it before it reaches Xano.

_FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com",
    "yahoo.com", "yahoo.co.uk", "yahoo.ca", "yahoo.com.au", "yahoo.fr",
    "yahoo.de", "yahoo.es", "yahoo.it", "ymail.com", "rocketmail.com",
    "hotmail.com", "hotmail.co.uk", "hotmail.fr", "hotmail.it", "hotmail.es",
    "outlook.com", "outlook.fr", "outlook.es", "outlook.com.br",
    "live.com", "live.co.uk", "live.nl", "msn.com",
    "aol.com", "aim.com",
    "icloud.com", "me.com", "mac.com",
    "proton.me", "protonmail.com", "pm.me",
    "gmx.com", "gmx.net", "gmx.de",
    "mail.com", "email.com", "usa.com",
    "yandex.com", "yandex.ru",
    "zoho.com",
    "tutanota.com", "tuta.com", "tutanota.de",
    "hey.com", "fastmail.com",
    # Consumer ISP / telco mailboxes
    "comcast.net", "verizon.net", "att.net", "sbcglobal.net", "bellsouth.net",
    "cox.net", "charter.net", "earthlink.net", "frontier.com", "windstream.net",
    "optonline.net", "roadrunner.com", "rcn.com", "juno.com", "netzero.net",
    "btinternet.com", "sky.com", "talktalk.net", "virginmedia.com", "ntlworld.com",
    "orange.fr", "free.fr", "wanadoo.fr", "laposte.net", "sfr.fr", "neuf.fr",
    "web.de", "t-online.de", "freenet.de",
    "libero.it", "virgilio.it", "alice.it", "tin.it",
}

# Country-TLD variants of the big consumer hosts (hotmail.com.mx, yahoo.com.ph,
# outlook.de, live.com.au, …) — match the family by domain prefix.
_FREEMAIL_PREFIXES = (
    "gmail.", "yahoo.", "hotmail.", "outlook.", "live.",
    "msn.", "gmx.", "yandex.", "ymail.",
)

_EMAIL_RE = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')


def _to_vendor_email(value):
    """
    Validate and gate a candidate VENDOR contact email.

    Returns a lowercased email string ONLY if it is well-formed AND its domain
    is not a known free / personal / ISP provider. Returns None otherwise, so
    Xano stores NULL rather than a personal address we must never expose to
    users. This is the hard backstop to the prompt-level instruction.
    """
    if not value:
        return None
    s = str(value).strip().strip("<>").strip()
    if s.lower() in _NOT_LISTED:
        return None
    m = _EMAIL_RE.search(s)
    if not m:
        return None
    email  = m.group(0).lower()
    domain = email.rsplit("@", 1)[-1]
    if domain in _FREEMAIL_DOMAINS:
        return None
    if any(domain.startswith(p) for p in _FREEMAIL_PREFIXES):
        return None
    return email


# ── XANO STATUS WRITEBACK ─────────────────────────────────────────────────────

def _update_pdf_status(xano_id, status, error="", cost_usd=0.0,
                       confidentiality_flag=False, confidentiality_evidence="",
                       bump_attempts=True):
    """
    PATCH wptp_pdfs/{xano_id} with the new extraction status fields.
    Returns a status string for logging. Never raises.

    Uses XANO_PATCH_PDF_ENDPOINT if set (preferred — dedicated PATCH route).
    Falls back to XANO_GET_ENDPOINT for backwards compatibility.

    confidentiality_flag/evidence are written for the human triage queue. They
    do NOT hide anything from the front-end — flagged venues stay live until
    someone reviews the list. Early-exit callers (download fail, non-venue, etc.)
    leave these at their False/"" defaults since detection happens in Pass 1.
    """
    patch_base = (
        os.environ.get("XANO_PATCH_PDF_ENDPOINT", "").rstrip("/")
        or os.environ.get("XANO_GET_ENDPOINT", "").rstrip("/")
    )
    if not patch_base:
        return "skip: neither XANO_PATCH_PDF_ENDPOINT nor XANO_GET_ENDPOINT is set"
    if not xano_id:
        return "skip: xano_id is None"

    url = f"{patch_base}/{xano_id}"
    payload = {
        "extraction_status":        status,
        "last_extracted_at":        datetime.now(timezone.utc).isoformat(),
        "last_error":               error[:1000] if error else "",
        "extraction_cost_usd":      round(float(cost_usd), 6),
        "confidentiality_flag":     bool(confidentiality_flag),
        "confidentiality_evidence": (confidentiality_evidence or "")[:1000],
    }
    # The submit-time "batch_submitted" marker passes bump_attempts=False — the real
    # attempt is counted once at ingest, so the marker must not inflate the counter.
    if bump_attempts:
        payload["extraction_attempts"] = 1  # Xano increments server-side (current + 1)
    # Retry on transient 5xx / network errors so a Xano blip doesn't drop the status
    # write (the "Marked 0/N batch_submitted" symptom) or lose an ingest status. 4xx
    # is returned immediately — it won't self-heal.
    last = "no attempt"
    for i in range(3):
        try:
            r = requests.patch(url, json=payload,
                               params={"secret": XANO_MACHINE_SECRET}, timeout=10)
            if r.status_code in (200, 201, 204):
                return f"ok ({r.status_code}) → {url}"
            if r.status_code < 500:
                return f"err {r.status_code}: {r.text[:200]}"
            last = f"err {r.status_code}: {r.text[:200]}"
        except Exception as e:
            last = f"exception: {e}"
        if i < 2:
            time.sleep(1.0 * (i + 1))
    return last


def _compute_cost(usage_dict):
    """Convert a usage dict → USD float."""
    return (
        usage_dict.get("input",        0) * _COST_INPUT       +
        usage_dict.get("output",       0) * _COST_OUTPUT       +
        usage_dict.get("cache_create", 0) * _COST_CACHE_WRITE  +
        usage_dict.get("cache_read",   0) * _COST_CACHE_READ
    )


# ── BLANK-ROW GUARD ───────────────────────────────────────────────────────────
# PDF_ID / VENDOR_ID / VENUE_NAME / Vendor_Category / last_extracted_at are stamped
# by the pipeline, never extracted. A row carrying ONLY those is content-free — the
# exact shape _post_summary wrote 448 times on 2026-07-28 when a non-venue merged
# response fell through the (then missing) __non_venue__ check. Never write one, and
# never call such a write "extracted".
_MEANINGFUL_VENUE_FIELDS = (
    "pricing_year", "venue_type", "venue_space", "max_capacity_seated",
    "admin_fee_pct", "ceremony_fee", "ceremony_fee_type",
    "venue_fee_high_sat", "fb_min_high_sat", "guest_min_high_sat", "per_person_fb_high_sat",
    "venue_fee_low_sat", "fb_min_low_sat", "guest_min_low_sat", "per_person_fb_low_sat",
    "months_highest_pricing", "months_lowest_pricing", "fb_spend_min_type",
    "base_menu_per_person", "base_bar_per_person",
    "additional_fees", "additional_fees_description", "outside_ceremony_space",
    "contact_information",
)
_MEANINGFUL_PACKAGE_FIELDS = (
    "package_name", "package_price", "hours_included", "hourly_rate",
    "overtime_hourly_rate", "team_size", "service_type", "included_services",
    "description", "pricing_year", "contact_information",
    # Added 2026-07-30. Deliberately EXCLUDES package_uid and currency: package_uid
    # always has a value (the slug falls back to "package") and currency defaults to
    # "USD", so either one would make every row look meaningful and silently disable
    # this guard — which is what let 448 blank rows be marked "extracted" on 2026-07-28.
    "package_type", "addon_services", "addons_detail", "package_notes", "vendor_blurb",
    # timing_list is EXCLUDED for the same reason (added 2026-08-02): it is derived from
    # coverage_band + package_type, both already listed above, so it can never be the only
    # signal that a row is meaningful — but it CAN be non-empty on an otherwise blank row
    # whenever hours_included alone parsed, which would defeat the guard.
)


def _has_content(entry, fields):
    """True if `entry` carries at least one non-empty value among `fields`."""
    for f in fields:
        v = (entry or {}).get(f, {})
        v = v.get('value', '') if isinstance(v, dict) else v
        if str(v or '').strip():
            return True
    return False


def _blank_row_reason(entries, category):
    """Empty string if `entries` contain at least one writable row, else a reason.
    Used at every write site so neither the sequential nor the batch path can mark
    a content-free write "extracted"."""
    fields = (_MEANINGFUL_VENUE_FIELDS if category == CAT_VENUE
              else _MEANINGFUL_PACKAGE_FIELDS)
    if not entries:
        return "nothing to post (no entries)"
    if any(_has_content(e, fields) for e in entries):
        return ""
    shape = "venue summary" if category == CAT_VENUE else "package"
    return (f"blank-row guard: {len(entries)} {shape} entr(y/ies) contained no "
            "extracted content — only pipeline-stamped identifiers. Not written.")


# ── ROUND 2 (2026-11-29): separate extras call, price-quote check ────────────

def _extract_extras_separate(client, pdf_b64, venue_name, pdf_text):
    """TULLE_READER_EXTRAS_SEPARATE: one small call AFTER the pricing steps, so the summary and
    pricing passes cannot change. Returns (facts_or_None, note, usage, dropped).
    Caching: the document block carries cache_control like every other pass, but Anthropic's
    cache key starts with the system prompt, and this call has its own system prompt, so the
    PDF is NOT expected to be a cache hit here (UNVERIFIED; the note shows hit/miss)."""
    parsed, note, usage = call_claude(
        client, pdf_b64, reader_r2.EXTRAS_SYSTEM,
        reader_r2.EXTRAS_USER.format(name=venue_name), max_tokens=3500)
    if not isinstance(parsed, dict):
        return None, note, usage, []
    facts, dropped = reader_r2.validate_extras_v2(parsed, pdf_text)
    return facts, note, usage, dropped


def _attach_extra_facts(summary_entries, facts):
    """PDF-level facts go on every summary row (same as the in-prompt path would give)."""
    if not facts:
        return
    for e in summary_entries:
        if isinstance(e, dict):
            e["extra_facts"] = facts
            e["_extra_facts_final"] = True


def _log_flagged_prices(pdf_id, venue_name, flagged):
    """Flagged prices go to the run log (caller emits lines) and, when
    TULLE_FLAGGED_PRICES_LOG is set, one JSON line each to that file for a person."""
    path = os.environ.get("TULLE_FLAGGED_PRICES_LOG", "").strip()
    if not path or not flagged:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            for it in flagged:
                fh.write(json.dumps({"pdf_id": pdf_id, "venue": venue_name, **it}) + "\n")
    except Exception:
        pass


def _run_verify_step(client, pdf_bytes, pdf_b64, pdf_id, venue_name, summary, pricing):
    """TULLE_READER_VERIFY: the one separate step after pricing (see reader_r3). Returns
    (log_lines, out, usage). Never raises for a model/parse problem: an unusable reply leaves a
    loud UNVERIFIED flag and stores nothing as verified. CreditExhausted propagates."""
    usage_box = {}

    def _call(system, user_text, max_tokens):
        parsed, note, usage = call_claude(client, pdf_b64, system, user_text, max_tokens=max_tokens)
        usage_box.update(usage or {})
        return parsed, note, usage

    out = reader_r3.run_verify(_call, PRICING_PROMPT, venue_name, summary, pricing, pdf_bytes)
    lines = []
    for a in out["audit"]:
        lines.append("verify: " + a)
    n_ok = sum(1 for r in out["results"].values() if r.get("status") == "verified")
    n_ocr = sum(1 for r in out["results"].values() if r.get("status") == "ocr")
    n_self = sum(1 for r in out["results"].values() if r.get("mode") == "self-reported")
    lines.append("verify: %d figure(s) asked, %d verified in the text layer, %d verified by local OCR, "
                 "%d unverified (%d of them only self-reported by the model); every value KEPT as stored%s"
                 % (len(out["figures"]), n_ok, n_ocr, len(out["flagged"]), n_self, out["note"]))
    for f in out["flagged"]:
        lines.append("  unverified, kept, for a person to check: %s / %s = %s (%s)"
                     % (f.get("where", ""), f["field"], f["value"], f["reason"]))
    _log_flagged_prices(pdf_id, venue_name, out["flagged"])
    for d in out["dropped"]:
        lines.append("  extras: %s -> unknown (%s)" % (d["field"], d["why"]))
    return lines, out, usage_box


_COLUMN_PROBE = {}


def _endpoint_has_column(endpoint, column, env_override):
    """One cached read of one row: True only if that row carries the key. env_override =1/0
    forces it. Any error or empty table -> False (the column is simply not written)."""
    ov = os.environ.get(env_override, "").strip().lower()
    if ov in ("1", "true", "yes", "on"):
        return True
    if ov in ("0", "false", "no", "off"):
        return False
    key = (endpoint, column)
    if key in _COLUMN_PROBE:
        return _COLUMN_PROBE[key]
    found = False
    try:
        r = requests.get(endpoint, params={"page": 1, "per_page": 1,
                                           "secret": XANO_MACHINE_SECRET}, timeout=20)
        r.raise_for_status()
        d = r.json()
        rows = d if isinstance(d, list) else (d.get("items") or d.get("data") or d.get("result") or [])
        found = bool(rows) and isinstance(rows[0], dict) and column in rows[0]
    except Exception:
        found = False
    _COLUMN_PROBE[key] = found
    return found


# ── XANO POST ─────────────────────────────────────────────────────────────────

_EXTRA_FACTS_COL = {}


def _t36_has_extra_facts_column(endpoint):
    """Feature check for the optional JSON column extra_facts on table 36, so deploying
    before the schema change is harmless. TULLE_T36_EXTRA_FACTS=1/0 overrides. Otherwise
    ONE read of one row (cached per process): True only if that row has the key. Any
    error or an empty table -> False (extra_facts is simply not written)."""
    ov = os.environ.get("TULLE_T36_EXTRA_FACTS", "").strip().lower()
    if ov in ("1", "true", "yes", "on"):
        return True
    if ov in ("0", "false", "no", "off"):
        return False
    if endpoint in _EXTRA_FACTS_COL:
        return _EXTRA_FACTS_COL[endpoint]
    found = False
    try:
        r = requests.get(endpoint, params={"page": 1, "per_page": 1,
                                           "secret": XANO_MACHINE_SECRET}, timeout=20)
        r.raise_for_status()
        d = r.json()
        rows = d if isinstance(d, list) else (d.get("items") or d.get("data") or d.get("result") or [])
        found = bool(rows) and isinstance(rows[0], dict) and "extra_facts" in rows[0]
    except Exception:
        found = False
    _EXTRA_FACTS_COL[endpoint] = found
    return found


def _post_summary(entries, classification, timestamp):
    summary_endpoint = os.environ["XANO_SUMMARY_ENDPOINT"]
    ok = fail = 0
    venue_offering    = ""
    venue_attributes  = ""
    category          = ""
    description       = ""
    preferred_vendors = ""
    if classification:
        venue_offering    = classification.get("venue_offering",    {}).get("value", "")
        venue_attributes  = classification.get("venue_attributes",  {}).get("value", "")
        category          = classification.get("category",          {}).get("value", "")
        description       = classification.get("description",       {}).get("value", "")
        preferred_vendors = classification.get("preferred_vendors", {}).get("value", "")

    for e in entries:
        def v(key):
            raw = _clean(e.get(key, {}).get("value", ""))
            if key in NUMERIC_FIELDS:
                return _to_number(raw)
            return raw

        if not _has_content(e, _MEANINGFUL_VENUE_FIELDS):
            fail += 1          # counted as a failure so status can never be "extracted"
            continue

        payload = {
            "PDF_ID":                                                  e.get("pdf_id",     {}).get("value", ""),
            "VENDOR_ID":                                               e.get("vendor_id",  {}).get("value", ""),
            "VENUE_NAME":                                              e.get("venue_name", {}).get("value", ""),
            "Pricing_Year":                                            v("pricing_year"),
            "Venue_Type":                                              v("venue_type"),
            "Venue_Offering":                                          _clean(venue_offering),
            "Venue_Attributes":                                        _clean(venue_attributes),
            "CATEGORY":                                                _clean(category),
            "Description":                                             _clean(description),
            "Preferred_Vendors":                                       _clean(preferred_vendors),
            "Admin_Service_Fee":                                       v("admin_fee_pct"),
            "Ceremony_Fee":                                            v("ceremony_fee"),
            "Ceremony_fee_Type":                                       v("ceremony_fee_type"),
            "Venue_Space_Name":                                        v("venue_space"),
            "Max_Capacity_Seated":                                     v("max_capacity_seated"),
            "Venue_Fee_on_a_Peak_Season_Saturday":                     v("venue_fee_high_sat"),
            "Food_and_Beverage_Min_on_a_Peak_Season_Saturday":         v("fb_min_high_sat"),
            "Guest_Min_Highest_Sat":                                   v("guest_min_high_sat"),
            "Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday":  v("per_person_fb_high_sat"),
            "Months__Highest_Pricing":                                 v("months_highest_pricing"),
            "Venue_Fee_on_Lowest_Saturday":                            v("venue_fee_low_sat"),
            "Food_and_Beverage_Min_on_Lowest_Saturday":                v("fb_min_low_sat"),
            "Guest_Min_Lowest_Sat":                                    v("guest_min_low_sat"),
            "Per_Person_Food_and_Beverage_on_Lowest_Saturday":         v("per_person_fb_low_sat"),
            "Months__Lowest_Pricing":                                  v("months_lowest_pricing"),
            "FB_Spend_Min_Type":                                       v("fb_spend_min_type"),
            "Base_Menu_Fee_Per_Person":                                v("base_menu_per_person"),
            "Base_Bar_Package_Per_Person":                             v("base_bar_per_person"),
            "Additional_Fees":                                         v("additional_fees"),
            "Additional_Fees_Description":                             v("additional_fees_description"),
            "Outside_Ceremony_Space":                                  v("outside_ceremony_space"),
            "Contact_Information":                                     _to_vendor_email(e.get("contact_information", {}).get("value", "")),
            "confidentiality_flag":                                    _is_yes(e.get("confidentiality_risk", {}).get("value", "")),
            "last_extracted_at":                                       timestamp[:10],
        }
        _fix_fb_min_type(payload)
        if ((reader_fixes.extras_enabled() or reader_r2.extras_separate_enabled())
                and _t36_has_extra_facts_column(summary_endpoint)):
            if e.get("_extra_facts_final"):
                _ef = e.get("extra_facts")      # already checked against the PDF text
            elif reader_r2.extras_separate_enabled():
                _ef = None                      # separate mode never stores an unchecked object
            else:
                _ef = reader_fixes.validate_extra_facts(e.get("extra_facts"))
            if _ef:
                payload["extra_facts"] = _ef
        if reader_fixes.currency_enabled() and v("currency") and v("currency").upper() != "USD":
            payload["Currency"] = v("currency").upper()   # t36 has a Currency column; non-USD only
        if _post_row(summary_endpoint, payload):
            ok += 1
        else:
            fail += 1
    return ok, fail


# A per-head food minimum above this is not a per-head figure. National median is
# $160/head and NY p75 is $285 (Xano table 63), so this sits ~7x above the priciest
# real market. Kept identical to the PP_CEILING in fn54 rebuild_venue_spaces.
_FB_PER_HEAD_CEILING = 2000


def _fix_fb_min_type(payload):
    """Force FB_Spend_Min_Type to 'Overall Min Spend' when the minimum is plainly a total.

    The prompt asks the model which of two things the F&B minimum is, and it gets this
    wrong in the expensive direction: a venue quoting "$240pp with a 100 guest minimum"
    has a 24,000 TOTAL floor, but the model sees a per-person quote and answers
    "Per Person Min". Downstream, fn56 computes
        food = per_person ? max(pp*g, fb_min*g) : max(pp*g, fb_min)
    so the 24,000 is multiplied by the guest count a second time. Please Touch Museum
    (V2371) rendered $1,200,000 of food at 50 guests instead of $24,000, and re-extraction
    runs on 2026-06-04 and 2026-06-25 put 112 rows into this state.

    Two rules, matching fn54's guard so the two layers cannot disagree:
      1. The minimum is above a plausible per-head ceiling.
      2. The minimum equals per-head x guest-minimum, i.e. it is a derived total.

    Mutates payload in place. Deliberately does NOT touch a minimum below the ceiling
    that fails rule 2 - genuine per-head minimums exist (~5,700 rows) and are correct.
    """
    if str(payload.get("FB_Spend_Min_Type", "")).strip().lower()[:10] != "per person":
        return

    def _num(key):
        try:
            return float(payload.get(key) or 0)
        except (TypeError, ValueError):
            return 0.0

    fb_min = _num("Food_and_Beverage_Min_on_a_Peak_Season_Saturday")
    if fb_min <= 0:
        return

    per_head = _num("Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday")
    guest_min = _num("Guest_Min_Highest_Sat")

    is_total = fb_min > _FB_PER_HEAD_CEILING
    if not is_total and per_head > 0 and guest_min > 0:
        is_total = abs(fb_min - per_head * guest_min) <= max(1.0, 0.01 * fb_min)

    if is_total:
        payload["FB_Spend_Min_Type"] = "Overall Min Spend"


def _post_row(endpoint, payload, attempts=4):
    """POST one row to Xano, retrying transient failures. Returns True on success.

    Xano's public API intermittently returns 502/503 under burst load (documented
    behaviour on this workspace), and a plain single-attempt POST silently DROPS
    the row: the run reports 'partial' and the data is simply gone. Observed live
    on 2026-07-27 — a 16-row package post lost its first 2 rows to a 5xx while the
    other 14 succeeded. Retrying with backoff is the difference between a complete
    extraction and a quietly incomplete one across a 698-PDF backfill.
    """
    delay = 1.0
    for attempt in range(attempts):
        try:
            r = requests.post(endpoint, json=payload,
                              params={"secret": XANO_MACHINE_SECRET}, timeout=20)
            if r.status_code in (200, 201):
                return True
            # 4xx other than 429 is a bad payload — retrying will not help.
            if 400 <= r.status_code < 500 and r.status_code != 429:
                return False
        except Exception:
            pass
        if attempt < attempts - 1:
            time.sleep(delay + random.uniform(0, 0.4))
            delay = min(delay * 2, 8)
    return False


def _purge_package_rows(pdf_id, vendor_id, category, log=None):
    """Delete this PDF's existing P/E package rows from table 36 before re-writing them.

    Table 36 appends with no dedupe, and a 🎯 Specific-PDF-IDs re-run skips the
    already-extracted check entirely — so re-running a PDF used to silently double its
    rows (V3961 carried literal duplicate tiers from exactly that). Purging first makes
    a re-run idempotent and frees the Package_UIDs.

    Uses the existing public CRUD rather than a bespoke purge endpoint: GET by vendor_id,
    then DELETE by row id. The row selection happens HERE, in Python, so it can be
    asserted and logged per row — safer than a Xano where-clause, where one wrong/empty
    parameter could match venue rows.

    Returns (deleted, failed). Never deletes a row that isn't this PDF's, and never
    a row whose Vendor_Category isn't Photography/Entertainment.
    """
    say = log if callable(log) else (lambda m: None)
    if category not in (CAT_PHOTOGRAPHY, CAT_ENTERTAINMENT):
        return 0, 0                       # venue rows are not managed here, ever
    base = os.environ["XANO_SUMMARY_ENDPOINT"]

    try:
        # The secret is REQUIRED: this endpoint was secret-gated on 2026-08-30 and this
        # one call site was missed, so every P/E purge lookup 401'd ("purge: lookup
        # failed (401)") and silently disabled the re-run guard below — while the DELETE
        # a few lines down kept sending it. Without the secret the purge never runs and
        # re-extracting a PDF duplicates its package tiers (the V3961 symptom).
        r = requests.get(base, params={"vendor_id": vendor_id,
                                       "secret": XANO_MACHINE_SECRET}, timeout=30)
        if r.status_code != 200:
            say(f"   ⚠  purge: lookup failed ({r.status_code}) — not purging, "
                f"re-run may duplicate rows")
            return 0, 1
        rows = r.json() or []
    except Exception as ex:
        say(f"   ⚠  purge: lookup error {ex} — not purging, re-run may duplicate rows")
        return 0, 1

    if not isinstance(rows, list):
        say("   ⚠  purge: unexpected lookup shape — not purging")
        return 0, 1

    doomed = [
        row for row in rows
        if isinstance(row, dict)
        and str(row.get("PDF_ID") or "").strip() == str(pdf_id).strip()
        and str(row.get("Vendor_Category") or "").strip() in (CAT_PHOTOGRAPHY,
                                                             CAT_ENTERTAINMENT)
        and row.get("id")
    ]
    if not doomed:
        return 0, 0

    deleted = failed = 0
    for row in doomed:
        try:
            d = requests.delete(f"{base}/{row['id']}",
                                params={"secret": XANO_MACHINE_SECRET}, timeout=30)
            if d.status_code in (200, 201, 204):
                deleted += 1
            else:
                failed += 1
                say(f"   ⚠  purge: delete {row['id']} failed ({d.status_code})")
        except Exception as ex:
            failed += 1
            say(f"   ⚠  purge: delete {row['id']} error {ex}")
    if deleted:
        say(f"   🧹 purged {deleted} existing {category} row(s) for {pdf_id}")
    return deleted, failed


def _post_packages(entries, timestamp, log=None):
    """POST Photography / Entertainment package rows to table 36 (one row per tier).

    Same endpoint as _post_summary — table 36 is the single source of truth for every
    category, discriminated by Vendor_Category. The venue-only columns are left unset.
    Table 37 (venue_pricing) is NOT written: the package tiers already are the pricing
    grid for these categories.

    Purges this PDF's prior package rows first (see _purge_package_rows), so the append
    semantics no longer duplicate on re-run.
    """
    summary_endpoint = os.environ["XANO_SUMMARY_ENDPOINT"]
    say = log if callable(log) else (lambda m: None)
    ok = fail = 0

    # Purge once per (pdf, category) before the first write.
    first = next((e for e in entries or [] if isinstance(e, dict)), None)
    if first:
        _purge_package_rows(
            first.get('pdf_id', {}).get('value', ''),
            first.get('vendor_id', {}).get('value', ''),
            first.get('vendor_category', {}).get('value', ''),
            log=say)

    seen_uids = set()
    for e in entries:
        def v(key):
            raw = _clean(e.get(key, {}).get('value', ''))
            if key in NUMERIC_FIELDS:
                return _to_number(raw)
            return raw

        if not _has_content(e, _MEANINGFUL_PACKAGE_FIELDS):
            fail += 1          # counted as a failure so status can never be "extracted"
            continue

        # Writer-side uniqueness. _package_uid already dedupes within a sheet; this is
        # the backstop that guarantees it, since no unique DB index can (a `text Foo?`
        # column stores "" not NULL, so an index would collide across ~24k venue rows).
        uid = v('package_uid')
        if uid and uid in seen_uids:
            say(f"   ⚠  duplicate Package_UID {uid} collapsed (not written)")
            continue
        if uid:
            seen_uids.add(uid)

        # Currency guard. P4511/P4515 each wrote 234375 for a Spanish-language sheet —
        # almost certainly MXN (~$13.7k USD) ingested as dollars. There is no FX
        # conversion here on purpose: a wrong number is worse than a missing one, so a
        # non-USD row keeps every other field but surrenders Package_Price, and the raw
        # amount is preserved as prose so nothing is lost.
        #
        # Package_Price lands as 0, not NULL — the column is int/nullable:false/default:0,
        # so Xano coerces None (verified 2026-07-30). That is the right outcome anyway:
        # 0 already means "no usable stated price" everywhere else in the stack, and both
        # readers skip it (ep119 filters Package_Price >= 1; fn21 only pushes values > 0).
        currency = (v('currency') or "USD").upper()
        price = v('package_price')
        notes = v('package_notes')
        if currency != "USD":
            raw_price = _clean(e.get('package_price', {}).get('value', ''))
            if raw_price:
                stamp = f"Price as printed: {raw_price} {currency}."
                notes = f"{notes} {stamp}".strip() if notes else stamp
            say(f"   ⚠  non-USD sheet ({currency}) — Package_Price suppressed for "
                f"{v('package_name') or 'unnamed tier'}")
            price = None

        payload = {
            "PDF_ID":               e.get('pdf_id',        {}).get('value', ''),
            "VENDOR_ID":            e.get('vendor_id',     {}).get('value', ''),
            "VENUE_NAME":           e.get('vendor_name',   {}).get('value', ''),
            "Vendor_Category":      e.get('vendor_category', {}).get('value', ''),
            "Pricing_Year":         v('pricing_year'),
            "Description":          v('description'),
            "Vendor_Blurb":         v('vendor_blurb'),
            "Package_UID":          uid,
            "Package_Name":         v('package_name'),
            "Package_Price":        price,
            "Currency":             currency,
            "Hours_Included":       v('hours_included'),
            "Coverage_Band":        v('coverage_band'),
            "Package_Type":         v('package_type'),
            # Timing_List merges the two above into the single facet the WeWeb "Package
            # Timing" panel filters on. See _TIMING_PACKAGE_TYPES.
            "Timing_List":          _split_multi(v('timing_list')),
            "Hourly_Rate":          v('hourly_rate'),
            "Overtime_Hourly_Rate": v('overtime_hourly_rate'),
            "Team_Size":            v('team_size'),
            "Service_Type":         v('service_type'),
            # Both the ";"-joined text (what raw consumers already read) and the
            # list-style columns ep119 filters on.
            "Included_Services":    v('included_services'),
            "Included_List":        _split_multi(v('included_services')),
            "Addons_List":          _split_multi(v('addon_services')),
            "Offers_List":          _split_multi(v('offers_list')),
            "Addons_Detail":        v('addons_detail'),
            "Package_Notes":        notes,
            "Contact_Information":  _to_vendor_email(
                e.get('contact_information', {}).get('value', '')),
            "confidentiality_flag": _is_yes(
                e.get('confidentiality_risk', {}).get('value', '')),
            "last_extracted_at":    timestamp[:10],
        }
        if _post_row(summary_endpoint, payload):
            ok += 1
        else:
            fail += 1
    return ok, fail


def _post_pricing_grid(rows, pdf_id, vendor_id, venue_name, timestamp):
    pricing_endpoint = os.environ["XANO_PRICING_ENDPOINT"]
    ok = fail = 0
    for row in rows:
        day   = row.get("Day_of_Week", "")
        month = row.get("Month", "")
        if not day or day.lower() in {"all", "any", "everyday", "all days", "any day"}:
            day = "Everyday"
        elif day not in DAYS:
            day = "Weekday"
        if month not in MONTHS and month != "All":
            month = "All"
        def r(key, default=""):
            return _clean(row.get(key, default))

        payload = {
            "PDF_ID": pdf_id, "Vendor_ID": vendor_id, "Venue_Name": venue_name,
            "Venue_Space_Name":            r("Venue_Space_Name"),
            "Max_Capacity_Seated":         r("Max_Capacity_Seated"),
            "Day_of_Week":                 day,
            "Month":                       month,
            "Meal_Type":                   r("Meal_Type") or "Dinner",
            "Guest_Min":                   r("Guest_Min"),
            "Guest_Max":                   r("Guest_Max"),
            "Venue_Fee":                   r("Venue_Fee"),
            "Venue_Fee_Type":              r("Venue_Fee_Type"),
            "FB_Min":                      r("FB_Min"),
            "FB_Min_Type":                 r("FB_Min_Type"),
            "Per_Person_FB":               r("Per_Person_FB"),
            "Base_Menu_Per_Person":        r("Base_Menu_Per_Person"),
            "Base_Bar_Per_Person":         r("Base_Bar_Per_Person"),
            "Ceremony_Fee":                r("Ceremony_Fee"),
            "Ceremony_Fee_Type":           r("Ceremony_Fee_Type"),
            "Admin_Fee_Pct":               r("Admin_Fee_Pct"),
            "Tax_Pct":                     r("Tax_Pct"),
            "Service_Fee_Pct":             r("Service_Fee_Pct"),
            "Additional_Fees":             r("Additional_Fees"),
            "Additional_Fees_Description": r("Additional_Fees_Description"),
            "Notes":                       r("Notes"),
            "last_extracted_at":           timestamp,
        }
        if (reader_r3.verify_enabled() and row.get("Flagged_Prices")
                and _endpoint_has_column(pricing_endpoint, "Flagged_Prices", "TULLE_T37_FLAGGED")):
            payload["Flagged_Prices"] = reader_r2.flagged_to_text(row["Flagged_Prices"])
        if _post_row(pricing_endpoint, payload):
            ok += 1
        else:
            fail += 1
    return ok, fail


# Shared machine-caller secret. Several of the endpoints this pipeline reads were gated on
# 2026-08-30 (wptp_pdfs alone returns ~8.6 MB including every Drive link, and was anonymous).
# The pipeline holds no Xano USER token, so those endpoints use the secret convention rather
# than auth="user" — putting user auth on wptp_pdfs is what took batch-ingest down with
# "INGEST FAILED - 401 Unauthorized". Same value as the dashboard's ANALYTICS_EXPORT_SECRET.
XANO_MACHINE_SECRET = os.environ.get(
    "ANALYTICS_EXPORT_SECRET",
    "",
)


def _fetch_xano_pages(endpoint, per_page=500):
    """Fetch all pages from a Xano endpoint. Yields (all_rows_so_far, page_num) tuples for progress.

    Sends the machine secret on every call. Endpoints that declare no `secret` input ignore
    the extra query param, and because Xano's response cache keys on declared INPUTS only, an
    ignored param cannot fragment their cache — so this is safe to send unconditionally
    rather than maintaining a list of which endpoints are gated."""
    all_rows = []
    page = 1
    while True:
        # Retry with jittered backoff: Xano throws transient 502/503 Bad Gateway
        # under load, and a single bad page must not abort the whole run. 8 attempts
        # with up to ~30s backoff rides out blips lasting a couple of minutes.
        for attempt in range(8):
            try:
                resp = requests.get(
                    endpoint,
                    params={"page": page, "per_page": per_page,
                            "secret": XANO_MACHINE_SECRET},
                    timeout=30,
                )
                resp.raise_for_status()
                break
            except Exception:
                if attempt == 7:
                    raise
                time.sleep(min(30, 2 * (attempt + 1)) + random.uniform(0, 2))
        data  = resp.json()
        batch = data if isinstance(data, list) else (data.get("items") or data.get("data") or data.get("result") or [])
        if not batch:
            break
        all_rows.extend(batch)
        yield all_rows, page
        if len(batch) >= per_page * 2 or len(batch) < per_page:
            break
        page += 1
        time.sleep(0.3)


# ── SHARED STARTUP-STATE CACHE ───────────────────────────────────────────────
# Every worker used to full-scan wptp_pdfs + the summary table + venue categories
# at startup, so an 8-12 worker launch fired ~300-400 concurrent list GETs at Xano
# (the documented 502 trigger that WORKER_STAGGER_SECONDS papers over).
# launch_parallel now calls prefetch_shared_xano_state() ONCE before spawning;
# workers read the disk cache instead of re-fetching. Dashboard/single runs that
# find no fresh cache just fetch live as before.

_SHARED_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".xano_cache")
_SHARED_CACHE_TTL = 900  # seconds — workers start within ~2 min of the prefetch


def _shared_cache_read(name, ttl=_SHARED_CACHE_TTL):
    """Return cached JSON payload for `name`, or None if missing/stale/unreadable."""
    path = os.path.join(_SHARED_CACHE_DIR, f"{name}.json")
    try:
        if time.time() - os.path.getmtime(path) <= ttl:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return None


def _shared_cache_write(name, data):
    """Atomically write a JSON cache file (tmp + rename); failures are non-fatal."""
    try:
        os.makedirs(_SHARED_CACHE_DIR, exist_ok=True)
        tmp = os.path.join(_SHARED_CACHE_DIR, f".{name}.{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, os.path.join(_SHARED_CACHE_DIR, f"{name}.json"))
    except Exception:
        pass


def prefetch_shared_xano_state():
    """Fetch the three Xano datasets every worker needs at startup and cache them
    to disk, so a parallel launch hits Xano with ONE set of scans instead of N.
    Returns a short human-readable summary string. Raises on pdf-list failure
    (the launch can't proceed without it); the summary list fails soft. The
    category map does NOT fail soft: if the endpoint is configured but returns
    nothing, no cache file is written and the summary says so, because every
    worker will (correctly) abort rather than run with an all-Venue default."""
    get_endpoint = os.environ["XANO_GET_ENDPOINT"]
    all_rows = []
    for all_rows, _ in _fetch_xano_pages(get_endpoint):
        pass
    _shared_cache_write("wptp_pdfs", all_rows)

    summary_ids = []
    try:
        summary_endpoint = os.environ.get("XANO_SUMMARY_ENDPOINT", "").strip()
        if summary_endpoint:
            existing = []
            for existing, _ in _fetch_xano_pages(summary_endpoint):
                pass
            summary_ids = sorted({
                str(r.get('PDF_ID') or r.get('pdf_id') or '').strip()
                for r in existing
            } - {''})
            _shared_cache_write("summary_pdf_ids", summary_ids)
    except Exception:
        pass

    vendor_categories = _fetch_vendor_categories()
    if vendor_categories:
        _shared_cache_write("vendor_categories", vendor_categories)
    elif vendor_categories == {}:
        # Configured but unreachable. Do NOT write a cache file — workers must see
        # the live failure and abort rather than run with an all-Venue default.
        return (f"{len(all_rows)} wptp_pdfs rows, {len(summary_ids)} extracted PDF_IDs, "
                f"⚠ CATEGORY MAP UNAVAILABLE — workers will abort. Fix the endpoint "
                f"before launching.")

    by_cat = collections.Counter(_category_of(vendor_categories, v)
                                 for v in (vendor_categories or {}))
    cat_summary = ", ".join(f"{n} {c}" for c, n in sorted(by_cat.items())) or "none"
    return (f"{len(all_rows)} wptp_pdfs rows, {len(summary_ids)} extracted PDF_IDs, "
            f"{len(vendor_categories or {})} in-scope vendor ids ({cat_summary}) "
            f"cached to {_SHARED_CACHE_DIR}")


def _split_categories(raw):
    """Table 11's Category column holds comma-joined multi-category values for a
    minority of vendors ("Venue, Food and Beverage", "Entertainment, Photography").
    Split so those vendors are not silently dropped by an exact-string compare."""
    return [p.strip() for p in str(raw or '').split(',') if p.strip()]


def _resolve_category(raw):
    """Map a raw table-11 Category value to one canonical SUPPORTED_CATEGORIES
    entry, or None if this vendor is out of scope for extraction.

    Multi-category vendors resolve to whichever supported category is listed
    first, so "Venue, Food and Beverage" -> "Venue". Comparison is
    case-insensitive because the column has no trim/case validator."""
    for part in _split_categories(raw):
        for canon in SUPPORTED_CATEGORIES:
            if part.lower() == canon.lower():
                return canon
    return None


def _fetch_vendor_categories():
    """Return {Vendor_ID: {"category": ..., "ent_type": [...]}} for every vendor
    whose mapping Category is in SUPPORTED_CATEGORIES.

    `ent_type` is the normalized Type_of_Entertainment seed (DJ / Band / Ensemble /
    Soloist as submitted at upload). It is used ONLY as a fallback when an
    Entertainment PDF does not state its own service type — see _extract_packages.

    Reads the slim categories endpoint (Vendor_ID + Category only) — the same
    Xano endpoint 177 as before; it always returned every category, the pipeline
    just used to throw the non-venue rows away.

    Return contract is THREE-state and callers MUST honour it:
      None  — no categories endpoint configured. The filter is deliberately
              disabled (local/dev runs); every PDF resolves to Venue as before.
      {}    — endpoint IS configured but unreachable, errored, or returned no
              in-scope vendors. This is a FAILURE, not "no filter": callers must
              ABORT. Treating it as "gate nothing" is what routed 464
              Photography/Entertainment PDFs through the Venue prompt on
              2026-07-28 and wrote 448 blank rows marked "extracted".
      dict  — usable {Vendor_ID: {"category": ..., "ent_type": [...]}} map.
    """
    endpoint = (os.environ.get("XANO_VENDOR_CATEGORIES_ENDPOINT", "").strip()
                or os.environ.get("XANO_VENUE_CATEGORIES_ENDPOINT", "").strip())
    if not endpoint:
        return None
    try:
        all_rows = []
        for all_rows, _ in _fetch_xano_pages(endpoint):
            pass
        if not all_rows:
            # Answered, but with nothing. Distinct from the exception path below and
            # just as fatal, so say which one it was.
            print(f"⚠ vendor categories: endpoint returned 0 rows — {endpoint}", flush=True)
        out = {}
        for r in all_rows:
            vid = str(r.get('Vendor_ID') or r.get('vendor_id') or '').strip()
            if not vid:
                continue
            cat = _resolve_category(r.get('Category') or r.get('category'))
            if cat:
                out[vid] = {
                    "category": cat,
                    "ent_type": _seed_service_types_from_entertainment(
                        r.get('Type_of_Entertainment') or ''),
                }
        return out          # {} here means the endpoint answered with nothing → fatal
    except Exception as e:
        # Say WHAT broke, not just that something did. Callers turn {} into
        # "vendor category map unavailable" and abort — a correct but undiagnosable
        # message. On 2026-08-06 that message was the ONLY symptom of endpoint 177
        # returning 502 (table 11 had grown to ~191 MB per unpaginated scan), and it
        # cost three failed ingest attempts and an afternoon to trace, because the
        # status code was swallowed right here. The HTTP status is the whole clue.
        status = getattr(getattr(e, "response", None), "status_code", None)
        print(f"⚠ vendor categories FETCH FAILED — {type(e).__name__}"
              f"{f' HTTP {status}' if status else ''}: {str(e)[:200]}\n"
              f"   endpoint: {endpoint}\n"
              f"   Callers will abort (fail-closed). Curl that URL directly to confirm.",
              flush=True)
        return {}


def _load_vendor_categories():
    """Shared-cache-then-live load of the vendor category map. Propagates
    _fetch_vendor_categories' three-state contract verbatim (None = unset,
    {} = unavailable → abort, dict = usable)."""
    cached = _shared_cache_read("vendor_categories")
    if cached:
        return dict(cached)
    return _fetch_vendor_categories()


def _category_of(vendor_categories, vendor_id, default=None):
    """Read the category out of the map produced by _fetch_vendor_categories.

    `vendor_categories` of None means the category filter is disabled (endpoint
    unset) — everything resolves to `default`/Venue. An unavailable map ({}) must
    have aborted the run before reaching here (see _load_vendor_categories)."""
    entry = (vendor_categories or {}).get(vendor_id)
    if entry is None:
        return default if default is not None else CAT_VENUE
    if not isinstance(entry, dict):
        raise TypeError(
            f"vendor_categories entry for {vendor_id!r} is {type(entry).__name__}, "
            "expected dict — stale .xano_cache/vendor_categories.json; delete it "
            "and re-run prefetch_shared_xano_state()")
    return entry.get("category") or (default if default is not None else CAT_VENUE)


def _ent_type_hint(vendor_categories, vendor_id):
    """Normalized Type_of_Entertainment seed values for a vendor, or []."""
    entry = (vendor_categories or {}).get(vendor_id)
    if isinstance(entry, dict):
        return entry.get("ent_type") or []
    return []


# ── BATCH API HELPERS ────────────────────────────────────────────────────────
# 50% cost reduction by submitting via the Batch API (async, up to 24hr).
# Pass 4 (classification) uses Haiku. Pass 2 (grid structure) is skipped —
# PRICING_PROMPT_DIRECT handles it directly. Net: ~55-60% cheaper.

def _parse_batch_text(text):
    """JSON-parse a raw Claude batch response text (same cleanup as _call_claude_messages)."""
    if not text:
        return None
    try:
        return reader_fixes.parse_model_json(text)
    except Exception:
        return None


def _upload_pdf_file(client, pdf_bytes, name):
    """Upload PDF bytes to the Files API → (file_id, error). Retries on the beta
    rate limit (~100 uploads/min) and transient errors."""
    last = None
    for attempt in range(4):
        try:
            up = client.beta.files.upload(
                file=(name, io.BytesIO(pdf_bytes), "application/pdf"))
            return up.id, None
        except Exception as e:
            last = e
            time.sleep(1.5 * (attempt + 1))   # back off (rate limit / transient)
    return None, str(last)


def _recent_uploads(client, max_age_hours=24):
    """{filename: file_id} for Files-API uploads newer than max_age_hours, newest kept
    per filename. Lets a re-submit skip PDFs a failed batch create already uploaded.
    Best effort: any listing error returns {} and the submit uploads as before."""
    cutoff = datetime.now(timezone.utc).timestamp() - max_age_hours * 3600
    out, seen_at = {}, {}
    try:
        for f in client.beta.files.list(limit=1000):
            created = getattr(f, "created_at", None)
            ts = created.timestamp() if hasattr(created, "timestamp") else 0
            name = getattr(f, "filename", "") or ""
            if ts < cutoff or not name:
                continue
            if ts > seen_at.get(name, 0):
                out[name], seen_at[name] = f.id, ts
    except Exception:
        return {}
    return out


# Batch API custom_id rule is ^[a-zA-Z0-9_-]{1,64}$. The builders append at most 4
# characters ("__p1"), so a PDF_ID is usable as long as it fits in 60.
_CUSTOM_ID_SAFE = re.compile(r'^[a-zA-Z0-9_-]{1,60}$')


def _build_extras_batch_request(file_id, pdf_id, venue_name):
    """TULLE_READER_EXTRAS_SEPARATE: the extras as their OWN request (custom_id __x), so the
    summary/pricing requests are untouched. Same Files-API document as the other requests."""
    return {
        "custom_id": f"{pdf_id}__x",
        "params": {
            "model": _MODEL_SONNET, "max_tokens": 3500, "system": reader_r2.EXTRAS_SYSTEM,
            "messages": [{"role": "user", "content": [
                {"type": "document", "source": {"type": "file", "file_id": file_id}},
                {"type": "text", "text": reader_r2.EXTRAS_USER.format(name=venue_name)},
            ]}],
        },
    }


def _build_batch_requests(file_id, pdf_id, vendor_id, venue_name, page_count=None):
    """Return 3 batch request dicts for one PDF: Pass 1 (summary/Sonnet), Pass 3
    (pricing/Sonnet), Pass 4 (classification/Haiku).

    The PDF is referenced by Files-API file_id (no base64), so each request is a
    few KB — big batches stay well under the 256MB cap. Otherwise this matches the
    known-good base64 path exactly (plain string system prompts, no cache_control)
    so file_id is the only variable vs the batch that processed with 0 errors."""
    doc_block = {
        "type": "document",
        "source": {"type": "file", "file_id": file_id},
    }
    return [
        {
            "custom_id": f"{pdf_id}__p1",
            "params": {
                "model": _MODEL_SONNET, "max_tokens": _summary_max_tokens(), "system": SUMMARY_PROMPT,
                "messages": [{"role": "user", "content": [
                    doc_block,
                    {"type": "text", "text": (
                        f'PDF_ID="{pdf_id}", Vendor_ID="{vendor_id}", venue="{venue_name}". '
                        'Return only JSON.')},
                ]}],
            },
        },
        {
            "custom_id": f"{pdf_id}__p3",
            "params": {
                "model": _MODEL_SONNET, "max_tokens": reader_fixes.scaled_max_tokens(page_count, 8000, pricing=True),
                "system": PRICING_PROMPT_DIRECT,
                "messages": [{"role": "user", "content": [
                    doc_block,
                    {"type": "text", "text": (
                        f'Extract all pricing. Venue="{venue_name}", PDF_ID="{pdf_id}". '
                        'Return only the JSON array.')},
                ]}],
            },
        },
        {
            "custom_id": f"{pdf_id}__p4",
            "params": {
                "model": _MODEL_HAIKU, "max_tokens": 1000, "system": CLASSIFICATION_PROMPT,
                "messages": [{"role": "user", "content": [
                    doc_block,
                    {"type": "text", "text": (
                        f'Classify venue offering and attributes for "{venue_name}". '
                        'Return only JSON.')},
                ]}],
            },
        },
    ]


def _build_merged_batch_request(file_id, pdf_id, vendor_id, venue_name,
                                category=CAT_VENUE, page_count=None):
    """ONE request per PDF (vs 3) — summary + pricing + classification in a single
    Sonnet response, so the PDF is sent once. ~half the per-PDF input cost. custom_id
    ends in __m; process_batch_results splits the response back into p1/p3/p4.

    For Photography / Entertainment the merged venue prompt does not apply: those
    PDFs get the single category prompt, which already returns everything in one
    object. custom_id ends in __k ("packages") so the ingest routes it to
    _post_packages instead of the venue writers."""
    if category in PROMPT_BY_CATEGORY:
        expected = "photography" if category == CAT_PHOTOGRAPHY else "entertainment"
        return [{
            "custom_id": f"{pdf_id}__k",
            "params": {
                # Must match the sequential path (_extract_packages) or a large sheet
                # truncates on batch but not on sync — the exact drift this shared
                # constant exists to prevent.
                "model": _MODEL_SONNET,
                "max_tokens": reader_fixes.scaled_max_tokens(page_count, _PACKAGE_MAX_TOKENS),
                "system": PROMPT_BY_CATEGORY[category],
                "messages": [{"role": "user", "content": [
                    {"type": "document", "source": {"type": "file", "file_id": file_id}},
                    {"type": "text", "text": (
                        f'PDF_ID="{pdf_id}", Vendor_ID="{vendor_id}", vendor="{venue_name}". '
                        f'First confirm vendor_type is "{expected}". If it is not, return only '
                        'the 2-field short-circuit. Return only JSON.')},
                ]}],
            },
        }]
    return [{
        "custom_id": f"{pdf_id}__m",
        "params": {
            # Headroom for all three sections (pricing alone can need ~8k) so the
            # combined JSON isn't truncated. Unused tokens aren't billed.
            "model": _MODEL_SONNET,
            "max_tokens": reader_fixes.scaled_max_tokens(page_count, 16000, pricing=True),
            "system": MERGED_PROMPT,
            "messages": [{"role": "user", "content": [
                {"type": "document", "source": {"type": "file", "file_id": file_id}},
                {"type": "text", "text": (
                    f'PDF_ID="{pdf_id}", Vendor_ID="{vendor_id}", venue="{venue_name}". '
                    'Return ONE JSON object with keys summary, pricing, classification.')},
            ]}],
        },
    }]


def _select_by_id_range(rows, start_row, end_row):
    """Select rows whose `id` falls in [start_row, end_row] (inclusive). end_row of
    0/None means no upper bound; start_row of 0/None means no lower bound. Matches the
    PDF Status Table's `id` column — what the user types — instead of a list position
    in Xano's (non-id) return order. Result is sorted by id for predictable ordering."""
    lo = int(start_row) if start_row else None
    hi = int(end_row) if end_row else None
    out = []
    for r in rows:
        try:
            rid = int(r.get('id'))
        except (TypeError, ValueError):
            continue
        if lo is not None and rid < lo:
            continue
        if hi is not None and rid > hi:
            continue
        out.append(r)
    out.sort(key=lambda r: int(r.get('id')))
    return out


def run_extraction_batch(
    start_row: int = 0,
    end_row: int | None = None,
    pdf_ids: list | None = None,
    rerun_failed: bool = False,
    merged: bool = None,
    job: str | None = None,
):
    """Submit a Batch API job for PDF extraction (50% cost discount, async).
    Downloads PDFs sequentially with a streaming log, then submits all Claude
    requests in one batch. Yields log strings; final item is a dict:
      {batch_submitted: True, batch_id, pdf_count, pdf_map}  — on success
      {batch_submitted: False, error}                         — on failure

    merged=True sends ONE request per PDF (summary+pricing+classification in a single
    Sonnet call) instead of 3 — ~half the input cost. Defaults to the EXTRACT_MERGED
    env flag when not passed explicitly.
    """
    if merged is None:
        merged = os.environ.get("EXTRACT_MERGED", "").strip().lower() in ("1", "true", "yes")
    log = []

    if job in EXTRA_JOBS:
        yield from _run_extra_job_batch(job, pdf_ids)
        return

    def emit(line):
        log.append(line)
        return (line,)

    # Both scans below are whole-table walks (~29 pages of wptp_pdfs, ~55 of the
    # summary table) and used to swallow every page with `pass` — so the UI sat on
    # "Fetching PDF work list..." for minutes with no output and looked hung. Report
    # every 10th page: enough to show progress, not enough to flood the log box.
    yield from emit("Fetching PDF work list...")
    try:
        rows_raw = []
        for rows_raw, _page in _fetch_xano_pages(os.environ.get("XANO_GET_ENDPOINT", "")):
            if _page % 10 == 0:
                yield from emit(f"   …{len(rows_raw)} rows scanned (page {_page})")
    except Exception as e:
        yield from emit(f"Failed to fetch PDF list: {e}")
        yield {"batch_submitted": False, "error": str(e)}
        return

    rows_with_links = [r for r in rows_raw
                       if str(r.get('PDF_Link') or r.get('pdf_link') or '').strip()]

    if pdf_ids:
        want = {p.strip() for p in pdf_ids}
        batch = [r for r in rows_with_links
                 if str(r.get('PDF_ID') or r.get('pdf_id') or '').strip() in want]
    elif rerun_failed:
        batch = [r for r in rows_with_links
                 if str(r.get('extraction_status') or '').strip().lower()
                 in RERUNNABLE_STATUSES]
    else:
        # Select by row id (matches the PDF Status Table's `id` column): start_row /
        # end_row are inclusive id bounds. end_row 0/None = no upper bound. This is
        # what the user reads in the table — NOT a position in Xano's return order.
        batch = _select_by_id_range(rows_with_links, start_row, end_row)
        yield from emit(f"   {len(batch)} rows in id range — checking which are already extracted…")
        try:
            done_rows = []
            for done_rows, _page in _fetch_xano_pages(os.environ.get("XANO_SUMMARY_ENDPOINT", "")):
                if _page % 10 == 0:
                    yield from emit(f"   …{len(done_rows)} extracted rows scanned (page {_page})")
            already = {str(r.get('PDF_ID') or r.get('pdf_id') or '').strip()
                       for r in done_rows if r.get('PDF_ID') or r.get('pdf_id')}
            batch = [r for r in batch
                     if str(r.get('PDF_ID') or r.get('pdf_id') or '').strip() not in already]
        except Exception:
            pass

    # Category gate: drop vendors outside SUPPORTED_CATEGORIES before upload/download.
    # FAIL CLOSED. An unavailable map used to mean "gate nothing", and because
    # _category_of defaults to Venue that silently routed every PDF through
    # MERGED_PROMPT (__m) instead of the Photography/Entertainment prompt (__k).
    vendor_categories = _load_vendor_categories()
    if vendor_categories is not None and not vendor_categories:
        yield from emit("ABORT: vendor category map unavailable — the categories "
                        "endpoint is configured but returned nothing (Xano down, "
                        "bad/unscoped XANO_VENDOR_CATEGORIES_ENDPOINT, or stale cache).")
        yield from emit("  Refusing to submit: every PDF would be treated as a Venue "
                        "and non-venue PDFs would post blank rows. Fix the endpoint "
                        "and re-submit. Nothing was uploaded, no credits spent.")
        yield {"batch_submitted": False, "error": "vendor_categories_unavailable"}
        return
    if vendor_categories is None:
        yield from emit("   ⚠ category endpoint unset — filter disabled, all PDFs treated as Venue")
    if vendor_categories:
        batch = [r for r in batch
                 if str(r.get('Vendor_ID') or r.get('vendor_id') or '').strip() in vendor_categories]
    # Row-level category, resolved once so the builders and the ingest agree.
    batch_categories = {
        str(r.get('PDF_ID') or r.get('pdf_id') or '').strip():
            _category_of(vendor_categories,
                         str(r.get('Vendor_ID') or r.get('vendor_id') or '').strip())
        for r in batch
    }
    _by_cat = collections.Counter(batch_categories.values())
    yield from emit("   categories: " + (", ".join(f"{n} {c}" for c, n in sorted(_by_cat.items())) or "none"))

    _mode_txt = "merged 1-call/PDF (~50% cheaper)" if merged else "3 passes/PDF"
    yield from emit(f"{len(batch)} PDF(s) to submit (Batch API — 50% discount · {_mode_txt})")
    if not batch:
        yield from emit("Nothing to do.")
        yield {"batch_submitted": False, "error": "empty_batch"}
        return

    # Download each PDF, upload it once to the Files API, and reference it by
    # file_id in all 3 passes. Requests are now ~KB each (no embedded base64), so
    # the 256MB per-batch cap is effectively a non-issue and big ranges go in one
    # batch. Files-API uploads need the anthropic client, so build it up front.
    drive_service = get_drive_service()
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    all_requests, pdf_map = [], {}
    recent_uploads = _recent_uploads(client)
    if recent_uploads:
        yield from emit(f"   {len(recent_uploads)} PDFs uploaded in the last 24h can be reused (no re-download)")
    timestamp = datetime.now(timezone.utc).isoformat()

    for i, row in enumerate(batch):
        pdf_id    = str(row.get('PDF_ID')    or row.get('pdf_id')    or '').strip()
        vendor_id = str(row.get('Vendor_ID') or row.get('vendor_id') or '').strip()
        venue_name = str(row.get('Name')     or row.get('name')      or '').strip()
        pdf_link  = str(row.get('PDF_Link')  or row.get('pdf_link')  or '').strip()
        xano_id   = row.get('id')

        yield from emit(f"  [{i+1}/{len(batch)}] {pdf_id} — {venue_name}")
        # The PDF_ID becomes the batch custom_id ("<PDF_ID>__m" etc.), which the Batch API
        # restricts to ^[a-zA-Z0-9_-]{1,64}$. ONE bad id rejects the WHOLE batch at create
        # time (2026-10-02: "P 17425" with a space blocked 1,906 PDFs), so skip it here,
        # before the download/upload, and record why. Fix the id in table 10, not here:
        # the ingest maps results back by splitting the custom_id, so it must be the real id.
        if not _CUSTOM_ID_SAFE.match(pdf_id):
            yield from emit(f"    PDF_ID {pdf_id!r} can't be a batch custom_id — skipping (fix it in table 10)")
            _update_pdf_status(xano_id, "failed",
                               error=f"invalid PDF_ID for batch custom_id: {pdf_id!r}")
            continue
        # Reuse a Files-API upload of this PDF from the last 24h. A batch create that
        # fails (e.g. one bad custom_id, 2026-10-02) leaves every upload in place; without
        # this a re-submit re-downloads and re-uploads the whole range for nothing.
        file_id = recent_uploads.get(f"{pdf_id}.pdf")
        page_count = None   # TULLE_READER_FIXES_TOKENS: only known when we hold the bytes (not on a reused upload)
        pdf_currency = None  # TULLE_READER_FIXES_CURRENCY: same; unknown -> ingest uses the reply-only rule
        if file_id:
            yield from emit("    Reusing PDF uploaded in the last 24h — no download")
        else:
            pdf_bytes, err = download_pdf(pdf_link, drive_service)
            if not pdf_bytes:
                yield from emit(f"    Download failed: {err} — skipping")
                # Record it. Without this the row keeps whatever status/last_error it
                # already had, attempts never increments, and the PDF is indistinguishable
                # from one that was never submitted (P874, 2026-07-28 pilot).
                _update_pdf_status(xano_id, "failed", error=f"download failed: {err}")
                continue
            # Downsample very large PDFs (Files API allows 500MB, but huge PDFs blow
            # past Claude's page limits and slow uploads).
            raw_mb = len(pdf_bytes) / 1024 / 1024
            if raw_mb > 38:
                smaller = _downsample_pdf(pdf_bytes, target_b64_mb=25)
                if smaller and len(smaller) < len(pdf_bytes):
                    pdf_bytes = smaller
                    raw_mb = len(pdf_bytes) / 1024 / 1024
            if raw_mb > 40:
                yield from emit(f"    Too large ({raw_mb:.0f}MB) — skipping")
                _update_pdf_status(xano_id, "failed",
                                   error=f"too large ({raw_mb:.0f}MB) after downsample")
                continue

            file_id, up_err = _upload_pdf_file(client, pdf_bytes, f"{pdf_id}.pdf")
            if reader_fixes.ceiling_enabled():
                page_count = reader_fixes.pdf_page_count(pdf_bytes)
            pdf_currency = reader_fixes.submit_currency(pdf_bytes)   # None unless CURRENCY switch on + text readable
            if not file_id:
                yield from emit(f"    Upload failed: {up_err} — skipping")
                _update_pdf_status(xano_id, "failed", error=f"files-api upload failed: {up_err}")
                continue

        # Photography / Entertainment always take the single category prompt —
        # the 3-pass venue split (summary / pricing grid / classification) has no
        # meaning for a package sheet, so `merged` is irrelevant for them.
        row_category = batch_categories.get(pdf_id, CAT_VENUE)
        if row_category in PROMPT_BY_CATEGORY or merged:
            reqs = _build_merged_batch_request(file_id, pdf_id, vendor_id, venue_name,
                                               category=row_category, page_count=page_count)
        else:
            reqs = _build_batch_requests(file_id, pdf_id, vendor_id, venue_name, page_count=page_count)
        if (reader_r2.extras_separate_enabled() and not reader_r3.verify_enabled()
                and row_category not in PROMPT_BY_CATEGORY):
            reqs = list(reqs) + [_build_extras_batch_request(file_id, pdf_id, venue_name)]
        all_requests.extend(reqs)
        pdf_map[pdf_id] = {"vendor_id": vendor_id, "venue_name": venue_name,
                           "xano_id": xano_id, "timestamp": timestamp,
                           "category": row_category}
        if pdf_currency is not None:
            pdf_map[pdf_id]["pdf_currency"] = pdf_currency
        if (reader_r2.extras_separate_enabled() or reader_r3.verify_enabled()) and pdf_link:
            pdf_map[pdf_id]["pdf_link"] = pdf_link   # ingest re-reads the text layer to check extras quotes

    if not all_requests:
        yield from emit("No valid PDFs to submit.")
        yield {"batch_submitted": False, "error": "no_valid_pdfs"}
        return

    yield from emit(f"Submitting {len(all_requests)} requests ({len(pdf_map)} PDFs)...")
    # Retry the batch-create on transient errors (Anthropic/Cloudflare 502/503).
    # The PDFs are already uploaded and referenced by file_id in all_requests, so a
    # retry costs nothing extra — without this, a single 502 throws away the whole
    # upload phase. No Claude processing/credits happen until create succeeds.
    batch_obj = None
    last_err = None
    for _attempt in range(4):
        try:
            # Beta path — required for requests that reference Files-API file_ids.
            batch_obj = client.beta.messages.batches.create(
                requests=all_requests, betas=["files-api-2025-04-14"])
            break
        except Exception as e:
            last_err = e
            if _attempt < 3:
                yield from emit(f"  Submit attempt {_attempt + 1} failed ({e}); retrying…")
                time.sleep(min(20, 3 * (_attempt + 1)))
    if batch_obj is None:
        yield from emit(f"Batch submission failed after retries: {last_err}")
        yield from emit("  (PDFs were uploaded but no batch was created — no credits spent. Re-submit to retry.)")
        yield {"batch_submitted": False, "error": str(last_err)}
        return

    batch_id = batch_obj.id
    # Persist batch_id + pdf_map to Xano the instant Anthropic accepts the batch,
    # so an interrupted submit can't lose the only handle to the in-flight batch.
    if pdf_ids:
        submitted_as = f"{len(pdf_map)} PDFs (by id)"
    elif rerun_failed:
        submitted_as = f"{len(pdf_map)} PDFs (rerun-failed)"
    else:
        submitted_as = f"rows {start_row}–{end_row if end_row else 'end'} ({len(pdf_map)} PDFs)"
    try:
        # NOT `from dashboard import ...` — under Streamlit that re-executes
        # dashboard.py and raises StreamlitDuplicateElementKey, which orphaned every
        # batch submitted from the dashboard. See job_status.py.
        from job_status import post_job_status as _post_job_status
        _post_job_status(
            "extraction", "completed",
            os.environ.get("LOGGED_IN_USER", "extraction-batch"),
            result_summary={"batch_submitted": True, "batch_id": batch_id,
                            "pdf_count": len(pdf_map), "pdf_map": pdf_map,
                            "submitted_as": submitted_as,
                            "start_row": start_row, "end_row": end_row},
            batch_id=batch_id,
        )
    except Exception as e:
        # Do NOT swallow this. The job record is how poll_and_ingest_batches()
        # finds the batch (_list_submitted_batches reads XANO_JOBS_ENDPOINT), so a
        # failure here means the batch is paid for but orphaned — nothing will
        # ingest it automatically. The batch_id below is the only remaining handle.
        yield from emit(
            f"WARNING: could not persist the job record ({type(e).__name__}: {e}). "
            f"This batch will NOT be picked up automatically. Recover it with: "
            f"python ingest_batch.py {batch_id} --wait 60"
        )

    # Mark every PDF in this batch as "batch_submitted" in wptp_pdfs immediately, so
    # the status table reflects the attempt (and when) before results are ingested.
    # bump_attempts=False — the attempt is counted once at ingest. rerun_failed also
    # re-selects rows stuck here, so a batch that's never checked isn't silently lost.
    marked = 0
    for _meta in pdf_map.values():
        if str(_update_pdf_status(_meta.get("xano_id"), "batch_submitted",
                                  error=f"batch={batch_id}", cost_usd=0,
                                  bump_attempts=False)).startswith("ok"):
            marked += 1
    yield from emit(f"Marked {marked}/{len(pdf_map)} PDFs as 'batch_submitted' in Xano.")

    yield from emit(f"Batch submitted — ID: {batch_id}")
    yield from emit("Processing takes up to 24 hours. Use 'Check Batch Results' to poll status.")
    yield {"batch_submitted": True, "batch_id": batch_id,
           "pdf_count": len(pdf_map), "pdf_map": pdf_map}


def _run_extra_job_batch(job, pdf_ids):
    """Submit a florals (__f) or venue-facts (__v) batch. Explicit pdf_ids only - neither job
    has an implicit 'everything' selection. Never touches table 36/37 and never marks the
    venue PDFs' extraction_status (facts is an extra pass over already-extracted PDFs)."""
    import extract_extras
    if not pdf_ids:
        yield f"ABORT: job={job} needs an explicit pdf_ids list"
        yield {"batch_submitted": False, "error": "pdf_ids_required"}
        return
    want = {str(p).strip() for p in pdf_ids}
    rows = []
    for rows, _page in _fetch_xano_pages(os.environ.get("XANO_GET_ENDPOINT", "")):
        pass
    rows = [r for r in rows if str(r.get('PDF_ID') or '').strip() in want
            and str(r.get('PDF_Link') or '').strip()]
    yield f"{len(rows)} of {len(want)} requested PDFs found with links (job={job})"
    lines = []
    try:
        batch_id, pdf_map = extract_extras.submit_job(job, rows, log=lines.append)
    except Exception as e:
        for l in lines:
            yield l
        yield {"batch_submitted": False, "error": str(e)}
        return
    for l in lines:
        yield l
    try:
        from job_status import post_job_status as _post_job_status
        _post_job_status("extraction", "completed",
                         os.environ.get("LOGGED_IN_USER", "extraction-batch"),
                         result_summary={"batch_submitted": True, "batch_id": batch_id,
                                         "pdf_count": len(pdf_map), "pdf_map": pdf_map,
                                         "submitted_as": f"{len(pdf_map)} PDFs (job={job})"},
                         batch_id=batch_id)
    except Exception as e:
        yield (f"WARNING: could not persist the job record ({e}). Recover with: "
               f"python extract_extras.py ingest {batch_id} --map <map.json>")
    yield {"batch_submitted": True, "batch_id": batch_id, "pdf_count": len(pdf_map),
           "pdf_map": pdf_map}


def _process_extra_job_results(batch_id, pdf_map):
    """Ingest an ended florals/facts batch into its own tables (purge-before-insert by
    PDF_ID). Florals PDFs get their table-10 status updated; facts PDFs do not (their
    status belongs to the main venue extraction)."""
    import extract_extras
    outcomes = extract_extras.fetch_outcomes(batch_id, pdf_map)
    lines = []
    summary = extract_extras.ingest_outcomes(outcomes, out_dir=os.environ.get(
        "EXTRA_LOCAL_OUT_DIR", "."), log=lines.append)
    for l in lines:
        yield l
    total = 0.0
    for pid, (job, oc) in outcomes.items():
        cost = extract_extras.batch_cost(oc.get("usage") or {})
        total += cost
        if job != "florals":
            continue
        xano_id = (pdf_map.get(pid) or {}).get("xano_id")
        status = {"ok": "extracted", "wrong_category": "category_mismatch"}.get(oc["status"], "failed")
        if oc["status"] == "ok" and pid in summary["errors"]:
            status = "partial"
        _update_pdf_status(xano_id, status, error=oc.get("error", ""), cost_usd=cost)
    yield f"Done - {summary['pdfs_ok']} ok, {summary['pdfs_failed']} failed, "           f"{summary['pdfs_wrong_category']} wrong category; ${total:.4f}"
    yield {"batch_done": True, "ok": summary["pdfs_ok"], "partial": 0,
           "failed": summary["pdfs_failed"], "skipped": summary["pdfs_wrong_category"],
           "cost_usd": total, "results": [], "credit_exhausted": False, "log": [],
           "extra_summary": summary}


def list_recent_batches(limit: int = 20):
    """List recent Anthropic Message Batches with live status — the source of
    truth for what's actually queued/processing/done on Anthropic's side,
    independent of whatever we tracked in Xano. Returns a list of plain dicts."""
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    # Show times in US Eastern (handles EST/EDT automatically) instead of UTC.
    try:
        from zoneinfo import ZoneInfo
        _ET = ZoneInfo("America/New_York")
    except Exception:
        _ET = None

    def _fmt(dt):
        if not dt:
            return ""
        try:
            if _ET is not None:
                return dt.astimezone(_ET).strftime("%Y-%m-%d %I:%M %p ET")
            return dt.strftime("%Y-%m-%d %H:%M UTC")
        except Exception:
            return str(dt)

    out = []
    # NOTE: iterating the SDK list object auto-paginates through EVERY batch on the
    # account — so cap it at `limit` to avoid a slow crawl through hundreds of old
    # batches (which made "Load batches" appear to hang).
    for b in client.messages.batches.list(limit=limit):
        if len(out) >= limit:
            break
        rc = getattr(b, "request_counts", None)
        succeeded = getattr(rc, "succeeded", 0) if rc else 0
        errored   = getattr(rc, "errored", 0) if rc else 0
        canceled  = getattr(rc, "canceled", 0) if rc else 0
        expired   = getattr(rc, "expired", 0) if rc else 0
        processing = getattr(rc, "processing", 0) if rc else 0
        total = succeeded + errored + canceled + expired + processing
        out.append({
            "id":          b.id,
            "status":      getattr(b, "processing_status", ""),  # in_progress|canceling|ended
            "processing":  processing,
            "succeeded":   succeeded,
            "errored":     errored,
            "canceled":    canceled,
            "expired":     expired,
            # Requests-per-PDF is NOT fixed: the venue 3-pass path sends 3, while
            # merged venue batches (__m) and Photography/Entertainment batches (__k)
            # send 1. Reporting total/3 unconditionally undercounted those 3x, so
            # report raw requests and let the caller interpret.
            "requests":    total,
            "created_at":  _fmt(getattr(b, "created_at", None)),
            "ended_at":    _fmt(getattr(b, "ended_at", None)),
            "expires_at":  _fmt(getattr(b, "expires_at", None)),
        })
    return out


_INGEST_TL = threading.local()


def _ingest_drive():
    """Per-thread Drive service + last re-read error (parallel ingest; Drive clients are not thread-safe)."""
    d = getattr(_INGEST_TL, "d", None)
    if d is None:
        d = _INGEST_TL.d = {}
    return d


def _ingest_pdf_bytes(meta):
    """PDF bytes re-downloaded at ingest (None if it cannot be read)."""
    link = (meta or {}).get("pdf_link")
    _ingest_drive()["last_err"] = ""
    if not link:
        _ingest_drive()["last_err"] = "no PDF link"
        return None
    try:
        if "svc" not in _ingest_drive():
            _ingest_drive()["svc"] = get_drive_service()
        data, _err = download_pdf(link, _ingest_drive()["svc"])
        if not data:
            _ingest_drive()["last_err"] = str(_err or "download returned nothing")[:200]
        return data or None
    except Exception as e:
        _ingest_drive()["last_err"] = f"{type(e).__name__}: {e}"[:200]
        return None


def _ingest_pdf_text(meta):
    """Text layer of the PDF for the extras quote check at ingest ('' if it cannot be read:
    then no extras yes/no can be verified and they all become unknown, never a guess)."""
    link = (meta or {}).get("pdf_link")
    if not link:
        return ""
    try:
        if "svc" not in _ingest_drive():
            _ingest_drive()["svc"] = get_drive_service()
        data, _err = download_pdf(link, _ingest_drive()["svc"])
        return reader_fixes.pdf_text(data) if data else ""
    except Exception:
        return ""


def process_batch_results(batch_id: str, pdf_map: dict, wait_secs: int = 30):
    """Poll a submitted batch and post results to Xano when complete.
    Yields log strings; final item is the same contract as run_extraction:
      {batch_done, ok, partial, failed, skipped, cost_usd, results, credit_exhausted, log}
    If still in_progress after wait_secs, yields {batch_done: False} — try again later.
    """
    log = []

    def emit(line):
        log.append(line)
        return (line,)

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    yield from emit(f"Checking batch {batch_id}...")

    try:
        batch_obj = client.messages.batches.retrieve(batch_id)
        status = getattr(batch_obj, "processing_status", "")
    except Exception as e:
        yield from emit(f"Could not retrieve batch: {e}")
        yield {"batch_done": False, "error": str(e)}
        return

    yield from emit(f"Status: {status}")
    waited = 0
    while status != "ended" and waited < wait_secs:
        time.sleep(5); waited += 5
        try:
            batch_obj = client.messages.batches.retrieve(batch_id)
            status = getattr(batch_obj, "processing_status", "")
            yield from emit(f"  Still {status} ({waited}s)...")
        except Exception:
            break

    if status != "ended":
        yield from emit("Still processing — check again later.")
        yield {"batch_done": False, "batch_id": batch_id}
        return

    # Florals (__f) / venue facts (__v) batches have their own tables and parser.
    if any((m or {}).get("job") in EXTRA_JOBS for m in (pdf_map or {}).values()):
        yield from emit("Batch complete — florals/facts job, ingesting to its own tables...")
        yield from _process_extra_job_results(batch_id, pdf_map)
        return

    # Collect results grouped by pdf_id
    yield from emit("Batch complete — posting results to Xano...")
    p1: dict = {}; p3: dict = {}; p4: dict = {}; pk: dict = {}; px: dict = {}; errors: dict = {}
    # Per-PDF token usage, summed across whichever passes that PDF ran (m / k / p1+p3+p4).
    # Batch mode previously hardcoded extraction_cost_usd=0 on every write, so the whole
    # batch path reported $0 spend and the full-run cost could not be forecast.
    usage: dict = {}
    try:
        for result in client.messages.batches.results(batch_id):
            cid = result.custom_id or ""
            if "__" not in cid:
                continue
            pdf_id_key, pass_tag = cid.rsplit("__", 1)
            if result.result.type != "succeeded":
                # Capture the ACTUAL error, not just "errored" — the detail lives in
                # result.result.error (shape varies: {type,message} or nested .error.error).
                detail = result.result.type
                try:
                    err_obj = getattr(result.result, "error", None)
                    if err_obj is not None:
                        inner = getattr(err_obj, "error", err_obj)
                        etype = getattr(inner, "type", "") or ""
                        emsg = getattr(inner, "message", "") or ""
                        if etype or emsg:
                            detail = f"{result.result.type}/{etype}: {emsg}"[:240]
                except Exception:
                    pass
                errors.setdefault(pdf_id_key, []).append(f"{pass_tag} {detail}")
                continue
            try:
                u = result.result.message.usage
                acc = usage.setdefault(pdf_id_key,
                                       {"input": 0, "output": 0, "cache_read": 0, "cache_create": 0})
                acc["input"]        += getattr(u, "input_tokens", 0) or 0
                acc["output"]       += getattr(u, "output_tokens", 0) or 0
                acc["cache_read"]   += getattr(u, "cache_read_input_tokens", 0) or 0
                acc["cache_create"] += getattr(u, "cache_creation_input_tokens", 0) or 0
            except Exception:
                pass
            raw_content = (result.result.message.content or [None])[0]
            text = getattr(raw_content, "text", "") if raw_content else ""
            parsed = _parse_batch_text(text)
            if pass_tag == "p1":   p1[pdf_id_key] = parsed
            elif pass_tag == "p3": p3[pdf_id_key] = parsed
            elif pass_tag == "p4": p4[pdf_id_key] = parsed
            elif pass_tag == "x":  px[pdf_id_key] = parsed       # separate extras (own request)
            elif pass_tag == "m":
                # Merged single-call response → split into the same p1/p3/p4 shapes
                # so all downstream posting is identical to the 3-pass path.
                # A NON-VENUE merged response puts TASK A's 2-field short-circuit in
                # "summary"; normalize it to the same sentinel the sequential path
                # emits so the "__non_venue__" ingest branch below fires instead of
                # posting a blank row.
                if isinstance(parsed, dict):
                    _sum = parsed.get("summary")
                    p1[pdf_id_key] = _non_venue_sentinel(_sum) or _sum
                    p3[pdf_id_key] = parsed.get("pricing")
                    p4[pdf_id_key] = parsed.get("classification")
                else:
                    errors.setdefault(pdf_id_key, []).append("m parse_failed (truncated?)")
            elif pass_tag == "k":
                # Photography / Entertainment package response — one object, not
                # the venue triple. Kept separate so the venue branch is untouched.
                if isinstance(parsed, dict):
                    pk[pdf_id_key] = parsed
                else:
                    errors.setdefault(pdf_id_key, []).append("k parse_failed (truncated?)")
    except Exception as e:
        yield from emit(f"Failed to iterate results: {e}")
        yield {"batch_done": False, "error": str(e)}
        return

    # Loaded once for the whole ingest: supplies the Type_of_Entertainment fallback
    # used when an Entertainment PDF states no service type of its own. Each row's
    # category comes from pdf_map (resolved at submit), NOT from this map, so a
    # missing map here degrades the hint only — it cannot mis-route a row.
    _ingest_vendor_categories = _load_vendor_categories() or {}

    results_log = []
    def _ingest_one(pdf_id, meta):
        vendor_id  = meta["vendor_id"]
        venue_name = meta["venue_name"]
        xano_id    = meta["xano_id"]
        timestamp  = meta["timestamp"]

        summary_data = p1.get(pdf_id)
        pricing_data = p3.get(pdf_id)
        classif_data = p4.get(pdf_id)
        package_data = pk.get(pdf_id)
        category     = meta.get("category", CAT_VENUE)
        errs         = errors.get(pdf_id, [])
        # Batch API bills at 50% of the sequential rate; _compute_cost uses list price.
        row_cost     = _compute_cost(usage.get(pdf_id, {})) * _BATCH_DISCOUNT

        yield from emit(f"  {pdf_id} — {venue_name}")

        # ── Photography / Entertainment branch ────────────────────────────────
        if category in PROMPT_BY_CATEGORY:
            entries, note = _build_package_entries(
                package_data, pdf_id, vendor_id, venue_name, category,
                _ent_type_hint(_ingest_vendor_categories, vendor_id))
            if isinstance(entries, dict) and entries.get('__wrong_category__'):
                actual = entries.get('category', 'unknown')
                reason = f"category mismatch: table 11 says {category}, PDF looks like {actual}"
                yield from emit(f"    {reason}")
                _update_pdf_status(xano_id, "category_mismatch", error=reason, cost_usd=row_cost)
                results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                    "status": "SKIPPED", "reason": reason,
                                    "cost_usd": row_cost, "category": category})
                return
            if not entries:
                reason = "; ".join(errs) or (f"no packages parsed{note}")
                yield from emit(f"    Failed: {reason}")
                _update_pdf_status(xano_id, "failed", error=reason, cost_usd=row_cost)
                results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                    "status": "FAILED", "reason": reason,
                                    "cost_usd": row_cost, "category": category})
                return
            blank = _blank_row_reason(entries, category)
            if blank:
                yield from emit(f"    Failed: {blank}")
                _update_pdf_status(xano_id, "failed", error=blank, cost_usd=row_cost)
                results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                    "status": "FAILED", "reason": blank,
                                    "cost_usd": row_cost, "category": category})
                return
            pkg_notes = []
            ok_k, fail_k = _post_packages(entries, timestamp, log=pkg_notes.append)
            for _m in pkg_notes:
                yield from emit(_m)
            status = "extracted" if (ok_k and not fail_k) else ("partial" if ok_k else "failed")
            _update_pdf_status(
                xano_id, status, cost_usd=row_cost,
                confidentiality_flag=any(
                    _is_yes(e.get('confidentiality_risk', {}).get('value', '')) for e in entries),
                confidentiality_evidence=next(
                    (str(e.get('confidentiality_evidence', {}).get('value', '')).strip()
                     for e in entries
                     if str(e.get('confidentiality_evidence', {}).get('value', '')).strip()), ""))
            yield from emit(f"    {ok_k} package rows ({category}) -> {status}")
            if errs:
                yield from emit(f"    ⚠ pass errors: {'; '.join(errs)}")
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                "status": "OK" if status == "extracted" else (
                                    "PARTIAL" if status == "partial" else "FAILED"),
                                "summary_rows": ok_k, "pricing_rows": 0,
                                "cost_usd": row_cost, "category": category})
            return

        if not summary_data:
            reason = "; ".join(errs) or "p1 missing"
            yield from emit(f"    Failed: {reason}")
            _update_pdf_status(xano_id, "failed", error=reason, cost_usd=row_cost)
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                 "status": "FAILED", "reason": reason, "cost_usd": row_cost})
            return

        if isinstance(summary_data, dict) and summary_data.get('__non_venue__'):
            cat = summary_data.get('category', 'unknown')
            yield from emit(f"    non-venue ({cat})")
            _update_pdf_status(xano_id, "skipped_non_venue", error=f"non-venue: {cat}", cost_usd=row_cost)
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                 "status": "SKIPPED", "reason": f"non-venue: {cat}", "cost_usd": row_cost})
            return

        if isinstance(summary_data, dict):
            summary_data = [summary_data]
        for e in summary_data:
            e.setdefault('pdf_id',     {"value": pdf_id,    "confidence": "high"})
            e.setdefault('vendor_id',  {"value": vendor_id, "confidence": "high"})
            e.setdefault('venue_name', {"value": venue_name,"confidence": "high"})

        # The guard that would have caught the 2026-07-28 incident on its own.
        blank = _blank_row_reason(summary_data, CAT_VENUE)
        if blank:
            reason = "; ".join(errs + [blank]) if errs else blank
            yield from emit(f"    Failed: {reason}")
            _update_pdf_status(xano_id, "failed", error=reason, cost_usd=row_cost)
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                "status": "FAILED", "reason": reason, "cost_usd": row_cost})
            return

        if reader_r2.quotes_enabled() and pricing_data:
            if isinstance(pricing_data, dict):
                pricing_data = [pricing_data]
            _flagged = reader_r2.check_price_quotes(pricing_data)
            _log_flagged_prices(pdf_id, venue_name, _flagged)
            for _f in _flagged:
                yield from emit(f"    price flagged for a person, not stored: {_f['space']} / {_f['field']} = {_f['value']} ({_f['reason']})")
        if (reader_r2.extras_separate_enabled() and not reader_r3.verify_enabled()
                and px.get(pdf_id) is not None):
            _facts, _edrop = reader_r2.validate_extras_v2(px.get(pdf_id), _ingest_pdf_text(meta))
            _attach_extra_facts(summary_data, _facts)
            for _d in _edrop:
                yield from emit(f"    extras: {_d['field']} -> unknown ({_d['why']})")

        if reader_fixes.enabled():
            # TULLE_READER_FIXES: currency / hourly / duplicate-fee fixes, in place, after the
            # blank-row guard so a suppressed price can never turn a real row into "blank".
            if isinstance(pricing_data, dict):
                pricing_data = [pricing_data]
            for _a in reader_fixes.apply(summary_data, pricing_data, pdf_currency=meta.get("pdf_currency")):
                yield from emit(f"    reader-fix: {_a}")
        if reader_r3.verify_enabled():
            if isinstance(pricing_data, dict):
                pricing_data = [pricing_data]
            _vb = _ingest_pdf_bytes(meta)
            if not _vb:
                yield from emit("    verify: PDF could not be re-read at ingest - figures UNVERIFIED, extras not stored"
                                 f" ({_ingest_drive().get('last_err') or 'unknown'})")
            else:
                try:
                    _vl, _vo, _vu = _run_verify_step(
                        client, _vb, base64.standard_b64encode(_vb).decode(), pdf_id, venue_name,
                        summary_data, pricing_data or [])
                    for _l in _vl:
                        yield from emit("    " + _l)
                    _attach_extra_facts(summary_data, _vo["facts"])
                except CreditExhausted:
                    yield from emit("    verify skipped: credit balance too low - figures UNVERIFIED")
                except Exception as _ve:
                    yield from emit(f"    verify failed ({_ve}) - figures UNVERIFIED")
        ok_s, fail_s = _post_summary(summary_data, classif_data, timestamp)
        ok_p = fail_p = 0
        if pricing_data:
            if isinstance(pricing_data, dict):
                pricing_data = [pricing_data]
            ok_p, fail_p = _post_pricing_grid(pricing_data, pdf_id, vendor_id, venue_name, timestamp)

        status = ("extracted" if (ok_s and not fail_s and not fail_p)
                  else ("partial" if ok_s else "failed"))
        _update_pdf_status(xano_id, status, cost_usd=row_cost)
        result_status = "OK" if status == "extracted" else ("PARTIAL" if status == "partial" else "FAILED")
        yield from emit(f"    {ok_s} summary rows, {ok_p} pricing rows -> {status}")
        if errs:
            yield from emit(f"    ⚠ pass errors: {'; '.join(errs)}")
        results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                             "status": result_status, "summary_rows": ok_s,
                             "pricing_rows": ok_p, "cost_usd": row_cost, "category": "Venue"})

    # Parallel ingest (owner 2026-11-30). The VERIFY step downloads each venue PDF and makes one
    # more model call, ~1 PDF/min one at a time, so a 2,400-PDF backlog took a day. Each PDF's
    # writes touch only its own rows, so N PDFs run at once; output stays grouped per PDF.
    # TULLE_BATCH_INGEST_WORKERS=1 restores the old one-at-a-time loop.
    try:
        _workers = max(1, int(os.environ.get("TULLE_BATCH_INGEST_WORKERS", "3") or 3))
    except ValueError:
        _workers = 3
    if _workers == 1 or len(pdf_map) <= 1:
        for pdf_id, meta in pdf_map.items():
            yield from _ingest_one(pdf_id, meta)
    else:
        def _drain(pid, m):
            out = []
            try:
                for item in _ingest_one(pid, m):
                    out.append(item)
            except Exception as ex:   # one bad PDF must not stop the batch; its row stays batch_submitted
                line = (f"  {pid} — ERROR, not finished (left as batch_submitted; re-run with "
                        f"'Ingest a batch by ID', which skips finished PDFs): {type(ex).__name__}: {ex}")
                out.append(line)
                results_log.append({"pdf_id": pid, "venue_name": (m or {}).get("venue_name", ""),
                                    "status": "ERROR", "reason": f"{type(ex).__name__}: {ex}"[:300],
                                    "cost_usd": 0})
            return out
        if reader_r3.verify_enabled():
            try:
                reader_r3._ocr_engine()   # load OCR once before the threads start
            except Exception:
                pass
        _log_start = len(log)
        _grouped = []
        _pool = ThreadPoolExecutor(max_workers=_workers)
        try:
            _futs = [_pool.submit(_drain, pid, m) for pid, m in pdf_map.items()]
            for _f in as_completed(_futs):
                _out = _f.result()
                _grouped.extend(x for x in _out if isinstance(x, str))
                for _item in _out:
                    yield _item
        finally:
            # Page closed / generator stopped: don't start new PDFs; let the few in flight finish
            # so none is left half-written (its status write is the last step).
            _pool.shutdown(wait=True, cancel_futures=True)
            log[_log_start:] = _grouped   # saved run log grouped per PDF, like the screen


    ok_c   = sum(1 for r in results_log if r["status"] == "OK")
    part_c = sum(1 for r in results_log if r["status"] == "PARTIAL")
    fail_c = sum(1 for r in results_log if r["status"] == "FAILED")
    skip_c = sum(1 for r in results_log if r["status"] == "SKIPPED")
    err_ids = [r["pdf_id"] for r in results_log if r["status"] == "ERROR"]
    batch_tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_create": 0}
    for _u in usage.values():
        for _k in batch_tokens:
            batch_tokens[_k] += _u.get(_k, 0)
    batch_cost = _compute_cost(batch_tokens) * _BATCH_DISCOUNT
    yield from emit(f"Done — {ok_c} extracted, {part_c} partial, {skip_c} skipped, {fail_c} failed"
                    + (f", {len(err_ids)} ERROR (not finished)" if err_ids else ""))
    if err_ids:
        yield from emit(f"⚠ Not finished, still batch_submitted: {', '.join(err_ids[:30])}"
                        f"{' …' if len(err_ids) > 30 else ''}. Re-run 'Ingest a batch by ID' "
                        f"(it skips finished PDFs) to pick them up.")
    yield from emit(f"💰 Batch cost: ${batch_cost:.4f} across {len(usage)} PDFs "
                    f"(50% Batch API discount applied)")
    yield {"batch_done": True, "ok": ok_c, "partial": part_c, "failed": fail_c,
           "skipped": skip_c, "errors": len(err_ids), "error_ids": err_ids,
           "cost_usd": batch_cost, "tokens": batch_tokens,
           "results": results_log, "credit_exhausted": False, "log": log}


# ── BACKGROUND AUTO-INGEST (Railway cron worker) ──────────────────────────────
# Lets batch results land in Xano WITHOUT a manual "Check Batch Results" click.
# A scheduled worker (batch_worker.py) calls poll_and_ingest_batches() every few
# minutes; any batch that has ENDED on Anthropic and isn't already ingested is
# pulled and posted to Xano. These helpers talk to Xano directly (no Streamlit) so
# the worker can run headless.

def _xano_get_json(url, timeout=20, attempts=5):
    """GET a Xano URL with retry on 5xx/exceptions. Returns parsed JSON or None.
    4xx is returned as None immediately (not retried — it won't self-heal)."""
    for i in range(attempts):
        try:
            r = requests.get(url, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code < 500:
                return None
        except Exception:
            pass
        time.sleep(min(15, 2 * (i + 1)) + random.uniform(0, 1))
    return None


def _list_submitted_batches(limit=40):
    """Return [(batch_id, pdf_map, job_id), …] for extraction jobs that submitted a
    batch, newest first, de-duplicated by batch_id. Mirrors the dashboard's resume
    logic but reads XANO_JOBS_ENDPOINT directly so it has no Streamlit dependency."""
    jobs_endpoint = os.environ.get("XANO_JOBS_ENDPOINT", "").strip()
    if not jobs_endpoint:
        return []
    data = _xano_get_json(
        f"{jobs_endpoint}?job_type=extraction&is_active=false&limit={limit}"
        f"&secret={XANO_MACHINE_SECRET}")
    out, seen = [], set()
    for job in (data or []):
        summary = job.get("result_summary") or {}
        if isinstance(summary, str):
            try:
                summary = json.loads(summary)
            except (json.JSONDecodeError, TypeError):
                summary = {}
        bid = summary.get("batch_id") or job.get("batch_id")
        pmap = summary.get("pdf_map")
        if bid and bid not in seen and isinstance(pmap, dict) and pmap:
            seen.add(bid)
            out.append((bid, pmap, job.get("id")))
    return out


def _batch_already_ingested(pdf_map):
    """True if this batch's PDFs have already left 'batch_submitted' status — i.e.
    it was already ingested (manually or by a prior worker run). Used as the
    idempotency guard so the worker never re-ingests and duplicates table-36 rows.
    Samples a few of the batch's PDFs against wptp_pdfs.

    Returns None ("unknown") when the sampled reads all fail: during a sustained
    Xano read outage we must SKIP ingest and retry next cycle — the old
    fail-open behavior (treat unverifiable as not-ingested) meant the 15-min cron
    could re-ingest the same ended batch every cycle, duplicating table-36/37 rows
    while also write-storming an already-struggling Xano."""
    patch_base = (os.environ.get("XANO_PATCH_PDF_ENDPOINT", "").rstrip("/")
                  or os.environ.get("XANO_GET_ENDPOINT", "").rstrip("/"))
    if not patch_base:
        return False
    ids = [m.get("xano_id") for m in pdf_map.values() if m.get("xano_id")][:3]
    if not ids:
        return False
    checked = still_submitted = 0
    for xid in ids:
        row = _xano_get_json(f"{patch_base}/{xid}")
        if row is None:
            continue
        checked += 1
        if str(row.get("extraction_status") or "").strip().lower() == "batch_submitted":
            still_submitted += 1
    if checked == 0:
        return None   # couldn't verify — caller must skip, not ingest
    return still_submitted == 0


def poll_and_ingest_batches(log=print):
    """Find submitted batches and ingest any that have ENDED on Anthropic and not
    yet been ingested — posting results to Xano via process_batch_results. Idempotent:
    a batch whose PDFs already left 'batch_submitted' is skipped, so table-36 rows
    aren't duplicated. Returns a summary dict. Safe to run on a schedule."""
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    summary = {"checked": 0, "ingested": 0, "still_processing": 0,
               "skipped": 0, "errors": 0, "batches": []}
    for bid, pmap, _job_id in _list_submitted_batches():
        summary["checked"] += 1
        ingested = _batch_already_ingested(pmap)
        if ingested is None:
            # Xano reads are failing — can't prove the batch wasn't already
            # ingested. Fail CLOSED (skip, retry next scheduled run) rather than
            # re-ingest and duplicate rows.
            summary["skipped"] += 1
            summary["batches"].append({"batch_id": bid, "result": "status_unverifiable_skipped"})
            continue
        if ingested:
            summary["skipped"] += 1
            summary["batches"].append({"batch_id": bid, "result": "already_ingested"})
            continue
        try:
            obj = client.messages.batches.retrieve(bid)
            status = getattr(obj, "processing_status", "")
        except Exception as e:
            summary["errors"] += 1
            summary["batches"].append({"batch_id": bid, "result": f"retrieve_error: {e}"})
            continue
        if status != "ended":
            summary["still_processing"] += 1
            summary["batches"].append({"batch_id": bid, "result": f"status:{status}"})
            continue
        log(f"Ingesting ended batch {bid} ({len(pmap)} PDFs)…")
        final = None
        try:
            for item in process_batch_results(bid, pmap, wait_secs=0):
                if isinstance(item, dict):
                    final = item
        except Exception as e:
            summary["errors"] += 1
            summary["batches"].append({"batch_id": bid, "result": f"ingest_error: {e}"})
            continue
        if final and final.get("batch_done"):
            summary["ingested"] += 1
            summary["batches"].append({
                "batch_id": bid, "result": "ingested",
                "ok": final.get("ok"), "partial": final.get("partial"),
                "failed": final.get("failed"), "skipped": final.get("skipped")})
            log(f"  ✓ {bid}: {final.get('ok')} ok, {final.get('failed')} failed")
        else:
            summary["batches"].append({"batch_id": bid, "result": "ingest_incomplete"})
    return summary


def ingest_batch_by_id(batch_id, wait_secs=0, only_pending=True):
    """Recovery ingest using ONLY a batch id — no saved job record / pdf_map needed.
    Reconstructs the pdf_map from the batch's OWN result custom_ids (each is
    "<PDF_ID>__<pass>") joined to wptp_pdfs for vendor_id / venue_name / xano_id, then
    runs the normal ingest. This rescues a batch whose job record was lost (e.g. a
    Xano outage at submit time, where the dashboard never persisted batch_id+pdf_map).
    Yields log strings; final item is the process_batch_results contract dict.

    only_pending=True (default) restricts the ingest to PDFs whose wptp_pdfs row is
    STILL 'batch_submitted' — i.e. the ones this batch never finished writing. This
    makes a half-finished ingest resumable: process_batch_results has no per-row
    "already written" guard, and table 36 appends venue rows with no dedupe (only P/E
    rows are purge-then-rewrite, see _purge_package_rows), so re-ingesting a PDF that
    already landed silently duplicates its venue row. That is exactly what happens
    when a long ingest dies partway — as on 2026-08-06, when a 3,174-PDF batch wrote
    984 rows and left 2,190 stuck in 'batch_submitted'.

    Pass only_pending=False to force a full re-ingest of every PDF in the batch
    (accepting duplicate venue rows) — e.g. to redo an ingest known to be bad."""
    log = []

    def emit(line):
        log.append(line)
        return (line,)

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    yield from emit(f"Reconstructing batch {batch_id} from its results…")

    # 1) Pull the authoritative PDF_IDs straight out of the batch result custom_ids.
    pdf_ids = set()
    try:
        for result in client.messages.batches.results(batch_id):
            cid = result.custom_id or ""
            if "__" in cid:
                pdf_ids.add(cid.rsplit("__", 1)[0])
    except Exception as e:
        yield from emit(f"Could not read batch results (is it ended yet?): {e}")
        yield {"batch_done": False, "error": str(e)}
        return
    if not pdf_ids:
        yield from emit("No PDF ids found in this batch's results.")
        yield {"batch_done": False, "error": "no_pdf_ids"}
        return
    yield from emit(f"{len(pdf_ids)} PDFs in batch — looking up vendors in wptp_pdfs…")

    # 2) Join to wptp_pdfs for vendor_id / venue_name / xano_id.
    rows = []
    try:
        for rows, _ in _fetch_xano_pages(os.environ.get("XANO_GET_ENDPOINT", "")):
            pass
    except Exception as e:
        yield from emit(f"Could not fetch wptp_pdfs (Xano down?): {e}")
        yield {"batch_done": False, "error": str(e)}
        return
    by_pdf = {}
    for r in rows:
        pid = str(r.get('PDF_ID') or r.get('pdf_id') or '').strip()
        if pid:
            by_pdf[pid] = r

    # The lost job record also lost each PDF's category, so re-derive it from the
    # vendor mapping — otherwise every recovered row would be ingested as a Venue
    # and a Photography batch's __k responses would be silently dropped.
    # Fail closed for the same reason the submit path does: an unavailable map would
    # re-derive every recovered PDF as a Venue.
    vendor_categories = _load_vendor_categories()
    if vendor_categories is not None and not vendor_categories:
        yield from emit("ABORT: vendor category map unavailable — every recovered PDF "
                        "would be ingested as a Venue and __k package responses dropped.")
        yield {"batch_done": False, "error": "vendor_categories_unavailable"}
        return

    timestamp = datetime.now(timezone.utc).isoformat()
    pdf_map, missing, already = {}, [], []
    for pid in pdf_ids:
        r = by_pdf.get(pid)
        if not r:
            missing.append(pid)
            continue
        # Resume guard: a row that has already left 'batch_submitted' was written by
        # an earlier (possibly interrupted) ingest of this same batch. Re-writing it
        # would append a duplicate venue row to table 36, so skip it by default.
        if only_pending and str(r.get('extraction_status') or '').strip().lower() != 'batch_submitted':
            already.append(pid)
            continue
        _vid = str(r.get('Vendor_ID') or r.get('vendor_id') or '').strip()
        pdf_map[pid] = {
            "vendor_id":  _vid,
            "venue_name": str(r.get('Name') or r.get('name') or '').strip(),
            "xano_id":    r.get('id'),
            "timestamp":  timestamp,
            "category":   _category_of(vendor_categories, _vid),
        }
        # 2026-11-29: the submit path stores pdf_link so ingest can re-download the PDF for
        # the VERIFY step and the extras quote check. This recovery path dropped it, so every
        # venue in the 2,459-PDF backlog ingested "figures UNVERIFIED, extras not stored".
        _link = str(r.get('PDF_Link') or r.get('pdf_link') or '').strip()
        if _link:
            pdf_map[pid]["pdf_link"] = _link
    if missing:
        yield from emit(f"⚠ {len(missing)} PDF id(s) not in wptp_pdfs: {', '.join(sorted(missing)[:10])}")
    if already:
        yield from emit(f"⏭  {len(already)} PDF(s) already ingested (no longer 'batch_submitted') — skipping "
                        f"so their table-36 rows aren't duplicated. Pass only_pending=False to force.")
    if not pdf_map:
        if already:
            # Everything mappable in this batch has already landed. That is a
            # SUCCESS (the batch is fully ingested), not a mapping failure — even
            # if a few ids were unresolvable, which `missing` already reported.
            yield from emit("Nothing left to ingest — every PDF in this batch has already been written.")
            yield {"batch_done": True, "ok": 0, "partial": 0, "failed": 0,
                   "skipped": len(already), "cost_usd": 0.0, "results": [], "log": log}
            return
        yield from emit("No PDFs could be mapped to vendors — aborting.")
        yield {"batch_done": False, "error": "no_mapping"}
        return
    yield from emit(f"Mapped {len(pdf_map)} PDFs to ingest"
                    + (f" ({len(already)} already done, skipped)" if already else "")
                    + " — ingesting to Xano…")

    # 3) Hand off to the normal ingest path.
    yield from process_batch_results(batch_id, pdf_map, wait_secs=wait_secs)


def validate_merge(pdf_ids, log=None):
    """Run BOTH the 3-pass path and the merged 1-call path on the same PDFs
    (synchronously) and report whether the merged output matches — so the cost-saving
    merge can be trusted BEFORE switching real batches to it. Yields log strings;
    final item is {results:[…], recommend: bool}. Costs a few PDFs' worth of tokens."""
    def emit(line):
        if log:
            log(line)
        return (line,)

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    drive_service = get_drive_service()

    want = [str(p).strip() for p in pdf_ids if str(p).strip()]
    yield from emit(f"Validating merge on {len(want)} PDF(s): {', '.join(want)}")
    rows = []
    try:
        for rows, _ in _fetch_xano_pages(os.environ.get("XANO_GET_ENDPOINT", "")):
            pass
    except Exception as e:
        yield from emit(f"Could not fetch wptp_pdfs: {e}")
        yield {"results": [], "recommend": False, "error": str(e)}
        return
    by_pdf = {str(r.get('PDF_ID') or '').strip(): r for r in rows if r.get('PDF_ID')}

    def _sync(model, max_tokens, system, file_id, user_text):
        # BETA path — file_id document references require it (the plain
        # client.messages.create rejects source type 'file' with a 400).
        msg = client.beta.messages.create(
            model=model, max_tokens=max_tokens, system=system,
            betas=["files-api-2025-04-14"],
            messages=[{"role": "user", "content": [
                {"type": "document", "source": {"type": "file", "file_id": file_id}},
                {"type": "text", "text": user_text}]}])
        raw = (msg.content or [None])[0]
        return _parse_batch_text(getattr(raw, "text", "") if raw else "")

    def _val(d, k):
        v = d.get(k) if isinstance(d, dict) else None
        return v.get("value") if isinstance(v, dict) else v

    def _rows(x):
        return len(x) if isinstance(x, list) else (1 if isinstance(x, dict) else 0)

    results = []
    for pid in want:
        r = by_pdf.get(pid)
        if not r:
            yield from emit(f"{pid}: not found in wptp_pdfs — skipping")
            continue
        vname = str(r.get('Name') or '').strip()
        vid = str(r.get('Vendor_ID') or '').strip()
        link = str(r.get('PDF_Link') or '').strip()
        yield from emit(f"── {pid} — {vname} ──")
        pdf_bytes, err = download_pdf(link, drive_service)
        if not pdf_bytes:
            yield from emit(f"  download failed: {err}")
            continue
        file_id, up_err = _upload_pdf_file(client, pdf_bytes, f"{pid}.pdf")
        if not file_id:
            yield from emit(f"  upload failed: {up_err}")
            continue
        try:
            yield from emit("  running 3-pass…")
            s1 = _sync(_MODEL_SONNET, _summary_max_tokens(), SUMMARY_PROMPT, file_id, f'PDF_ID="{pid}". Return only JSON.')
            s3 = _sync(_MODEL_SONNET, 8000, PRICING_PROMPT_DIRECT, file_id, 'Extract all pricing. Return only the JSON array.')
            s4 = _sync(_MODEL_HAIKU, 1000, CLASSIFICATION_PROMPT, file_id, f'Classify "{vname}". Return only JSON.')
            yield from emit("  running merged (1 call)…")
            m = _sync(_MODEL_SONNET, 16000, MERGED_PROMPT, file_id,
                      f'PDF_ID="{pid}". Return ONE JSON object with keys summary, pricing, classification.')
        except Exception as e:
            yield from emit(f"  API error: {e}")
            continue
        m_sum = m.get("summary") if isinstance(m, dict) else None
        m_pri = m.get("pricing") if isinstance(m, dict) else None
        m_cls = m.get("classification") if isinstance(m, dict) else None

        cmp = {
            "pdf_id": pid, "venue": vname,
            "merged_parsed": isinstance(m, dict) and m_sum is not None,
            "vendor_type":  (_val(s1, 'vendor_type'),  _val(m_sum, 'vendor_type')),
            "pricing_year": (_val(s1, 'pricing_year'), _val(m_sum, 'pricing_year')),
            "pricing_rows": (_rows(s3), _rows(m_pri)),
            "offering":     (_val(s4, 'venue_offering'), _val(m_cls, 'venue_offering')),
            "category":     (_val(s4, 'category'),       _val(m_cls, 'category')),
        }
        results.append(cmp)
        yield from emit(f"  merged parsed:  {cmp['merged_parsed']}")
        yield from emit(f"  vendor_type:    3pass={cmp['vendor_type'][0]} | merged={cmp['vendor_type'][1]}")
        yield from emit(f"  pricing rows:   3pass={cmp['pricing_rows'][0]} | merged={cmp['pricing_rows'][1]}")
        yield from emit(f"  offering:       3pass={cmp['offering'][0]} | merged={cmp['offering'][1]}")
        yield from emit(f"  category:       3pass={cmp['category'][0]} | merged={cmp['category'][1]}")

    def _rows_close(a, b):
        return abs(a - b) <= max(1, 0.25 * max(a, 1))

    ok = bool(results) and all(
        c["merged_parsed"]
        and c["vendor_type"][0] == c["vendor_type"][1]
        and _rows_close(c["pricing_rows"][0], c["pricing_rows"][1])
        for c in results)
    yield from emit("")
    yield from emit("✅ Merged matches the 3-pass output — safe to enable." if ok
                    else "⚠ Differences found — review above before enabling merged mode.")
    yield {"results": results, "recommend": ok}


# ── PUBLIC GENERATOR ──────────────────────────────────────────────────────────

def run_extraction(
    start_row: int,
    end_row: int | None,
    pdf_ids: list[str] | None = None,
    rerun_failed: bool = False,
    force_all: bool = False,
):
    """
    Generator — yields log strings as extraction proceeds.
    The dashboard iterates this and displays each line in real time.

    Modes (mutually exclusive, checked in order):
      pdf_ids      — run only the specified PDF_ID strings
      rerun_failed — run only rows where extraction_status == "failed"
      start_row / end_row — original row-range behaviour (default)

    force_all — within the default row-range mode, re-extract every row even if
      it is already present in table 36 (skips the dedup check). Used for a full
      refresh. The venue pre-filter still applies (non-venues are skipped). NOTE:
      table 36 / 37 posts APPEND, so a forced re-run leaves a fresh generation of
      rows behind older ones — clear table 37 beforehand and prune table 36's
      stale rows afterward (see the run runbook).

    Yields strings. Final item is always a dict:
        {"ok": int, "partial": int, "failed": int, "log": [...]}
    """
    log = []

    def emit(msg: str):
        log.append(msg)
        yield msg

    get_endpoint = os.environ["XANO_GET_ENDPOINT"]

    yield from emit("🔄 Fetching PDF list from Xano...")
    try:
        all_rows = _shared_cache_read("wptp_pdfs")
        if all_rows is not None:
            yield from emit(f"   using prefetched list ({len(all_rows)} rows) — no Xano scan")
        else:
            all_rows = []
            for all_rows, pg in _fetch_xano_pages(get_endpoint):
                yield from emit(f"   page {pg} — {len(all_rows)} rows fetched so far...")
        rows_with_links = [
            r for r in all_rows
            if 'drive.google.com' in str(r.get('PDF_Link') or r.get('pdf_link') or '')
        ]
        yield from emit(f"✓  {len(all_rows)} total rows, {len(rows_with_links)} with Drive links")
    except Exception as e:
        yield from emit(f"❌ Failed to fetch from Xano: {e}")
        yield {"ok": 0, "partial": 0, "failed": 0, "log": log}
        return

    # ── Build the work batch depending on run mode ────────────────────────────
    if pdf_ids:
        # Specific PDF IDs requested — look them up regardless of current status
        pdf_id_set = {str(p).strip() for p in pdf_ids if str(p).strip()}
        batch = [
            r for r in rows_with_links
            if str(r.get('PDF_ID') or r.get('pdf_id') or '').strip() in pdf_id_set
        ]
        yield from emit(f"   Mode: specific PDF IDs — {len(batch)} matched of {len(pdf_id_set)} requested")
        not_found = pdf_id_set - {str(r.get('PDF_ID') or r.get('pdf_id') or '').strip() for r in batch}
        if not_found:
            yield from emit(f"   ⚠  Not found: {', '.join(sorted(not_found))}")

    elif rerun_failed:
        # Re-run anything previously marked failed, plus rows stuck in batch_submitted
        # (a batch was fired but its results were never checked/ingested).
        batch = [
            r for r in rows_with_links
            if str(r.get('extraction_status') or '').strip().lower()
            in RERUNNABLE_STATUSES
        ]
        yield from emit(f"   Mode: re-run failed — {len(batch)} rows")

    else:
        # Default: select by row id (matches the PDF Status Table `id` column),
        # inclusive bounds; end_row 0/None = no upper bound. Skips already-extracted.
        batch = _select_by_id_range(rows_with_links, start_row, end_row)
        _hi_txt = end_row if end_row else "end"
        yield from emit(f"   Mode: id {start_row} → {_hi_txt} ({len(batch)} venues)")

    # ── For default mode: skip already-extracted (dedup by PDF_ID in summary table) ──
    already_done: set[str] = set()
    if force_all and not pdf_ids and not rerun_failed:
        yield from emit("")
        yield from emit("♻️  FORCE-ALL mode — dedup disabled; every venue row will be re-extracted (table 36/37 posts append)")
    if not pdf_ids and not rerun_failed and not force_all:
        yield from emit("")
        yield from emit("🔍 Checking already-extracted PDF IDs...")
        try:
            cached_ids = _shared_cache_read("summary_pdf_ids")
            if cached_ids is not None:
                already_done = {str(x).strip() for x in cached_ids}
            else:
                summary_endpoint = os.environ["XANO_SUMMARY_ENDPOINT"]
                existing = []
                for existing, _ in _fetch_xano_pages(summary_endpoint):
                    pass
                already_done = {str(r.get('PDF_ID') or r.get('pdf_id') or '').strip() for r in existing}
            already_done.discard('')
            yield from emit(f"✓  {len(already_done)} already extracted — will skip")
        except Exception as e:
            yield from emit(f"⚠  Could not fetch existing records: {e}. Proceeding without dedup.")

    yield from emit("")

    # ── Category pre-filter: load Vendor_ID -> category from wptp_updated_mappings ──
    # Vendors outside SUPPORTED_CATEGORIES are skipped BEFORE any download or model
    # call (cost saver). In-scope vendors are routed to the prompt for their category.
    # An UNAVAILABLE map aborts the run — see _fetch_vendor_categories' three-state contract.
    vendor_categories = _load_vendor_categories()
    if vendor_categories is not None and not vendor_categories:
        yield from emit("❌ ABORT: vendor category map unavailable — XANO_VENDOR_CATEGORIES_ENDPOINT "
                        "is set but returned nothing (Xano error / wrong env scope / stale cache).")
        yield from emit("   Refusing to run: every PDF would default to the Venue prompt. "
                        "No PDFs were downloaded and no Claude calls were made.")
        yield {"ok": 0, "partial": 0, "failed": 0, "skipped_non_venue": 0,
               "cost_usd": 0.0, "log": log, "error": "vendor_categories_unavailable"}
        return
    if vendor_categories:
        _cat_counts = collections.Counter(_category_of(vendor_categories, v)
                                          for v in vendor_categories)
        _cat_txt = ", ".join(f"{n} {c}" for c, n in sorted(_cat_counts.items()))
        yield from emit(f"✓  Category filter active — {len(vendor_categories)} in-scope vendors ({_cat_txt}); out-of-scope PDFs skip download + extraction")
    else:
        yield from emit("⚠  Category filter DISABLED (no categories endpoint configured) — "
                        "every PDF will use the Venue prompt and rely on LLM vendor_type detection")
    yield from emit("")

    client        = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    drive_service = get_drive_service()
    yield from emit("✓  Google Drive authenticated")
    yield from emit("")

    results_log  = []
    credit_halted = False   # set True if Anthropic reports the credit balance is too low
    total_tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_create": 0}
    total_rows   = len(rows_with_links)

    # Progress tracking for job status updates
    processed_count = 0
    current_pdf  = ""
    last_progress_update = time.time()
    progress_update_interval = 30  # seconds between progress updates

    def _add_usage(u):
        for k in total_tokens:
            total_tokens[k] += u.get(k, 0)

    def _maybe_post_progress():
        """Post progress update if enough time has passed."""
        nonlocal last_progress_update
        now = time.time()
        if now - last_progress_update >= progress_update_interval:
            try:
                from job_status import post_job_status as _post_job_status
                user_email = os.environ.get("LOGGED_IN_USER", "extraction-batch")
                # Count current results by status
                ok = sum(1 for r in results_log if r.get('status') == 'OK')
                failed = sum(1 for r in results_log if r.get('status') == 'FAILED')
                pending = len(batch) - len(results_log)
                # Extract job params
                batch_pdfs = [str(r.get('PDF_ID') or r.get('pdf_id') or '').strip() for r in batch[:5]]
                batch_vendors = [str(r.get('Vendor_ID') or r.get('vendor_id') or '').strip() for r in batch[:5]]
                progress = _post_extraction_progress(
                    current_pdf=current_pdf,
                    ok=ok,
                    failed=failed,
                    pending=pending,
                    total=len(batch),
                    start_row=start_row,
                    end_row=min(start_row + len(batch), total_rows),
                    pdf_ids=batch_pdfs,
                    vendor_ids=batch_vendors
                )
                _post_job_status("extraction", "running", user_email, progress)
            except Exception:
                pass  # Fail silently — don't interrupt extraction
            last_progress_update = now

    for i, row in enumerate(batch):
        pdf_id    = str(row.get('PDF_ID')    or row.get('pdf_id')    or '').strip()
        vendor_id = str(row.get('Vendor_ID') or row.get('vendor_id') or '').strip()
        venue_name = str(row.get('Name')     or row.get('name')      or '').strip()
        pdf_link  = str(row.get('PDF_Link')  or row.get('pdf_link')  or '').strip()
        xano_id   = row.get('id')   # Xano integer primary key — used for PATCH
        row_num   = i + 1           # position within this batch (selection is by id now)

        # Update progress tracking
        current_pdf = pdf_id
        pending_count = len(batch) - i
        _maybe_post_progress()

        # Default mode dedup
        if not pdf_ids and not rerun_failed and pdf_id in already_done:
            yield from emit(f"[{row_num}/{len(batch)}] {pdf_id} — {venue_name} — ⏭  skipping (already extracted)")
            continue

        # Category pre-filter: skip out-of-scope vendors entirely (no download, no
        # model calls). Only a DELIBERATELY UNSET categories endpoint disables the gate
        # (vendor_categories is None); an unavailable map aborted the run far above.
        # Rows with a blank Vendor_ID bypass it, as before.
        if vendor_categories and vendor_id and vendor_id not in vendor_categories:
            reason = "unsupported category: mapping category not in " + "/".join(SUPPORTED_CATEGORIES)
            yield from emit(f"[{row_num}/{len(batch)}] {pdf_id} — {venue_name} — ⏭  skipping ({reason})")
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name, "status": "SKIPPED", "reason": reason, "cost_usd": 0})
            _update_pdf_status(xano_id, "skipped_unsupported_category", error=reason)
            _maybe_post_progress()
            continue

        # Which prompt set this PDF gets. Defaults to Venue only when the categories
        # endpoint is UNSET, so behaviour with no endpoint configured is exactly what it
        # was before. An unavailable endpoint aborted the run rather than landing here.
        row_category = _category_of(vendor_categories, vendor_id) if vendor_id else CAT_VENUE

        yield from emit(f"")
        yield from emit(f"[{row_num}] {pdf_id} — {venue_name}")
        yield from emit(f"  ↓  Downloading...")

        pdf_bytes, err = download_pdf(pdf_link, drive_service)
        if not pdf_bytes:
            msg = f"Download failed: {err}"
            yield from emit(f"  ⚠  {msg}")
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name, "status": "FAILED", "reason": msg})
            patch_result = _update_pdf_status(xano_id, "failed", error=msg)
            yield from emit(f"  📝 Status writeback: {patch_result}")
            _maybe_post_progress()
            continue
        yield from emit(f"  ✓  Downloaded ({len(pdf_bytes)//1024}KB)")

        pdf_b64 = base64.standard_b64encode(pdf_bytes).decode("utf-8")
        _rf_pdf_text = reader_fixes.pdf_text(pdf_bytes) if reader_fixes.currency_enabled() else ""  # TULLE_READER_FIXES_CURRENCY
        b64_mb = len(pdf_b64) / 1024 / 1024
        if b64_mb > 50:
            msg = "PDF too large (>50MB base64)"
            yield from emit(f"  ⚠  {msg}, skipping")
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name, "status": "FAILED", "reason": msg})
            patch_result = _update_pdf_status(xano_id, "failed", error=msg)
            yield from emit(f"  📝 Status writeback: {patch_result}")
            _maybe_post_progress()
            continue
        if b64_mb > 30:
            # Over Anthropic's ~32MB inline request limit — downsample to fit.
            smaller = _downsample_pdf(pdf_bytes, target_b64_mb=25)
            if smaller and len(smaller) < len(pdf_bytes):
                pdf_b64 = base64.standard_b64encode(smaller).decode("utf-8")
                yield from emit(f"  ⬇  Downsampled {b64_mb:.1f}MB → {len(pdf_b64)/1024/1024:.1f}MB base64 to fit API limit")
            else:
                yield from emit(f"  ⚠  {b64_mb:.1f}MB over API inline limit, downsample unavailable — may fail")

        timestamp    = datetime.now(timezone.utc).isoformat()
        run_usage    = {"input": 0, "output": 0, "cache_read": 0, "cache_create": 0}

        def _track(u):
            _add_usage(u)
            for k in run_usage:
                run_usage[k] += u.get(k, 0)

        # ── Photography / Entertainment: ONE call, then done ──────────────────
        # These are short package sheets. There is no pricing grid to map and no
        # venue classification to run, so the 4-pass venue flow does not apply.
        if row_category in PROMPT_BY_CATEGORY:
            yield from emit(f"  🤖 [1/1] Extracting {row_category.lower()} packages...")
            try:
                entries, note, usage = _extract_packages(
                    client, pdf_b64, pdf_id, vendor_id, venue_name, row_category,
                    service_type_hint=_ent_type_hint(vendor_categories, vendor_id))
            except CreditExhausted as ce:
                credit_halted = True
                yield from emit(f"  🛑 CREDIT BALANCE EXHAUSTED at [{row_num}] — halting this worker to avoid mass false-failures.")
                yield from emit(f"     ({ce})")
                yield from emit("  ℹ  Remaining rows left PENDING (not marked failed) — add credits, then rerun_failed / re-run the range.")
                _slack_alert(f"🛑 Tulle extraction HALTED — Anthropic credit balance too low (stopped near row {row_num}/{total_rows}, pdf {pdf_id}). Add credits + re-run.")
                break
            _track(usage)
            run_cost = _compute_cost(run_usage)

            if isinstance(entries, dict) and entries.get('__wrong_category__'):
                actual = entries.get('category', 'unknown')
                msg = f"category mismatch: table 11 says {row_category}, PDF looks like {actual}"
                yield from emit(f"  ⏭  {msg}")
                results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                    "status": "SKIPPED", "reason": msg,
                                    "cost_usd": run_cost, "category": row_category})
                _update_pdf_status(xano_id, "category_mismatch", error=msg, cost_usd=run_cost)
                if i < len(batch) - 1:
                    time.sleep(1)
                continue

            if not entries:
                msg = f"Package extraction failed:{note}"
                yield from emit(f"  ❌ {msg}")
                results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                    "status": "FAILED", "reason": msg,
                                    "cost_usd": run_cost, "category": row_category})
                patch_result = _update_pdf_status(xano_id, "failed", error=msg, cost_usd=run_cost)
                yield from emit(f"  📝 Status writeback: {patch_result}")
                _maybe_post_progress()
                continue

            conf_flag = any(_is_yes(e.get('confidentiality_risk', {}).get('value', ''))
                            for e in entries)
            conf_evidence = next(
                (str(e.get('confidentiality_evidence', {}).get('value', '')).strip()
                 for e in entries
                 if str(e.get('confidentiality_evidence', {}).get('value', '')).strip()), "")
            if conf_flag:
                yield from emit(f"  🚩 Confidentiality risk flagged — for review (stays live): \"{conf_evidence[:140]}\"")

            yield from emit(f"  ✓  {len(entries)} package(s){note}")
            blank = _blank_row_reason(entries, row_category)
            if blank:
                yield from emit(f"  ❌ {blank}")
                results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                    "status": "FAILED", "reason": blank,
                                    "cost_usd": run_cost, "category": row_category})
                patch_result = _update_pdf_status(xano_id, "failed", error=blank, cost_usd=run_cost)
                yield from emit(f"  📝 Status writeback: {patch_result}")
                _maybe_post_progress()
                continue
            pkg_notes = []
            ok_k, fail_k = _post_packages(entries, timestamp, log=pkg_notes.append)
            for _m in pkg_notes:
                yield from emit(_m)
            status = "extracted" if (ok_k and not fail_k) else ("partial" if ok_k else "failed")
            patch_result = _update_pdf_status(
                xano_id, status, cost_usd=run_cost,
                confidentiality_flag=conf_flag, confidentiality_evidence=conf_evidence)
            yield from emit(f"  📤 {ok_k} package rows posted ({fail_k} failed) → {status} (${run_cost:.4f}) · writeback: {patch_result}")
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                "status": "OK" if status == "extracted" else (
                                    "PARTIAL" if status == "partial" else "FAILED"),
                                "summary_rows": ok_k, "pricing_rows": 0,
                                "cost_usd": run_cost, "category": row_category})
            processed_count += 1
            _maybe_post_progress()
            if i < len(batch) - 1:
                time.sleep(2)
            continue

        # ── Pass 1: Summary ───────────────────────────────────────────────────
        yield from emit(f"  🤖 [1/4] Extracting summary + pricing year + venue type...")
        try:
            summary, note, usage = _extract_summary(client, pdf_b64, pdf_id, vendor_id, venue_name)
        except CreditExhausted as ce:
            credit_halted = True
            yield from emit(f"  🛑 CREDIT BALANCE EXHAUSTED at [{row_num}] — halting this worker to avoid mass false-failures.")
            yield from emit(f"     ({ce})")
            yield from emit("  ℹ  Remaining rows left PENDING (not marked failed) — add credits, then rerun_failed / re-run the range.")
            _slack_alert(f"🛑 Tulle extraction HALTED — Anthropic credit balance too low (stopped near row {row_num}/{total_rows}, pdf {pdf_id}). Add credits + re-run.")
            break
        _track(usage)
        if not summary:
            msg = f"Summary extraction failed: {note}"
            yield from emit(f"  ❌ {msg}")
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name, "status": "FAILED", "reason": msg})
            patch_result = _update_pdf_status(xano_id, "failed", error=msg, cost_usd=_compute_cost(run_usage))
            yield from emit(f"  📝 Status writeback: {patch_result}")
            continue

        # ── Non-venue short-circuit ───────────────────────────────────────────
        if isinstance(summary, dict) and summary.get('__non_venue__'):
            cat = summary.get('category', 'unknown')
            run_cost = _compute_cost(run_usage)
            yield from emit(f"  ⏭  Non-venue vendor detected ({cat}) — skipping pricing extraction{note}")
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name, "status": "SKIPPED", "reason": f"non-venue: {cat}", "cost_usd": run_cost})
            patch_result = _update_pdf_status(xano_id, "skipped_non_venue", error=f"non-venue: {cat}", cost_usd=run_cost)
            yield from emit(f"  📝 Status → skipped_non_venue (${run_cost:.4f}) · writeback: {patch_result}")
            if i < len(batch) - 1:
                time.sleep(1)
            continue

        yield from emit(f"  ✓  {len(summary)} space(s){note}")

        # ── Confidentiality flag (PDF-level; any space flagging = PDF flagged) ──
        conf_flag = any(_is_yes(e.get("confidentiality_risk", {}).get("value", "")) for e in summary)
        conf_evidence = next(
            (str(e.get("confidentiality_evidence", {}).get("value", "")).strip()
             for e in summary
             if str(e.get("confidentiality_evidence", {}).get("value", "")).strip()),
            "",
        )
        if conf_flag:
            yield from emit(f"  🚩 Confidentiality risk flagged — for review (stays live): \"{conf_evidence[:140]}\"")

        # ── Pass 2: Grid structure ────────────────────────────────────────────
        yield from emit(f"  🤖 [2/4] Mapping pricing grid structure...")
        structure, note, usage = _extract_grid_structure(client, pdf_b64, venue_name)
        _track(usage)
        if structure:
            yield from emit(f"  ✓  {len(structure.get('spaces', []))} space(s) mapped{note}")
        else:
            yield from emit(f"  ⚠  Structure mapping failed — proceeding without it{note}")

        # ── Pass 3: Pricing grid ──────────────────────────────────────────────
        yield from emit(f"  🤖 [3/4] Extracting pricing grid...")
        pricing, note, usage = _extract_pricing_grid(client, pdf_b64, pdf_id, venue_name, structure)
        _track(usage)
        if not pricing:
            yield from emit(f"  ⚠  Pricing grid with structure failed{note} — trying direct extraction...")
            # Fallback: attempt extraction without structure map using format-agnostic prompt
            try:
                _fb_max = _pricing_step_max_tokens(pdf_b64)
                _fb_kw = {}
                if reader_fixes.call_timeout_for(_fb_max):
                    _fb_kw["timeout"] = reader_fixes.call_timeout_for(_fb_max)
                msg = client.messages.create(
                    model=_MODEL_SONNET,
                    max_tokens=_fb_max,
                    system=PRICING_PROMPT_DIRECT,
                    messages=[{"role": "user", "content": [
                        {
                            "type": "document",
                            "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_b64},
                            "cache_control": {"type": "ephemeral"}
                        },
                        {"type": "text", "text": f'Extract all pricing data from this venue PDF. Venue="{venue_name}", PDF_ID="{pdf_id}". Return only the JSON array.'}
                    ]}],
                    **_fb_kw
                )
                fb_usage = msg.usage
                fb_usage_dict = {
                    "input":        getattr(fb_usage, 'input_tokens',                0) or 0,
                    "output":       getattr(fb_usage, 'output_tokens',               0) or 0,
                    "cache_read":   getattr(fb_usage, 'cache_read_input_tokens',     0) or 0,
                    "cache_create": getattr(fb_usage, 'cache_creation_input_tokens', 0) or 0,
                }
                _track(fb_usage_dict)
                raw   = msg.content[0].text.strip()
                clean = re.sub(r'```json|```', '', raw).strip()
                pricing = reader_fixes.parse_model_json(clean)
                if isinstance(pricing, dict):
                    pricing = [pricing]
                if pricing:
                    yield from emit(f"  ✓  Direct extraction: {len(pricing)} pricing rows (💾 cache hit)" if fb_usage_dict['cache_read'] else f"  ✓  Direct extraction: {len(pricing)} pricing rows")
                else:
                    yield from emit(f"  ⚠  Direct extraction returned empty — summary only")
                    pricing = []
            except Exception as fb_err:
                yield from emit(f"  ⚠  Direct extraction failed: {fb_err} — summary only")
                pricing = []
        else:
            yield from emit(f"  ✓  {len(pricing)} pricing rows{note}")

        if reader_r2.quotes_enabled() and pricing:
            # TULLE_READER_QUOTES: a price whose number is not in its own source quote is not stored.
            if isinstance(pricing, dict):
                pricing = [pricing]
            _flagged = reader_r2.check_price_quotes(pricing)
            _log_flagged_prices(pdf_id, venue_name, _flagged)
            for _f in _flagged:
                yield from emit(f"  🚩 price flagged for a person, not stored: {_f['space']} / {_f['field']} = {_f['value']} ({_f['reason']})")
            if _flagged:
                yield from emit(f"  🚩 {len(_flagged)} price(s) flagged of {len(pricing)} row(s)")

        # ── Pass 4: Classification ────────────────────────────────────────────
        yield from emit(f"  🤖 [4/4] Classifying offering + attributes + category...")
        classification, note, usage = _extract_classification(client, pdf_b64, venue_name)
        _track(usage)
        if classification:
            offering  = classification.get('venue_offering',  {}).get('value', '?')
            attrs     = classification.get('venue_attributes',{}).get('value', '?')
            category  = classification.get('category',        {}).get('value', '') or '—'
            desc_val  = classification.get('description',     {}).get('value', '') or ''
            prefs_val = classification.get('preferred_vendors',{}).get('value', '') or ''
            n_prefs   = len([p for p in prefs_val.split(',') if p.strip()]) if prefs_val else 0
            yield from emit(f"  ✓  {offering} | {category} | {attrs}{note}")
            yield from emit(f"  ✓  desc {len(desc_val)} chars · {n_prefs} preferred vendor(s)")
        else:
            yield from emit(f"  ⚠  Classification failed{note}")

        # ── Extras (own small call, after the pricing steps) ──────────────────
        if reader_r2.extras_separate_enabled() and not reader_r3.verify_enabled():
            yield from emit(f"  🤖 [extras] separate call (outside caterer, lodging, indoor/outdoor, deposit, price lines)...")
            try:
                _facts, _enote, _eu, _edrop = _extract_extras_separate(
                    client, pdf_b64, venue_name, reader_fixes.pdf_text(pdf_bytes))
                _track(_eu)
                _attach_extra_facts(summary, _facts)
                for _d in _edrop:
                    yield from emit(f"  extras: {_d['field']} -> unknown ({_d['why']})")
                yield from emit(f"  ✓  extras {'kept' if _facts else 'none stated'}{_enote}")
            except CreditExhausted:
                # Not fatal for this PDF (its pricing is done): skip extras; the next paid
                # call halts the run through the normal credit path.
                yield from emit("  ⚠  extras skipped: credit balance too low — pricing unaffected")
            except Exception as _ee:
                yield from emit(f"  ⚠  extras call failed ({_ee}) — pricing unaffected")

        # ── Post to Xano ──────────────────────────────────────────────────────
        blank = _blank_row_reason(summary, CAT_VENUE)
        if blank:
            run_cost = _compute_cost(run_usage)
            yield from emit(f"  ❌ {blank}")
            results_log.append({"pdf_id": pdf_id, "venue_name": venue_name,
                                "status": "FAILED", "reason": blank, "cost_usd": run_cost})
            patch_result = _update_pdf_status(xano_id, "failed", error=blank, cost_usd=run_cost)
            yield from emit(f"  📝 Status writeback: {patch_result}")
            _maybe_post_progress()
            if i < len(batch) - 1:
                time.sleep(2)
            continue

        if reader_fixes.enabled():
            if isinstance(pricing, dict):
                pricing = [pricing]
            for _a in reader_fixes.apply(summary, pricing, _rf_pdf_text):
                yield from emit(f"  reader-fix: {_a}")
        if reader_r3.verify_enabled():
            # TULLE_READER_VERIFY: one step after pricing (cached PDF): every stored figure gets a
            # quote checked against the PDF; failures are flagged and withheld; extras come from here.
            if isinstance(pricing, dict):
                pricing = [pricing]
            yield from emit(f"  🤖 [verify] source of every stored figure + extras (one call)...")
            try:
                _vl, _vo, _vu = _run_verify_step(client, pdf_bytes, pdf_b64, pdf_id, venue_name, summary, pricing or [])
                _track(_vu)
                for _l in _vl:
                    yield from emit("  " + _l)
                _attach_extra_facts(summary, _vo["facts"])
            except CreditExhausted:
                yield from emit("  ⚠  verify skipped: credit balance too low - figures UNVERIFIED")
            except Exception as _ve:
                yield from emit(f"  ⚠  verify failed ({_ve}) - figures UNVERIFIED")
        yield from emit(f"  📤 Posting summary ({len(summary)} row(s))...")
        s_ok, s_fail = _post_summary(summary, classification, timestamp)
        yield from emit(f"  {'✓' if s_fail == 0 else '⚠'}  {s_ok} posted, {s_fail} failed")

        if pricing:
            yield from emit(f"  📤 Posting {len(pricing)} pricing rows...")
            p_ok, p_fail = _post_pricing_grid(pricing, pdf_id, vendor_id, venue_name, timestamp)
            yield from emit(f"  {'✓' if p_fail == 0 else '⚠'}  {p_ok} posted, {p_fail} failed")
        else:
            p_ok = p_fail = 0

        # ── Write status back to wptp_pdfs ────────────────────────────────────
        run_cost   = _compute_cost(run_usage)
        all_failed = s_fail + p_fail
        status     = "extracted" if all_failed == 0 else "partial"
        error_msg  = f"{s_fail} summary row(s) failed to post" if s_fail else (
                     f"{p_fail} pricing row(s) failed to post" if p_fail else "")
        patch_result = _update_pdf_status(
            xano_id,
            status                   = status,
            error                    = error_msg,
            cost_usd                 = run_cost,
            confidentiality_flag     = conf_flag,
            confidentiality_evidence = conf_evidence,
        )
        yield from emit(f"  📝 Status → {status} (${run_cost:.4f}){' · 🚩 confidential' if conf_flag else ''} · writeback: {patch_result}")

        results_log.append({
            "pdf_id":       pdf_id,
            "venue_name":   venue_name,
            "status":       "OK" if all_failed == 0 else "PARTIAL",
            "summary_rows": s_ok,
            "pricing_rows": p_ok,
            "failed":       all_failed,
            "cost_usd":     run_cost,
            "confidentiality_flag":     conf_flag,
            "confidentiality_evidence": conf_evidence,
            "offering":     classification.get('venue_offering',  {}).get('value', '') if classification else '',
            "category":     classification.get('category',        {}).get('value', '') if classification else '',
            "attributes":   classification.get('venue_attributes',{}).get('value', '') if classification else '',
        })

        _maybe_post_progress()

        if i < len(batch) - 1:
            time.sleep(2)

    # Final progress update
    current_pdf = ""
    _maybe_post_progress()

    # ── Summary ───────────────────────────────────────────────────────────────
    ok_count   = sum(1 for r in results_log if r['status'] == 'OK')
    fail_count = sum(1 for r in results_log if r['status'] == 'FAILED')
    part_count = sum(1 for r in results_log if r['status'] == 'PARTIAL')
    skip_count = sum(1 for r in results_log if r['status'] == 'SKIPPED')

    cost_usd = (
        total_tokens["input"]        * _COST_INPUT       +
        total_tokens["output"]       * _COST_OUTPUT      +
        total_tokens["cache_create"] * _COST_CACHE_WRITE +
        total_tokens["cache_read"]   * _COST_CACHE_READ
    )

    yield from emit("")
    yield from emit("─" * 48)
    if credit_halted:
        yield from emit("🛑 HALTED — Anthropic credit balance too low. Add credits, then re-run.")
    _cat_counts = collections.Counter(
        r.get('category', CAT_VENUE) for r in results_log if r.get('status') == 'OK')
    _cat_txt = ", ".join(f"{n} {c}" for c, n in sorted(_cat_counts.items()))
    yield from emit(f"✅ Done — {ok_count} succeeded, {part_count} partial, {skip_count} skipped (out of scope / mismatch), {fail_count} failed")
    if _cat_txt:
        yield from emit(f"   by category: {_cat_txt}")
    yield from emit(
        f"💰 Claude cost: ${cost_usd:.4f}  "
        f"({total_tokens['input']:,} input · {total_tokens['output']:,} output · "
        f"{total_tokens['cache_read']:,} cache reads · {total_tokens['cache_create']:,} cache writes)"
    )

    if fail_count:
        yield from emit("Failed:")
        for r in results_log:
            if r['status'] == 'FAILED':
                yield from emit(f"  {r['pdf_id']}: {r.get('reason', '')}")

    yield {
        "ok":                 ok_count,
        "partial":            part_count,
        "skipped_non_venue":  skip_count,
        "failed":             fail_count,
        "log":                log,
        "cost_usd":           cost_usd,
        "tokens":             total_tokens,
        "results":            results_log,
        "credit_exhausted":   credit_halted,
    }


# ── PIPELINE STATUS QUERY ─────────────────────────────────────────────────────

def get_pipeline_status() -> dict:
    """
    Fetch all wptp_pdfs rows and return a status summary dict:
      {
        "rows":      [...],        # full list of dicts
        "counts":    {status: n},  # e.g. {"pending": 12, "extracted": 340, ...}
        "total":     int,
        "with_link": int,
      }
    Statuses: pending | extracted | partial | failed | skipped | skipped_non_venue |
              skipped_unsupported_category | category_mismatch | batch_submitted |
              (blank → pending)

    skipped_non_venue           — legacy; a Venue-categorized PDF the model judged non-venue.
                                  ~484 Photography/Entertainment PDFs are ALSO parked here
                                  from before multi-category support and are re-runnable.
    skipped_unsupported_category — vendor category is outside SUPPORTED_CATEGORIES
                                  (Flowers, Beauty, Catering, ...). Genuinely out of scope.
    category_mismatch           — table 11's category and the PDF's own content disagree;
                                  nothing written, needs a human to fix the vendor record.
    """
    get_endpoint = os.environ.get("XANO_GET_ENDPOINT", "")
    if not get_endpoint:
        return {"rows": [], "counts": {}, "total": 0, "with_link": 0}

    all_rows = []
    try:
        for all_rows, _ in _fetch_xano_pages(get_endpoint):
            pass
    except Exception as e:
        return {"rows": [], "counts": {"error": str(e)}, "total": 0, "with_link": 0}

    counts: dict[str, int] = {}
    with_link = 0
    for r in all_rows:
        has_link = 'drive.google.com' in str(r.get('PDF_Link') or r.get('pdf_link') or '')
        if has_link:
            with_link += 1
        raw_status = str(r.get('extraction_status') or '').strip().lower()
        status = raw_status if raw_status in (
            'extracted', 'partial', 'failed', 'skipped', 'skipped_non_venue',
            'skipped_unsupported_category', 'category_mismatch', 'batch_submitted',
        ) else 'pending'
        counts[status] = counts.get(status, 0) + 1

    return {
        "rows":      all_rows,
        "counts":    counts,
        "total":     len(all_rows),
        "with_link": with_link,
    }
