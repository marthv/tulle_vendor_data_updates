"""REC_GAP_KIND_GUARD and REC_GAP_GEO_DC (2026-12-09): two small answer-quality fixes found by diagnosing the 12-08 regrade
(decisions_2026-12-09/today/ASSISTANT_WORK.md). Pure helpers, no network. Reached only when the matching config flag is on.

1. KIND GUARD. The name lookup answered two questions with the wrong kind of vendor:
   - "videographer in philadelphia" was read as the NAME "videographer" and answered with one videographer named
     "... | Videographer" in Massachusetts, labelled a photographer (the couple asked for a search, not a name).
   - "sapphire estate" (no such venue) was answered with two entertainers called "Sapphire ...", because the other-vendor
     search matches on the first word only. A typed venue-type word (estate, manor, inn ...) that the match's own name does
     not contain means it is not that vendor.
2. DC. xano.geocode_city drops "Washington D.C." (the geocoder's name differs from "Washington") and, with the couple's
   states Maryland / Virginia / Washington DC, keeps only Washington, Virginia (population 128). "Vendors in the dmv under
   $5000" was searched around that village: every pick was 16-23 miles from it and ~45 miles from DC.
"""
import re

CATEGORY_WORDS = {
    "videographer", "videographers", "videography", "photographer", "photographers", "photography", "photo", "photos",
    "dj", "djs", "band", "bands", "musician", "musicians", "florist", "florists", "flowers", "caterer", "caterers",
    "catering", "officiant", "officiants", "planner", "planners", "makeup", "hair", "baker", "bakery", "cake",
}
_FILLER = {"a", "an", "the", "any", "some", "good", "best", "great", "top", "cheap", "wedding", "vendor", "vendors", "for",
           "and", "or", "my", "our", "need", "needs", "find", "me", "looking", "want", "show", "i", "we", "near", "in"}

# Words that say "this is a venue of that kind". A match that lacks the word the couple typed is a different place.
VENUE_TYPE_WORDS = {"estate", "manor", "mansion", "inn", "barn", "farm", "farms", "vineyard", "vineyards", "winery",
                    "castle", "chateau", "lodge", "ranch", "garden", "gardens", "resort", "hotel", "villa", "plantation",
                    "brewery", "distillery", "museum", "loft", "ballroom", "pavilion", "greenhouse", "lakehouse"}


def _tokens(text):
    return re.findall(r"[a-z0-9]+", str(text or "").lower().replace("&", " and "))


def category_only(q):
    """True when the typed "name" is only a vendor-type word (plus filler), e.g. "videographer" from "videographer in
    philadelphia": a search request, not the name of a vendor."""
    ws = [w for w in _tokens((q or {}).get("name")) if w not in _FILLER]
    return bool(ws) and all(w in CATEGORY_WORDS for w in ws)


def venue_word_mismatch(q, match):
    """True when the couple typed a venue-type word ("estate") that the matched vendor's own name does not contain, so the
    match (an entertainer called "Sapphire Orchestra" for "sapphire estate") is not what they named."""
    typed = {w for n in ((q or {}).get("name"), (q or {}).get("alt_name")) if n for w in _tokens(n)}
    wanted = typed & VENUE_TYPE_WORDS
    if not wanted:
        return False
    have = set(_tokens((match or {}).get("name"))) | set(_tokens((match or {}).get("google_name")))
    return not (wanted & have)


# ---------------------------------------------------------------- 2. Washington DC
DC_LATLNG = (38.9072, -77.0369, "Washington, District of Columbia")
_DC_STATES = {"district of columbia", "washington dc", "washington d.c.", "dc", "d.c."}
_DMV_STATES = _DC_STATES | {"maryland", "virginia"}
_DC_NAMES = {"washington", "washington dc", "washington d c", "washington d.c.", "dc", "d c", "d.c."}
_DMV_NAMES = {"dmv", "the dmv"}


def dc_alias(name, states):
    """(lat, lng, label) for Washington DC when the couple's own states say that is what "Washington" / "DMV" means, else
    None. "Washington" alone with no DC in their states stays ambiguous (Washington state, Washington, Virginia): None."""
    n = re.sub(r"\s+", " ", str(name or "").split(",")[0]).strip().lower()
    st = {str(s or "").strip().lower() for s in (states or []) if s}
    if n in _DC_NAMES and st & _DC_STATES:
        return DC_LATLNG
    if n in _DMV_NAMES and st and st <= _DMV_STATES:
        return DC_LATLNG
    return None
