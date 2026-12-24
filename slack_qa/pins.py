"""The copies of the live Xano functions that the bot's two price checks were written against (hashes only: this repo is public,
so the function source is never committed).

merge_checker.py and price_impact.py re-implement the DATABASE STEPS of these functions. A different live copy means the
re-implementation may be wrong, so both refuse ("can't run" / "can't compute") and say which function differs.

HOW A PIN IS REFRESHED (a deliberate, logged step; there is no script that writes this file):
  1. Who: whoever changes one of these functions in Xano (the developer or the Claude session doing that work), the same day.
     `python slack_qa/pin_status.py --save <folder outside this repo>` shows which differ and saves the live source.
  2. Compare the live source with the previous copy (.claude/xano_backups in the tulletogether repo). Port every change to the
     database steps into merge_checker.py AND price_impact.py. NEVER change a hash without reading the difference.
  3. Change the hash below AND add a LOG entry (date, who, why, what it was compared with). tests/test_bot_acts_pause.py fails when
     the latest logged hash of a function is not the pinned one.
  4. Deploy with the owner's yes (a push to main redeploys the bot).
"""
from __future__ import annotations

NAMES = {
    54: "utils/rebuild_venue_spaces",
    56: "utils/venue_pricing_panel",
    61: "utils/rebuild_venue_preferred_vendors",
    21: "recompute_vendor_filter_aggregates",
    167: "utils/hidden_pdf_ids",
}

# merge_checker.pin() and price_impact.fingerprint() normalise differently, so each has its own hashes
MERGE_CHECKER = {54: "0d7ed8216296204e", 61: "9bfdf91ca9e823f0", 21: "184292bcfda4f29d", 167: "3b1e5a8cfda66850"}
PRICE_IMPACT = {54: "06849c1eb2c6f47d", 56: "cc7e5f6fa20217b8", 21: "25347ad7735f7ec5", 167: "1532b085511ab925"}

LOG = [
    {"date": "2026-12-21", "by": "Claude (tulle-bot-build session)",
     "why": "fn54 changed about 2026-12-13 (Show_PDF read) and fn54, fn61, fn21 on 2026-12-19 (hidden PDFs' prices left out, "
            "new fn167); merging had been refused since.",
     "compared_with": "live source read 2026-12-21 against the *_pre_hide_pdf_prices_2026-12-19 and fn54_pre_shown_pdf_count_"
                      "2026-12-13 backups; database steps ported into merge_checker.py and price_impact.py",
     "merge_checker": {54: "0d7ed8216296204e", 61: "9bfdf91ca9e823f0", 21: "184292bcfda4f29d", 167: "3b1e5a8cfda66850"},
     "price_impact": {54: "06849c1eb2c6f47d", 21: "25347ad7735f7ec5", 167: "1532b085511ab925"}},
    {"date": "2026-11-22", "by": "bot build (price_impact)", "why": "fn56 pin as first written; live fn56 still matches it "
     "(read 2026-12-21).", "compared_with": "live source", "price_impact": {56: "cc7e5f6fa20217b8"}},
]


def describe(fids) -> str:
    """"fn54 utils/rebuild_venue_spaces, fn21 ..." """
    return ", ".join(f"fn{f} {NAMES.get(f, '')}".strip() for f in sorted(fids))
