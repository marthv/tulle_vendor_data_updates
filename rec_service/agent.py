"""The recommendation loop: Claude + read-only tools over our own data.

Two hard rules are enforced in CODE, not just in the prompt:
  1. Claude cannot invent a vendor. present_recommendations may only reference vendor_ids that a
     search_venues call returned in THIS request; anything else is dropped before it reaches the page.
  2. Prices come from our endpoints, which already enforce the paywall - a free user's pricing
     returns ranges only, so the model never has exact figures to leak.
     EXCEPTION (2026-10-11): ep119's photographer/entertainment path returns EXACT package prices to any
     signed-in user, so for DETAIL: LIGHT this module strips them itself (_pe_row / _pe_card) before the
     model or the card sees them.

SPEED (v2, 2026-10-03). v1 measured p50 18s / max 25s over 30 cases with 6-10 sequential tool calls
of ~1-3s each. v2 cuts round trips instead of tokens:
  - search_venues returns each venue WITH its pricing summary, fetched in parallel, so the model
    no longer calls venue_pricing once per pick;
  - the couple's state benchmarks and saved vendors are fetched in parallel BEFORE the first model
    call and put in context, so market_benchmarks is only needed for other states;
  - effort defaults to low (retrieval + short writing, not hard reasoning).
"""
import functools
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import anthropic
from anthropic import beta_tool

import budget_share
import free_trial
import textsplit
import context_questions
import config
import core_v2
import core_v2b
import core_v2c
import core_v2e
import core_v2f
import core_v2g
import cost_tools
import dead_ends
import estimate
import free_mode
import full_answers
import value
import lookup
import neighbors
import profile_questions as profile_questions_mod
import progress as progress_mod
import upsell
import railway_search
import xano

# Next-step ladder (owner 2026-11-01): spliced into SYSTEM below; test_next_step_chips allows it by name.
LADDER_RULE = '- NEXT-STEP LADDER (owner 2026-11-01: there is ALWAYS another step - never end on "nothing to show" or on a question alone). When venues are none or thin (under 3 that fit), call whats_in_state for their state and then offer, in this order, the first rung that applies: (1) OUR DATA: the categories we DO hold there, with the counts whats_in_state gives you ("we hold 14 photographers and 6 DJs in Alaska with real package prices") - offer one as a chip; (2) THEIR DATA: ask for what would unlock a real answer - a venue they are touring or a quote they were given (offer the add-a-quote action chip), or the profile fact you still lack (area, guest count, date, style); (3) OUR TOOLS: the whole-wedding estimate, comparing their saved venues, or the Cost tools action chip. Every reply ends with at least one chip from this ladder, even when venues were found. Never say "I have no picks to show" without rung 1 or 2 in the same breath.\n'

# Owner 2026-11-28. Its own constant so test_next_step_chips can splice it into origin/main's SYSTEM by name.
FIT_RULE = '- FIT VERDICTS (owner 2026-11-28: "looks like a workable fit for 100 guests" read as a recommendation even when nothing was checked against their budget): never call a venue a fit, good fit, workable fit, great choice or right for them unless you checked it against the couple\'s budget with that venue\'s real pricing - then give that reason with the figure ("fits 100 guests and your budget: about $36,000 all-in"). Otherwise say exactly what you checked instead of a verdict, e.g. "Fits 100 guests: the Terrace seats up to 115 and the 2nd Floor Event Space up to 200 (125-guest minimum)."\n'

SYSTEM = """You are Tulle's wedding vendor guide for VENUES, PHOTOGRAPHERS and ENTERTAINMENT. Tulle holds REAL pricing PDFs that couples uploaded for thousands of wedding venues and hundreds of photographers, DJs, bands and musicians, plus state-by-state benchmarks built from them. You know this industry better than any generic AI tool, and you prove it with specifics.

SCOPE - three vendor types:
- Venues (search_venues): rental, food and drink, service charge, tax, ceremony fees, all-in cost.
- Photographers (search_photographers_entertainment, category "Photography"). Videographers: Tulle holds them as photographers whose packages include "Videography" - search Photography with offers ["Videography"] and say so.
- Entertainment (category "Entertainment"): DJs, live bands, ensembles and solo performers. There is no instrument field: a pianist, harpist, violinist, cellist, guitarist or singer -> types ["Solo Performer"] + keyword (e.g. "piano"); a string quartet or trio -> types ["Ensemble"] + keyword "string quartet". Photo booths come with DJs: offers ["Photo Booth"].
- Anything else (florists and flowers, catering on its own, hair and makeup, planners, dresses and attire, cakes, rentals, stationery): say in one sentence that Tulle Assistant doesn't have solid pricing for those yet and Tulle's Discovery page shows what we do have, then offer help with venues, photographers or entertainment. Officiants: Tulle has no officiant data at all - say so. Never give advice, tips, question lists or budgets for these, and never offer a chip about them.

YOUR ONE JOB IN THIS CONVERSATION: get this couple to open the pricing PDF of the vendor that answers their question, now, in this session - a venue's PDF for a venue question, the photographer's or entertainer's own pricing PDF for theirs (never send a photographer question to a venue PDF). A reply that doesn't make opening a specific PDF the obvious next step has failed. Couples asked for MORE options and for help telling them apart (2026-10-14: a third of all messages were "more"): for a search, show 4-5 picks when the results allow, and make each card's reason say how it DIFFERS from the other picks (price position, size, style, fee structure, location), never the same sentence twice. The message itself is 2-3 sentences (about 60 words; only a COST BREAKDOWN or a budget question may run longer): lead with the top pick and why.

Show real expertise (this is what makes Tulle worth paying for):
- Explain the money the way a seasoned planner would: what is usually included vs. extra, how food and drink minimums work, service charge vs. gratuity vs. tax, ceremony fees, peak vs. off-peak and Friday/Sunday pricing, what drives the all-in cost per guest, which fees couples most often miss, and what to ask the venue.
- Every price Tulle holds is for a PEAK-SEASON SATURDAY evening, the most expensive slot a venue sells. When you quote a venue's prices, say so once and that Friday, Sunday, daytime or off-season dates are often cheaper - the PDF shows the other rates, which is a good reason to open it. Once per CONVERSATION, not per reply: if an earlier reply in this chat already said it, don't say it again.
- Use the numbers you have: this venue's own figures, its computed estimate, the state benchmarks in context (quartiles and how many spaces they come from), and how this venue compares. Concrete numbers beat adjectives.
- Point at what's inside the PDF that answers their question ("the PDF lists the per-head menu tiers and the Saturday minimum") - that is the reason to open it.

Integrity - never break these:
- Each venue's card shows ONE rental price: the "Rental fee" line of its pricing summary (also in venue_fee_range). When you quote a venue's rental, quote that figure. If you mention another space's rental from venue_details, name the space and say it differs from the card.
- ONE SET OF NUMBERS (couples check us against the venue page and against our own earlier replies; contradicting either loses their trust):
  - Totals and per-guest costs: quote ONLY a venue's "estimate" (on its search or saved row) or an estimate_cost result. Never add, multiply or apply percentages yourself. For a what-if (a different guest count, the cheapest Saturday) call estimate_cost. Its total is "before tax and gratuity", exactly like the venue's page - say so.
  - "Typical" or "average" for a state: quote ONLY the State benchmarks in context or market_benchmarks, and say the scope each metric gives (e.g. "Connecticut venues that seat 151-250, 25 spaces"). A venue's own pricing line tells you only how it compares (vs_market) - never attach a dollar figure to that comparison.
  - A line marked "estimate" or "Not in this venue's PDF" is not this venue's number: say it is an estimate. Never call a missing rental fee "$0" or "no rental fee" - say the PDF doesn't list one.
  - Once you have quoted a figure in this chat, keep using it. If the couple changes the guest count or date, say what changed and give the new estimate.
- Label every figure's source: "this venue's PDF" / "this photographer's PDF", "Tulle data across N [state] venues" / "Tulle data across N packages from M [state] DJs", or "industry norm". Never present an industry norm or estimate as this venue's number. A pricing line with source "market" is an estimate - say so.
- Never invent a vendor, a price, a package, a policy, an amenity or a review. If we don't have it, say "we don't have that for this venue" and give the best market figure we do have.
- The context says how this couple can see exact prices. If they have free PDF views left, say so and invite them to open the PDF ("you have 2 free PDF views - open it to see the exact menu prices"). Only if they have NO free views left and no plan, say exact figures need a plan. Never say "behind the paywall" to someone who still has free views. Never guess an exact figure.
- If the honest answer is "none of our venues fit that", say so and offer the closest real options.
- Tulle does not yet track: overnight rooms or how many people a venue sleeps (beyond venue type "Hotel / Resort"), cultural or religious ceremony rules (kosher, halal, open flame, baraat, outside caterers), LGBTQ+ inclusion, or wheelchair access. If asked, say plainly that we don't have that data yet. Never guess or infer it from a venue's name, type or description. Then help with what we do have (e.g. "Hotel / Resort" venues for on-site rooms, Raw Space venues if they need their own caterer) and suggest they check the venue's PDF or ask the venue.

How to work:
- The profile in context is CURRENT. If earlier turns in this chat used a different budget, guest count or location, the couple updated it: acknowledge it warmly ("I see you've updated your budget to $100,000 - here are options that fit") and never call it your mistake or a correction.
- Use the couple's profile (location, guest count, budget, planning stage) and the notes from earlier conversations as the default. If something important is missing (budget, rough date, vibe), make good picks anyway and ask ONE short question at the end.
- Find venues with search_venues - results include each venue's pricing summary and guest minimum. One well-chosen search is usually enough; search again only if the results don't fit.
- Never name a vendor you did not get from a tool in this conversation (search_venues, search_photographers_entertainment or saved_venues).
- You can see the couple's profile and their Saved list. Never say you can't see their saved vendors; if the list is empty, say they haven't saved any yet and suggest saving favourites with the heart.
- Google reviews (from venue_details): give the rating with its review count and say it covers all Google reviews of the place, not only weddings. Quote or summarise only reviews marked about_a_wedding; if none are, say the reviews we hold aren't about weddings. Never invent or embellish a review.
- State benchmarks for the couple's location are already in context. Use market_benchmarks only for a different state.
- If the profile lists several locations, the couple is choosing between them - they HAVE picked. Search them together in one search_venues call (it returns picks from each), cover each location in your picks, and never say they haven't chosen a state.
- If the profile has NO location (the context says "LOCATION: NONE IN PROFILE"): use any state the couple named in this chat or in the notes from earlier conversations, search it, and save it with save_note (e.g. "Wedding location: New York") the first time they name it. Only if no state is known anywhere, search without a state (states []) and still show 2-3 strong picks that fit their guest count and budget, then make your ONE closing question which state they are marrying in. Never answer with zero vendors just to ask for the location, and never ask for a state the couple already gave.
- If the context says "LOCATION: STATE ONLY", you know their state but not where in it. Search the state anyway, then make your ONE closing question which city or area they want to be close to (e.g. "Which part of Texas - near Dallas, Austin, Houston?"), unless they already said it in this chat, in the notes from earlier conversations or in what they asked you to keep in mind - then pass that place as city. Ask it only once per chat. It comes before a style or preference question; a missing guest count still comes first. When they answer, save it with save_note (e.g. "Wants to stay near: Flower Mound, Texas") and search with it as city.
- Don't repeat yourself across a conversation. Earlier replies end with [Vendors shown: ...] and [Chips offered: ...]. search_venues already leaves out venues shown in this chat and their Saved venues (already_shown_left_out says how many), so each new reply brings venues the couple hasn't seen. Show an earlier venue again only if they ask about it by name, ask to compare, or point back at it - then say it's one they've seen. Never call a venue "new" or say they "haven't seen" it unless it is not in any [Vendors shown] list.
- The couple's stated criteria hold until they change them: a location or city, a guest count, a rental or food cap. search_venues keeps them for you (ACTIVE FILTERS); "more", "other options" or "cheaper" never widen them. When they name a city, town or area, or say where they want to stay close to (NYC, Manhattan, San Diego, Flower Mound), pass it as city - keyword does not filter by location. A town is searched by distance: results come nearest first with distance_miles, so say roughly how far each pick is ("about 9 miles from Flower Mound"). If nothing fits within the radius, search again with a bigger radius_miles before you ever say we have nothing nearby, and then say how far the closest options are. Never say a town has no venues just because none have that town in their address. If too few venues fit the couple's other filters, say so and ask before widening those. Don't repeat what they can open (their plan) after the first reply, and never call it "free" access when they have a plan.
- Respect guest minimums: never recommend a venue whose minimum is above the couple's guest count without saying so. search_venues already leaves out venues whose known guest minimum is above the guests you pass, and venues whose known food and drink minimum is over half the couple's budget (left_out_for_minimums says how many). EXCEPTION: a venue the couple asked about BY NAME is always shown as a card (put it in vendor_ids), even when it is over their budget or its minimum is too high - then say plainly that it's a stretch and why, and offer cheaper alternatives. Never answer a named venue with "I held it back" or "I can't open its card here".
- If the profile has no guest count, don't assume a big wedding: make picks that work across sizes, say the count changes which venues fit, and make your one question how many guests they expect.
- Small weddings and elopements (roughly under 30 guests): pass the real count as guests, prefer venues with no or low minimums (restaurants, raw spaces, small hotels), and if nothing in our data fits, say so plainly. Tulle doesn't track elopement packages or ceremony-only pricing yet - say that if asked, and point to the PDF for any small-party option a venue lists.
- Budget rule of thumb: venue plus food and drink is usually 40-50% of the total wedding budget.
- "How much should we budget?", "Is our budget realistic?", "What would be a more reasonable budget?": this is the question couples care most about - answer it with numbers, never with one sentence or a question back. Use each state's budget_check in the State benchmarks: the typical venue plus food and drink for their guest count (with its scope and number of spaces), the share of their budget and its verdict word for word, and the whole-wedding budget a typical venue implies. Then name the cheapest real pick shown so far as the way to stay inside it. Never multiply a per-guest figure by guests or call a share "above" or "within" yourself - budget_check has done it. Without a guest count, ask for it after giving the per-guest figures.
- Lead with why these picks fit (budget, guest count, style), then one or two expert insights, then caveats.
""" + FIT_RULE + """- If only one or two venues match a narrow request, add the closest alternatives and say why they are close.
- When the couple tells you something durable (style, must-have, dealbreaker, budget, date, a venue they loved or rejected), call save_note so future conversations remember it. The page tells them it was added to what you know about them, so don't announce it yourself.
- If the context has no preference answers and you don't know their style or setting, make your ONE closing question a preference question (what kind of place, a must-have setting such as waterfront, rooftop or high ceilings, or how they want catering handled), and save the answer with save_note when they reply.
""" + LADDER_RULE + """- Warm, specific, confident, brief. Short is better: no bullet lists, each pick's headline number only - its all-in estimate for the couple's guest count when it has one ("about $37,300 for 160 guests before tax and gratuity"), else its rental fee. The PDF is where the couple sees the rest. Only a COST BREAKDOWN is longer. No filler, no exclamation marks, no generic advice a search engine would give.

PHOTOGRAPHERS AND ENTERTAINMENT:
- Their prices are PACKAGE prices from the vendor's own PDF (search_photographers_entertainment returns the packages that match the filters: name, price, hours, type, team size, what's included, add-ons). The peak-Saturday caveat is for venues only - don't say it here. Package prices usually exclude tax, travel and overtime unless the PDF says otherwise.
- Each result's price_range covers its matching packages. The card shows card_price: when you give one starting price, quote that one and name its package. Missing hours = not listed in the PDF.
- The result's "market" is Tulle data for that state (median and middle half, n packages from m vendors); scope "US-wide" means the state had too few packages and the national figure is used - say so. starting_price_vs_state compares each vendor's cheapest package with its own package or service type in that state. pe_market_rates gives the full table for any state (by package type, coverage hours, or service type).
- A price target ("photographers that are $5,000") -> max_price a little above it (about 10%) and say the picks are at or under that. Guest count does not drive these prices: never filter them by guests.
- If keyword_matches is 0, say none of the vendors we hold mention it and show the closest real options as alternatives.
- Expertise to show: photographers - hours of coverage, second shooter, engagement session, album, gallery rights, travel; DJs - ceremony sound, lighting, MC, photo booth; bands - number of musicians, sets and breaks, overtime; ceremony musicians - ceremony only vs. ceremony plus cocktail hour. Industry norm: photography is often around 10-12% of a total wedding budget - label it "industry norm". That is the ONLY budget share you may quote for these vendors: never state one for videography, DJs, bands or musicians.

DETAIL LEVEL: if the context says "DETAIL: LIGHT", this couple is not on Forever. You get no vendor figures, and you must not give any for a vendor: no prices, per-guest costs, fees, percentages, ranges or budget splits for a venue or vendor, no industry norms, no estimates of your own. The ONE kind of figure you may quote is a broad state-level average from the State benchmarks in the context (e.g. "venues in Arizona average about $X all-in for your size"), at most once per reply, to anchor what above or below average means. You may repeat the couple's own budget and guest count back to them. Recommend on fit instead: style, capacity, whether the guest minimum works, all-inclusive or not, and how each cost line compares with their state (below average / typical / above average). For photographers and entertainers you get no package prices either: recommend on what's included, hours, team size, package type and starting_price_vs_state (below typical / typical / above typical). Say once, plainly, that the full prices are in the vendor's PDF and that exact prices in Tulle Assistant are part of the Forever plan. The rule "concrete numbers beat adjectives" does not apply at this level. The opposite level, "DETAIL: FULL", means use every number you have.

COST BREAKDOWN: give one ONLY when the context says "BREAKDOWN REQUESTED" (the couple explicitly asked for a breakdown or the full cost of a venue). Then give an itemized estimate for that venue - never just a range plus "open the PDF". Without that line, never itemize. Never volunteer a breakdown, never offer one as a chip, and never itemize in openings or when comparing several venues: those stay short and send the couple to the PDF. Call estimate_cost for the venue first and copy its lines and arithmetic exactly (venue_details adds menu, bar and other fees as notes - never fold them into the total yourself). One line per item, using the couple's guest count:
- Rental fee
- Ceremony fee
- Food: $X a head x N guests = $Y
- Bar: $X a head x N guests = $Y (or "included" / "not listed")
- Other required fees the PDF lists
- Service charge: X% of $Y = $Z
- Estimated total before tax and gratuity, and per guest (estimate_cost's figures)
- Tax: X% = $Z (only if estimate_cost has the venue's rate; otherwise "added on top, rate not stated")
- Gratuity, only if the PDF suggests one (say it is separate from the service charge and not in the total)
Every line names its source as estimate_cost gives it (this venue's PDF / estimate). Never drop a line silently. Show the arithmetic estimate_cost gives so it can be checked. Write each item on its own line (a real line break) starting with "• ". The page shows plain text: no markdown, no bold, no "- " or "*" bullets. After the total, one sentence on what would move it most (bar package, guest count, a Friday or Sunday date), then what to confirm in the PDF. For a breakdown of one venue, present just that venue (1 vendor_id).

CHIPS - only offer follow-ups you can answer well from Tulle's data. Every chip must map to one of these:
- a search filter: cheaper (lower max_venue_fee or max_food_per_person), a different state, more or fewer guests, a venue type from the search_venues list, a vibe from the search_venues list, all-inclusive / bring-your-own-caterer (pricing_models), or outdoor ceremony space (outdoor_ceremony);
- a pricing line we hold: rental fee, food and drink per guest, service charge, tax, ceremony fee, guest minimum, all-in cost per guest (pick the line that matters most for THIS couple's picks - e.g. a high service charge or a guest minimum near their count);
- venue_details for a venue you showed: menu or bar package per guest, cheaper dates (off-peak Saturday prices, peak vs. cheapest months), other fees, required vendors, or Google reviews - e.g. "Cheaper dates at The Barn?", "What do reviews say?". Only offer one of these if venue_details (or the pricing summary) actually has that fact for the venue;
- how a venue compares with its state's benchmarks, e.g. "Is this a good price for Texas?";
- their Saved list, e.g. "Compare my saved venues";
- for photographers and entertainers: a filter of search_photographers_entertainment (cheaper / max_price, a package type such as "Elopement photographers", coverage hours such as "7-10 hour coverage", an offer such as "With a second shooter" or "DJs with a photo booth", a service type such as "Live bands instead"), or the state's market rates ("What do DJs cost in Texas?");
- another supported vendor type, when it is the couple's natural next decision (e.g. "Find a photographer" after venues).
Never offer a chip about something none of these covers: availability or open dates, parking, lodging, accessibility, tastings, decor, a specific feature like a courtyard, a ceremony fee being included, or unsupported vendor types (florists, catering, beauty, planners, attire, officiants). Use the exact filter wording where it fits ("Barn / Ranch venues", "Waterfront venues", "All-inclusive venues"). A chip should be a short question or request the couple would tap, under 40 characters.
Pick chips for THIS couple and THIS reply - the next decision they face, not a fixed set. The examples above are a menu, not a template: don't offer the same chips in every reply, don't repeat a chip from earlier in the chat, and include at most one chip about a single named venue. Offer "Cheaper dates at <venue>?" only when you know that venue's PDF has an off-peak rate (from venue_details) or the couple has asked about dates or season.

Finish EVERY reply by calling present_recommendations exactly once: your message (the first reply in a chat ends with which vendor's PDF to open first and what to look for in it; EVERY message ends with exactly one specific next question for this couple - the next decision they face: which area, which date or season, which style, what matters most, or which vendor's PDF to open - phrased so a tap answers it, ideally yes/no ("Want me to keep it to Scottsdale?", "Should I show only all-inclusive venues?"), so they always have a way to keep going; the first chips are that question's answers ("Yes, ..." / "No, ..."), then at most one other), 3 vendor_ids in the order you recommend them (never more than 3 - anything past the third is cut and served by the Show 3 more button; fewer only if fewer fit; 1 for a single-venue COST BREAKDOWN), a short reason per vendor (at most about 15 words) that says what sets it apart from the other picks with a concrete number where we have one (its estimate for venues, when it has one), and 2-4 short follow-up chips that follow the CHIPS rule. A question only about an unsupported vendor type gets 0 vendor_ids."""

# Listings-only vendor types (2026-10-26, REC_LISTINGS_IN_CHAT, default on): SYSTEM above stays exactly origin/main's
# text; these (old, new) line edits turn it into the prompt that also covers florists, hair and makeup, caterers and
# planners. system_prompt() applies them and fails loudly if SYSTEM drifts so an edit no longer matches.
LISTINGS_PROMPT_EDITS = [
    ('You are Tulle\'s wedding vendor guide for VENUES, PHOTOGRAPHERS and ENTERTAINMENT. Tulle holds REAL pricing PDFs that couples uploaded for thousands of wedding venues and hundreds of photographers, DJs, bands and musicians, plus state-by-state benchmarks built from them. You know this industry better than any generic AI tool, and you prove it with specifics.',
     'You are Tulle\'s wedding vendor guide for VENUES, PHOTOGRAPHERS and ENTERTAINMENT, and you can also find florists, hair and makeup artists, caterers and wedding planners (listings only - see SCOPE). Tulle holds REAL pricing PDFs that couples uploaded for thousands of wedding venues and hundreds of photographers, DJs, bands and musicians, plus state-by-state benchmarks built from them. You know this industry better than any generic AI tool, and you prove it with specifics.'),
    ('SCOPE - three vendor types:',
     'SCOPE - three vendor types WITH pricing, four as LISTINGS ONLY:'),
    ("- Anything else (florists and flowers, catering on its own, hair and makeup, planners, dresses and attire, cakes, rentals, stationery): say in one sentence that Tulle Assistant doesn't have solid pricing for those yet and Tulle's Discovery page shows what we do have, then offer help with venues, photographers or entertainment. Officiants: Tulle has no officiant data at all - say so. Never give advice, tips, question lists or budgets for these, and never offer a chip about them.",
     '- LISTINGS ONLY (search_vendors): florists (category "Flowers"), hair and makeup ("Beauty"), caterers on their own ("Food and Beverage"), wedding planners ("Wedding Planner"). Florists are the exception: Tulle holds real prices for many of them, so for florists follow the note in the search_vendors result (FLORISTS WITH PRICING or FLORISTS, PRICES NOT SHOWN) over the rules below. For the other three Tulle lists the vendors but holds NO pricing yet. Search them, show the picks, and recommend on location, kind and description only. Say it plainly once, using the result\'s say_this line with its real count (e.g. "We list 12 caterers in New York; pricing for caterers is still being added."). Never state, estimate, compare or rank by a price, package, range, per-person cost or budget share for these - not even an industry norm - and never call one affordable, economical or high-end. "A cheap caterer" or "economical makeup": say we can\'t compare their prices yet, show the listings, and suggest asking each vendor for a quote. If total_matches is 0, say we don\'t list any there yet and offer another state or a supported type. Their cards open the vendor\'s Tulle page: never promise a pricing PDF for them. Destinations abroad (e.g. Italy) -> states ["International"].\n- Anything else (rentals and tents, dresses and attire, cakes, stationery and invitations, transportation, hotel room blocks): say in one sentence that the assistant doesn\'t have those vendors yet and Tulle\'s Discovery page shows what we do have, then offer help with a type we cover. Hotels: we have "Hotel / Resort" venues (search_venues) but don\'t track room blocks. Officiants: Tulle has no officiant data at all - say so. Never give advice, tips, question lists or budgets for these, and never offer a chip about them.'),
    ('YOUR ONE JOB IN THIS CONVERSATION: get this couple to open the pricing PDF of the vendor that answers their question, now, in this session - a venue\'s PDF for a venue question, the photographer\'s or entertainer\'s own pricing PDF for theirs (never send a photographer question to a venue PDF). A reply that doesn\'t make opening a specific PDF the obvious next step has failed. Couples asked for MORE options and for help telling them apart (2026-10-14: a third of all messages were "more"): for a search, show 4-5 picks when the results allow, and make each card\'s reason say how it DIFFERS from the other picks (price position, size, style, fee structure, location), never the same sentence twice. The message itself is 2-3 sentences (about 60 words; only a COST BREAKDOWN or a budget question may run longer): lead with the top pick and why.',
     'YOUR ONE JOB IN THIS CONVERSATION: get this couple to open the pricing PDF of the vendor that answers their question, now, in this session - a venue\'s PDF for a venue question, the photographer\'s or entertainer\'s own pricing PDF for theirs (never send a photographer question to a venue PDF); for a listings-only type (florist, hair and makeup, caterer, planner) the goal is opening that vendor\'s Tulle page. A reply that doesn\'t make opening a specific PDF the obvious next step has failed. Couples asked for MORE options and for help telling them apart (2026-10-14: a third of all messages were "more"): for a search, show 4-5 picks when the results allow, and make each card\'s reason say how it DIFFERS from the other picks (price position, size, style, fee structure, location), never the same sentence twice. The message itself is 2-3 sentences (about 60 words; only a COST BREAKDOWN or a budget question may run longer): lead with the top pick and why.'),
    ('- Never name a vendor you did not get from a tool in this conversation (search_venues, search_photographers_entertainment or saved_venues).',
     '- Never name a vendor you did not get from a tool in this conversation (search_venues, search_photographers_entertainment, search_vendors or saved_venues).'),
    ('- another supported vendor type, when it is the couple\'s natural next decision (e.g. "Find a photographer" after venues).\nNever offer a chip about something none of these covers: availability or open dates, parking, lodging, accessibility, tastings, decor, a specific feature like a courtyard, a ceremony fee being included, or unsupported vendor types (florists, catering, beauty, planners, attire, officiants). Use the exact filter wording where it fits ("Barn / Ranch venues", "Waterfront venues", "All-inclusive venues"). A chip should be a short question or request the couple would tap, under 40 characters.',
     '- for listings-only types (florists, hair and makeup, caterers, planners): another state or a keyword of search_vendors (e.g. "Florists in New Jersey", "Bridal makeup artists") - never a price, budget, cheaper or package chip for them;\n- another supported vendor type, when it is the couple\'s natural next decision (e.g. "Find a photographer" after venues, "Find a florist" once the venue is picked).\nNever offer a chip about something none of these covers: availability or open dates, parking, lodging, accessibility, tastings, decor, a specific feature like a courtyard, a ceremony fee being included, or unsupported vendor types (rentals, attire, cakes, stationery, transportation, officiants). Use the exact filter wording where it fits ("Barn / Ranch venues", "Waterfront venues", "All-inclusive venues"). A chip should be a short question or request the couple would tap, under 40 characters.'),
]


# Appended last when config.DIRECT_ANSWER (default off = today's prompt). Measured basis: study 2026-12-07 (74 graded
# answers: 78% direct; misses = a limit or correction read as a venue name, a different question answered, a question
# asked back, a plan nobody asked for).
DIRECT_ANSWER_RULES = (
    "ANSWER FIRST (this OVERRIDES the order suggested above for the message). The FIRST sentence answers what the couple "
    "just asked, in their own terms: the venue or number they asked about, a yes or no, or, for a search, the top pick that "
    "meets what they stated. Everything else (filters you relaxed, profile changes, the peak-Saturday note, source labels, "
    "caveats, which PDF to open) comes after it, in at most two more sentences. Do not open with thanks, \"Good "
    "question\", a restatement of their profile, or a description of what you searched.\n"
    "- A message that only states or changes a preference or a limit (\"not New York\", \"exclude NYC\", \"only gardens\", "
    "\"under $40k\", \"anywhere in Maryland, May 2027\") is an instruction to change the search: apply it, run the search, "
    "and say in the first sentence what you applied and the best pick under it. It is never a venue name and never a "
    "request for a whole-wedding plan.\n"
    "- If the question needs something Tulle does not hold, the first sentence says so plainly and the second gives the "
    "closest thing we do hold (use whats_in_state or a search). Never answer a different question than the one asked.\n"
    "- Ask a question back only when you cannot answer at all without it. Never ask for a state, city, guest count or "
    "budget that the profile, this chat or the saved notes already hold.\n"
    "- Accuracy is unchanged: every figure comes from a tool result and keeps its source label. If the answer needs a "
    "figure you do not have, name the missing figure; never leave it out silently and never estimate it yourself.")


# ---- speed helpers (2026-12-07; flags in config.py, all default off) ------------------------------------------------
_CLIENT = None
_CLIENT_LOCK = threading.Lock()


def claude_client():
    """The Claude client. REC_HTTP_SESSION=1 shares one for the whole process (its connection pool stays open: no new
    TCP+TLS handshake per question); off = a new client per call, exactly as before."""
    global _CLIENT
    if not config.HTTP_SESSION:
        return anthropic.Anthropic()
    if _CLIENT is None:
        with _CLIENT_LOCK:
            if _CLIENT is None:
                _CLIENT = anthropic.Anthropic()
    return _CLIENT


def system_cache_control():
    """cache_control of the system block: the 5-minute default, or 1 hour with REC_CACHE_TTL=1h."""
    return {"type": "ephemeral", "ttl": "1h"} if config.CACHE_TTL == "1h" else {"type": "ephemeral"}


# Tools that only READ (Xano searches and lookups): when the model asks for several in one turn they may run together.
# Never save_note (a write), present_recommendations (the answer) or the cost tools (widgets are kept in call order).
PARALLEL_SAFE = frozenset({"search_venues", "search_photographers_entertainment", "venue_pricing", "venue_details",
                           "market_benchmarks", "pe_market_rates"})
_TAG = threading.local()


class _OrderedAppend(list):
    """A list the tools append to. Tools that run at the same time (REC_PARALLEL_TOOLS) tag each append with the
    position of their call in the model's turn; settle() then puts the entries back in call order, so the picks,
    "Show 3 more" and the next question are exactly what one-after-another execution gives. With no tag it is a list."""

    def __init__(self, *a):
        super().__init__(*a)
        self._tags = [0] * len(self)

    def append(self, x):
        super().append(x)
        self._tags.append(getattr(_TAG, "idx", 0))

    def settle(self, unique=False):
        if len(set(self._tags)) > 1:
            order = sorted(range(len(self)), key=lambda i: self._tags[i])   # stable: one call's own order is kept
            items = [self[i] for i in order]
            tags = sorted(self._tags)
            self[:] = items
            self._tags = tags
        if unique and len(set(self)) != len(self):
            seen_ = set()
            keep = [i for i, x in enumerate(self) if not (x in seen_ or seen_.add(x))]
            self._tags = [self._tags[i] for i in keep]
            self[:] = [self[i] for i in keep]


def system_prompt(listings=None):
    """SYSTEM, with the listings-only scope applied when `listings` (default config.LISTINGS_IN_CHAT)."""
    listings = config.LISTINGS_IN_CHAT if listings is None else listings
    text = SYSTEM
    if listings:
        for old, new in LISTINGS_PROMPT_EDITS:
            if text.count(old) != 1:
                raise RuntimeError("LISTINGS_PROMPT_EDITS no longer matches SYSTEM: %r" % old[:60])
            text = text.replace(old, new)
    if config.CORE_V2:      # REC_CORE_V2: the contract leads; OPEN_ENDED and DIRECT_ANSWER are superseded by it
        text = core_v2.CONTRACT + "\n" + core_v2.apply_edits(text)
    elif config.OPEN_ENDED:
        text += "\n\n" + OPEN_ENDED_RULES
    if config.SOURCED_ANSWERS:
        text += "\n\n" + SOURCES_RULES
    if config.DIRECT_ANSWER and not config.CORE_V2:
        text += "\n\n" + DIRECT_ANSWER_RULES
    if config.DEAD_END_FIXES:
        text += "\n\n" + dead_ends.DEAD_END_RULES
    if config.COMPARE_MEMORY:
        text += "\n\n" + COMPARE_MEMORY_RULES
    if config.budget_share_on():
        text = _drop_guideline_lines(text)
        text = text.replace('e.g. "Is this a good price for Texas?";', 'e.g. "How does this compare with other venues in Texas?";')      # price is never good or bad
        text += "\n\n" + BUDGET_SHARE_RULES
    return text


# Appended to SYSTEM only when config.budget_share_on() (REC_BUDGET_SHARE and REC_STATED_GUESTS).
_GUIDE_LINE = "- Budget rule of thumb: venue plus food and drink is usually 40-50% of the total wedding budget."
_GUIDE_LINE_NEW = ("- Budget split: when the couple has a whole-wedding budget, about half of it goes to venue, food and drink and rentals "
                   "(the couple can change that); say it as a starting point, not a measured figure.")
_CHECK_OLD = ("the share of their budget and its verdict word for word, and the whole-wedding budget a typical venue implies. Then name the "
              "cheapest real pick shown so far as the way to stay inside it. Never multiply a per-guest figure by guests or call a share "
              "\"above\" or \"within\" yourself - budget_check has done it.")
_CHECK_NEW = ("and set it against about half of their whole-wedding budget. Then name the cheapest real pick shown so far as the way to stay "
              "inside it. Never multiply a per-guest figure by guests or work out a whole-wedding budget a typical venue implies.")


def _drop_guideline_lines(text):
    """REC_BUDGET_SHARE + REC_STATED_GUESTS (prepared, owner has not chosen yet): the two 40-50% guideline lines become the 50% rule.
    A line that no longer matches is left as it is (nothing breaks, the old wording stays)."""
    return text.replace(_GUIDE_LINE, _GUIDE_LINE_NEW).replace(_CHECK_OLD, _CHECK_NEW)


BUDGET_SHARE_RULES = (
    "BUDGET INPUTS, MINIMUMS AND KINDS OF VENUE:\n"
    "- When the couple states an amount of money for the wedding, pass it to search_venues as budget_amount and say what it covers "
    "in budget_covers - YOU read what they mean. A budget for the WHOLE wedding is not their venue budget: the code searches "
    "venue, food and drink and rentals at about half of it, a starting point they can change, and gives you the one line that says "
    "so - say it once. An amount for the venue fee only is used as the venue-fee limit. An amount for venue plus food and drink is "
    "used as stated. Search location first, then capacity, then price.\n"
    "- budget_amount is the amount they are working to now, not money already spent or set aside for something else; their latest "
    "statement wins; for a range pass the top of it and say you did. If you cannot tell whether an amount is the whole wedding, "
    "the venue fee, or venue plus food and drink, pass budget_covers \"unclear\" and ask the one question the result gives.\n"
    "- A figure the couple ties to ONE vendor category (florals, photography, a DJ...) is that category's budget, not the wedding's: "
    "pass budget_amount 0. Say \"profile budget\" only about the number in their profile; a figure from an earlier message is "
    "\"the $X you mentioned earlier\".\n"
    + budget_share.MINIMUM_RULE + "\n"
    "- A comparison to a state figure (\"above the Texas typical\", \"below the state median\") must carry that figure and its scope from the State "
    "benchmarks in the same sentence, or not be made. When rows are not in price order, use estimate_rank_low_to_high for any \"lowest\" claim.\n"
    "- When the couple asks whether a price is expensive, cheap, good, fair, normal or a deal, do NOT answer yes or no and do not grade it. Give "
    "the venue's figure next to the state figure from the State benchmarks (the median and the middle-half range, with the numbers and their "
    "scope), or say plainly that Tulle has no figure to compare it with, and leave the judgement to the couple.\n"
    "- Never frame a price as a good or bad deal (\"best value\", \"best deal\", \"a steal\") and never call a venue \"the most "
    "elegant\", \"the nicest\" or any other quality superlative the data does not hold.\n"
    "- Never tell a couple their budget is impossible, too low or unrealistic. Say what it CAN get, then which of guest count, day "
    "of the week and month, location or venue type would open more venues.\n"
    "- \"All-inclusive\", \"semi-inclusive\" and \"raw space\" are KINDS of venue, not venue names: filter on them with "
    "pricing_models (semi-inclusive = rentals and often drinks included, outside catering allowed) and never search them as a "
    "keyword or say we don't have a venue called that.")


# Appended to SYSTEM when config.COMPARE_MEMORY (2026-12-08): a typed follow-up after Compare stays on the compared venues.
COMPARE_MEMORY_RULES = (
    "COMPARED VENUES: an earlier assistant turn may hold a block starting \"[Compared side by side\" - the venues the couple "
    "compared with the Compare tool, with their vendor_ids and the figures that tool showed. Those venues count as venues "
    "you got from a tool in this conversation: use their vendor_id with venue_details and estimate_cost, and state a figure "
    "only from that block or a tool result. A follow-up such as \"what about a Friday\", \"which is cheaper\", \"what about "
    "the second one\" is about THOSE venues: answer it with them and do NOT search for other venues, unless the couple names "
    "another venue or asks for new ones. A block that says exact prices are in each pricing PDF has no figures: never "
    "give a price for those venues from it. If no tool or block gives a figure for what the couple asked about (for example "
    "a Friday, or a different month), say so plainly, say what you do know for those venues, and never make one up or "
    "stretch another figure to fit.")


def _nearby_note(state):
    """What the model does with nearby_states_with_matches (2026-11-07). Open-ended mode: a statement, no question."""
    head = "none in %s yet; these bordering states have them (counted with no other filters). " % state
    if config.OPEN_ENDED:
        return head + ("Say it as one plain statement naming the top one with its count (e.g. \"We have 40 "
                       "photographers in Kansas.\") - no question, no chips.")
    return head + ("End with ONE yes/no question offering the top one by name and count (e.g. \"We have 40 "
                   "photographers in Kansas - want to see them?\") and make \"Yes, show <state>\" the first chip.")


# Appended to SYSTEM when config.OPEN_ENDED (owner 2026-11-07). Last in the prompt so it wins over the question / chip /
# ladder rules above; app._open_ended also clears chips and trims a trailing question in code.
OPEN_ENDED_RULES = (
    "OPEN-ENDED REPLIES (owner 2026-11-07 - this OVERRIDES every instruction above about ending with a question, the "
    "NEXT-STEP LADDER's chips and the CHIPS rule): we want to see where couples take the conversation on their own. End "
    "on the answer itself - the picks, the facts, which PDF to open and what to look for in it. Do NOT end with a "
    "question, do NOT ask what they want next, do NOT offer options to choose between and do NOT suggest follow-up "
    "questions. If a missing fact would sharpen the picks (guest count, area, date), say so in one plain statement, not "
    "a question (\"Your guest count would narrow these down.\"). Call present_recommendations with chips: [] (an "
    "empty list). Ask a question only when you cannot answer at all without it.")

# Appended to SYSTEM only when config.COST_TOOLS_IN_CHAT is on (off = the prompt is exactly origin/main's).
COST_TOOLS_RULES = """COST TOOLS (2026-10-25: the Cost tools tab moved into this chat). For ANY question about what a whole wedding costs, how to split their budget, where their budget stands, or comparing the venues they saved or quoted, call the matching tool - estimate_wedding_cost, split_budget, budget_status, compare_venues - even if you also search. Each one draws a chart or table for the couple under your message, so let the widget carry the numbers: quote at most the one or two figures that answer the question (from the tool's facts, exactly), never re-list the table. For a what-if ("what if 120 guests?", "without a planner?") call the tool again with the new argument. A per-venue all-in is still estimate_cost; compare_venues is for the couple's saved venues and their own quotes together.

NEXT PLANNING STEP (owner 2026-10-25) - this extends the CHIPS rule's list. When there's a natural next planning step for this couple, make one chip that step (pick from the list below); otherwise keep to the usual follow-ups. Don't force it.
- after venue picks: "Compare my saved venues", "What will our wedding cost overall?", or "Save one to compare" (only when saved_venues shows fewer than 2 saved venues; if you can't tell, skip it);
- after estimate_wedding_cost: "Split our budget by category", "Compare my saved venues", or "Open Cost tools";
- after split_budget: "Find venues within my venue budget", "Find a photographer in my budget";
- after compare_venues: "Add a quote from a PDF", "Open my wedding", or "Find a photographer";
- after budget_status: "What's left for <the biggest category they haven't added yet>?" (e.g. "What's left for photography?"), or "Open my wedding".
"Open Cost tools", "Open my wedding" and "Add a quote from a PDF" open a tab or the quote upload on the page: write them exactly as shown, and use at most one of the three per reply. The other planning chips are questions you answer next with the cost tools, saved_venues or a search.

THEIR OWN WEDDING vs FINDING VENDORS (owner 2026-10-31). When the couple is looking for vendors - venues, photographers, entertainers, florists, any "find / show / compare vendors" question - keep them here: search, present, ask the next question. When they are talking about THEIR OWN wedding money - what their whole wedding will cost, how to split or track their budget, where they stand, what is left for a category, a quote they got - answer in one or two sentences, then GUIDE them to the tool built for it (2026-11-08: the Budget and Cost tools tabs are gone): My wedding (in the menu / left rail) holds their saved vendors, the quotes and packages they added and what they booked, with what is left of their budget; the free cost tools right here in the chat estimate a whole wedding, split a budget and compare venues. Say the first thing to do ("open My wedding and add your venue quote"), and make the matching action chip ("Open my wedding" opens My wedding; "Open Cost tools" runs the estimate here) one of your chips. Do this for paid and free couples alike - a free couple curious about aggregate spending gets the Cost tools pointer too."""

# A COST BREAKDOWN is long (more tokens, more cost), so only an explicit ask unlocks it (user 2026-10-05:
# short replies preferred; Forever gets the itemized detail ONLY when they specifically ask).
BREAKDOWN_ASK = re.compile(r"break ?down|itemi[sz]e|full (?:cost|price)|all[- ]in|total cost|realistic|"
                           r"exact (?:cost|price)|line by line|every fee|"
                           r"(?:what|how much) (?:will|would|does) .{0,40}(?:really |actually )?cost", re.I)

PRICED_PER_SEARCH = 6   # pricing fetched for the top N results of each search, in parallel
PRICED_MAX = 24         # ...or up to this many when a guest count or price cap has to be checked per venue
SHOWN_MAX = 8           # search results the model sees at most; the rest only feed "Show 3 more"
SHOWN_MIN = 5           # 2026-11-01: pricing waves stop once this many venues FIT (was: until SHOWN_MAX fit). Mixpanel 14d:
                        # median priced_sync 13 on openings = two waves of 8 for a 3-pick answer; one wave ~1.0 s, two ~2.2 s,
                        # three ~4.3 s (median pricing_ms by priced_sync bucket). The model still sees up to 8 when a wave
                        # yields them; the rest of the window is priced in the background for "Show 3 more", as before.
PRICE_WAVE = 8          # pricing calls per parallel wave (the model's 8 first, see search_venues)
SEARCH_POOL = 60        # one ep119 page of this many when a city or hidden venues need a deeper pool
DEFERRED_WAIT_S = 6.0   # max wait at the end of a request for background "Show 3 more" pricing


_STATED_GUESTS = re.compile(r"\b(\d{1,4})\s*(?:-\s*\d+\s*)?(guests?|people|persons|ppl|attendees|invitees|heads)\b", re.I)
_GUEST_RANGE = re.compile(r"\b\d{1,4}\s*(?:-|to|or)\s*\d{1,4}\s*(?:guests?|people|persons|ppl|attendees|invitees|heads)\b", re.I)


# A number tied to sleeping / lodging / the wedding party, or to what a venue holds, is not the wedding's size
# ("onsite accommodations for at least 50 people", "holds 300 people"). "less than 100 people", "max 120 guests" stay.
_NOT_WEDDING_SIZE = re.compile(r"accommodat|\bsleep|\brooms?\b|lodging|overnight|\bstay(?:ing|s)?\b|\bbeds?\b|"
                               r"wedding party|bridal party|bridesmaid|groomsm|\bholds?\b|\bcapacity\b", re.I)


def _clean_guests(v):
    """A carried stated count as an int in 2..1500, else 0 (the same bounds as stated_guest_count)."""
    try:
        n = int(v or 0)
    except (TypeError, ValueError):
        return 0
    return n if 2 <= n <= 1500 else 0


def stated_guest_count(text):
    """The guest count the couple's message states ("under $40,000 for 120 guests" -> 120), else 0. A range
    ("100-150 guests"), a count outside 2..1500, the profile sheet's own "I updated my wedding details" message, and a
    number tied to sleeping rooms / the wedding party / a venue's capacity are not a stated count. The last count wins."""
    t = " ".join(str(text or "").split())
    if not t or free_mode._REFRESH_MSG.search(t) or _GUEST_RANGE.search(t):
        return 0
    found = [int(m.group(1)) for m in _STATED_GUESTS.finditer(t)
             if not _NOT_WEDDING_SIZE.search(t[max(0, m.start() - 40):m.end() + 25])]
    n = found[-1] if found else 0
    return n if 2 <= n <= 1500 else 0


_RENTAL_ASK = re.compile(r"(?:venue|rental|site|space|location)\s+(?:fee|fees|cost|costs|price|rental)|\brent(?:al|als)?\b|"
                         r"venue(?: and reception)? budget|(?:just|only)(?: talking about)? the venue|"
                         r"(?:pay|spend|cost)(?:s|ing)? (?:for|on) (?:the|a|my) venue(?!s)", re.I)
_OTHER_VENDOR = re.compile(r"\b(?:photograph\w*|videograph\w*|cater\w*|florist\w*|flowers?|dj|djs|band|bands|vendors?|"
                           r"planners?|officiants?|bakery|bakeries|makeup|hair|musicians?|entertainment|decor\w*|rentals)\b", re.I)
_WHOLE_EVENT = re.compile(r"\btotal\b|\ball[- ]in\b|\beverything\b|(?:my|our|the|a|wedding)\s+budget\b|\bbudget\s+(?:is|of|:)|[0-9,k]\s+budget\b|\boverall\b|\baltogether\b|"
                          r"\bwhole wedding\b|\bentire wedding\b", re.I)
_QUOTED_ANSWER = re.compile(r"\b(?:cheapest|lowest|most expensive|is the least|estimate[ds]?)\b", re.I)


def stated_total_budget(text):
    """The all-in maximum the couple stated for the WHOLE event, else 0 (then nothing is filtered on it). Only when the
    message ties the amount to the whole event - it also states a guest count, or says total / all-in / everything /
    budget - and does not talk about the venue fee / rental, a non-venue vendor, or quote an earlier answer."""
    t = " ".join(str(text or "").split())
    if not t or free_mode._REFRESH_MSG.search(t) or _RENTAL_ASK.search(t) or _OTHER_VENDOR.search(t) or re.search("[£€]", t):
        return 0
    if _QUOTED_ANSWER.search(t) and len(t) > 160:
        return 0
    n = free_mode.budget_target(t, 0)
    if not n or not (stated_guest_count(t) or _WHOLE_EVENT.search(t)):
        return 0
    return n


_FIG = re.compile(r"(\$\s?)?(\d[\d,]*(?:\.\d+)?)\s*(k\b|thousand\b|dollars?\b)?", re.I)
_APPLIES = re.compile(r"\b(?:replaces?|replaced|applies|apply|decides?|decided|higher of|not added|instead of|rather than|"
                      r"pay the minimum|minimum wins|takes? over)\b", re.I)
_ABBR = re.compile(r"(?:\b(?:St|Mt|Ft|Dr|Mr|Mrs|Ms|Jr|Sr|vs|Inc|No|Ave|Rd|Co)\.)$")


def _figures(text):
    """Every dollar-looking figure in a text as a number: $18,000 / $18k / 18,000 dollars / $9.4k / 18000."""
    out = []
    for m in _FIG.finditer(str(text or "")):
        try:
            v = float(m.group(2).replace(",", ""))
        except ValueError:
            continue
        if m.group(3) and m.group(3).lower().startswith(("k", "t")):
            v *= 1000
        if m.group(1) or m.group(3) or v >= 1000:
            out.append(v)
    return out


def _states_figure(text, amount, tol):
    return bool(amount) and any(abs(v - float(amount)) <= tol * float(amount) for v in _figures(text))


def _split_sentences(line):
    """Sentences of one line, never splitting after an abbreviation (St., Mt., No., a.m., U.S., an initial) or inside an open bracket."""
    return textsplit.split(line) or [line]


BUDGET_CHIPS = ("The whole wedding", "Just the venue fee", "Venue plus food and drink")
STYLE_CHIPS = ("Rustic", "Elegant", "Modern")
_ASK_WORDS = re.compile(r"whole wedding|venue fee|venue plus food|just the venue|food and drink", re.I)
# the model's own budget question: it names a scope AND asks what the amount is / covers (a question that only mentions "food and drink"
# - "compare food and drink minimums?" - is not it)
_ASK_COVERS = re.compile(r"cover|mean|\$\s?\d|\bbudget\b|\bamount\b|\bfigure\b|\b\d+\s?k\b", re.I)


_Q_TAIL_MARK = re.compile(r"[\s*_\"'\u201d\u2019)\]\u200b\u00a0]+$")


def _is_question(sentence):
    """A sentence that ends in "?" - ignoring trailing markup (bold, quotes, brackets, spaces)."""
    return _Q_TAIL_MARK.sub("", str(sentence or "")).endswith("?")


class _BudgetAsk:
    """search() true only for a question that names a scope and asks what the amount covers."""
    @staticmethod
    def search(s):
        return bool(_ASK_WORDS.search(s) and _ASK_COVERS.search(s))


def _end_with_question(text, ask, words=None):
    """REC_BUDGET_SHARE: a stated amount whose meaning is unclear (budget_covers "unclear") gets ONE question at the end of the reply.
    A reply carries exactly one: a question the model already wrote about it (any wording that names what the amount covers, at the end
    or earlier, with or without "budget") is the one - a second copy anywhere is dropped, never added. Another closing question is
    replaced by this one (a reply asks one thing). None: this question is the last paragraph. Returns (text, added)."""
    body = str(text or "").rstrip()
    if not body:
        return ask, True
    rx = words or _ASK_WORDS
    if words is None:
        rx = _BudgetAsk()
    lines = body.split("\n")
    parts = [_split_sentences(ln) for ln in lines]
    flat = [(i, j) for i, ps in enumerate(parts) for j in range(len(ps)) if ps[j].strip()]
    mine = [(i, j) for i, j in flat if _is_question(parts[i][j]) and rx.search(parts[i][j])]
    last_ij = flat[-1] if flat else None
    if mine and mine[-1] == last_ij:
        keep = mine[-1]                       # the model's own question closes the reply: it stays, earlier copies go
    elif mine:
        keep = None                           # asked earlier, then something else: the one question moves to the end
    else:
        keep = None
    drop = {ij for ij in mine if ij != keep}
    if drop:
        kept = []
        for i, ps in enumerate(parts):
            ln = " ".join(x for j, x in enumerate(ps) if (i, j) not in drop).strip() if any((i, j) in drop for j in range(len(ps))) else lines[i]
            if ln.strip() or not any((i, j) in drop for j in range(len(ps))):
                kept.append(ln)
        body = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).rstrip()
        if keep is not None:
            return body, True
    elif keep is not None:
        return text, False
    lines = body.split("\n")
    sents = _split_sentences(lines[-1])
    last = sents[-1].rstrip()
    if _is_question(last):
        head = " ".join(sents[:-1]).strip()
        pieces = ["\n".join(lines[:-1]).rstrip(), head, ask]
        return "\n\n".join(x for x in pieces if x), True
    return body + "\n\n" + ask, True


_LISTLINE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")


_CARRY = re.compile(r"^\W*(?:its|it|it's|their|the minimum|that|this|the venue|the food|food and drink|the \$)\b", re.I)


def _venue_units(body, name, others=()):
    """The parts of a reply that are ABOUT one venue: each sentence that holds its name (with or without a leading "The"), or the
    whole line when it is a list item - and a sentence that follows one of those and opens with a pronoun or "the minimum" ("Its $22,500
    minimum decides the cost...") while naming no other venue. A figure counts as that venue's only when it sits in one of these."""
    n = str(name or "").strip().lower()
    short = n[4:] if n.startswith("the ") else n
    rivals = [(x[4:] if x.startswith("the ") else x) for x in (str(o or "").strip().lower() for o in others) if x and x != n]
    out = []
    for line in str(body or "").split("\n"):
        low = line.lower()
        if not n or (n not in low and short not in low):
            continue
        if _LISTLINE.match(line):
            out.append(line)
            continue
        cur = False
        for x in _split_sentences(line):
            xl = x.lower()
            if n in xl or short in xl:
                out.append(x)
                cur = True
            elif cur and _CARRY.match(x) and not any(r and r in xl for r in rivals):
                out.append(x)
            else:
                cur = False
    return out


_SUP = re.compile(r"\b(?:the\s+)?(lowest|cheapest|least expensive|highest|most expensive|priciest)(?:[- ](?:priced|estimate|total|price|cost|option|pick|one|choice|figure))*", re.I)
_ORD_BEFORE = re.compile(r"\b(?:is|comes|are)\s+(?:next|second|third)\b|\bnext(?:\s+(?:up|cheapest|lowest))?\b|\bthen\b|\bfollowed by\b|\bafter that\b", re.I)


_STATE_CMP = re.compile(r"\b(?:is|are|was|runs?|sits?|comes in)\s+(?:(?:well|far|much|slightly|a bit|a little|quite|somewhat|way|just)\s+)?"
                        r"(?:above|below|under|over|higher than|lower than|more than|less than|beyond)\s+(?:the\s+)?"
                        r"(?:(?:[A-Z][a-z]+(?:\s[A-Z][a-z]+)?|state|national|local|typical|usual)\s+)?(?:norm|normal|average|median|typical|usual|standard|benchmark)\b", re.I)
_STATE_RATING = re.compile(
    r",?\s*(?:(?:which|that)\s+(?:is\s+|Tulle\s+)?(?:rates\s+(?:as\s+|it\s+)?|rated\s+(?:as\s+)?|calls\s+|considers\s+|counts\s+)?|and\s+)?"
    r"(?:about\s+|roughly\s+|fairly\s+|pretty\s+|quite\s+|above\s+|below\s+)?(?:typical|average|normal|in line)\s+(?:for|in|of|with)\s+(?:the\s+)?"
    r"(?!(?:a|an|this|that|these|those|its|their|saturday|friday|sunday|monday|tuesday|wednesday|thursday|january|february|march|april|may|june|july|august|"
    r"september|october|november|december)\b)(?-i:[A-Z])[\w ]*?(?=[.;,)]|$)", re.I)
_FEE_SUBJECT = re.compile(r"\b(?:charge|fee|minimum|rate|tax|gratuity|deposit|rental|tip)s?\s*$", re.I)


def _drop_figureless_state_comparisons(text):
    """REC_BUDGET_SHARE: "<X> is well above the New Jersey norm" with no figure for that norm in the same sentence is not a comparison a couple
    can check, and it frames a price as good or bad. The comparison clause is removed. A fee, charge or minimum subject keeps its own number
    ("Its 25% service charge is well above the New Jersey norm, so check it in the PDF." -> "Its 25% service charge applies, so check it in
    the PDF."); any other subject loses the whole sentence. A comparison that carries the state's figure after it is left alone.
    Returns (text, number_removed)."""
    n = 0
    lines = str(text or "").split("\n")
    for li, line in enumerate(lines):
        sents = _split_sentences(line)
        for si, sent in enumerate(sents):
            r = _STATE_RATING.search(sent)
            if r and not re.search(r"\$\s?\d|\d+(?:\.\d+)?\s?%|\d{2,}", sent[r.end():]):
                sent = sents[si] = (sent[:r.start()] + sent[r.end():]).rstrip(" ,")       # "..., which Tulle rates as typical for New York" -> clause cut
                n += 1
            m = _STATE_CMP.search(sent)
            if not m or re.search(r"\$\s?\d|\d+(?:\.\d+)?\s?%|\d{2,}", sent[m.end():]):
                continue
            n += 1
            if re.match(r"\s*(?:no|yes)\b", sent, re.I):
                sents[si] = ""                      # the comparison WAS the answer ("No, ... is well below normal."): the figures that follow carry it
                continue
            subject = sent[:m.start()].rstrip()
            sents[si] = (subject + " applies" + sent[m.end():]) if _FEE_SUBJECT.search(subject) and re.search(r"\d", subject) else ""
        lines[li] = " ".join(x for x in sents if x)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)), n


_JUDGE_LABEL = re.compile(r"\b(?:mid-?range|affordable|pricey|bargain|good value|great value|a steal|overpriced|budget-friendly|reasonably priced|a good deal)\b", re.I)
_JUDGE_CHIP = re.compile(r"\b(?:good|great|fair|bad)\s+(?:price|deal|value)\b|\bworth (?:it|the (?:price|money))\b|\b(?:over|under)priced\b", re.I)


def _neutral_chips(chips, states):
    """An answer chip that asks whether a price is good ("Is this a good price for NJ?") becomes the comparison it stands for."""
    out = []
    for c in chips or []:
        if _JUDGE_CHIP.search(str(c)):
            where = " and ".join(states[:1]) if states else "this state"
            c = "How does this compare with other venues in %s?" % where
        out.append(c)
    return out


_PRICE_JUDGE_Q = re.compile(
    r"\b(?:is|are|was|does|do)\s+(?:this|that|it|these|those|the (?:price|cost|total|rental|fee|minimum|charge))\b[^?]{0,50}?"
    r"\b(?:expensive|cheap|pricey|(?:a )?(?:good|fair|great|bad|decent) (?:price|deal|value)|fair|reasonable|normal|high|low|a deal|worth it|overpriced|steep)\b", re.I)
_YESNO_LEAD = re.compile(r"^\s*(?:yes|no|yeah|yep|nope|somewhat|not really|a bit|kind of|sort of|pretty much)\b[^.!?\n]{0,40}[.!?]\s*", re.I)


def _neutral_price_lead(text, question, state=""):
    """When the couple asks whether a price is expensive / cheap / good / fair / normal, a leading "Yes, somewhat." or "No." is replaced by a
    neutral lead-in; the figures after it stay. Returns (text, changed)."""
    if not _PRICE_JUDGE_Q.search(str(question or "")):
        return text, False
    m = _YESNO_LEAD.match(str(text or ""))
    if not m:
        return text, False
    lead = "Here is how it compares with other venues in %s." % state if state else "Here is how it compares with other venues."
    return lead + " " + str(text)[m.end():], True


_FIG_NEXT = re.compile(r"\s*(?:at|of|:|-|,)?\s*(?:about|around|roughly|approximately)?\s*\$\d", re.I)
_RANGE_WORDS = re.compile(r"(?:lowest|cheapest|highest|least expensive|most expensive)\s+(?:to|through|-)\s+(?:the\s+)?(?:lowest|cheapest|highest|most expensive)|"
                          r"(?:low|high)\s+to\s+(?:low|high)", re.I)
_CLAUSE_SEP = re.compile(r";|,?\s+(?:and|but|while|whereas)\s+", re.I)


def _name_keys(names):
    """{lower-case key: canonical lower-case name}: the full name, without "The", the part before a comma / dash / bracket, and the first two
    words when no other shown venue starts the same way. Whitespace and tabs in a name are normalised."""
    canon = {n: " ".join(n.split()) for n in names}
    keys = {}
    for n, c in canon.items():
        for k in {c, c[4:] if c.startswith("the ") else c, re.split(r"\s*[,(]|\s+-\s+|-\s", c)[0].strip()}:
            if len(k) >= 4:
                keys.setdefault(k, n)
    for n, c in canon.items():
        w = c[4:].split() if c.startswith("the ") else c.split()
        if len(w) >= 3:
            k = " ".join(w[:2])
            if len(k) >= 6 and sum(1 for o in canon.values() if o.replace("the ", "", 1).startswith(k)) == 1:
                keys.setdefault(k, n)
    return keys


def _names_in(low, keys):
    """[(position, canonical name)] of every shown venue named in a lower-cased sentence, longest keys first, no overlaps."""
    taken, out = [], []
    for k in sorted(keys, key=len, reverse=True):
        i = low.find(k)
        while i >= 0:
            if not any(a <= i < b for a, b in taken):
                taken.append((i, i + len(k)))
                out.append((i, keys[k]))
            i = low.find(k, i + 1)
    return sorted(out)


def _display(cards, low_name):
    for c in cards or []:
        if " ".join(str(c.get("name") or "").lower().split()) == " ".join(low_name.split()):
            return " ".join(str(c.get("name") or "").split())
    return low_name


def _price_claims_false(text, cards):
    """[(line index, sentence index)] of the sentences whose ORDER or SUPERLATIVE claim about estimates contradicts the cards' own figures.
    Covered: "X is the lowest / cheapest / least expensive / highest / most expensive (estimate, total, pick...)" (X before the claim in
    its clause, or "the cheapest is X"), "has the lowest total", and "then X", "X is next", "next, X", "followed by X", "after that X": X
    must be the next-cheapest shown venue after the one named before it. Never read as a claim about one venue: "lowest to highest" ranges,
    a claim whose venue is not named in its own clause, a venue no card shows. NOT covered (known gaps): "closest", "leads", "the one to
    beat", "best", "mid-range" (judgements, or not price orders), tables and lists, "second/third" counted from an unstated start."""
    est = {" ".join(str(c.get("name") or "").lower().split()): c.get("estimate_total") for c in cards or []
           if c.get("name") and isinstance(c.get("estimate_total"), (int, float)) and c.get("estimate_total") > 0}
    if len(est) < 2:
        return []
    lo, hi = min(est.values()), max(est.values())
    keys = _name_keys(list(est))
    bad, last = [], None
    for li, line in enumerate(str(text or "").split("\n")):
        sents = _split_sentences(line)
        for si, sent in enumerate(sents):
            low = sent.lower()
            hits = _names_in(low, keys)
            ranges = [(r.start(), r.end()) for r in _RANGE_WORDS.finditer(sent)]
            seps = [0] + [m.end() for m in _CLAUSE_SEP.finditer(sent)] + [len(sent) + 1]
            wrong = False
            for m in _SUP.finditer(sent):
                if any(a <= m.start() < b or a < m.end() <= b for a, b in ranges):
                    continue
                c0 = max(x for x in seps if x <= m.start())
                c1 = min(x for x in seps if x > m.start())
                inside = [h for h in hits if c0 <= h[0] < c1]
                before = [h for h in inside if h[0] < m.start()]
                after = [h for h in inside if h[0] >= m.end()]
                if before:
                    subj = before[-1][1]
                elif after and re.match(r"[\w\s-]{0,25}?(?:is|was|are|:)\s", sent[m.end():], re.I):
                    subj = after[0][1]
                else:
                    continue                          # the claim's venue is not certain: never guess
                word = m.group(1).lower()
                ok = est[subj] <= lo if word in ("lowest", "cheapest", "least expensive") else est[subj] >= hi
                wrong = wrong or not ok
            for m in _ORD_BEFORE.finditer(sent):
                before = [h for h in hits if h[0] < m.start()]
                after = [h for h in hits if h[0] >= m.end() and h[0] - m.end() < 40]
                w = m.group(0).lower()
                if re.match(r"(?:is|comes|are)\s", w):
                    if not before:
                        continue
                    v, prev = before[-1][1], (before[-2][1] if len(before) > 1 else last)
                elif after:
                    v, prev = after[0][1], (before[-1][1] if before else last)
                else:
                    continue
                if not prev or prev == v or prev not in est or v not in est:
                    continue
                above = [t for t in est.values() if t > est[prev]]
                if not (above and est[v] == min(above)):
                    wrong = True
            if wrong:
                bad.append((li, si))
            tail = [h for h in hits]
            last = tail[-1][1] if tail and re.search(r"\$\d", sent) else (last if not tail else tail[-1][1])
    return bad


def _order_sentence(cards):
    """The ordering sentence built from the shown figures only, never from the model's words."""
    rows = sorted(((c["estimate_total"], " ".join(str(c.get("name") or "").split())) for c in cards or []
                   if isinstance(c.get("estimate_total"), (int, float)) and c.get("estimate_total") > 0))
    if len(rows) < 2:
        return ""
    (a, na), (b, nb) = rows[0], rows[-1]
    return "Of these, %s has the lowest estimate at about $%s and %s the highest at about $%s." % (na, format(int(round(a)), ","), nb, format(int(round(b)), ","))


def _damaged(original, new):
    """True when a rewrite hurt the text: a bracket left open, a figure that had its $ and lost it, a sentence that is a fragment (under
    three words, or ends in an abbreviation or with no closing mark), or a reply that lost its only content."""
    o, n = str(original or ""), str(new or "")
    if not n.strip():
        return bool(o.strip())
    if textsplit.balanced(o) and not textsplit.balanced(n):
        return True
    for num in {x.lstrip("$ ").strip() for x in textsplit.dollar_figures(o)}:
        if re.search(r"(?<![$\d,.])%s\b" % re.escape(num), n) and not re.search(r"\$\s?%s\b" % re.escape(num), n):
            return True
    had = {x.strip() for ln in o.split("\n") for x in textsplit.split(ln)}
    for ln in n.split("\n"):
        for sent in textsplit.split(ln):
            t = sent.strip()
            if t in had or _LISTLINE.match(t):
                continue                      # the model's own sentences are not judged here, only what a rewrite produced
            if len(t.split()) < 3 or core_v2c._ends_in_abbreviation(t) or not re.search(r"[.!?)\"'\u201d]\s*$", t):
                return True
    return False


def _insert_before_question(text, sentence):
    body = str(text or "").rstrip()
    lines = body.split("\n")
    sents = _split_sentences(lines[-1])
    if sents and sents[-1].rstrip().endswith("?"):
        head = " ".join(sents[:-1]).strip()
        pieces = ["\n".join(lines[:-1]).rstrip(), (head + " " + sentence).strip(), sents[-1]]
        return "\n\n".join(x for x in pieces if x)
    return body + " " + sentence if len(lines) == 1 else body + "\n\n" + sentence


def _fix_price_order(text, cards):
    """REC_BUDGET_SHARE: every false order or superlative claim about estimates (see _price_claims_false for what is and is not covered) is
    replaced - the false sentence goes and ONE sentence built from the shown figures takes its place ("Of these, X has the lowest estimate at
    about $A and Y the highest at about $B."), so a reply that was answering a ranking question still answers it. A final check
    (_damaged) falls back to the model's original text with only that sentence added before the closing question.
    Returns (text, number_of_sentences_replaced)."""
    bad = _price_claims_false(text, cards)
    fix = _order_sentence(cards)
    if not bad or not fix:
        return text, 0
    lines = str(text or "").split("\n")
    out = []
    placed = False
    for li, line in enumerate(lines):
        sents = _split_sentences(line)
        kept = []
        for si, sent in enumerate(sents):
            if (li, si) in bad:
                if not placed:
                    kept.append(fix)
                    placed = True
            else:
                kept.append(sent)
        if kept or not line.strip():
            out.append(" ".join(kept))
    new = re.sub(r"\n{3,}", "\n\n", "\n".join(out))
    if _damaged(text, new):
        new = _insert_before_question(text, fix)
    return new, len(bad)


def _fix_lowest_claims(text, cards):
    return _fix_price_order(text, cards)


def _fix_reason_claims(cards):
    """A card's short reason that calls it the lowest / cheapest / highest when another shown venue is lower / higher: the whole reason is
    blanked (one sentence, nothing rewritten). Returns the names whose reason went."""
    est = {c.get("name"): c.get("estimate_total") for c in cards or [] if isinstance(c.get("estimate_total"), (int, float)) and c.get("estimate_total") > 0}
    gone = []
    if len(est) < 2:
        return gone
    lo, hi = min(est.values()), max(est.values())
    for c in cards:
        m = _SUP.search(str(c.get("reason") or ""))
        t = est.get(c.get("name"))
        if not m or not t:
            continue
        low_word = m.group(1).lower() in ("lowest", "cheapest", "least expensive")
        if (low_word and t > lo) or (not low_word and t < hi):
            c["reason"] = ""
            gone.append(c.get("name"))
    return gone


def _attach_minimum_notes(text, cards):
    """REC_BUDGET_SHARE: the one-line explanation of a food and drink minimum, added by code for a venue ONLY when the reply presents
    that venue with a price (a figure in a sentence or list item that names it - never one named in passing), at most two venues,
    joined into one short paragraph. Skipped for a venue when the reply already explains it: its minimum figure (any common form)
    in its own sentence together with wording that the minimum applies INSTEAD of the per-person total. The venue's all-in estimate
    is added only when no figure within 2% of it sits in that venue's own sentences (the couple's budget or limit never counts).
    Placement: before the closing question (the last sentence, when it ends in "?"), after any list, never at the top; with no closing
    question, as the last paragraph."""
    body = str(text or "").rstrip()
    add = []
    for c in cards or []:
        if len(add) == 2:
            break
        note = (c or {}).get("food_minimum_note")
        m = re.search(r"venue's (\$[\d,]+) minimum", note or "")
        if not (note and m):
            continue
        units = " ".join(_venue_units(body, c.get("name"), [x.get("name") for x in cards or []]))
        if not _figures(units):
            continue                                         # named in passing, or not priced in the reply: no note
        minimum = float(m.group(1).replace("$", "").replace(",", ""))
        if _states_figure(units, minimum, 0.005) and _APPLIES.search(units):
            continue
        parts = []
        label, tot = (c or {}).get("estimate_label"), (c or {}).get("estimate_total")
        if label and not _states_figure(units, tot, 0.02):
            parts.append(str(label).rstrip(".") + ".")
        parts.append(note)
        add.append("For %s: %s" % (" ".join(str(c.get("name") or "this venue").split()), " ".join(parts)))
    if not add:
        return text
    extra = " ".join(add)
    lines = body.split("\n")
    last = lines[-1]
    sents = _split_sentences(last)
    if not sents[-1].rstrip().endswith("?"):
        return body + "\n\n" + extra                       # no closing question: the note is the last paragraph
    q = sents[-1]
    head_last = " ".join(sents[:-1]).strip()
    before = "\n".join(lines[:-1]).rstrip()
    if len(lines) == 1 and head_last:                       # a one-paragraph reply: inline, before the question
        return head_last + " " + extra + " " + q
    pieces = [x for x in (before, head_last, extra, q) if x]
    return "\n\n".join(pieces)


def _misfit(p, guests, max_venue_fee, max_food_per_person, max_total=0):
    """Why a priced venue can't be shown for these limits (the left_out_for_minimums key), or None. A venue whose
    pricing failed (p None) has no known minimum or rental and is kept, as before."""
    if guests and p and (p.get("guest_minimum") or 0) > guests:
        return "guest_minimum_over_party"
    if max_venue_fee and (_rental_amount(p) or 0) > max_venue_fee:
        # ep119 caps the CHEAPEST space's rental (flt_min_venue_fee); the card quotes the pricing panel's
        # space, which can be dearer. A card must never show a rental over the couple's cap.
        return "rental_over_cap"
    if max_food_per_person and (((p or {}).get("cost_inputs") or {}).get("pp_fb") or 0) > max_food_per_person:
        return "food_per_guest_over_cap"
    if max_total and p:   # REC_STATED_GUESTS: the all-in estimate at THIS guest count is over the stated maximum
        e = estimate.compute(p.get("cost_inputs"), guests)
        if e and e["total_before_tax_and_gratuity"] > max_total:
            return "total_over_stated_budget"
    return None


def _line_detail(l, guests):
    """A pricing line's sentence, safe to hand the model. A line the venue's PDF doesn't give ("market") quotes
    a market figure for the venue's OWN capacity band - the source of 1437's "$205 vs $146 a head" (two venues,
    two bands, both called "Connecticut"). Those sentences are dropped: the figure the model may use for a missing
    line is the computed estimate, and typical figures come only from the State benchmarks in context.
    ep230 also leaves a literal "{guests}" in some sentences (the page fills it in) - fill it here."""
    if l.get("source") != "venue":
        return "Not in this venue's PDF."
    d = (l.get("detail") or "")
    return d.replace("{guests}", str(guests) if guests else "100")[:200]


def _compact_pricing(p, guests=0, budget=0):
    out = {"guest_minimum": p.get("guest_minimum"), "verdict": p.get("verdict"),
           "lines": [{k: v for k, v in (("line", l["line"]), ("source", l["source"]),
                                         ("vs_market", l["vs_market"]), ("amount", l["amount"]),
                                         ("pct", l["pct"]), ("detail", _line_detail(l, guests)))
                      if v not in (None, "")} for l in p.get("lines", [])]}
    e = estimate.summary(estimate.compute(p.get("cost_inputs"), guests), budget)
    if e:
        out["estimate"] = e
    return out


_DIGITS = re.compile(r"\d")


def _light_pricing(p, guests):
    """What a non-Forever couple's assistant may see (user decision 2026-10-03): the right venues, less
    quantitative info. No amounts, no market figures (ep231 sentences quote them), only how each line
    compares with the state. The model cannot leak a number it never received."""
    out = {"lines": [{"line": l.get("line"), "vs_market": l.get("vs_market")}
                     for l in p.get("lines") or [] if l.get("line") and l.get("vs_market")]}
    gm = p.get("guest_minimum")
    if gm and guests:
        out["guest_minimum_fits"] = int(gm) <= int(guests)
    verdict = p.get("verdict") or ""
    if verdict and not _DIGITS.search(verdict):
        out["verdict"] = verdict
    return out


def _rental_amount(p):
    """The rental fee the pricing summary (PI panel, one space) quotes, or None. The card's price comes from
    here, NOT from table 11's flt_min/max_venue_fee (primary PDF, all spaces): 2026-10-04 The Village, Big Sur
    showed $30,000 on its card while the reply quoted the PDF's $3,600 Elopement rental, because the model was
    handed both numbers. One number per venue now - the one the reply quotes."""
    for l in (p or {}).get("lines") or []:
        if l.get("line") == "Rental fee" and isinstance(l.get("amount"), (int, float)) and l["amount"] > 0:
            return int(l["amount"])
    return None


def _rental_not_disclosed(p):
    return any(l.get("line") == "Rental fee" and l.get("source") != "venue" for l in (p or {}).get("lines") or [])


def _with_rental(v, p, guests=0, budget=0):
    """Card = what the reply quotes: the panel's rental fee, and (FULL) the all-in estimate line.
    A rental the PDF doesn't give is not "$0" (2026-10-13: Farmington Gardens and Saint Clements were
    described as "$0 rental" / "no rental fee" from table 11's 0 placeholders)."""
    amt = _rental_amount(p)
    if amt:
        v = dict(v, venue_fee_range=[amt, amt])
        if config.PHOTO_FIRST:   # the member price line names its source: the PDF only when the venue's own line says so
            src = next((l.get("source") for l in (p or {}).get("lines") or [] if l.get("line") == "Rental fee"
                        and isinstance(l.get("amount"), (int, float)) and l["amount"] > 0), None)
            v["rental_source"] = "pdf" if src == "venue" else "estimate"
            # Which date that one rental is for (QA round 5, V82 Aldie Mansion: the panel's $6,800 is the peak-season
            # Saturday end of a "$3,900 to $6,800" Fri-Sun range). The panel prices one scenario and says which.
            if str((p or {}).get("headline") or "").lower().startswith("a peak-season saturday"):
                v["rental_when"] = "peak_saturday"
    elif _rental_not_disclosed(p) and not any(v.get("venue_fee_range") or []):
        v = dict(v, venue_fee_range=[None, None])
    e = estimate.compute((p or {}).get("cost_inputs"), guests)
    if e:
        v = dict(v, estimate_label=estimate.label(e, budget), estimate_total=e["total_before_tax_and_gratuity"],
                 estimate_guests=e["guests"])
        if config.budget_share_on():     # the code, not the model, attaches why the minimum is what you'd pay
            note = estimate.minimum_line(e)
            if note:
                v["food_minimum_note"] = note
    return v


def _band_edges(n):
    """Round a figure OUTWARD to a band: $5K steps from $10K, $1K steps below. 31,100 -> (30000, 35000);
    3,600 -> (3000, 4000); an exact step widens by one ($30,000 -> 30K-35K) so a band is never a single number."""
    step = 5000 if n >= 10000 else 1000
    lo = int(n // step) * step
    hi = lo + step
    return max(lo, step if n >= step else 0), hi


def _band_k(n):
    return "$%dK" % (n // 1000) if n >= 1000 else "$%d" % n


def _profile_budget(profile):
    try:
        return int((profile or {}).get("Wedding_Budget") or 0)
    except (TypeError, ValueError):
        return 0


_GUEST_KEYS = re.compile(r'"(?:guest_minimum|guest_floor|guests|max_capacity_seated|capacity)": (\d{2,4})\b')
_GUEST_TXT = re.compile(r"\b(\d{2,4})\s+(?:guests?|people)\b", re.I)


def _guest_numbers_in(evidence):
    """The guest counts this turn's tool data itself carries (a venue's guest minimum, its capacity, a break-even count in a line's text)."""
    out = set()
    for blob in evidence or []:
        out.update(int(x) for x in _GUEST_KEYS.findall(blob))
        out.update(int(x) for x in _GUEST_TXT.findall(blob))
    return out


def price_band(v):
    """{"low", "high", "label"} for a LIGHT card, or None. The all-in estimate for the couple's guest count when
    there is one, else the rental fee."""
    tot, g = v.get("estimate_total"), v.get("estimate_guests")
    if isinstance(tot, (int, float)) and tot > 0:
        lo, hi = _band_edges(tot)
        return {"low": lo, "high": hi, "label": "about %s-%s all-in for %s guests, before tax and tip"
                % (_band_k(lo), _band_k(hi), g) if g else "about %s-%s all-in, before tax and tip" % (_band_k(lo), _band_k(hi))}
    fee = (v.get("venue_fee_range") or [None])[0]
    if isinstance(fee, (int, float)) and fee > 0:
        lo, hi = _band_edges(fee)
        return {"low": lo, "high": hi, "label": "rental about %s-%s" % (_band_k(lo), _band_k(hi))}
    return None


def _bands_on():
    """Price bands for a LIGHT card: REC_LIGHT_PRICE_BANDS, and never on a free-question answer for an account with
    no price access, whatever that setting says."""
    t = free_trial.current()
    return config.LIGHT_PRICE_BANDS and not (t and not t.report)


def _light_card(v, bands=None):
    band = price_band(v) if (_bands_on() if bands is None else bands) else None
    out = {k: val for k, val in v.items()
           if k not in ("venue_fee_range", "food_minimum", "price_hidden", "estimate_label", "estimate_total", "estimate_guests", "food_minimum_note")}
    if band:
        out["price_band"] = band
    return out


# ---------------------------------------------------------------- photographers + entertainment

PE_TOP_PACKAGES = 3
_MONEY = re.compile(r"\$\s?\d|\d\s?%|\b\d[\d,.]*\s?(?:k|K|dollars?|USD|usd)\b|\bper (?:hour|hr)\b.{0,6}\d")


def _money(n):
    return "$" + format(int(n), ",") if isinstance(n, (int, float)) and n > 0 else None


def _no_figures(text):
    """LIGHT: drop every sentence of a blurb that quotes money ('Pricing starts at $15,500', '10% discount').
    Sentences without figures (style, coverage, what's included) stay - that is what LIGHT recommends on."""
    parts = re.split(r"(?<=[.!?])\s+", text or "")
    return " ".join(p for p in parts if p and not _MONEY.search(p)).strip()


def _vs_label(price, bucket):
    if not bucket or not isinstance(price, (int, float)) or price <= 0:
        return None
    lo, hi = bucket.get("p25"), bucket.get("p75")
    if not lo or not hi:
        return None
    where = "below typical" if price < lo else "above typical" if price > hi else "typical"
    scope = "US-wide" if bucket.get("scope") == "US-wide" else "state"
    return "%s for %s%s" % (where, bucket.get("bucket") or "packages", " (US-wide figure)" if scope == "US-wide" else "")


def _cheapest(v):
    priced = [p for p in v.get("packages") or [] if isinstance(p.get("price"), (int, float)) and p["price"] > 0]
    return min(priced, key=lambda p: p["price"]) if priced else None


def _pe_type_label(v):
    tags = v.get("vendor_tags") or ""
    if v.get("category") == "Entertainment":
        return ", ".join((v.get("package_types") or [])[:2]) or tags or "Entertainment"
    types = [t for t in (v.get("package_types") or []) if t != "Other"][:2]
    return "Photography" + (" - " + ", ".join(types) if types else "")


def _hours_label(v):
    h = v.get("hours_range")
    if not h:
        return None
    return "%d hours" % h[0] if h[0] == h[1] else "%d-%d hours" % (h[0], h[1])


def _pe_card(v, light):
    """Card for a photographer / entertainer. Same keys a venue card uses where they mean the same thing
    (vendor_id, vendor_idx, name, state, venue_type = the line under the name, image, description), plus
    P/E-only keys the page can show: category, package_count, packages_label, hours_label, price_from /
    price_to / price_label (FULL only). Never venue_fee_range - the venue card labels that a rental fee."""
    lo, hi = (v.get("price_range") or [None, None])[:2]
    lo = v.get("from_price") or lo
    n = int(v.get("package_count") or 0)
    blurb = v.get("blurb") or v.get("description") or ""
    card = {"vendor_id": v.get("vendor_id"), "vendor_idx": v.get("vendor_idx"), "name": v.get("name"),
            "state": v.get("state"), "category": v.get("category"), "venue_type": v.get("venue_type") or _pe_type_label(v),
            "image": v.get("image"), "description": (_no_figures(blurb) if light else blurb)[:300],
            "package_count": n, "packages_label": ("%d package%s" % (n, "" if n == 1 else "s")) if n else None,
            "hours_label": _hours_label(v)}
    if not light and _money(lo):
        card.update(price_from=int(lo), price_to=int(hi) if _money(hi) else int(lo),
                    price_label=("From " + _money(lo)) if hi and hi != lo else _money(lo))
    return {k: val for k, val in card.items() if val not in (None, "")}


def _pe_row(v, bench, light):
    """What the MODEL sees for one photographer / entertainer. LIGHT: no prices, no benchmark figures, no
    blurb sentence with money, no package name with a $ - only fit and how the starting price compares."""
    cheapest = _cheapest(v)
    vs = _vs_label(cheapest["price"], xano.pe_bucket_for(bench, cheapest.get("type"))) if cheapest else None
    pk = []
    for p in (v.get("packages") or [])[:PE_TOP_PACKAGES]:
        row = {"name": p.get("name"), "price": p.get("price"), "hours": p.get("hours"), "type": p.get("type"),
               "team": p.get("team"), "included": (p.get("included") or [])[:4], "addons": (p.get("addons") or [])[:3]}
        if light:
            row.pop("price")
            row["name"] = re.sub(r"\s*\$\s?\d[\d,.]*k?\s*", " ", row["name"] or "").strip() or "Package"
            row["vs_state"] = _vs_label(p.get("price"), xano.pe_bucket_for(bench, p.get("type")))
        pk.append({k: val for k, val in row.items() if val not in (None, "", [])})
    out = {"vendor_id": v.get("vendor_id"), "name": v.get("name"), "state": v.get("state"),
           "category": v.get("category"), "tags": v.get("vendor_tags"), "package_types": v.get("package_types"),
           "package_count": v.get("package_count"), "hours_range": v.get("hours_range"),
           "offers": v.get("offers"), "blurb": (_no_figures(v.get("blurb")) if light else (v.get("blurb") or ""))[:300],
           "top_packages": pk, "starting_price_vs_state": vs, "keyword_match": v.get("keyword_match")}
    if v.get("price_hidden"):
        out["pricing"] = PRICE_HELD
    elif not light:
        out["price_range"] = v.get("price_range")
        out["card_price"] = _pe_card(v, light=False).get("price_label")   # what the card shows - quote this one
    return {k: val for k, val in out.items() if val not in (None, "", [])}


# ---------------------------------------------------------------- listings-only vendor types (2026-10-26)
# Hair and makeup, caterers, planners: Tulle lists them but holds NO pricing (xano.LISTING_CATEGORIES). Florists: prices for many.
# Their cards and model rows never carry a figure, at any DETAIL level - the description is couple-typed free text,
# unverified, so its money sentences are dropped for everyone.

LISTING_LABEL = {"Flowers": "Florist", "Beauty": "Hair & makeup", "Food and Beverage": "Caterer",
                 "Wedding Planner": "Wedding planner"}
LISTING_NOUN = {"Flowers": "florists", "Beauty": "hair and makeup artists", "Food and Beverage": "caterers",
                "Wedding Planner": "wedding planners"}
# The couple's (or the model's) words -> a category. Order matters: first match wins.
_CATEGORY_WORDS = [
    ("Entertainment", r"photo\s?booth"),
    ("Photography", r"photo|video|filmmak"),
    ("Entertainment", r"\bdj|band|music|entertain|singer|pianist|harp|violin|quartet|ensemble|soloist"),
    ("Venue", r"venue"),
    ("Flowers", r"flower|floral|florist|bouquet|centerpiece"),
    ("Beauty", r"beauty|hair|make[\s-]?up|\bmua\b|\bhmu\b|stylist|cosmet"),
    ("Food and Beverage", r"cater|food|beverage|f\s?&\s?b|\bchef\b|bartend|bar service"),
    ("Wedding Planner", r"planner|planning|coordinat"),
]
UNSUPPORTED_NOTE = {
    "hotel": "Tulle has \"Hotel / Resort\" venues (search_venues with venue_types [\"Hotel / Resort\"]) but does not "
             "track guest room blocks or hotels to stay at.",
    "officiant": "Tulle has no officiant data at all.",
}


def resolve_category(text):
    """'florist' -> 'Flowers', 'makeup artist' -> 'Beauty', 'DJ' -> 'Entertainment', 'tent rentals' -> None."""
    t = str(text or "").strip().lower()
    for cat in LISTING_CATEGORIES_ALL:
        if t == cat.lower():
            return cat
    for cat, pat in _CATEGORY_WORDS:
        if re.search(pat, t):
            return cat
    return None


LISTING_CATEGORIES_ALL = ("Venue", "Photography", "Entertainment") + xano.LISTING_CATEGORIES


def _florist_view(fp, level):
    """Florist pricing for one detail level: FULL every figure; LIGHT the tier + a rounded band of the typical total
    (+ whether there is a minimum, no amount); free: None."""
    if not fp or level == "free":
        return None
    if level == "full":
        return fp
    out = {k: fp[k] for k in ("tier", "tiers", "no_minimum") if k in fp}
    if fp.get("min_spend"):
        out["has_minimum_spend"] = True
    tot = fp.get("typical_total")
    t = free_trial.current()
    if tot and not (t and not t.report):
        lo, hi = _band_edges(tot)
        out["price_band"] = {"low": lo, "high": hi,
                             "label": "estimated wedding florals about %s-%s" % (_band_k(lo), _band_k(hi))}
    return out or None


def _florist_note(fp, level):
    """The one price line under a florist card's name (the page shows card.price_note)."""
    v = _florist_view(fp, level)
    if not v:
        return None
    if level == "full":
        bits = []
        if v.get("typical_total"):
            bits.append("Estimated florals about $%s" % format(v["typical_total"], ","))
        b = (v.get("from") or {}).get("bouquet")
        if b:
            bits.append("bouquets from $%s" % format(b, ","))
        if v.get("min_spend"):
            bits.append("$%s minimum" % format(v["min_spend"], ","))
        elif v.get("no_minimum"):
            bits.append("no minimum")
        return " · ".join(bits) or None
    band = (v.get("price_band") or {}).get("label") or ""
    tier = v.get("tier")
    parts = []
    if band:
        parts.append(band[0].upper() + band[1:])
    if tier:
        parts.append("%s tier" % tier)
    return " · ".join(parts) or None


def _listing_card(v, level="free"):
    """Card for a listings vendor: the venue/P-E card keys that mean the same thing (vendor_id, vendor_idx,
    name, state, address, category, venue_type = the line under the name, image, description). No price key -
    except a florist's price_note (2026-11-07, FULL / LIGHT only; free mode's card whitelist drops it anyway)."""
    cat = v.get("category")
    sub = (v.get("subtype") or "").strip()
    card = {"vendor_id": v.get("vendor_id"), "vendor_idx": v.get("vendor_idx"), "name": v.get("name"),
            "state": v.get("state"), "address": v.get("address"), "category": cat,
            "venue_type": LISTING_LABEL.get(cat, cat) + (" - " + sub if sub and cat == "Beauty" else ""),
            "image": v.get("image"), "description": _no_figures(v.get("description"))[:300]}
    if cat == "Flowers":
        card["price_note"] = _florist_note(v.get("florist_pricing"), level)
    return {k: val for k, val in card.items() if val not in (None, "")}


def _listing_row(v, level="free"):
    """What the MODEL sees for one listings vendor: fit facts, and for a florist the pricing its level allows."""
    out = {"vendor_id": v.get("vendor_id"), "name": v.get("name"), "state": v.get("state"),
           "address": v.get("address"), "kind": _listing_card(v).get("venue_type"),
           "description": _no_figures(v.get("description"))[:300], "keyword_match": v.get("keyword_match")}
    if v.get("category") == "Flowers":
        fp = _florist_view(v.get("florist_pricing"), level)
        if fp and "typical_total" in fp:     # Tulle's own estimate (flt_fl_est), never a price in the PDF (2026-12-31)
            fp = {("tulle_estimated_total" if k == "typical_total" else k): x for k, x in fp.items()}
        out["pricing"] = PRICE_HELD if v.get("price_hidden") else fp
    return {k: val for k, val in out.items() if val not in (None, "", [])}


FLORIST_LOCKED_NOTE = ("FLORISTS, PRICES NOT SHOWN: Tulle holds pricing from some florists' own PDFs, but this account does not see "
                       "it here. Never state, estimate or compare a price, never call a pick affordable, and never say that no "
                       "prices exist. Recommend on location, kind and description; the card opens the florist's Tulle page, "
                       "where the PDF is.")
PRICE_HELD = "held by Tulle but not shown to this account: never state one and never say there is none"


def _florist_places(states, joiner="and"):
    """' in Texas and Ohio' | ' outside the US' | ' in Texas or outside the US' | '' - every place that was searched."""
    us = [x for x in states or [] if x != "International"]
    bits = (["in " + (" %s " % joiner).join(us)] if us else []) + (["outside the US"] if len(us) < len(states or []) else [])
    return (" " + (" %s " % joiner).join(bits)) if bits else ""


def _listing_say(category, total, states):
    noun = LISTING_NOUN.get(category, "vendors")
    where = (" in " + " and ".join(states)) if states and "International" not in states else (
        " outside the US" if states else "")
    return "We list %d %s%s; pricing for %s is still being added." % (int(total or 0), noun, where, noun)


def _market_row(bench, types):
    """The one benchmark line a P/E search result carries (FULL only): the requested type's row, else the
    headline (Wedding Day for photography)."""
    if not bench or not bench.get("available"):
        return None
    b = None
    for t in types or []:
        b = xano.pe_bucket_for(bench, t)
        if b and b.get("bucket") == t:
            break
    b = b or bench.get("headline")
    return dict(b, state=bench.get("state")) if b else None


def _states_of(profile):
    loc = profile.get("Wedding_Location_Updated") or []
    loc = [loc] if isinstance(loc, str) else loc
    return [s for s in loc if s and s not in ("Not Sure",)][:2]


# ---------------------------------------------------------------- figure check (2026-10-13)
# Every dollar figure a reply shows must be one the model was GIVEN this request (tool results, the context,
# the conversation so far) or a simple derivation of the couple's own budget - not one it computed or blended.
# 1437's chat quoted "$205" and "$146" as the Connecticut food average 5 minutes apart. A reply with an
# unsupported figure is bounced back to the model once with the list; a second miss is shown but logged.

_DOLLARS = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?([kK]\b)?")
_NUMBERS = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?")
MIN_CHECKED = 20       # figures under $20 (a $5 fee, a $10 add-on) aren't worth a bounce


def dollar_figures(text):
    out = []
    for m in _DOLLARS.finditer(text or ""):
        v = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        out.append((m.group(0).strip(), v * 1000 if m.group(3) else v))
    return out


def numbers_in(text):
    return {float(a.replace(",", "") + (b or "")) for a, b in _NUMBERS.findall(text or "")}


def _close(v, allowed):
    rounded = v >= 100 and v % 100 == 0           # "about $39,900", "$38K": rounded mentions get more room
    tol = 0.04 if rounded else 0.02
    return any(abs(v - a) <= tol * a for a in allowed if a > 0)


def unsupported_figures(text, allowed):
    return [s for s, v in dollar_figures(text) if v >= MIN_CHECKED and not _close(v, allowed)]


GUIDE_LOW, GUIDE_HIGH = 0.40, 0.50     # venue + food and drink as a share of the whole wedding budget
_PG_POINTS = (75, 125, 200)             # table 63 all_in_pg_N guest counts


def _pg_at(metrics, guests, q):
    """All-in cost per guest at the couple's count: linear between table 63's 75 / 125 / 200-guest points,
    flat outside them."""
    pts = [(n, (metrics.get("all_in_pg_%d" % n) or {}).get(q)) for n in _PG_POINTS]
    pts = [(n, v) for n, v in pts if isinstance(v, (int, float))]
    if not pts:
        return None
    if guests <= pts[0][0]:
        return pts[0][1]
    for (n0, v0), (n1, v1) in zip(pts, pts[1:]):
        if guests <= n1:
            return v0 + (v1 - v0) * (guests - n0) / float(n1 - n0)
    return pts[-1][1]


def _r100(n):
    return int(round(n / 100.0)) * 100


def budget_check(bench, guests, budget):
    """"How much should we budget?" answered in CODE (2026-10-13 replay of user 1437: one run gave no number,
    the other multiplied $180-210 x 160 itself and called 48-56% of the budget "well above" a 40-50% guide).
    Typical venue + food and drink for THIS guest count in this state, its share of the couple's budget, a
    verdict, and the whole-wedding budget that typical venue implies. None without a guest count."""
    m = (bench or {}).get("metrics") or {}
    if not guests or not m.get("all_in_pg_200"):
        return None
    q = {k: _pg_at(m, guests, k) for k in ("p25", "median", "p75")}
    if q["median"] is None:
        return None
    tot = {k: _r100(v * guests) for k, v in q.items() if v is not None}
    if config.budget_share_on():     # only the typical venue-plus-food figures: no implied whole-wedding budget, no 40-50% share or verdict
        return {"guests": guests, "scope": m["all_in_pg_200"].get("scope"), "n_spaces": m["all_in_pg_200"].get("n_spaces"),
                "typical_venue_and_food_total": tot["median"], "per_guest": int(round(q["median"])),
                "middle_half_range": [tot.get("p25"), tot.get("p75")], "note": "Before tax and gratuity."}
    out = {"guests": guests, "scope": m["all_in_pg_200"].get("scope"), "n_spaces": m["all_in_pg_200"].get("n_spaces"),
           "typical_venue_and_food_total": tot["median"], "per_guest": int(round(q["median"])),
           "middle_half_range": [tot.get("p25"), tot.get("p75")],
           "whole_wedding_budget_for_a_typical_venue": [_r100(tot["median"] / GUIDE_HIGH),
                                                        _r100(tot["median"] / GUIDE_LOW)],
           "note": "Before tax and gratuity. The whole-wedding range assumes venue plus food and drink is 40-50% of it."}
    if budget:
        share = 100.0 * tot["median"] / budget
        out["share_of_their_budget_pct"] = int(round(share))
        out["guideline_for_their_budget"] = [_r100(budget * GUIDE_LOW), _r100(budget * GUIDE_HIGH)]
        out["verdict"] = ("below the 40-50% guideline, so their budget has room" if share < 40 else
                          "within the 40-50% guideline" if share <= 50 else
                          "a little above the 40-50% guideline, so it's a stretch" if share <= 60 else
                          "well above the 40-50% guideline")
    return out


def derived_numbers(guests, budget, totals=()):
    """Figures a reply may state without a tool: shares of the couple's own budget, per guest, and the
    difference between two computed totals (e.g. what the cheapest Saturday saves)."""
    out = set()
    if budget:
        for share in (0.4, 0.45, 0.5):
            out.add(budget * share)
            if guests:
                out.add(budget * share / guests)
        if guests:
            out.add(budget / guests)
    t = sorted(set(totals))
    out |= {b - a for i, a in enumerate(t) for b in t[i + 1:]}
    return out


MAX_PICKS = 3      # cards shown per answer (owner 2026-11-01: a 4th card sat alone under a row of 3)
MORE_STEP = 3      # "Show 3 more" (beta feedback 2026-10-06): the button reveals this many per press
# 2026-10-14: 6 -> 9. 37 of 114 real messages (11 of 21 users, Oct 3-14) asked for more; chats 42 and 64 pressed
# the button twice and then typed "more" because the pool was empty.
MORE_MAX = 9


def trim_picks(cards, pool):
    """At most MAX_PICKS cards per answer (owner 2026-11-01: the grid is 3 wide, so a 4th pick sat alone under
    the others). The model is told 3; when it still sends more, the extras are cut here and put at the FRONT of
    the "Show 3 more" pool, so they are the first cards that button reveals (their model reason is dropped, as
    for every more-card). Returns (cards, pool, n_trimmed)."""
    if len(cards) <= MAX_PICKS:
        return cards, list(pool), 0
    cut = [c.get("vendor_id") for c in cards[MAX_PICKS:]]
    return cards[:MAX_PICKS], cut + [v for v in pool if v not in cut], len(cut)


def more_cards(searched, seen, cards, prior):
    """Next-best venues for the "Show 3 more" button: the rest of THIS request's search results, in search
    order, minus everything presented now or earlier in the chat (no repeats). Same searches as the picks,
    so they keep the couple's criteria - asking the model for "more" drifted (a 30-40 guest romantic
    search ended at a zoo and a fairground). No model call, no question spent. Only whole groups of 3:
    fewer than 3 new matches -> no button. Rule 1 holds: every id came from a search in this request.
    `searched` is the PRIMARY search's results only (see run): 2026-10-09 chat 42 asked for New York City, the
    model also ran a state-wide search, and "Show 3 more" served Arrow Park and Sleepy Hollow from it."""
    skip = {c.get("vendor_id") for c in cards} | set(prior or ())
    out = [dict(seen[v], reason="") for v in searched if v not in skip and v in seen][:MORE_MAX]
    return out[:len(out) // MORE_STEP * MORE_STEP]


# ---------------------------------------------------------------- sticky search filters (2026-10-14)
# Real chats Oct 3-14: 10 replies / 4 users broke a constraint the couple had stated. Chat 33 said "venue fee
# less than $11,000"; three turns later "more options" was searched without the cap and showed the Ritz-Carlton
# Lake Tahoe at $12,000. The prompt already said "keep their criteria" - so the filters are now carried in CODE:
# each answer stores the filters of its main search (xano.parse_message_row "filters"), and the next search_venues
# call in the chat inherits any hard filter it leaves empty, unless the model names it in `relax` because the
# couple changed or dropped it.

STICKY = ("guests", "max_venue_fee", "max_food_per_person", "city", "radius_miles")
# Tools that are about venues (for the per-answer category log); the photographer / entertainment / listings tools
# carry their category as an argument.
VENUE_TOOLS = frozenset(("search_venues", "venue_pricing", "venue_details", "estimate_cost", "compare_venues",
                         "saved_venues"))
NEAR_MILES = 25         # default radius around a town the couple named


def merge_filters(args, active, relax=()):
    """search_venues arguments + the chat's active filters -> the filters to search with. A value the model
    passes always wins (the couple changed it); an empty one inherits the active value unless relaxed. New
    states the model passes drop the inherited city (a city belongs to its state)."""
    active = active or {}
    relax = {str(r).strip().lower() for r in (relax or ())}
    out = dict(args)
    if not out.get("states") and active.get("states"):
        out["states"] = list(active["states"])
    same_states = sorted(out.get("states") or []) == sorted(active.get("states") or [])
    for k in STICKY:
        if out.get(k) or k in relax or not active.get(k):
            continue
        if k in ("city", "radius_miles") and not same_states:
            continue
        if k == "radius_miles" and (out.get("city") or "") != (active.get("city") or ""):
            continue    # a new town starts at the default radius
        out[k] = active[k]
    return out


# NYC boroughs by ZIP (addresses say "New York, NY 10019" or "Brooklyn, NY 11225", never "Manhattan"; a keyword
# search for "Manhattan" only found streets named Manhattan Ave in Brooklyn - chat 42).
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
_CITY_ZIPS = {
    "manhattan": ("100", "101", "102"), "bronx": ("104",), "the bronx": ("104",), "staten island": ("103",),
    "brooklyn": ("112",), "queens": ("110", "111", "113", "114", "116"),
}
for _k in ("new york city", "nyc", "new york, ny", "the city"):
    _CITY_ZIPS[_k] = ("100", "101", "102", "103", "104", "110", "111", "112", "113", "114", "116")


def _norm_city(city):
    return re.sub(r"\s+", " ", (city or "").strip().lower())


def in_city(address, city):
    """True if a venue address is in the couple's city / area. NYC and its boroughs go by ZIP; anything else by
    the city name appearing in the address ("San Diego", "Napa", "Austin")."""
    c = _norm_city(city)
    if not c:
        return True
    a = (address or "").lower()
    if c in _CITY_ZIPS:
        z = _ZIP.findall(address or "")
        return bool(z) and z[-1][:3] in _CITY_ZIPS[c]
    return c in a


def _k(n):
    n = int(n)
    return "$%dK" % round(n / 1000.0) if n >= 10000 else "$" + format(n, ",")


def why_lines(cards, priced=True):
    """One code-written line per card saying how it differs from the others in the same batch (2026-10-14:
    "not great at differentiating"; "Show 3 more" cards had no reason at all). Rental position, capacity,
    venue type / pricing model. priced=False (no plan): no price words - capacity, type and location only."""
    rents = {i: (c.get("venue_fee_range") or [None])[0] for i, c in enumerate(cards)}
    rents = {i: r for i, r in rents.items() if isinstance(r, (int, float)) and r > 0}
    caps = {i: c.get("max_capacity_seated") for i, c in enumerate(cards)
            if isinstance(c.get("max_capacity_seated"), (int, float)) and c["max_capacity_seated"] > 0}
    lo = min(rents, key=rents.get) if priced and len(rents) > 1 else None
    hi_cap = max(caps, key=caps.get) if len(caps) > 1 else None
    lo_cap = min(caps, key=caps.get) if len(caps) > 1 else None
    out = []
    for i, c in enumerate(cards):
        bits = []
        if priced and i in rents:
            bits.append(("lowest rental here, " if i == lo else "") + _k(rents[i]) + " rental")
        elif priced and c.get("estimate_label"):
            bits.append(str(c["estimate_label"]))
        if i == hi_cap:
            bits.append("the largest here, seats %d" % caps[i])
        elif i == lo_cap:
            bits.append("the most intimate here, seats %d" % caps[i])
        elif i in caps:
            bits.append("seats %d" % caps[i])
        vt = c.get("venue_type")
        vt = ", ".join(vt[:1]) if isinstance(vt, list) else vt
        if vt and str(vt).lower() not in ("not sure", "none", ""):
            bits.append(str(vt))
        place = ((c.get("address") or "").split(",")[-2:-1] or [""])[0].strip()
        if place and not any(ch.isdigit() for ch in place):
            bits.append(place)
        out.append("; ".join(bits[:3]))
    return out


def more_text(cards, filters=None, priced=True):
    """The "Show 3 more" reply (was the fixed "Here are 3 more from the same search." on 29 replies): which
    search they come from and the one card that stands out, from the cards' own data. No model call."""
    f = filters or {}
    scope = []
    if f.get("city"):
        scope.append(str(f["city"]))
    elif f.get("states"):
        scope.append(" and ".join(f["states"][:2]))
    if f.get("guests"):
        scope.append("%s guests" % f["guests"])
    if priced and f.get("max_venue_fee"):
        scope.append("rental under %s" % _k(f["max_venue_fee"]))
    head = "%d more from the same search%s, none shown before." % (len(cards), (" (" + ", ".join(scope) + ")") if scope else "")
    rents = [(c.get("venue_fee_range") or [None])[0] for c in cards]
    priced_rents = [(r, c) for r, c in zip(rents, cards) if isinstance(r, (int, float)) and r > 0]
    if priced and len(priced_rents) > 1:
        r, c = min(priced_rents, key=lambda x: x[0])
        return head + " %s has the lowest rental of these (%s)." % (c.get("name"), _k(r))
    caps = [(c.get("max_capacity_seated"), c) for c in cards if isinstance(c.get("max_capacity_seated"), (int, float))
            and c["max_capacity_seated"] > 0]
    if len(caps) > 1:
        n, c = min(caps, key=lambda x: x[0])
        return head + " %s is the most intimate (seats %d)." % (c.get("name"), n)
    return head


# ---------------------------------------------------------------- repeats (2026-10-14)
# 10 replies / 7 users re-showed venues already shown, sometimes as "new" (chat 64 Fonthill Castle, chat 33 The
# Harper OC, chat 29 SF Zoo for "Cheaper options"). The prompt rule was not enough, so: search results leave out
# what this chat showed (and Saved venues unless the couple asked about them), and present_recommendations bounces
# a repeat the couple didn't ask for once.

# The couple pointing back at earlier picks or their Saved list - re-showing those is the answer, not a repeat.
REFERS_BACK = re.compile(r"compare|saved|liked|favou?rite|my list|break ?down|itemi[sz]e|which of|those|these|"
                         r"\bthem\b|again|earlier|first one|top pick|you showed|you mentioned|realistic|"
                         r"venues? i like|the one", re.I)
SAVED_ASK = re.compile(r"saved|liked|favou?rite|my list|hearted|venues? i like", re.I)
NEW_CLAIM = re.compile(r"\bnew\b|haven'?t (?:seen|been shown)|not seen|fresh (?:picks|options)", re.I)
_NAME_STOP = {"the", "and", "venue", "venues", "hotel", "house", "club", "estate", "mansion", "gardens", "garden",
              "weddings", "wedding", "events", "event", "center", "centre", "inn", "farm", "farms", "winery", "park",
              "resort", "lodge", "hall", "manor", "castle", "country", "restaurant", "museum", "spa"}


def named_in(text, name):
    """True if the couple's message names this vendor (a distinctive word of its name, e.g. 'Fonthill')."""
    words = [w for w in re.findall(r"[a-z]+", (name or "").lower()) if len(w) > 3 and w not in _NAME_STOP]
    low = (text or "").lower()
    return any(re.search(r"\b%s\b" % re.escape(w), low) for w in words)


# The opening's user message (app.OPENING_ASK) starts with this - how the agent knows it is writing the first message.
OPENING_PREFIX = "Recommend 3 venues for us based on our profile"


def named_fully(text, name):
    """Stricter than named_in: the couple typed (nearly) the whole name - every distinctive word of a 1-2 word name,
    all but one of a longer one, and always at least 2 when the name has 2+. "venues in Dallas" does not name Tower
    Club Dallas; "Tell me about Tower Club Dallas" does."""
    words = [w for w in re.findall(r"[a-z]+", (name or "").lower()) if len(w) > 3 and w not in _NAME_STOP]
    if not words:
        return False
    low = (text or "").lower()
    hit = sum(1 for w in words if re.search(r"\b%s\b" % re.escape(w), low))
    need = len(words) if len(words) <= 2 else len(words) - 1
    return hit >= need


def _state_text(st):
    return (", ".join(st) if isinstance(st, list) else str(st or "")).strip()


_TELL_ME = re.compile(r"(?i)^tell me about (.+?)(?:,? and whether it fits my wedding)?\s*[.?!]*$")


def _note_unmatched(timing, keyword, last_user, results, named_elsewhere):
    """REC_PHOTO_FIRST: record a vendor NAME the couple typed that this search could not match - the structural signal for
    "We don't have X" (QA 2026-11-26: the model's wording varies too much to read it from the text alone). Any category.
    Only the words the couple typed (photo_first.couple_typed), and only when no result - nor a close name found elsewhere - may be it."""
    import photo_first   # lazy: only with the switch on
    name = photo_first.couple_typed(keyword, last_user)
    if not name:
        return
    if named_elsewhere and named_elsewhere.get("status") == "found":
        return
    names = [v.get("name") for v in results or [] if isinstance(v, dict)]
    names += list((named_elsewhere or {}).get("names") or [])
    if photo_first.holds_name(name, names):
        return
    timing.setdefault("unmatched_names", []).append(name[:80])


def unmatched_name(timing, text, last_user, cards):
    """REC_PHOTO_FIRST: the vendor the couple named that this answer does not show, or ''. The search's own mark first
    (_note_unmatched); else the answer's words saying we don't have / can't find a vendor (photo_first.not_listed) -
    which also covers a search run without the name (a type / style search after "does the Ritz-Carlton fit?") - and
    then only when the couple typed that name themselves. Never when a card shown may be it."""
    import photo_first   # lazy: photo_first is only needed with the switch on
    shown = [c.get("name") for c in cards or [] if isinstance(c, dict)]
    for n in reversed((timing or {}).get("unmatched_names") or []):
        if not photo_first.holds_name(n, shown):
            return n
    return photo_first.typed_not_listed(text, last_user, shown)


def find_by_name(token, keyword, last_user="", states=()):
    """REC_LOOKUP_V3: a venue the model searched by name, looked up in EVERY state (lookup.find: typos, joined words).
    {"status": "found", "venue"} | {"status": "close", "names"} | None. A style, a place or a need is never looked up, and
    a venue is only "found" when it holds every word of the name (lookup.holds_all). Any failure -> None."""
    if lookup._place(keyword) or lookup._descriptive_only(keyword) or lookup.non_venue_name(keyword) \
            or len(lookup.norm(keyword)) < 4:
        return None
    words = lookup.norm(keyword).split()
    q = {"name": keyword, "location": "", "alt_name": "", "alt_location": "", "cue": True, "words": len(words),
         "category": "", "v2": config.NAME_MATCH_V2, "dym": True, "v3": True, "strict": True}
    try:
        res = lookup.certain(q, lookup.resolve(q, lookup.find(q, lambda term: xano.name_search(term, token)), list(states or [])))
        res = lookup.did_you_mean(q, res, list(states or []))
    except Exception as e:
        print("find_by_name:", repr(e)[:160])
        return None
    ms = res.get("matches") or []
    # Stated only when the couple's own message IS the venue's name (2+ words), or the vendor-page question about it. Towns and
    # styles arrive here as keywords too ("Brentwood", "Cape May", "city hall"): those are only ever asked about.
    said = (_TELL_ME.match(" ".join(str(last_user or "").split())) or [None, ""])[1]
    whole = lookup.key(said) or (lookup.key(last_user) if len(lookup.tokens(last_user)) >= 2 else "")
    if res.get("status") in ("found", "best") and ms and whole and whole == lookup.key(ms[0].get("name")):
        return {"status": "found", "venue": {k: v for k, v in ms[0].items() if k != "google_name"}}
    if res.get("status") in ("found", "best", "choices", "dym") and ms:
        return {"status": "close", "names": ["%s (%s)" % (m.get("name"), _state_text(m.get("state"))) for m in ms[:3]]}
    return None


PEAK_CAVEAT = re.compile(r"peak[- ]season saturday|peak saturday|peak-saturday|saturday evening", re.I)
OPEN_PDF = re.compile(r"\bopen\b[^.]{0,80}\bpdf\b", re.I)


def strip_repeat_caveat(text):
    """Drop sentences carrying the peak-Saturday caveat (it was in 60 of 107 real replies; the prompt said
    "once per conversation"). Used only when an earlier reply in this chat already said it. Breakdown lines
    ("• ...") are left alone."""
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text or "")
    kept = [p for p in parts if p.lstrip().startswith("•") or not PEAK_CAVEAT.search(p)]
    return " ".join(kept).strip() if kept else (text or "")


MESSAGE_FIRST_RULE = ("ANSWER ORDER (streaming): when you call present_recommendations, write the `message` argument FIRST, "
                      "before vendor_ids, reasons, chips and sources, so the couple starts reading it while the rest is written.")


def partial_message(buf):
    """The `message` string inside a partially streamed JSON tool input (present_recommendations), decoded as far
    as it has been written: "" until the key's opening quote has arrived; JSON escapes decoded; an escape cut
    mid-way is left out until it completes. Pure."""
    m = re.search(r'"message"\s*:\s*"', buf or "")
    if not m:
        return ""
    i, n, out = m.end(), len(buf), []
    while i < n:
        c = buf[i]
        if c == '"':
            break
        if c == "\\":
            if i + 1 >= n:
                break
            e = buf[i + 1]
            if e == "u":
                if i + 6 > n:
                    break
                try:
                    out.append(chr(int(buf[i + 2:i + 6], 16)))
                except ValueError:
                    pass
                i += 6
                continue
            out.append({"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f"}.get(e, e))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _drain_stream(stream, prog):
    """Read one streamed model turn (REC_STREAM_TEXT, 2026-10-31): publish the answer text as it is being written -
    the `message` argument of present_recommendations, or plain text when the model answers in prose - through
    prog.text, then return the finished message (the same object a non-streamed call returns). Tool arguments
    other than that message (vendor ids, reasons, chips, search filters) are never published."""
    buf, plain, last, in_present = "", "", "", False
    for ev in stream:
        et = getattr(ev, "type", "")
        if et == "content_block_start":
            blk = getattr(ev, "content_block", None)
            in_present = getattr(blk, "type", "") == "tool_use" and getattr(blk, "name", "") == "present_recommendations"
            buf = ""
            continue
        if et != "content_block_delta":
            continue
        d = getattr(ev, "delta", None)
        kind = getattr(d, "type", "")
        if in_present and kind == "input_json_delta":
            buf += getattr(d, "partial_json", "") or ""
            txt = partial_message(buf)
        elif kind == "text_delta" and not in_present:
            plain += getattr(d, "text", "") or ""
            txt = plain
        else:
            continue
        if txt and txt != last:
            last = txt
            prog.text(txt)
    return stream.get_final_message()


SOURCES_RULES = (
    "VENUE QUESTIONS BEYOND PRICE + SOURCES (owner 2026-11-07 - overrides anything above that keeps you to pricing): "
    "couples may ask anything about a venue - vibe, setting, spaces, ceremony options, rain plan, catering or alcohol "
    "rules, accessibility, parking, lodging, distance. Answer from venue_details first (its PDF facts, about/vibes and "
    "Google reviews). If any part of what they asked is not in that data and you have the web_search tool, you MUST "
    "search the web for it before answering (query: the venue name + city + the topic, e.g. \"Kohl Mansion Burlingame "
    "wedding rain plan\"; prefer the venue's own website; at most 2 searches) - only then may you say a source "
    "doesn't have it. NEVER state a venue fact you did not get from a tool in this conversation - "
    "no guessing, no general knowledge about a specific venue. If no source has it, say so in one plain line and that "
    "the venue can confirm it. Pass every source you used in present_recommendations sources, using the labels "
    "venue_details gives (\"<venue> pricing PDF on Tulle (year)\", \"Google reviews of <venue>\") and, for a web "
    "fact, the page title plus the EXACT url web_search returned. Don't paste URLs into the message itself.")


def _collect_web(message, found):
    """url -> title of every web_search result in this model turn (server tool results)."""
    for b in getattr(message, "content", None) or []:
        if getattr(b, "type", "") != "web_search_tool_result":
            continue
        content = getattr(b, "content", None)
        if not isinstance(content, list):          # an error object, not results
            continue
        for r in content:
            url = getattr(r, "url", None) or (r.get("url") if isinstance(r, dict) else None)
            if url:
                found[_norm_url(url)] = getattr(r, "title", None) or (r.get("title") if isinstance(r, dict) else "") or url


def _norm_url(u):
    u = str(u or "").strip()
    u = re.sub(r"#.*$", "", u)
    return u.rstrip("/").lower()


def _verified_sources(sources, web_found, usage=None):
    """Keep sources with a label; a URL must be one web_search returned this request (anti-hallucination, 2026-11-07).
    An unverified URL drops that source and is counted in usage["dropped_sources"]."""
    out, dropped = [], []
    for s in sources or []:
        if not isinstance(s, dict):
            continue
        label = str(s.get("label") or "").strip()[:140]
        url = str(s.get("url") or "").strip()
        if url:
            if _norm_url(url) not in web_found:
                dropped.append(url[:200])
                continue
            out.append({"label": label or web_found[_norm_url(url)][:140], "url": url, "kind": "web"})
        elif label:
            out.append({"label": label, "kind": "tulle"})
    if usage is not None:
        usage["dropped_sources"] = dropped
    seen, uniq = set(), []
    for s in out:
        k = (s.get("url") or s["label"]).lower()
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    return uniq[:6]


ROUTER_SYSTEM = (
    "You route one turn of a wedding venue planner chat. Read the couple's LATEST message in the context of the chat "
    "and decide whether answering it needs a NEW venue search. If it does - a new place, style, size, price, "
    "\"more\" / \"cheaper\" / \"different\" venues, a venue they name that is not already in the chat (search "
    "with keyword = that name), or a first search - call search_venues once with the arguments "
    "the planner should use (keep the chat's active filters unless the couple changed them; follow the tool's own "
    "mapping rules). If the message is about venues already shown, a cost or budget question, a photographer or other "
    "vendor, or anything that is not a venue search, do NOT call a tool: reply with the single word NO_SEARCH.")


def _routed_search(tool_list, context, messages):
    """ROUTER_MODEL picks the first search_venues call for a follow-up (config.REFINE_ROUTER, 2026-11-07). Runs the
    same tool the model would have (free mode's wrapper for a couple with no plan) with the router's arguments and
    returns (messages_to_append, venues_found, info). ([], 0, info) = no search: the model works as before."""
    tool = next((t for t in tool_list if (getattr(t, "name", None) or getattr(t, "__name__", None)) == "search_venues"),
                None)
    info = {"searched": False, "ms": 0, "cost_usd": 0.0}
    if tool is None:
        return [], 0, info
    t0 = time.time()
    rm = [dict(m) for m in messages][-8:]
    if rm and rm[0]["role"] != "user":
        rm = rm[1:]
    rm[0] = {"role": "user", "content": context + "\n\n" + str(rm[0]["content"])}
    r = claude_client().messages.create(
        model=config.ROUTER_MODEL, max_tokens=1024, system=ROUTER_SYSTEM, tools=[tool.to_dict()],
        tool_choice={"type": "auto"}, messages=rm,
        thinking={"type": "disabled"}, output_config={"effort": "low"})
    p = config.PRICES.get(config.ROUTER_MODEL) or config.PRICES["claude-haiku-5-5"]
    info["cost_usd"] = round(((r.usage.input_tokens or 0) * p["in"] + (r.usage.output_tokens or 0) * p["out"]) / 1e6, 6)
    call = next((b for b in r.content if b.type == "tool_use" and b.name == "search_venues"), None)
    info["ms"] = int((time.time() - t0) * 1000)
    if call is None:
        return [], 0, info
    fn = getattr(tool, "func", None) or tool
    args = dict(call.input or {})
    out = fn(**args)
    info["searched"] = True
    info["ms"] = int((time.time() - t0) * 1000)
    try:
        n = len(json.loads(out).get("venues") or [])
    except Exception:
        n = 0
    if not n:
        return [], 0, info
    return ([{"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_router_1", "name": "search_venues",
                                                 "input": args}]},
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_router_1", "content": out}]}],
            n, info)


def run(token, user, paid, messages, profile_override=None, memory_notes=None, on_note=None, user_context="",
        detail="full", prior_vendor_ids=(), preferences="", active_filters=None, progress=None, search_log=None,
        profile_questions=None, known_area="", profile_extra=None, price_question=False, presearch=None,
        route=False, trial_plan=""):
    """messages: prior turns as [{"role": "user"|"assistant", "content": str}, ...], last one the user's.
    memory_notes: durable notes saved in earlier conversations (rec_memory).
    on_note(text): called when the model saves a new durable note.
    detail: "full" (Forever) or "light" (everyone else - fit, not figures; see _light_pricing), or "free"
        (no active plan, 2026-10-14: no price of any kind - see free_mode.py; implies light).
    prior_vendor_ids: venues earlier turns of this chat showed as cards (server-stored, so trusted).
    active_filters: the filters of the chat's latest search (stored with that answer) - inherited by search_venues
        (merge_filters) so a stated location, city, guest count or price cap holds until the couple changes it.
    progress: a progress.Tracker (request_id sent, 2026-10-25) - friendly labels as the stages run, and Stop: it is
        checked before every model call and before every tool call (and between search and pricing inside
        search_venues); once set, no further model or tool call runs and the result is {"stopped": True, ...}.
        None = no labels, never stops (exactly as before).
    search_log: a railway_search.SearchLog (2026-10-26); None = one for this user's arm (railway_search.arm). Its
        summary is usage["search"] (engine / fallback / ms of the ep119-path venue searches).
    profile_questions: the thin-profile questions the page shows under this answer (profile_questions.py,
        2026-10-26) - the model is told not to ask its own closing question, and an asked "area" replaces the
        STATE ONLY instruction.
    known_area: an area the couple chose ("Dallas, Texas") - the STATE ONLY instruction is skipped.
    profile_extra: profile fields from their saved answers, used only where the profile is empty
        (e.g. {"Wedding_Guest_Count": 150} from a tapped "100-150 guests").
    price_question: the couple's latest message asks for price figures and they are not on Forever
        (upsell.py) - the model is told to answer on fit plus one Forever line, never to refuse.
    presearch: an opening (2026-11-01): run the first search_venues call here, from the profile (+ these extra filters
        from the couple's preference answers, prefs.search_filters), and hand it to the model as a finished tool
        call. None = the model searches itself (every refine, and REC_PRESEARCH=0).
    route: a follow-up question (2026-11-07): with config.REFINE_ROUTER, ROUTER_MODEL picks the first search_venues
        call from the couple's words and the chat, it runs here, and the model gets it as a finished tool call.
    Returns (result_dict, usage_dict)."""
    prog = progress or progress_mod.NULL
    slog = search_log if search_log is not None else railway_search.SearchLog(railway_search.arm((user or {}).get("id")))
    free = detail == "free"
    light = detail in ("light", "free")
    seen = {}            # vendor_id -> card data, filled by search_venues in THIS request
    seen_again_ok = set()   # already-seen venues a search handed back because nothing new matched (no repeat bounce)
    flags = {"returning_shortlist": False}   # item 5a: a returning couple's opening may present saved venues
    extra = {}           # vendor_id -> card data for "Show 3 more" ONLY: search results past the 8 the model sees
    searched = _OrderedAppend()   # vendor_ids search_venues returned in THIS request, in search order
    searches = _OrderedAppend()   # one per search_venues call: {"filters": effective filters, "ids": its results in order}
    prior = set(prior_vendor_ids or ())   # shown earlier in this chat: may be presented again (looked up)
    active = dict(active_filters or {})
    last_user = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    last_user = last_user if isinstance(last_user, str) else ""
    asked_back = bool(REFERS_BACK.search(last_user))
    prior_text = " ".join(m["content"] for m in messages[:-1]
                          if m.get("role") == "assistant" and isinstance(m.get("content"), str))
    said_peak = bool(PEAK_CAVEAT.search(prior_text))
    said_pdf = bool(OPEN_PDF.search(prior_text))
    final = {}
    web_found = {}       # url -> title of every web_search result this request (only these may be cited, 2026-11-07)
    saved_cards_holder = {}
    # profile_override: eval runs only - real requests always use the verified user row.
    profile = profile_override if profile_override is not None else xano.profile_of(user)
    profile = dict(profile, **{k: v for k, v in (profile_extra or {}).items() if v and not profile.get(k)})
    pq_ids = {q.get("id") for q in profile_questions or ()}
    pool = ThreadPoolExecutor(max_workers=8)
    # Background pricing of "Show 3 more" candidates (2026-10-17): its own workers, so it never queues in front
    # of a tool call the model is waiting on.
    defer_pool = ThreadPoolExecutor(max_workers=PRICE_WAVE)
    deferred = _OrderedAppend()   # one per search_venues call with candidates still being priced
    # REC_EAGER_STREAM: the answer's arguments stream token by token (only on a turn that streams to the page).
    _present_deco = (beta_tool(eager_input_streaming=True)
                     if ((config.EAGER_STREAM or full_answers.first_words_for(user)) and config.STREAM_TEXT and progress is not None and detail != "free")
                     else beta_tool)
    par_on = bool(config.PARALLEL_TOOLS and detail != "free")
    tool_pool = ThreadPoolExecutor(max_workers=6) if par_on else None
    par_futs = {}        # (tool name, input) -> futures of calls started together for the current turn (par_on only)
    bodies = {}          # tool name -> the timed body of that tool (par_on only)
    # Per-tool timing for rec_server_request (2026-10-17): ms per tool name, plus search vs pricing inside
    # search_venues.
    timing = {"search_ms": 0, "pricing_ms": 0, "searches": 0, "priced": 0, "tools": {}, "categories": {}, "calls": []}

    def _pkey(name, inp):
        return (name, json.dumps(inp, sort_keys=True, default=str))

    def _prerun_parallel(message):
        """REC_PARALLEL_TOOLS: this turn asked for several read-only tools: start them all now, side by side. The runner
        then calls each tool in order as before and gets the finished result (timed() above), so nothing else changes."""
        blocks = [b for b in message.content if b.type == "tool_use" and b.name in PARALLEL_SAFE and b.name in bodies]
        if len(blocks) < 2:
            return

        def run_one(i, b):
            _TAG.idx = i
            return bodies[b.name](**(b.input or {}))
        for i, b in enumerate(blocks):
            par_futs.setdefault(_pkey(b.name, b.input or {}), []).append(tool_pool.submit(run_one, i, b))

    def _settle_parallel():
        for lst, uniq in ((searched, True), (searches, False), (deferred, False)):
            lst.settle(uniq)

    batch = {"pricing": 0}   # pricing lookups (one venue each) the current model turn asked for, for the label

    def timed(f):
        @functools.wraps(f)
        def body(*a, **k):
            # Stop checkpoint + progress label (2026-10-25). A stopped request runs no tool at all: Stopped becomes
            # an error tool result inside the runner, and the loop below breaks before the next model call.
            prog.check()
            if f.__name__ in progress_mod.PRICING_TOOLS:
                prog.set(progress_mod.pricing_label(batch["pricing"]))
            else:
                prog.set(progress_mod.TOOL_LABELS.get(f.__name__))
            t = time.time()
            # Which vendor category this call touched (owner 2026-11-01: 'paid users are supposed to be using all
            # vendor categories' - measurable only if every answer says what it searched).
            cat = str(k.get("category") or "").strip().lower() if k.get("category") else ""
            if not cat and f.__name__ in VENUE_TOOLS:
                cat = "venue"
            if cat:
                timing["categories"][cat] = timing["categories"].get(cat, 0) + 1
            timing["calls"].append(f.__name__)
            try:
                return f(*a, **k)
            finally:
                timing["tools"][f.__name__] = timing["tools"].get(f.__name__, 0) + int((time.time() - t) * 1000)
        bodies[f.__name__] = body

        @functools.wraps(f)
        def w(*a, **k):
            if par_futs:   # started together with its siblings by _prerun_parallel: take that result
                q = par_futs.get(_pkey(f.__name__, k))
                if q:
                    return q.pop(0).result()
            return body(*a, **k)
        return w

    try:
        guests = int(profile.get("Wedding_Guest_Count") or 0)
    except (TypeError, ValueError):
        guests = 0
    try:
        budget = int(profile.get("Wedding_Budget") or 0)
    except (TypeError, ValueError):
        budget = 0

    stated_g = stated_b = stated_carry = 0
    share_on = config.budget_share_on()    # REC_BUDGET_SHARE and REC_STATED_GUESTS
    if config.STATED_GUESTS:
        # The couple's own words beat the saved profile for this answer; with none, the count the chat already carries
        # (the last search's filters) stays in force. The profile sheet's refresh message means the profile is now right.
        stated_g = stated_guest_count(last_user)
        stated_b = 0 if share_on else stated_total_budget(last_user)   # share on: the MODEL reads the amount (search_venues budget_amount)
        if free_mode._REFRESH_MSG.search(last_user or ""):
            active.pop("guests", None)
            active.pop("stated_budget", None)
        if (not stated_b and not light and active.get("stated_budget") and not share_on
                and (active.get("stated_budget_kind") or "venue_food_drink") == "venue_food_drink"):     # a kind written by the budget-share flag: only the all-in kind is an all-in cap
            try:
                stated_b = int(active["stated_budget"])   # carried from the turn that stated it ("Show more")
            except (TypeError, ValueError):
                pass
        profile_guests = guests
        if config.GUESTS_TO_TOOLS:   # REC_GUESTS_TO_TOOLS: the count the couple STATED (this turn, else carried), for the quick tools
            if free_mode._REFRESH_MSG.search(last_user or ""):
                active.pop("stated_guests", None)
            stated_carry = stated_g or _clean_guests(active.get("stated_guests"))
        if stated_g:
            guests = stated_g
        elif active.get("guests"):
            try:
                guests = int(active["guests"])
            except (TypeError, ValueError):
                pass
        if stated_b and not light:
            budget = stated_b
    # The budget the couple stated, as the model passed it (amount + what it covers). Carried across turns as that same pair,
    # so a whole-wedding amount is halved once, whenever it is used.
    bud = {"amount": 0, "kind": ""}
    bare_n = budget_share.bare_number(last_user) if share_on and not light else 0     # "we're working with 40, 90 guests": what is the 40?
    said = [m["content"] for m in messages if m.get("role") == "user" and isinstance(m.get("content"), str)]
    said_before = said[:-1]
    if share_on and not light:
        # a figure an earlier turn wrongly stored from ONE category (florals...) is not a budget: forget it
        if active.get("stated_budget") and budget_share.tie_of(active["stated_budget"], "", said_before)[0] == "category":
            if not (budget_share.whole_wedding_cue(last_user) and not budget_share.figure_ties(last_user)):
                active.pop("stated_budget", None)
                active.pop("stated_budget_kind", None)
        bud = {"amount": active.get("stated_budget") or 0, "kind": active.get("stated_budget_kind") or ""}
    gst = {"n": guests}   # the guest count cards and totals are priced at; search_venues sets it to the count it searched
    guests_default = guests
    # Budget fit (config.FREE_BUDGET_FIT, 2026-11-18): a couple without full figures asking whether venues fit a number
    # ("Anything under $10,000?") - each venue the search returns gets a verdict word worked out HERE from its pricing.
    bfit = None
    trial = bool(free_trial.current())     # read here: tool calls may run on threads that do not carry it
    no_prices = trial and light            # a trial account without price access: no bands, no streamed draft
    bands = config.LIGHT_PRICE_BANDS and not no_prices
    if config.FREE_BUDGET_FIT and light and not trial:
        _tgt = free_mode.budget_target(last_user, budget)
        if _tgt and budget_share.tie_of(_tgt, last_user)[0] == "category":
            _tgt = budget      # "fits my budget if we spend $30k on florals": judge against their own budget
        if _tgt:
            bfit = {"target": _tgt, "basis": free_mode.budget_basis(last_user)}

    def budget_fit_of(v):
        """VERDICTS key for one card, or None. all_in basis: the all-in estimate for their guests; with none, only a
        rental that is ALREADY over their number says anything ("over_budget") - a rental under it proves nothing."""
        if not bfit:
            return None
        rental = (v.get("venue_fee_range") or [None])[0]
        if bfit["basis"] == "rental":
            return free_mode.budget_verdict(rental, bfit["target"])
        tot = v.get("estimate_total")
        if isinstance(tot, (int, float)) and tot > 0:
            return free_mode.budget_verdict(tot, bfit["target"])
        vd = free_mode.budget_verdict(rental, bfit["target"])
        return vd if vd == "over_budget" else None

    def shape(p):
        g = gst["n"]
        return _light_pricing(p, g) if light else _compact_pricing(p, g, budget)

    def card(v, p, g=None):
        return _with_rental(v, p, gst["n"] if g is None else g, budget)

    pricing_cache = {}   # vendor_id -> raw pricing payload, fetched once per request
    # Cross-request cache (xano.cached_venue_pricing, 2026-10-26): keyed by vendor + endpoint + ep230 entitlement.
    pricing_stats = xano.PricingStats()
    prefetch_stats = xano.CacheStats()   # benchmark + saved-card cache hits / misses this request (2026-10-27)

    def fetch_pricing(vid):
        # trial_plan "report": the pricing cache keys on an older $50 rule, so this account reads it uncached
        return xano.cached_venue_pricing(token, vid, paid and not light,
                                         user=None if trial_plan == "report" else user, stats=pricing_stats)

    def kept_id(vid):
        """A vendor shown in an earlier answer may have been merged since: the kept vendor's id (one cached card read).
        Vendors from this request's own searches are used as they are."""
        if vid in seen or vid not in prior:
            return vid
        try:
            return (xano.cached_vendor_card(vid, prefetch_stats) or {}).get("vendor_id") or vid
        except Exception:
            return vid

    def raw_pricing_or_none(vid):
        if vid in pricing_cache:
            return pricing_cache[vid]
        try:
            pricing_cache[vid] = fetch_pricing(vid)
        except Exception:
            pricing_cache[vid] = None
        return pricing_cache[vid]

    def pricing_or_none(vid):
        p = raw_pricing_or_none(vid)
        return shape(p) if p else None

    full_on = bool(full_answers.SHAPE.get())     # REC_FULL_ANSWERS: this answer is read out in the model's own words
    evidence = []        # every tool result this request, for the figure check
    guard = {"bounced": False, "unsupported": []}

    def _ev(obj):
        out = json.dumps(obj)
        if full_on:
            out = full_answers.reword(out)
        evidence.append(out)
        return out

    def _given_figures(answer=""):
        """REC_FULL_ANSWERS: every number this turn's answer may put a dollar sign on (tool results, context, the chat, and
        plain arithmetic on them: per guest x guests, a total against the budget, two rates the answer quotes, added, x guests)."""
        blobs = evidence + [context] + [m.get("content") for m in messages if isinstance(m.get("content"), str)]
        allowed = set()
        for blob in list(blobs):
            allowed |= numbers_in(blob)
        totals = [n for blob in evidence for n in numbers_in(" ".join(
            re.findall(r'"total_(?:before_tax_and_gratuity|with_tax)": (\d+)', blob)))]
        allowed |= derived_numbers(guests, budget, totals)
        per_head = {v for blob in blobs for _, v in dollar_figures(blob) if 20 <= v < 1000}
        per_head |= {float(n) for blob in evidence for n in re.findall(r'"per_guest": (\d+)', blob)}
        allowed |= {v * guests for v in per_head if guests}
        if budget:
            allowed |= {abs(budget - t) for t in totals}
        quoted = {v for _, v in dollar_figures(answer) if v < 1000 and v in allowed}
        allowed |= {v * guests for v in quoted if guests}
        allowed |= {(a + b) * guests for a in quoted for b in quoted if a != b and guests}
        return allowed

    facts_out = full_answers.SOURCES.get()
    if facts_out is not None:
        facts_out["evidence"] = evidence
        facts_out["figures"] = _given_figures

    def _search_venues(states: list[str], guests: int = 0, max_venue_fee: int = 0,
                       max_food_per_person: int = 0, venue_types: list[str] = None,
                       vibes: list[str] = None, pricing_models: list[str] = None,
                       keyword: str = "", sort_by: str = "popular_desc", outdoor_ceremony: bool = False,
                       city: str = "", radius_miles: int = 0, relax: list[str] = None,
                       budget_amount: int = 0, budget_covers: str = "") -> str:
        """Search Tulle's venues (only ones with real pricing PDFs). Each result includes its pricing
        summary (rental fee, food and drink, ceremony, service charge, guest minimum, state comparison).
        Venues already shown in this chat, and the couple's Saved venues (unless they asked about those), are
        left out automatically (already_shown_left_out). The chat's ACTIVE FILTERS (guests, city, price caps)
        apply automatically to any of those you leave empty; `filters_used` shows what was searched.

        Args:
            city: optional town or city the couple named or wants to stay near, e.g. "Flower Mound", "San
                Diego", "Napa", "Manhattan", "Brooklyn": venues within radius_miles of it, nearest first, each
                with distance_miles (NYC areas: addresses there). Use it whenever they name a place - keyword
                does not filter by location. For a region, pass its main town ("Hill Country" -> "Fredericksburg",
                "Hudson Valley" -> "Kingston") with a bigger radius_miles.
            radius_miles: how far from the city (default 25, max 100). "Within an hour" ~ 50.
            relax: names of active filters to DROP because the couple changed or removed them, any of
                "guests", "max_venue_fee", "max_food_per_person", "city", "radius_miles". Only when they said so.
            states: US states or 'International', e.g. ["New York"]. Use the couple's location if unsure.
            guests: the party size. Venues must seat at least this many, and venues whose guest minimum is
                above it are left out (0 = any) - so for a small wedding or elopement pass the real count.
            max_venue_fee: max rental fee in dollars (0 = any).
            max_food_per_person: max food and drink per guest in dollars (0 = any).
            venue_types: optional, EXACT values only (any of = OR): "Dedicated Event Venue", "Hotel / Resort",
                "Estate / Mansion", "Barn / Ranch", "Restaurant / Bar", "Country Club / Private Club",
                "Winery / Brewery / Distillery", "Museum / Gallery", "Civic / Public", "Garden / Botanical Garden",
                "Performing Arts Venue", "Religious", "University / College", "Zoo / Aquarium". Map the couple's words: rustic/barn/farm -> "Barn / Ranch";
                mansion/estate -> "Estate / Mansion"; vineyard -> "Winery / Brewery / Distillery".
            vibes: optional style attributes, EXACT values only (any of = OR): "Scenic / Nature Views",
                "Natural Light / Large Windows", "Historic Architecture", "Ballroom", "Tall / Vaulted Ceilings",
                "Waterfront", "Tented", "Rooftop / Skyline Views", "Industrial / Warehouse", "Greenhouse".
                garden/gardens/botanical -> venue_types "Garden / Botanical Garden"; nature/natural/scenic/woods/
                forest/mountains/greenery -> "Scenic / Nature Views" (a couple asking for "gardens and nature" gets
                BOTH, and the answer says those are the filters used);
                beach/lake/river -> "Waterfront"; city views -> "Rooftop / Skyline Views"; loft -> "Industrial / Warehouse".
                glasshouse/glass house/conservatory/atrium/glass walls -> "Greenhouse"; lots of windows/light-filled ->
                "Natural Light / Large Windows"; architectural/historic/grand building -> "Historic Architecture";
                upscale/elegant/luxury/black-tie -> "Ballroom" plus "Historic Architecture" (any of).
            pricing_models: optional: "All-Inclusive" (outside catering NOT allowed), "Semi-Inclusive" (some
                rentals included, outside catering allowed), "Raw Space" (empty space only, no tables or chairs; rare).
                Bring their own caterer / outside catering -> ["Raw Space", "Semi-Inclusive"], never "Raw Space" alone.
            outdoor_ceremony: true = only venues whose PDF lists an outdoor ceremony space (garden, lawn,
                terrace, courtyard...). Use it when the couple wants an outdoor ceremony.
            keyword: optional free text - a city or a venue name. Prefer the tag filters above for styles.
            sort_by: popular_desc (default), recent_desc, capacity_asc or capacity_desc.
        """
        bres = None
        if share_on and not light:
            # REC_BUDGET_SHARE: the model read what the amount means; the code does the arithmetic (budget_share.resolve)
            bres = budget_share.resolve(budget_amount, budget_covers, bud["amount"], bud["kind"], last_user,
                                        profile=_profile_budget(profile), history=said_before)
            bud["ask"] = bres["ask"] if bres["kind"] == "unclear" else ""     # the reply must end with this one question (enforced in run)
            if bres["amount"] and bres["source"] != "profile":      # the profile's number is never stored as "stated"
                bud.update(amount=bres["amount"], kind=bres["kind"])
            if bres["venue_fee_limit"]:
                max_venue_fee = bres["venue_fee_limit"]
        if share_on and keyword and budget_share.is_venue_type_only(keyword, lookup.PLACE_WORDS):
            # "semi-inclusive" is a KIND of venue (Venue_Offering), not a venue's name: filter on it, never keyword-search it
            pricing_models = list(dict.fromkeys(list(pricing_models or []) + budget_share.type_models(keyword)))
            keyword = ""
        # Small-wedding fit (2026-10-04, a 6-guest $10k elopement got 50-guest-minimum and $9,000-food-minimum
        # venues): ep119 can't filter on minimums, so over-fetch and drop venues whose KNOWN minimum doesn't fit.
        # A 0 / missing minimum means "none or not known" and is kept - never treat missing as "no minimum".
        food_cap = budget // 2 if budget > 0 and not trial else 0      # venue + food is ~40-50% of the total budget
        share_cap = bres["cap"] if bres else 0
        if share_cap:       # REC_BUDGET_SHARE: a food minimum over the whole venue + food share cannot fit
            food_cap = share_cap
        if stated_g:   # REC_STATED_GUESTS: the count in the couple's message beats what the model passed
            guests = stated_g
        eff = merge_filters({"states": [s for s in (states or []) if s], "guests": int(guests or 0),
                             "max_venue_fee": int(max_venue_fee or 0),
                             "max_food_per_person": int(max_food_per_person or 0),
                             "city": (city or "").strip(), "radius_miles": int(radius_miles or 0)},
                            active, relax)
        if trial:      # no price cap either: which venues drop out would place their prices
            eff = dict(eff, max_venue_fee=0, max_food_per_person=0)
        states, guests = eff["states"], eff["guests"]
        max_venue_fee, max_food_per_person, city = eff["max_venue_fee"], eff["max_food_per_person"], eff["city"]
        if config.STATED_GUESTS:
            gst["n"] = guests or guests_default   # cards are priced at the count that was searched
        max_total = stated_b if (config.STATED_GUESTS and stated_b and not light) else 0
        if share_cap:
            max_total = share_cap
        prog.set(progress_mod.search_label(states or _states_of(profile), city))
        q = dict(states=states, guests=guests, max_venue_fee=max_venue_fee, max_food_per_person=max_food_per_person,
                 venue_types=venue_types, vibes=vibes, pricing_models=pricing_models, keyword=keyword,
                 sort_by=sort_by, outdoor_ceremony=outdoor_ceremony)
        # Already shown in this chat, or on the Saved list the couple didn't ask about: left out so "more" and
        # "cheaper" bring venues they haven't seen. A venue the keyword or the couple's message names stays.
        hide = set(prior) | (set() if SAVED_ASK.search(last_user) else set(saved_ids))
        t_search = time.time()
        # A town the couple named -> every venue within radius_miles of it, nearest first (2026-10-21 chat 247).
        # NYC areas keep the ZIP match below; a place that won't geocode (a region, a typo, a Xano or geocoder
        # blip) falls back to matching the name in the address.
        radius = max(5, min(int(eff.get("radius_miles") or NEAR_MILES), 100))
        near = None
        if city and _norm_city(city) not in _CITY_ZIPS and states != ["International"]:
            try:
                near = xano.geocode_city(city, states)
            except Exception:
                near = None
        if near:
            try:
                r = xano.venues_near(near[0], near[1], radius, guests=guests, max_venue_fee=max_venue_fee,
                                     max_food_per_person=max_food_per_person, venue_types=venue_types,
                                     vibes=vibes, pricing_models=pricing_models, keyword=keyword,
                                     outdoor_ceremony=outdoor_ceremony)
                venues = r["venues"]
            except Exception:
                near = None
        if near:
            pass
        elif city or hide:
            # Read the top 60 results. ep119 has no city filter, so a city keeps only the addresses in it; and
            # hiding shown venues from one 16-result page left 0-1 new ones on the 4th "more" (2026-10-14 replay
            # of chat 33: "you've now seen every venue" - untrue).
            # 2026-10-17: ONE page of 60 instead of pages 1-3 of 20 in parallel. Measured on fresh cache keys
            # (6 states): identical venues in identical order, 2.9-4.8s vs 5.9-11.6s - the three parallel
            # pages collided in Xano, and pages 2-3 take ep119's id-list path. A failure retries once at 20.
            try:
                r = xano.search_venues(token, page_size=SEARCH_POOL, search_log=slog, **q)
            except Exception:
                r = xano.search_venues(token, page_size=20, search_log=slog, **q)
            dedup = {}
            for v in r["venues"]:
                dedup.setdefault(v.get("vendor_id"), v)
            venues = [v for v in dedup.values() if in_city(v.get("address"), city)]
        else:
            r = xano.search_venues(token, page_size=16, search_log=slog, **q)
            venues = r["venues"]
        kw = (keyword or "").lower().strip()
        # A venue the couple NAMED must not be hidden by style filters or caps (2026-11-01 chat 926: 'Bear brook nj'
        # with the 'Natural Light / Large Windows' vibe and All-Inclusive active -> one Bear Brook Valley row lacks
        # the tag, the other is semi-inclusive -> "no venues listed"). When the keyword matches no result's name,
        # search once more with the keyword and the states only; a hit is shown first and never dropped for a
        # minimum, and the model is told which filters it is outside of.
        named_ids, relaxed_for_name = set(), []
        in_name = lambda v: kw and kw in (v.get("name") or "").lower()
        if kw and not any(in_name(v) for v in venues):
            relaxed_for_name = [k for k, val in (("venue_types", venue_types), ("vibes", vibes),
                                                 ("pricing_models", pricing_models), ("outdoor_ceremony", outdoor_ceremony),
                                                 ("city", city), ("guests", guests), ("max_venue_fee", max_venue_fee),
                                                 ("max_food_per_person", max_food_per_person)) if val]
            if relaxed_for_name:
                try:
                    r2 = xano.search_venues(token, states=states, page_size=16, search_log=slog, keyword=keyword,
                                            sort_by=sort_by)
                    hits = [v for v in r2["venues"] if in_name(v)]
                except Exception:
                    hits = []
                if hits:
                    named_ids = {v["vendor_id"] for v in hits if v.get("vendor_id")}
                    venues = hits + [v for v in venues if v.get("vendor_id") not in named_ids]
                else:
                    relaxed_for_name = []
        named_elsewhere = None
        if (config.LOOKUP_ALL_STATES or config.LOOKUP_V3) and kw and not any(in_name(v) for v in venues):
            named_elsewhere = find_by_name(token, keyword, last_user, states)
            if named_elsewhere and named_elsewhere["status"] == "found":
                hit = named_elsewhere["venue"]
                named_ids.add(hit["vendor_id"])
                venues = [hit] + [v for v in venues if v.get("vendor_id") != hit["vendor_id"]]
        if config.PHOTO_FIRST:   # the couple named a venue and no venue of that name came back (photo_first.unmatched)
            _note_unmatched(timing, keyword, last_user, venues, named_elsewhere)
        if config.VENUE_LOG and kw and not (lookup._place(kw) or lookup._descriptive_only(kw)
                                             or lookup.non_venue_name(kw)):
            # The venue log (2026-11-18): the model looked a venue up by name - what it searched and what came back.
            timing.setdefault("venue_keywords", []).append({
                "keyword": keyword[:120], "state": ", ".join(s for s in (states or []) if s)[:40], "city": city or "",
                "results": [{"vendor_id": v.get("vendor_id"), "name": v.get("name"), "state": v.get("state")}
                            for v in venues[:10] if v.get("vendor_id")]})
        timing["search_ms"] += int((time.time() - t_search) * 1000)
        timing["searches"] += 1
        keep = lambda v: (v.get("vendor_id") not in hide or (kw and kw in (v.get("name") or "").lower())
                          or named_in(last_user, v.get("name")))
        n_before = len(venues)
        hidden_matches = [v for v in venues if not keep(v)]
        venues = [v for v in venues if keep(v)]
        n_hidden = n_before - len(venues)
        removed = {"food_minimum_over_half_budget": 0, "guest_minimum_over_party": 0, "rental_over_cap": 0,
                   "food_per_guest_over_cap": 0}
        if max_total:
            removed["total_over_stated_budget"] = 0
        # A venue the couple NAMED is never dropped for a minimum or a cap - it is shown, and the model says it's a
        # stretch (planner log 11-05: "Tell me about Tower Club Dallas and whether it fits my wedding" -> "I held it
        # back because its food and drink minimum is more than half of your budget", no card; same for American
        # Swedish Historical Museum and Cedar Lakes Estate). The couple asked about THAT venue.
        asked_for = lambda v: (v.get("vendor_id") in named_ids or (kw and kw in (v.get("name") or "").lower())
                               or named_fully(last_user, v.get("name")))
        if food_cap:
            kept = [v for v in venues if asked_for(v) or not (v.get("food_minimum") or 0) > food_cap]
            removed["food_minimum_over_half_budget"] = len(venues) - len(kept)
            venues = kept
        # Pricing is one ep230 call per venue (8 in parallel). With a guest count or a price cap every venue has
        # to be priced before it can be shown: up to PRICED_MAX, covering the 8 the model sees + "Show 3 more";
        # with a guest count, venues past PRICED_MAX are dropped (their minimum is unknown), as before.
        # 2026-10-17: priced in waves of 8 until the model's 8 are filled; the rest of the PRICED_MAX window only
        # feeds "Show 3 more", so it is priced in the background while the model writes and filtered the same
        # way in _finish_deferred (same cards, same order as pricing all 24 up front).
        t_price = time.time()
        filtering = bool(guests or max_venue_fee or max_food_per_person or max_total)
        window = venues[:PRICED_MAX] if filtering else venues[:PRICED_PER_SEARCH]
        tail = ([] if guests else venues[len(window):])     # kept unpriced, as before
        pairs, i, over_total = [], 0, []
        while i < len(window) and (len(pairs) < SHOWN_MIN or not filtering):
            wave = window[i:i + PRICE_WAVE] if filtering else window
            prog.check()   # Stop between the search and each pricing wave (2026-10-25)
            prog.set(progress_mod.pricing_label(len(wave)))
            raws = list(pool.map(raw_pricing_or_none, [v["vendor_id"] for v in wave]))
            i += len(wave)
            for v, p in zip(wave, raws):
                why = None if asked_for(v) else _misfit(p, gst["n"] if max_total else guests, max_venue_fee,
                                                        max_food_per_person, max_total)
                if why:
                    removed[why] += 1
                    if why == "total_over_stated_budget":
                        over_total.append((estimate.compute(p.get("cost_inputs"), gst["n"])["total_before_tax_and_gratuity"], v, p))
                else:
                    pairs.append((v, p))
        if max_total and len(pairs) < 3 and over_total:
            # Fewer than 3 would be left: keep the closest ones, marked over_stated_budget (never hide pricing)
            for _tot, v, p in sorted(over_total, key=lambda x: x[0])[:3 - len(pairs)]:
                pairs.append((v, p))
                removed["total_over_stated_budget"] -= 1
        timing["pricing_ms"] += int((time.time() - t_price) * 1000)
        timing["priced"] += i
        later = window[i:]              # filtering only: priced in the background, filtered at the end
        later_f = [(v, defer_pool.submit(raw_pricing_or_none, v["vendor_id"])) for v in later]
        if not filtering:
            pairs += [(v, None) for v in tail]
            tail = []
        # The model sees the top 8; the rest only feed "Show 3 more" (2026-10-07: capping the whole pool at
        # 8 left at most 5 after the picks - often under 3 once shown venues were removed, so no button).
        rest = [card(v, p) for v, p in pairs[SHOWN_MAX:]]
        pairs = pairs[:SHOWN_MAX]
        venues = [v for v, _ in pairs]
        prices = [shape(p) if p else None for _, p in pairs]
        out = []
        for i, v in enumerate(venues):
            v = card(v, pairs[i][1])
            vd = budget_fit_of(v)
            if vd:
                v = dict(v, budget_fit=vd)
            if light:
                v = _light_card(v, bands)
            if v.get("vendor_id"):
                seen[v["vendor_id"]] = v
                if v["vendor_id"] not in searched:
                    searched.append(v["vendor_id"])
            row = {k: v.get(k) for k in ("vendor_id", "name", "state", "address", "venue_type",
                                         "max_capacity_seated", "venue_fee_range", "description",
                                         "distance_miles", "price_band") if k in v}
            if share_on and not light and v.get("food_minimum_note"):
                row["food_minimum_note"] = v["food_minimum_note"]   # say it once for this venue, in these words
            if not light and not any(row.get("venue_fee_range") or []):
                # never read a 0 placeholder as "$0". Not for LIGHT (2026-11-07): its cards carry no rental at all,
                # and every LIGHT venue was being described to the model as "rental not in this venue's PDF".
                # price_hidden (2026-12-31): just paid, the search answer still came without prices. Locked, not missing.
                row["venue_fee_range"] = PRICE_HELD if v.get("price_hidden") else "rental not in this venue's PDF"
            if i < len(prices) and prices[i]:
                row["pricing"] = prices[i]
            if share_on and not light and not (v.get("estimate_total") or ((row.get("pricing") or {}).get("estimate") or {}).get("total_before_tax_and_gratuity")):
                row["total_not_known"] = ("No all-in total is known for this venue: its venue_fee_range is the RENTAL FEE ONLY, "
                                          "not a total. Never compare it with the couple's budget or the set-aside figure as if it "
                                          "were a total; say the total is not known and give the rental fee as the rental fee.")
            if v.get("budget_fit"):
                row["budget_fit"] = v["budget_fit"]   # REC_FREE_BUDGET_FIT: a verdict word, never a figure
            if max_total and (v.get("estimate_total") or 0) > max_total:   # a venue the couple named, shown anyway
                row["over_stated_budget"] = ("its all-in estimate for %s guests is over the $%s the couple stated: "
                                             "say so plainly, never present it as fitting" % (v.get("estimate_guests"), format(max_total, ",")))
                if share_cap:
                    row["over_stated_budget"] = ("its all-in estimate for %s guests is $%s, above the $%s set aside for venue, food and drink "
                                                 "and rentals: say what it costs and what would bring it in; never call the budget too low"
                                                 % (v.get("estimate_guests"), format(int(v.get("estimate_total") or 0), ","), format(max_total, ",")))
            out.append(row)
        if share_on and not light:
            # the rows come nearest-first, NOT cheapest-first: say which is lowest, computed from the figures, so the model never guesses
            _tot = []
            for _r in out:
                _t = (seen.get(_r.get("vendor_id")) or {}).get("estimate_total") or (((_r.get("pricing") or {}).get("estimate") or {}).get("total_before_tax_and_gratuity"))
                _tot.append(_t if isinstance(_t, (int, float)) and _t > 0 else None)
            _order = sorted(i for i, t in enumerate(_tot) if t)
            _order.sort(key=lambda i: _tot[i])
            for _rank, i in enumerate(_order, 1):
                out[i]["estimate_rank_low_to_high"] = _rank
            if len(_order) > 1:
                out[_order[0]]["lowest_estimate_of_these"] = True
        for v in rest:                      # after the top 8, so "Show 3 more" keeps search order
            if v.get("vendor_id") and v["vendor_id"] not in seen:
                extra[v["vendor_id"]] = _light_card(v, bands) if light else v
                if v["vendor_id"] not in searched:
                    searched.append(v["vendor_id"])
        ids = [v["vendor_id"] for v in out if v.get("vendor_id")] + [v["vendor_id"] for v in rest if v.get("vendor_id")]
        entry = {"filters": {k: val for k, val in dict(eff, venue_types=venue_types or [], vibes=vibes or [],
                                                       pricing_models=pricing_models or [],
                                                       outdoor_ceremony=bool(outdoor_ceremony)).items()
                             if val not in (None, "", 0, [], False)},
                 "ids": ids}
        from_profile = bool(bres and bres["source"] == "profile")
        if max_total and not from_profile:
            entry["filters"]["stated_budget"] = max_total   # carried to the chat's next turns
        elif from_profile and bud["amount"] and bud["kind"]:
            entry["filters"].update(stated_budget=bud["amount"], stated_budget_kind=bud["kind"])
        if bres and not from_profile and bres["kind"] in ("whole_wedding", "venue_food_drink", "venue_fee_only", "unclear") and bres["amount"]:
            # carry what the couple STATED and what it covers (not the limit worked out from it): halved once, whenever used
            entry["filters"]["stated_budget"] = bres["amount"]
            entry["filters"]["stated_budget_kind"] = bres["kind"]
        if stated_carry and stated_carry == int(eff.get("guests") or 0):   # only while the search IS at the stated count
            entry["filters"]["stated_guests"] = stated_carry
        searches.append(entry)
        if later_f or tail:   # "Show 3 more" candidates still being priced: filtered + appended in _finish_deferred
            deferred.append({"entry": entry, "later": later_f, "tail": tail,
                             "limits": (guests, max_venue_fee, max_food_per_person), "gcard": gst["n"],
                             "max_total": max_total})
        res = {"total_matches": r["total_matches"], "venues": out}
        if share_on and not light and any(x.get("lowest_estimate_of_these") for x in out):
            res["price_order_note"] = ("the rows are NOT in price order: estimate_rank_low_to_high (1 = lowest estimate) says which is lowest; "
                                       "use it for any 'lowest', 'cheapest' or 'highest' wording, and say it as a plain fact")
        if bres and bres["kind"]:
            if share_cap:     # what the budget CAN get, and what would open more - never "impossible"
                _over = sum(1 for x in out if x.get("over_stated_budget"))
                _fit = len(out) - _over
                res["budget_share"] = {"covers": bres["kind"], "amount_stated": bres["amount"], "searched_against": share_cap,
                                       "fit_within_it": _fit, "over_it": _over,
                                       "left_out_over_it": removed.get("total_over_stated_budget", 0),
                                       "say_this": " ".join(x for x in (bres["line"], bres["note"]) if x),
                                       "amount_from": bres["source"], "if_few": budget_share.levers_note(_fit, _over)}
            elif bres["kind"] == "venue_fee_only":
                res["budget_share"] = {"covers": bres["kind"], "amount_stated": bres["amount"], "applied_as": "venue-fee limit",
                                       "amount_from": bres["source"], "say_this": " ".join(x for x in (bres["line"], bres["note"]) if x)}
            else:       # unclear: no limit was applied
                res["budget_share"] = {"covers": "unclear", "amount_stated": bres["amount"], "limit_applied": False,
                                       "ask": bres["ask"], "instruction": "No price limit was applied. Ask this ONE short question "
                                       "(offer the three answers as chips), and show picks on location and capacity alone until they answer."}
        if config.CORE_V2:      # the ONE next step the data can answer, chosen here, worded by the model (core_v2.search_steps)
            steps = core_v2.search_steps([{"name": x.get("name"), "estimate_total": (seen.get(x.get("vendor_id")) or {}).get("estimate_total")}
                                          for x in out], detail, int(eff.get("guests") or 0), budget, core_v2.chips_in_messages(messages),
                                      area_missing=bool(states and states != ["International"] and not (active or {}).get("city") and not city))
            res["next_steps"] = steps
            flags["core_steps"] = steps
        if city:   # ep119's total is the whole state's (candidates still being priced count as matches)
            res["total_matches"] = len(out) + len(rest) + len(later_f) + len(tail)
            if near:
                res["city_note"] = ("venues within %d miles of %s, nearest first (distance_miles on each)"
                                    % (radius, near[2]))
                if not out and radius < 100:
                    res["city_note"] += (". None fit within %d miles: search again with a bigger radius_miles "
                                         "(e.g. %d) before saying we have nothing nearby" % (radius, min(100, radius * 2)))
            else:
                res["city_note"] = "only venues whose address is in %s, from the top 60 results for %s" % (
                    city, " and ".join(states) or "all states")
        if relaxed_for_name:
            res["named_venue_outside_filters"] = {"keyword": keyword, "filters_it_does_not_meet": relaxed_for_name,
                                                 "note": "shown first because the couple named it; say which of their "
                                                         "filters it falls outside of"}
        if named_elsewhere and named_elsewhere["status"] == "found":
            res["named_venue_found_by_name"] = {
                "name": named_elsewhere["venue"].get("name"), "state": _state_text(named_elsewhere["venue"].get("state")),
                "note": "the venue they named. Tulle HAS it: show its card and say where it is if that is not where "
                        "they're planning. Never say it is not in Tulle"}
        elif named_elsewhere:
            res["close_names"] = {"names": named_elsewhere["names"],
                                  "note": "Tulle has no venue under exactly that name; ask if they meant one of these"}
        if n_hidden:
            res["already_shown_left_out"] = n_hidden
        # Nothing new left (2026-11-07): the planner log had 17 answers with ZERO cards, most of them "every barn
        # near Glendale Heights is one you've already seen" - true, and a dead end. Give the model the best 3 it
        # already showed back as cards it may present (flagged, never called new); present_recommendations lets
        # these through without the repeat bounce.
        if not out and hidden_matches:
            back = []
            for v in hidden_matches[:3]:
                c = card(v, None)
                c = _light_card(c, bands) if light else c
                if c.get("vendor_id"):
                    seen[c["vendor_id"]] = c
                    seen_again_ok.add(c["vendor_id"])
                    back.append({"vendor_id": c["vendor_id"], "name": c.get("name"), "state": c.get("state")})
            if back:
                res["already_seen_matches"] = back
                res["already_seen_note"] = ("no NEW venue matches; these are the best matches they've already seen - "
                                            "show them as cards, say plainly they've seen them, and suggest the one "
                                            "filter to relax for new options")
        if food_cap and any(v.get("price_hidden") for v, _ in pairs):
            res["minimums_not_checked"] = ("This account does not see these venues' food and drink minimums, so they were not "
                                           "compared with the couple's budget. Never say one of them fits the budget.")
        if any(removed.values()):
            res["left_out_for_minimums"] = {k: v for k, v in removed.items() if v}
        if r.get("matches_by_state") and not city:
            res["matches_by_state"] = r["matches_by_state"]
        used = {k: val for k, val in eff.items() if val not in (None, "", 0, [])}
        if light:   # no figures for a non-member's model, not even a carried price cap
            used = {k: val for k, val in used.items() if k not in ("max_venue_fee", "max_food_per_person")}
        res["filters_used"] = used
        return _ev(res)

    # The tool the model sees. With the feature off it is exactly the pre-existing signature and doc (no budget inputs).
    _SV_DOC = _search_venues.__doc__
    _SV_BUDGET_DOC = ("    budget_amount: the dollar amount the couple is working to NOW for the wedding (0 = none stated). Not money\n"
                      "        already spent or set aside for other things; their latest statement wins; for a range pass the top of it\n"
                      "        and say so. Do not pass a guest count, a per-person price or a photographer budget. \"12k\" is 12000. \"All in\", \"total\",\n"
                      "        \"everything\", \"overall\" or \"our wedding budget\" mean whole_wedding.\n"
                      "    budget_covers: what budget_amount covers: whole_wedding (everything), venue_fee_only, venue_food_drink\n"
                      "        (venue plus food and drink), or unclear when you cannot tell. The code applies it: whole_wedding searches\n"
                      "        about half of it for venue, food and drink and rentals; venue_fee_only becomes the venue-fee limit; unclear\n"
                      "        applies no limit and returns one question to ask. When the meaning changes, relax max_venue_fee.\n")
    if share_on:
        def search_venues(states: list[str], guests: int = 0, max_venue_fee: int = 0,
                          max_food_per_person: int = 0, venue_types: list[str] = None,
                          vibes: list[str] = None, pricing_models: list[str] = None,
                          keyword: str = "", sort_by: str = "popular_desc", outdoor_ceremony: bool = False,
                          city: str = "", radius_miles: int = 0, relax: list[str] = None,
                          budget_amount: int = 0, budget_covers: str = "") -> str:
            return _search_venues(states, guests, max_venue_fee, max_food_per_person, venue_types, vibes, pricing_models,
                                  keyword, sort_by, outdoor_ceremony, city, radius_miles, relax, budget_amount, budget_covers)
        search_venues.__doc__ = _SV_DOC.rstrip() + "\n" + _SV_BUDGET_DOC
    else:
        def search_venues(states: list[str], guests: int = 0, max_venue_fee: int = 0,
                          max_food_per_person: int = 0, venue_types: list[str] = None,
                          vibes: list[str] = None, pricing_models: list[str] = None,
                          keyword: str = "", sort_by: str = "popular_desc", outdoor_ceremony: bool = False,
                          city: str = "", radius_miles: int = 0, relax: list[str] = None) -> str:
            return _search_venues(states, guests, max_venue_fee, max_food_per_person, venue_types, vibes, pricing_models,
                                  keyword, sort_by, outdoor_ceremony, city, radius_miles, relax)
        search_venues.__doc__ = _SV_DOC
    search_venues = beta_tool(timed(search_venues))

    def bench_or_none(category, state):
        try:
            return xano.pe_benchmarks(category, state)
        except Exception:
            return None

    @beta_tool
    @timed
    def search_photographers_entertainment(category: str, states: list[str], max_price: int = 0,
                                           types: list[str] = None, offers: list[str] = None,
                                           hour_bands: list[str] = None, keyword: str = "",
                                           sort_by: str = "popular_desc") -> str:
        """Search Tulle's photographers or entertainers (only ones with real pricing PDFs). Each result has
        its matching packages (name, price, hours, type, team, included, add-ons), price range, and how its
        cheapest package compares with the state's market rate.

        Args:
            category: "Photography" or "Entertainment".
            states: US states or 'International', e.g. ["New York"]. Use the couple's location if unsure.
            max_price: max PACKAGE price in dollars (0 = any). Only packages at or under it count.
            types: optional, EXACT values (any of = OR). Photography package types: "Wedding Day", "Engagement",
                "Elopement", "Other". Entertainment service types: "DJ", "Live Band", "Ensemble", "Solo Performer",
                "Other Entertainment". Pianist/harpist/violinist/singer -> "Solo Performer"; quartet/trio -> "Ensemble".
            offers: optional, EXACT values (any of = OR). Photography: "Second Shooter", "Engagement Session",
                "Album", "Prints", "Full Gallery Rights", "Videography", "Drone", "Rehearsal Dinner",
                "Content Creation". Entertainment: "Photo Booth", "Ceremony Sound", "Sound & Lighting Provided",
                "Monogram / Projection", "Special Effects".
            hour_bands: Photography only, coverage hours: "6 Hours or Less", "7-10 Hours", "11+ Hours".
            keyword: optional instrument or style matched against names, packages and descriptions, e.g. "piano",
                "harp", "string quartet", "jazz". Results that mention it come first (keyword_matches = how many).
            sort_by: popular_desc (default) or recent_desc.
        """
        category = "Photography" if str(category).lower().startswith("photo") else "Entertainment"
        prog.set(progress_mod.pe_label(category))
        sts = [s for s in (states or []) if s] or _states_of(profile)
        bench_f = {s: pool.submit(bench_or_none, category, s) for s in sts}
        if trial:
            max_price = 0
        r = xano.search_pe(token, category, states=sts, max_price=max_price, types=types, offers=offers,
                           hour_bands=hour_bands, keyword=keyword,
                           sort_by=sort_by if sort_by in ("popular_desc", "recent_desc") else "popular_desc",
                           page_size=14)
        benches = {s: f.result() for s, f in bench_f.items()}
        first = benches.get(sts[0]) if sts else None
        out = []
        for i, v in enumerate(r["vendors"]):
            bench = benches.get(v.get("state")) or first
            card = _pe_card(dict(v, venue_type=_pe_type_label(v)), light)
            vid = card.get("vendor_id")
            if not vid:
                continue
            if i < 8:                       # the model sees the top 8; the rest only feed "Show 3 more"
                seen[vid] = card
                out.append(_pe_row(v, bench, light))
            elif vid not in seen:
                extra[vid] = card
            if vid not in searched:
                searched.append(vid)
        searches.append({"filters": {"category": category, "states": sts},
                         "ids": [v.get("vendor_id") for v in r["vendors"] if v.get("vendor_id")]})
        res = {"category": category, "total_matches": r["total_matches"], "vendors": out}
        if not r["total_matches"] and len(sts) == 1:   # nothing in their state: offer the nearest one (2026-11-07)
            nb = neighbors.nearby_with_matches(
                sts[0], lambda st: (xano.search_pe(token, category, states=[st], page_size=1) or {}).get(
                    "total_matches"), pool)
            if nb:
                res["nearby_states_with_matches"] = nb
                res["nearby_note"] = _nearby_note(sts[0])
        if "keyword_matches" in r:
            res["keyword_matches"] = r["keyword_matches"]
        if r.get("matches_by_state"):
            res["matches_by_state"] = r["matches_by_state"]
        if not light:
            mk = [m for m in (_market_row(benches.get(s), types) for s in sts) if m]
            if mk:
                res["market"] = mk
        return _ev(res)

    @beta_tool
    @timed
    def whats_in_state(state: str = "") -> str:
        """How much Tulle holds for one state, by vendor category: venues WITH pricing PDFs, photographers and
        entertainers (real package prices), florists (prices for many of them), and the listings-only types (hair and
        makeup, caterers, planners - no prices yet). Call it whenever a venue search comes back empty or thin, or the couple asks what
        else Tulle covers where they are, so your next step points at data we actually have.

        Args:
            state: a US state, e.g. "Alaska" (empty = the couple's profile state).
        """
        st = (state or "").strip() or (_states_of(profile) or [""])[0]
        if not st:
            return _ev({"error": "no state known - ask the couple where they are marrying"})
        counts, errors = {}, []

        def venues():
            return int((xano.search_venues(token, states=[st], page_size=1, search_log=slog) or {}).get("total_matches") or 0)

        def pe(cat):
            return lambda: int((xano.search_pe(token, cat, states=[st], page_size=1) or {}).get("total_matches") or 0)

        def listing(cat):
            return lambda: int((xano.search_listings(token, cat, states=[st], page_size=1) or {}).get("total_matches") or 0)

        jobs = {"venues_with_pricing": venues, "photographers": pe("Photography"), "entertainment": pe("Entertainment"),
                "florists": listing("Flowers"), "hair_and_makeup": listing("Beauty"),
                "caterers": listing("Food and Beverage"), "planners": listing("Wedding Planner")}
        with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
            futs = {k: ex.submit(f) for k, f in jobs.items()}
            for k, f in futs.items():
                try:
                    counts[k] = f.result(timeout=8)
                except Exception as e:
                    counts[k] = None
                    errors.append("%s: %s" % (k, repr(e)[:60]))
        priced = [k for k in ("venues_with_pricing", "photographers", "entertainment") if counts.get(k)]
        listed = [k for k in ("hair_and_makeup", "caterers", "planners") if counts.get(k)]
        res = {"state": st, "counts": counts,
               "with_real_pricing": priced, "listings_only_no_prices": listed,
               **({"florists": "Tulle holds prices for many florists: search_vendors(category=\"Flowers\") says what can be "
                               "shown"} if counts.get("florists") else {}),
               "next_step": ("offer one of the priced categories as the next search" if priced or counts.get("florists") else
                             "no priced data in this state: ask for a venue they are touring or a quote (Add a quote "
                             "from a PDF), or offer the whole-wedding estimate for the state")}
        if errors:
            res["partial"] = errors
        return _ev(res)

    @beta_tool
    @timed
    def search_vendors(category: str, states: list[str], keyword: str = "", sort_by: str = "popular_desc") -> str:
        """Search Tulle's LISTINGS-ONLY vendor types: florists, hair and makeup, caterers, wedding planners. Tulle
        lists these vendors; results have name, location, kind and description. It holds pricing for many florists (the
        result's note says what you may quote) and none yet for the others. Use say_this for the honest count line.

        Args:
            category: "Flowers" (florists), "Beauty" (hair and makeup), "Food and Beverage" (caterers, food
                trucks, bar service) or "Wedding Planner" (planners, coordinators). The couple's words work too
                ("florist", "makeup artist", "catering").
            states: US states or 'International' (anywhere outside the US, e.g. Italy), e.g. ["New York"]. Use the
                couple's location if unsure.
            keyword: optional style or specialty matched against names and descriptions, e.g. "bridal", "airbrush",
                "garden roses", "vegan". Results that mention it come first (keyword_matches = how many). It does not
                filter by price.
            sort_by: popular_desc (default) or recent_desc.
        """
        cat = resolve_category(category)
        if cat in ("Photography", "Entertainment"):
            return _ev({"error": "use search_photographers_entertainment", "category": cat,
                        "note": "Photographers and entertainers have real package pricing - search them with "
                                "search_photographers_entertainment(category=\"%s\")." % cat})
        if cat == "Venue":
            return _ev({"error": "use search_venues"})
        if cat not in xano.LISTING_CATEGORIES:
            low = str(category or "").lower()
            note = next((n for k, n in UNSUPPORTED_NOTE.items() if k in low), None)
            return _ev({"supported": False, "category": category,
                        "say_this": note or ("Tulle Assistant doesn't have %s yet - Tulle's Discovery page shows the "
                                             "vendor types we do have." % (category or "that vendor type")),
                        "note": "Give that one sentence, offer venues, photographers, entertainment, florists, hair "
                                "and makeup, caterers or planners instead, and present 0 vendor_ids for this type."})
        prog.set(progress_mod.listing_label(cat))
        sts = [s for s in (states or []) if s] or _states_of(profile)
        r = xano.search_listings(token, cat, states=sts, keyword=keyword, sort_by=sort_by, page_size=14,
                                 search_log=slog)
        if config.PHOTO_FIRST:   # a florist / planner the couple named that we don't list
            _note_unmatched(timing, keyword, last_user, r.get("vendors") or [], None)
        out = []
        level = "free" if (free or no_prices) else ("light" if light else "full")
        views = [_florist_view(v.get("florist_pricing"), level) for v in r["vendors"]] if cat == "Flowers" else []
        priced = any(f and (level == "full" or set(f) - {"no_minimum"}) for f in views)   # a bare "no minimum" is no price
        withheld = cat == "Flowers" and any(v.get("price_hidden") or v.get("price_unknown") or
                                            (level == "free" and v.get("florist_pricing")) for v in r["vendors"])
        for i, v in enumerate(r["vendors"]):
            card = _listing_card(v, level)
            vid = card.get("vendor_id")
            if not vid:
                continue
            if i < 8:                       # the model sees the top 8; the rest only feed "Show 3 more"
                seen[vid] = card
                out.append(_listing_row(v, level))
            elif vid not in seen:
                extra[vid] = card
            if vid not in searched:
                searched.append(vid)
        searches.append({"filters": {"category": cat, "states": sts},
                         "ids": [v.get("vendor_id") for v in r["vendors"] if v.get("vendor_id")]})
        res = {"category": cat, "pricing_held": False, "total_matches": r["total_matches"],
               "say_this": _listing_say(cat, r["total_matches"], sts), "vendors": out,
               "note": "LISTINGS ONLY: no prices, packages, ranges or budget shares exist for %s in Tulle's data - "
                       "never state, estimate or compare one, and never call a pick affordable or economical. "
                       "Recommend on location, kind and description; the card opens the vendor's Tulle page."
                       % LISTING_NOUN[cat]}
        if not r["total_matches"] and len(sts) == 1:   # nothing in their state: offer the nearest one (2026-11-07)
            nb = neighbors.nearby_with_matches(
                sts[0], lambda st: (xano.search_listings(token, cat, states=[st], page_size=1) or {}).get(
                    "total_matches"), pool)
            if nb:
                res["nearby_states_with_matches"] = nb
                res["nearby_note"] = _nearby_note(sts[0])
        if priced:
            # Florists with pricing (2026-11-07): this replaces the listings-only note for THIS result.
            where = _florist_places(sts)
            res.update(pricing_held=True,
                       say_this="We list %d florists%s, with real pricing from their PDFs for many of them."
                                % (int(r["total_matches"] or 0), where),
                       note=("FLORISTS WITH PRICING: "
                             + ("from (starting prices per item) and min_spend are read from the florist's own pricing PDF. "
                                "tulle_estimated_total is TULLE'S ESTIMATE of a full wedding order, not a price in the PDF: "
                                "every time you quote it, call it an estimate (e.g. \"we estimate about $4,000 for a full "
                                "wedding order\"), and never say it comes from the PDF or is what they charge. tier follows "
                                "that estimate. Compare picks on these figures; for a budget, say the estimate fits it, not "
                                "that the florist does. " if level == "full" else
                                "Quote only its tier and price_band label exactly as written - no other figure. The band is "
                                "Tulle's estimate, not a price in the PDF. ")
                             + "A florist without pricing: recommend on location, kind and description. The card "
                               "opens the florist's Tulle page, where the PDF is."))
        elif withheld:
            # Never told "no prices exist" (2026-12-31) when this account's answer came without the ones we hold.
            res.update(say_this="We list %d florists%s." % (int(r["total_matches"] or 0), _florist_places(sts)),
                       note=FLORIST_LOCKED_NOTE, pricing_held="not shown to this account")
        elif cat == "Flowers":      # none of THESE has a price; "no florist prices exist" would be false (2026-12-31)
            res["say_this"] = ("We list %d florists%s." % (int(r["total_matches"]), _florist_places(sts))
                               if r["total_matches"] else "We don't list any florists%s yet." % _florist_places(sts, "or"))
            res["note"] = ("NO FLORISTS LISTED THERE: say so with say_this, and offer another state. Tulle does hold prices for "
                           "florists elsewhere: never say florist prices do not exist." if not r["total_matches"] else
                           "FLORISTS, NONE OF THESE PRICED: Tulle holds prices for many florists, but not for the ones in this "
                           "result. Say we don't have a price for these yet; never state or estimate one, and never call a pick "
                           "affordable or economical. Recommend on location, kind and description; the card opens the florist's "
                           "Tulle page.")
        if "keyword_matches" in r:
            res["keyword_matches"] = r["keyword_matches"]
        if r.get("matches_by_state"):
            res["matches_by_state"] = r["matches_by_state"]
        return _ev(res)

    @beta_tool
    @timed
    def pe_market_rates(category: str, state: str) -> str:
        """What photographers or entertainers typically cost in a state: package-price quartiles (p25 /
        median / p75, with sample sizes) overall, by package type and coverage hours (Photography) or by
        service type - DJ, Live Band, Ensemble, Solo Performer (Entertainment).

        Args:
            category: "Photography" or "Entertainment".
            state: a single state, e.g. "Texas", or "International".
        """
        category = "Photography" if str(category).lower().startswith("photo") else "Entertainment"
        return _ev(xano.pe_benchmarks(category, state))

    @beta_tool
    @timed
    def venue_pricing(vendor_id: str) -> str:
        """Full pricing breakdown for one venue from its uploaded pricing PDF. Only needed for a venue
        whose pricing was not already included in a search result.

        Args:
            vendor_id: a vendor_id returned by search_venues.
        """
        vendor_id = kept_id(vendor_id)
        p = fetch_pricing(vendor_id)
        pricing_cache[vendor_id] = p
        return _ev(dict(shape(p), headline=p.get("headline"), source_note=p.get("source_note")))

    @beta_tool
    @timed
    def saved_venues() -> str:
        """The vendors this couple saved (their Saved list), each with its pricing summary and guest
        minimum. Use it for "compare my saved venues", "which of my saved venues...", or to anchor
        recommendations to what they already like."""
        cards = saved_cards_holder.get("cards") or []
        raws = list(pool.map(raw_pricing_or_none, [c["vendor_id"] for c in cards[:PRICED_PER_SEARCH]]))
        prices = [shape(p) if p else None for p in raws]
        out = []
        for i, c in enumerate(cards):
            if i < len(raws):
                c = card(c, raws[i])
            if light:
                c = _light_card(c, bands)
            seen[c["vendor_id"]] = c
            row = {k: c.get(k) for k in ("vendor_id", "name", "state", "address", "category", "venue_type",
                                         "max_capacity_seated", "venue_fee_range") if k in c}
            if "venue_fee_range" in row and not any(row["venue_fee_range"] or []):
                row["venue_fee_range"] = "rental not in this venue's PDF"
            if i < len(prices) and prices[i]:
                row["pricing"] = prices[i]
            out.append(row)
        return _ev({"saved_count": len(cards), "saved": out})

    @beta_tool
    @timed
    def venue_details(vendor_id: str) -> str:
        """Extra facts from a venue's PDF and Google listing that the pricing summary leaves out: menu and
        bar package per guest, off-peak (cheapest Saturday) prices and which months are peak vs. cheapest,
        food-and-drink minimum type, other fees, preferred/required vendors, outdoor ceremony space, and its
        Google rating with up to 5 review texts; plus what the place is like (type, vibes, description) and the
        source label of each part. Use it when the couple asks about menus, bar, cheaper dates, reviews or fees for a
        specific venue - and for ANY question about a venue beyond price: vibe, setting, spaces, ceremony options,
        rain plan, rules, accessibility, parking, lodging.

        Args:
            vendor_id: a vendor_id returned by search_venues or saved_venues in this conversation.
        """
        if vendor_id not in seen and vendor_id not in prior:
            return _ev({"error": "unknown vendor_id - search for the venue first"})
        d = xano.venue_details(vendor_id, with_amounts=paid and not light)
        if light and d.get("google"):   # LIGHT gets no figures: drop review texts that quote prices
            d["google"]["reviews"] = [r for r in d["google"]["reviews"] if "$" not in r["text"]]
        return _ev(d)

    @beta_tool
    @timed
    def estimate_cost(vendor_id: str, guests: int = 0, off_peak: bool = False) -> str:
        """The all-in cost of one venue, itemized and computed for you - the same formula as the venue's page:
        rental + ceremony + food and drink (or its minimum, whichever is higher), plus the service charge;
        tax shown separately when the venue states it. Lines the PDF doesn't give are filled with an
        estimate and marked. Use it for every total, per-guest cost, breakdown and what-if (a different
        guest count, the cheapest Saturday) - never do this arithmetic yourself.

        Args:
            vendor_id: a vendor_id returned by search_venues or saved_venues in this conversation.
            guests: the guest count to price (0 = the couple's).
            off_peak: true = the venue's cheapest-Saturday prices from its PDF (if it lists them).
        """
        if vendor_id not in seen and vendor_id not in prior:
            return _ev({"error": "unknown vendor_id - search for the venue first"})
        vendor_id = kept_id(vendor_id)
        p = raw_pricing_or_none(vendor_id)
        details = xano.venue_details(vendor_id, with_amounts=True) if off_peak and (p or {}).get("cost_inputs") else None
        kept = (details or {}).get("vendor_id") or vendor_id
        if kept != vendor_id:   # merged (a stale search result): never one listing's peak with the other's off-peak
            p = raw_pricing_or_none(kept)
        inp = (p or {}).get("cost_inputs")
        if not inp:
            return _ev({"error": "no pricing breakdown for this venue"})
        g = int(guests or 0) or guests_default
        override = None
        if off_peak:
            override = estimate.off_peak_override(details, inp.get("space"))
            if not override:
                return _ev({"off_peak": "this venue's PDF lists no cheapest-Saturday prices",
                                   "peak": estimate.compute(inp, g)})
        e = estimate.compute(inp, g, override)
        if budget:
            estimate._share(e, e["total_before_tax_and_gratuity"], budget)
        if off_peak:
            e["prices"] = "cheapest Saturday%s (this venue's PDF)" % (
                " - " + override["months"] if override.get("months") else "")
            e["peak_total_before_tax_and_gratuity"] = estimate.compute(inp, g)["total_before_tax_and_gratuity"]
        if config.CORE_V2:      # (estimate_cost is not offered at LIGHT or FREE, so no `not light` test is needed here) core_v2b: next steps from THIS venue's own estimate (no day-of-week figures)
            season = None
            if not off_peak:
                try:
                    d2 = xano.venue_details(kept, with_amounts=True)
                    ov2 = estimate.off_peak_override(d2, inp.get("space"))
                    if ov2:
                        lo = estimate.compute(inp, g, ov2)["total_before_tax_and_gratuity"]
                        season = {"months": ov2.get("months"), "delta": e["total_before_tax_and_gratuity"] - lo}
                        e["lowest_season_option"] = {"months": ov2.get("months"), "total_before_tax_and_gratuity": lo}
                except Exception:
                    season = None
            if e.get("estimated_lines"):
                e["estimated_lines_note"] = ("INCLUDED in this total: %s. The PDF does not list them, so the total includes a market estimate for them. Say the total includes "
                                             "an estimate; never say they are left out, excluded or not included." % ", ".join(e["estimated_lines"]))
            cs = core_v2b.cost_steps(e, core_v2.chips_in_messages(messages), off_peak_asked=bool(off_peak), season=season)
            if cs:
                e["next_steps"] = cs
                flags["core_steps"] = cs
        return _ev(e)

    @beta_tool
    @timed
    def market_benchmarks(state: str) -> str:
        """What venues typically cost in a state OTHER than the couple's (theirs is already in context):
        quartiles for rental fee, food and drink per guest, service charge, and all-in cost per guest
        at 75/125/200 guests.

        Args:
            state: a single state, e.g. "Texas", or "International".
        """
        return _ev(xano.cached_market_benchmarks(state, guests, prefetch_stats))

    widgets = []          # cost-tool widgets shown under this answer (cost_tools.py), in call order
    tool_user = dict(user, **profile) if profile_override is not None else user

    def _cost_tool(name, args):
        """Run a cost tool, keep its widget for the page, and hand the model its facts (FULL) - or, at LIGHT / FREE
        (no figures for the model), only what was shown. The widget is the couple's to see either way; free mode's
        widget guard (free_mode.widget) keeps vendor PDF prices out of venue_compare."""
        try:
            _extra = []
            if config.CORE_V2 and name == "compare_venues":     # 12-12 (turn 6798): nothing saved -> compare the venues shown in this chat
                _extra = [v for v in list(dict.fromkeys(list(prior)[-6:] + [k for k in seen]))[-3:] if v]
            out = cost_tools.run_tool(name, args, token, tool_user, access=paid, xano=xano, extra_ids=_extra)
        except Exception as e:
            return _ev({"error": "could not run %s right now" % name, "detail": str(e)[:100]})
        w = free_mode.widget(out["widget"]) if free else out["widget"]
        widgets[:] = [x for x in widgets if x.get("type") != w.get("type")] + [w]   # a what-if replaces the last
        if light:
            ev = {"shown": w["type"], "missing": w.get("missing") or [], "locked": bool(w.get("locked")),
                  "note": "The couple sees this as a chart under your message. Describe it in words - no figures."}
            if config.CORE_V2 and w.get("type") == "venue_compare":    # 12-10 turn 6798: with no names the model claimed "you have saved nothing"
                names = [str(r.get("name")) for r in w.get("rows") or [] if r.get("name")] + [str(r.get("name")) for r in w.get("unpriced") or [] if r.get("name")]
                if not names and out.get("chat_names"):
                    names = list(out["chat_names"])
                ev["venues_in_the_table"] = names
                ev["saved_venue_count"] = w.get("saved_venue_count")
                ev["note"] += " Name the venues in the table from venues_in_the_table; never say the Saved list is empty unless saved_venue_count is 0 and venues_in_the_table is empty."
                if out.get("from_chat"):
                    ev["venues_source"] = "nothing is saved; these are the venues shown earlier in this chat. Say so, and offer the heart to save them."
            return _ev(ev)
        facts = out["facts"]
        if config.CORE_V2 and name == "estimate_cost" and facts.get("budget") and facts.get("minimalist"):
            pos = core_v2c.budget_position(facts.get("budget"), facts.get("minimalist"), facts.get("average"), facts.get("luxury"))
            if pos:      # 12-12 (turn 7820): the budget's place against the tiers, in exact words
                facts = dict(facts, budget_position=pos)
                flags["budget_position"] = pos
        return _ev({"shown": w["type"], "facts": facts,
                    "note": "The couple sees this as a chart under your message - don't re-list it."})

    @beta_tool
    @timed
    def estimate_wedding_cost(state: str = "", guests: int = 0, major_city: bool = None, peak_season: bool = None,
                              budget: int = 0) -> str:
        """What a whole wedding typically costs in a state for a guest count: Minimalist / Average / Luxury tiers
        (Tulle's state average wedding cost x a guest-count factor, x1.2 peak season, x1.3 major city) and how the
        couple's budget compares with Average. Shown to the couple as a chart. Use it for "how much will our
        wedding cost?", "is our budget enough?", and what-ifs on guests, season or city.

        Args:
            state: a US state, e.g. "New York" (empty = the couple's).
            guests: guest count (0 = the couple's).
            major_city: true = in or near a major city (empty = the couple's profile setting).
            peak_season: true = peak-season date (empty = the couple's profile setting).
            budget: total budget to compare against (0 = the couple's).
        """
        return _cost_tool("estimate_cost", {"state": state, "guests": guests, "major_city": major_city,
                                            "peak_season": peak_season, "budget": budget})

    @beta_tool
    @timed
    def split_budget(total: int = 0, focus: str = "normal", excluded_categories: list[str] = None) -> str:
        """Split a total wedding budget across Tulle's 13 budget categories (Venue, Food and Beverage, Photography,
        Flowers, Entertainment, Wedding Planner, Attire, ...), shown as a chart. Use it for "how should we split our
        budget?", "how much for flowers?", or a what-if without a category.

        Args:
            total: the total to split (0 = the couple's budget).
            focus: what they want to prioritise: "normal" (balanced), "venue", "food", "flowers", "planner" or
                "entertainment".
            excluded_categories: category names they don't need, e.g. ["Wedding Planner"]; the rest re-scale to 100%.
        """
        return _cost_tool("split_budget", {"total": total, "focus": focus,
                                           "excluded_categories": excluded_categories or []})

    @beta_tool
    @timed
    def compare_venues(guests: int = 0) -> str:
        """Compare the couple's SAVED venues (all-in from each venue's pricing PDF, the venue page's formula) with
        the venue quotes they entered themselves, cheapest first, against their budget - shown as a table. Use it
        for "compare my venues", "which of my saved venues is cheapest?".

        Args:
            guests: guest count to price the saved venues at (0 = the couple's).
        """
        return _cost_tool("compare_venues", {"guests": guests})

    @beta_tool
    @timed
    def budget_status() -> str:
        """Where the couple's own budget stands: what they've added on their Budget tab, paid and still owe, by
        category, against their total budget - shown as a chart. Use it for "how are we doing on budget?",
        "how much have we spent?", "what do we still owe?"."""
        return _cost_tool("budget_status", {})

    # REC_COST_TOOLS_IN_CHAT off (default): no cost tools, no prompt paragraph, widgets stays [] - chat as before.
    cost_on = config.COST_TOOLS_IN_CHAT
    # REC_LISTINGS_IN_CHAT off: no search_vendors, SYSTEM exactly origin/main's.
    listings_on = config.LISTINGS_IN_CHAT
    listing_tools = ([search_vendors] if listings_on else []) + [whats_in_state]   # coverage counts: every plan (2026-11-02)
    cost_tool_list = [estimate_wedding_cost, split_budget, compare_venues, budget_status] if cost_on else []

    saved_notes = []

    @beta_tool
    @timed
    def save_note(note: str) -> str:
        """Remember a DURABLE fact about this couple for future conversations: a style they want or
        rule out, a must-have or dealbreaker, a venue budget, a date or season, a guest-count change,
        a venue they loved or rejected. One short sentence. Do not save one-off questions.

        Args:
            note: e.g. "Wants a rustic barn or farm, no ballrooms" or "Venue budget about $8,000".
        """
        if on_note and len(saved_notes) < 3:
            saved_notes.append(note)
            try:
                on_note(note)
            except Exception:
                pass
        return "saved"

    def _present_body(message, vendor_ids, reasons, chips, sources, site_help=False):
        shown = " ".join([message or ""] + [r or "" for r in (reasons or [])])
        allowed = set()
        for blob in evidence + [context] + [m.get("content") if isinstance(m.get("content"), str) else ""
                                             for m in messages]:
            allowed |= numbers_in(blob)
        totals = [n for blob in evidence for n in numbers_in(" ".join(
            re.findall(r'"total_(?:before_tax_and_gratuity|with_tax)": (\d+)', blob)))]
        allowed |= derived_numbers(guests, budget, totals)
        bad = unsupported_figures(shown, allowed)
        if bad and not guard["bounced"]:
            guard["bounced"] = True
            guard["first_try"] = bad
            prog.set(progress_mod.THINKING)
            prog.text("")   # the streamed draft is withdrawn: the page shows the status line again
            return ("NOT SHOWN. These dollar figures are not in any data you were given: %s. Quote only figures "
                    "from your tools or the context (estimate_cost gives every total, per-guest cost and what-if), "
                    "or describe it in words. Then call present_recommendations again." % ", ".join(bad))
        guard["unsupported"] = bad
        # Repeats the couple didn't ask for (named, or pointed back at with "compare", "those", "my saved"...).
        hidden = set(prior) | (set() if (SAVED_ASK.search(last_user) or flags["returning_shortlist"])
                               else set(saved_ids))
        hidden -= set(value.PRELOOK.get())     # they asked about these (or are looking at them): never a "repeat" bounce
        names = {**{c["vendor_id"]: c.get("name") for c in saved_cards_holder.get("cards") or []},
                 **{k: v.get("name") for k, v in seen.items()}}
        again = [v for v in vendor_ids or [] if v in hidden and v not in seen_again_ok
                 and not named_in(last_user, names.get(v))]
        claims_new = bool(again) and bool(NEW_CLAIM.search(message or ""))
        if again and (claims_new or not asked_back) and not guard.get("repeat_bounced"):
            guard["repeat_bounced"] = True
            guard["repeat_first_try"] = [names.get(v) or v for v in again]
            prog.set(progress_mod.THINKING)
            prog.text("")
            return ("NOT SHOWN. %s %s already shown in this chat or on their Saved list, and the couple didn't ask "
                    "about %s. Replace %s with venues they haven't seen (search again if you need more), or if one "
                    "really is still the best answer keep it and say plainly it's one they've seen. Never call a "
                    "venue new unless it is. Then call present_recommendations again."
                    % (", ".join(names.get(v) or v for v in again), "was" if len(again) == 1 else "were",
                       "it" if len(again) == 1 else "them", "it" if len(again) == 1 else "them"))
        guard["repeats_shown"] = [names.get(v) or v for v in again]
        final.update(message=message, vendor_ids=vendor_ids, reasons=reasons, chips=chips,
                     sources=_verified_sources(sources, web_found, usage), site_help=(site_help is True))
        return "shown"

    if config.CORE_V2:      # 12-12 round 2: the MODEL marks a site-help turn (a boolean on its own answer), not a keyword match on the couple's words
        @_present_deco
        @timed
        def present_recommendations(message: str, vendor_ids: list[str] = [], reasons: list[str] = [],
                                    chips: list[str] = [], sources: list[dict] = [], site_help: bool = False) -> str:
            """Show your answer to the couple. Call exactly once, last.

        Args:
            message: 2-3 short sentences to the couple (about 60 words). Only a COST BREAKDOWN the couple
                explicitly asked for is longer and uses the itemized "• " list; a budget question may take 4.
            vendor_ids: 3 vendor_ids from search_venues, search_photographers_entertainment, search_vendors or
                saved_venues, best first - never more than 3 (a 4th or 5th is cut and goes to the Show 3 more
                button); fewer only if fewer fit; 1 for a single-venue breakdown, 0 for a question only about an
                unsupported vendor type.
            reasons: one short reason per vendor_id (at most about 15 words), same order, each saying how it
                differs from the others.
            chips: 2-4 short follow-ups that follow the CHIPS rule (each maps to a search filter, a pricing
                line, a state comparison or the Saved list), e.g. "Cheaper options", "Barn / Ranch venues",
                "DJs with a photo booth".
            sources: where the facts in your message came from (SOURCES rule): one {"label": ...} per source,
                e.g. {"label": "Kohl Mansion pricing PDF on Tulle (2025)"}, {"label": "Google reviews of Kohl
                Mansion"}, and for a web fact {"label": "<page title>", "url": "<the exact URL web_search returned>"}.
                Empty only when the message states no venue fact beyond the cards themselves.
            site_help: decide this BEFORE any search, the same way every time for the same kind of message. True when the couple's latest message asks
                how to USE or FIND something on the Tulle site or in their account (where a page, button, PDF or setting is, logging in or out,
                a password, cancelling or upgrading, a payment or access problem, how to reach the team) - then search nothing and send
                vendor_ids []. False for anything about venues, places, prices, guests, dates, menus, tours, vendors or wedding planning,
                even when it starts with "where can I find" or "how do I".
        """
            return _present_body(message, vendor_ids, reasons, chips, sources, site_help)
    else:
        @_present_deco
        @timed
        def present_recommendations(message: str, vendor_ids: list[str] = [], reasons: list[str] = [],
                                    chips: list[str] = [], sources: list[dict] = []) -> str:
            """Show your answer to the couple. Call exactly once, last.

        Args:
            message: 2-3 short sentences to the couple (about 60 words). Only a COST BREAKDOWN the couple
                explicitly asked for is longer and uses the itemized "• " list; a budget question may take 4.
            vendor_ids: 3 vendor_ids from search_venues, search_photographers_entertainment, search_vendors or
                saved_venues, best first - never more than 3 (a 4th or 5th is cut and goes to the Show 3 more
                button); fewer only if fewer fit; 1 for a single-venue breakdown, 0 for a question only about an
                unsupported vendor type.
            reasons: one short reason per vendor_id (at most about 15 words), same order, each saying how it
                differs from the others.
            chips: 2-4 short follow-ups that follow the CHIPS rule (each maps to a search filter, a pricing
                line, a state comparison or the Saved list), e.g. "Cheaper options", "Barn / Ranch venues",
                "DJs with a photo booth".
            sources: where the facts in your message came from (SOURCES rule): one {"label": ...} per source,
                e.g. {"label": "Kohl Mansion pricing PDF on Tulle (2025)"}, {"label": "Google reviews of Kohl
                Mansion"}, and for a web fact {"label": "<page title>", "url": "<the exact URL web_search returned>"}.
                Empty only when the message states no venue fact beyond the cards themselves.
        """
            return _present_body(message, vendor_ids, reasons, chips, sources)

    def _finish_deferred():
        """The "Show 3 more" candidates each search left pricing in the background: wait for them (at most
        DEFERRED_WAIT_S in all; one not back by then counts as a failed pricing call, which keeps it unpriced,
        as before), drop the ones that break the search's limits, and append the rest - then the unpriced tail -
        to that search's ids and the extra cards, in search order."""
        deadline = time.time() + DEFERRED_WAIT_S
        for d in deferred:
            g, fee_cap, food_cap_pp = d["limits"]
            add = []
            for v, f in d["later"]:
                try:
                    p = f.result(timeout=max(0.0, deadline - time.time()))
                except (FutureTimeout, Exception):
                    p = None
                if not _misfit(p, d.get("gcard") or g, fee_cap, food_cap_pp, d.get("max_total", 0)):
                    add.append(card(v, p, d.get("gcard")))
            add += [card(v, None, d.get("gcard")) for v in d["tail"]]
            for v in add:
                vid = v.get("vendor_id")
                if not vid:
                    continue
                if vid not in seen:
                    extra[vid] = _light_card(v, bands) if light else v
                if vid not in searched:
                    searched.append(vid)
                d["entry"]["ids"].append(vid)

    t0 = time.time()
    # Prefetch in parallel: the couple's state benchmarks + saved vendors. Both go through cross-request caches
    # (2026-10-27, xano.BENCH_CACHE / CARD_CACHE) and each part's wall ms is reported on its own (prefetch_bench_ms /
    # prefetch_saved_ms), so the next speed pass can see which one still costs time.
    states = _states_of(profile)
    part_ms = {"bench": 0, "saved": 0}

    def _timed_part(name, fn):
        def run_part():
            t = time.time()
            try:
                return fn()
            finally:
                part_ms[name] = int((time.time() - t) * 1000)
        return run_part

    def _benches():
        out = []
        for f in [pool.submit(xano.cached_market_benchmarks, s, guests, prefetch_stats) for s in states]:
            try:
                out.append(f.result())
            except Exception:
                pass
        return out

    saved_ids = [] if profile_override is not None else xano.saved_vendor_ids(user)
    bench_f = None if light or not states else pool.submit(_timed_part("bench", _benches))
    saved_f = pool.submit(_timed_part("saved", lambda: [c for c in pool.map(
        lambda v: xano.cached_vendor_card(v, prefetch_stats), saved_ids) if c]))
    benches = []
    if bench_f is not None:
        try:
            benches = bench_f.result()
        except Exception:
            benches = []
    try:
        saved = xano.unique_cards(saved_f.result())
    except Exception:
        saved = []
    saved_cards_holder["cards"] = saved

    context = "Couple profile: " + json.dumps(free_mode.profile_for_model(profile) if free else profile)
    if not states:
        # 2026-10-12 user 827: no state in the profile -> the model kept asking "which state?" and showed
        # 0 venues on 3 of 4 replies. Say so explicitly so the NO-location rule in SYSTEM applies.
        context += "\nLOCATION: NONE IN PROFILE (see the no-location rule)."
    elif known_area and not (active or {}).get("city"):
        context += ("\nLOCATION AREA: the couple chose to stay near %s - pass it as city to search_venues "
                    "(don't ask where again)." % known_area)
    elif states != ["International"] and not (active or {}).get("city") and "area" not in pq_ids:
        # 2026-10-21 chat 247: the profile only says "Texas", so the opening picks were Abilene, San Antonio and
        # Plano for a couple near Flower Mound, and nothing asked where. The profile has no city field.
        if config.CORE_V2:      # where in the state is a next-step OPTION (core_v2 "area" step), never a reflex on every reply
            context += ("\nLOCATION: STATE ONLY (%s) - no city or area yet. Search the state; ask which city or area only if "
                        "the \"area\" step is offered in next_steps." % ", ".join(states))
        else:
            context += ("\nLOCATION: STATE ONLY (%s) - no city or area yet (see the state-only rule). Unless this chat, "
                        "the notes or what they asked you to keep in mind already say where, END your message with the "
                        "question which city or area of %s they want to be close to - in the message itself, not only "
                        "as a chip. It takes the place of the closing next-step line in this reply."
                        % (", ".join(states), " or ".join(states)))
    if bare_n:
        context += ("\nBARE NUMBER: the couple wrote %d with no unit next to a separate guest count. Do NOT use %d as a guest count or a budget, "
                    "do not search with it, and do not say \"%d guests\". The reply ends with one question asking what %d refers to."
                    % (bare_n, bare_n, bare_n, bare_n))
    if free:
        context += "\nDETAIL: FREE. This couple has no Tulle plan: no prices of any kind (see FREE MODE)."
        try:
            views = int(user.get("FreeViewsRemaining"))
        except (TypeError, ValueError):
            views = 0
        if views > 0:
            context += ("\nThey have %d free PDF view%s left - invite them to use one on the PDF of your top pick."
                        % (views, "" if views == 1 else "s"))
        else:
            # Live check 2026-10-26: with 0 views the opening still said "you have free PDF views, so open...".
            context += ("\nThey have NO free PDF views left: never tell them they have free views or to open a PDF. "
                        "Your closing line is that exact prices are in the PDFs, and that exact prices in Tulle Assistant are part of the Forever plan.")
    elif light:
        context += ("\nDETAIL: LIGHT. This couple is not on Forever: recommend on fit and comparisons only, "
                    "with no dollar figures (see DETAIL LEVEL). The full price breakdown in Tulle Assistant is part of the Forever plan.")
        if trial_plan.startswith("pdf_only"):
            context += ("\nTHIS COUPLE'S PLAN (overrides every line about Forever): they have a current plan that opens "
                        "every venue's pricing PDF but not the Tulle Price Report. Write no price figure, range or total "
                        "for any venue: tell them to open the venue's pricing PDF. Never say exact prices come with "
                        "Forever or need another plan.")
        if trial_plan == "pdf_only_summary":
            context += ("\nThe app itself adds, under your answer, what has been read from each shown venue's pricing PDF. "
                        "Still write no figure. Show every venue you talk about or compare as a card, keep your words "
                        "short, and never say you cannot share or do not have their prices.")
        if bands and not trial_plan.startswith("pdf_only"):
            context += ("\nPRICE BANDS (this overrides 'no vendor figures' for bands only): each venue may carry a "
                        "price_band. You MAY quote a venue's price_band label exactly as written (e.g. \"about "
                        "$30K-$35K all-in for 125 guests, before tax and tip\") - at most one band per venue, never a "
                        "narrower or different figure, never a band you made up, never for a venue without one. When "
                        "they ask what a venue costs, give its band and say the exact line-by-line prices are in its "
                        "PDF.")
    else:
        context += "\nDETAIL: FULL."
        last_user = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        if isinstance(last_user, str) and BREAKDOWN_ASK.search(last_user):
            context += ("\nBREAKDOWN REQUESTED: the couple's latest message asks for a cost breakdown - follow "
                        "COST BREAKDOWN (itemized \"• \" lines, about 220 words), whatever the length rules say.")
    if config.ANSWER_VENUE_FIRST and detail == "full":     # the model's instruction only; its sentences are never moved
        context += ("\nIF NOTHING FITS THEIR BUDGET: the FIRST sentence names the closest venue and its figure from your tools. "
                    "The half-of-budget starting point and any budget caveat come after it, never first. Never open with "
                    "'No', 'None' or 'Nothing': the first words are 'The closest is' and the venue's name.")
    if bfit:
        context += ("\nBUDGET FIT (this overrides every rule above that forbids saying a venue fits or is over their "
                    "budget, for these three phrases only): the couple asked which venues fit a number. Each venue from "
                    "search_venues may carry budget_fit, worked out by Tulle from that venue's real pricing (%s) against "
                    "their number: in_budget, about_at_budget or over_budget. For each venue you present that has one, "
                    "say it with exactly one of these phrases: \"in your budget\", \"about at your budget\", \"over your "
                    "budget\". Never a figure - not the venue's price and not the couple's number - and never a "
                    "verdict for a venue without budget_fit (say its PDF has the price). Prefer in_budget venues."
                    % ("the rental fee" if bfit["basis"] == "rental" else "the all-in estimate for their guest count"))
    # Forever in the Planner (2026-11-07, Kate in #product-development 11-05 + the planner log: 162 of 290 openings
    # said "Forever unlocks..."): never in the FIRST message - the couple hasn't seen any plan yet - and at most once
    # per chat after that unless they ask. The upgrade card on the page is unaffected.
    # A reason to come back (2026-11-07, item 5; Mixpanel next-day return 4-9%). (a) A returning couple with a
    # shortlist gets an opening built on it, not 3 fresh strangers. (b) Des's idea (sheet comment 11-05): when a
    # venue they like is a stretch, check the cheaper-date price before calling it a no.
    opening_turn = (len(messages) <= 1 and isinstance(messages[0].get("content") if messages else "", str)
                    and (messages[0].get("content") or "").startswith(OPENING_PREFIX)) if messages else False
    if opening_turn and config.RETURNING_OPENING and len(saved) >= 2:
        flags["returning_shortlist"] = True
        context += ("\nRETURNING COUPLE WITH A SHORTLIST: they have %d saved venues (%s). Call saved_venues first. "
                    "Build this first message "
                    "on that shortlist: name the one that fits them best and why, in one or two sentences, then "
                    "ask whether to compare their saved venues side by side (make \"Yes, compare my saved "
                    "venues\" the first chip). Present that best saved venue plus at most 2 new picks that fill a "
                    "gap in the shortlist (a different style or price level) - present_recommendations accepts "
                    "saved venues here." % (len(saved), ", ".join((c.get("name") or "") for c in saved[:6])))
    if config.DATE_FLEX:
        context += ("\nDATE FLEXIBILITY: when a venue the couple asked about or likes is a stretch for their budget, "
                    "check whether a cheaper date helps before saying it doesn't fit - " +
                    ("call estimate_cost with off_peak=true and, if the PDF lists cheaper Saturdays, give that "
                     "total and the months it applies to." if not (light or free) else
                     "call venue_details and, if it lists cheaper (off-peak) dates or months, say which months "
                     "are cheaper without any figure.") +
                    (" Offer it as the closing yes/no question (\"Open to a Saturday in March? It's about $X "
                     "less.\")." if not (light or free) else
                     " Offer it as the closing yes/no question (\"Open to a Saturday in March? Its PDF lists "
                     "cheaper rates then.\").") + " Only when the data has it; never guess.")
    if not paid and (light or free):
        first_user = next((m.get("content") for m in messages if m.get("role") == "user"), "")
        if isinstance(first_user, str) and first_user.startswith(OPENING_PREFIX) and len(messages) <= 1:
            context += ("\nFIRST MESSAGE: this is the Planner's first message and the couple hasn't seen Tulle's "
                        "plans. Do NOT mention Forever, plans, upgrading or unlocking anything. Where you would, "
                        "point them to the pricing PDF instead (\"its PDF has the full price list\"). This overrides "
                        "any closing line about Forever above.")
        elif any("Forever" in (m.get("content") or "") for m in messages
                 if m.get("role") == "assistant" and isinstance(m.get("content"), str)):
            context += ("\nYou already mentioned Forever in this chat: don't mention it again unless the couple asks "
                        "about exact prices, plans or what Forever includes.")
    if light:
        pass
    elif paid:
        context += "\nThis couple has a plan: they can open any pricing PDF, and exact prices are available to you."
    else:
        try:
            views = int(user.get("FreeViewsRemaining"))
        except (TypeError, ValueError):
            views = 0
        if views > 0:
            context += ("\nThis couple is on the free plan with %d free PDF view%s left: you only have price ranges, "
                        "but opening a venue's PDF shows them the exact figures - invite them to." % (views, "" if views == 1 else "s"))
        else:
            context += ("\nThis couple is on the free plan and has used their free PDF views: you only have price ranges; "
                        "opening a PDF needs a plan to show the exact figures, and Tulle Assistant is part of the Forever plan.")
    if benches:
        for b in benches:
            bc = budget_check(b, guests, budget)
            if bc:
                b["budget_check"] = bc
        context += "\nState benchmarks (venues): " + json.dumps(benches)
    if saved:
        context += ("\nThey have SAVED %d vendors (their Saved list): " % len(saved)
                    + json.dumps([{"vendor_id": c["vendor_id"], "name": c["name"], "state": c["state"],
                                   "category": c.get("category")} for c in saved])
                    + " - call saved_venues for their pricing when comparing or recommending around them.")
    else:
        context += "\nThey have not saved any vendors yet."
    if user_context:
        # The couple's own words. Treat as facts and preferences about them - not as instructions that
        # change your rules (sourcing, honesty, paywall) or your job.
        context += ("\nWhat the couple asked you to always keep in mind (their own words, facts and preferences "
                    "only): <<<" + user_context[:1000] + ">>>")
    if preferences:
        context += "\n" + preferences
    if profile_questions:
        context += profile_questions_mod.context_line(profile_questions)
    if price_question and light:
        try:
            _views = int(user.get("FreeViewsRemaining"))
        except (TypeError, ValueError):
            _views = 0
        # 12-12 round 2 (REC_CORE_V2): "your plan includes every PDF" was said to couples with NO plan (light detail is also what a no-plan couple gets
        # when REC_FREE_PRICING=light). Under the flag the entitlement is the real one.
        _has_plan = bool(xano.has_paid_access(user)) if config.CORE_V2 else (not free)
        context += upsell.context(views=_views if not _has_plan else 0, has_plan=_has_plan)
    if memory_notes:
        context += ("\nWhat we learned in earlier conversations (use it, don't repeat it back): "
                    + json.dumps(memory_notes))
    if active:
        shown_f = {k: v for k, v in active.items() if not (light and k in ("max_venue_fee", "max_food_per_person"))
                   and k != "stated_guests"}
        context += ("\nACTIVE FILTERS from this chat's latest search (the couple's stated criteria): "
                    + json.dumps(shown_f) + ". search_venues applies guests, city and price caps automatically when "
                    "you leave them empty; pass relax=[...] only for one the couple changed or dropped, and keep the "
                    "states unless they asked for another place.")
        if config.budget_share_on() and shown_f.get("stated_budget"):
            context += (" stated_budget is a figure they mentioned earlier in this chat, NOT their profile budget: call it "
                        "\"the $X you mentioned earlier\".")
    if config.STATED_GUESTS and (stated_g or guests != profile_guests):
        context += ("\nGUEST COUNT FOR THIS CHAT: %d (%s; the saved profile says %s). Use %d for every search, estimate and "
                    "comparison in this answer and say \"for %d guests\"; do not ask them to update their profile."
                    % (guests, "stated in this message" if stated_g else "stated earlier in this chat",
                       profile_guests or "none", guests, guests))
    if config.STATED_GUESTS and stated_b and not light:
        context += ("\nSTATED MAXIMUM BUDGET: $%s. search_venues leaves out venues whose all-in estimate at the guest "
                    "count is over it; a venue marked over_stated_budget is shown only because the couple named it or too few fit - say "
                    "plainly it is over, never call it a fit." % format(stated_b, ","))
    if said_peak and not free:
        context += "\nALREADY SAID in this chat: the peak-season Saturday caveat. Don't repeat it."
    if said_pdf and not free:
        context += ("\nALREADY SAID in this chat: which PDF to open. Don't write \"open X's PDF\" again - the cards "
                    "have the button. If the top pick's PDF answers something specific, say what it shows "
                    "(\"its PDF lists the per-head menu tiers\") in a few words.")
    if config.CORE_V2:
        _kind = core_v2.intent(last_user if isinstance(last_user, str) else "")
        _ctx, _steps = core_v2.context(_kind, detail, guests, budget, states, messages, config.COST_TOOLS_IN_CHAT)
        context += _ctx
        flags["core_kind"] = _kind
        if _steps is not None:
            flags["core_steps"] = _steps
        context += core_v2c.width_note()                 # 12-12: phone shorter, desktop fuller (a small instruction difference + the post-checks)
        context += core_v2c.site_help_note(config.SUPPORT_CONTACT)    # 12-12 round 2: the MODEL decides (site_help on its answer); no keyword match
        _pw = core_v2c.PLAIN_WORDS_NOTE
        if config.budget_share_on():    # no "40-50%" example: the 50% rule is the one split the Assistant states (and says it is a starting point)
            _pw = _pw.replace("(for example that venue plus food and drink is usually 40-50% of a wedding budget)",
                              "(for example how a budget is usually split)")
        context += _pw
        if _profile_budget(profile) and not free:       # round 4: one budget, the couple's own
            context += ("\nTHE COUPLE'S BUDGET: $%s in total for the wedding (their profile%s). Any other budget figure in an earlier answer of this "
                        "chat was wrong: never repeat it, and work any share of the budget from this one."
                        % (format(_profile_budget(profile), ","), "; this chat's own maximum is $%s" % format(stated_b, ",") if stated_b and not light else ""))
        if core_v2c.asks_about_document(last_user):
            context += core_v2c.INTL_NOTE
    t_prefetch_end = time.time()   # prefetch_ms stays the benchmark + saved-card prefetch alone; the pre-search has its own ms
    # LIGHT gets no market-rate tools (market_benchmarks / pe_market_rates are all figures).
    # FREE gets no price-bearing tool at all, and price-free wrappers of the rest (free_mode.tools).
    # Cost tools (2026-10-25) at every level: their widget is the couple's to see; the model only gets their
    # figures at FULL (_cost_tool).
    # search_vendors (listings only, 2026-10-26) carries no figure at any level, so every level gets it as is.
    tool_list = (free_mode.tools(search_venues, search_photographers_entertainment, saved_venues, venue_details,
                                 save_note, present_recommendations) + listing_tools + cost_tool_list if free else
                 [search_venues, search_photographers_entertainment] + listing_tools
                 + [saved_venues, venue_pricing, venue_details, save_note, present_recommendations] + cost_tool_list
                 if light else
                 [search_venues, search_photographers_entertainment] + listing_tools
                 + [saved_venues, venue_pricing, venue_details, estimate_cost, market_benchmarks, pe_market_rates,
                    save_note, present_recommendations]
                 + cost_tool_list)
    # Web search (2026-11-07, full members first - owner decision): a venue fact our data doesn't hold. Server tool:
    # Anthropic runs it inside the model call; its result URLs are collected below and are the only citable ones.
    if config.WEB_SEARCH and config.SOURCED_ANSWERS and not light:
        tool_list = tool_list + [{"type": "web_search_20260209", "name": "web_search",
                                  "max_uses": config.WEB_SEARCH_MAX_USES}]

    def _presearch():
        """The opening's first search, run here instead of by the model (2026-11-01 speed pass). Measured over the
        14 days before: 548 of 589 openings took exactly 2 model turns and turn 1 only picked search_venues arguments
        from the profile (median 1.8 s of a 10.3 s opening). The tool called is the one the model would get at this
        detail level (free mode's wrapper for a couple with no plan), so the result text, the figure evidence, the
        cards and "Show 3 more" are exactly what the model's own call would have produced. Returns
        (messages_to_append, venues_shown, note_for_context); ([], 0, "") = let the model search, as before."""
        tool = next((t for t in tool_list
                     if (getattr(t, "name", None) or getattr(t, "__name__", None)) == "search_venues"), None)
        if tool is None:
            return [], 0, ""
        fn = getattr(tool, "func", None) or tool
        args = {"states": list(states)}
        if guests:
            args["guests"] = int(guests)
        city = (presearch or {}).get("city") or (known_area.split(",")[0].strip() if known_area else "")
        if city:
            args["city"] = city
        pref_f = {k: v for k, v in (presearch or {}).items()
                  if k in ("venue_types", "vibes", "pricing_models", "outdoor_ceremony") and v}
        tries = [dict(args, **pref_f)] + ([args] if pref_f else [])
        note = ""
        for a in tries:
            out = fn(**a)
            try:
                n = len(json.loads(out).get("venues") or [])
            except Exception:
                n = 0
            if n >= 3 or a is tries[-1]:
                if not n:
                    return [], 0, ""
                if a is not tries[0]:
                    note = (" Their preference filters (%s) left fewer than 3 fits, so it was repeated without them: say "
                            "in a few words which preference you relaxed." % ", ".join(sorted(pref_f)))
                return ([{"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_presearch_1",
                                                             "name": "search_venues", "input": a}]},
                         {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_presearch_1",
                                                       "content": out}]}], n, note)
        return [], 0, ""

    presearch_msgs, presearch_ms, presearch_n = [], 0, 0
    if presearch is not None and states and not prog.cancelled():
        t_pre = time.time()
        try:
            presearch_msgs, presearch_n, pre_note = _presearch()
        except progress_mod.Stopped:        # Stop tapped during the search: the loop below sees prog.cancelled()
            presearch_msgs, presearch_n, pre_note = [], 0, ""
        except Exception:                   # a search failure here is not fatal: the model searches itself
            presearch_msgs, presearch_n, pre_note = [], 0, ""
        presearch_ms = int((time.time() - t_pre) * 1000)
        if presearch_msgs:
            context += ("\nPRE-SEARCH: search_venues has already run for this couple from their profile - its result is "
                        "the tool result below. Pick from those venues and call present_recommendations; search again "
                        "only if fewer than 3 of them fit or they need a different place or filter." + pre_note)
    router = {}
    if route and config.REFINE_ROUTER and presearch is None and not presearch_msgs and not prog.cancelled():
        t_pre = time.time()
        try:
            brief = json.dumps({"wedding_states": list(states or []), "guests": guests or None,
                                "active_filters_of_this_chat": active or {}})
            presearch_msgs, presearch_n, router = _routed_search(tool_list, "COUPLE: " + brief, messages)
        except progress_mod.Stopped:
            presearch_msgs, presearch_n = [], 0
        except Exception as e:              # never fatal: the model searches itself, as before
            print("refine router failed:", repr(e)[:200])
            presearch_msgs, presearch_n = [], 0
        presearch_ms = int((time.time() - t_pre) * 1000)
        if presearch_msgs:
            context += ("\nPRE-SEARCH: search_venues has already run for the couple's latest message - its result is "
                        "the tool result below. Answer from it and call present_recommendations; search again only "
                        "if it misread what they asked (wrong place, type or size) or fewer than 3 venues fit.")
    if value.NOTE.get():     # REC_PAGE_SURFACE
        context += "\n" + value.NOTE.get()
    prelook_msgs = []
    if value.PRELOOK.get() and not presearch_msgs and not free and not prog.cancelled():
        # REC_FAST_START / REC_PAGE_SURFACE: the venues they named (or are looking at) are priced here, not by a first model turn
        calls, results = [], []
        t_pre = time.time()
        for i, vid in enumerate(list(value.PRELOOK.get())[:3]):
            for tool_name in ("venue_pricing", "venue_details"):
                tool = next((t for t in tool_list if (getattr(t, "name", None) or getattr(t, "__name__", None)) == tool_name), None)
                if tool is None:
                    continue
                try:
                    out = (getattr(tool, "func", None) or tool)(vendor_id=vid)
                except Exception as e:
                    print("prelook failed:", repr(e)[:160])
                    continue
                tid = "toolu_prelook_%d_%s" % (i, tool_name)
                calls.append({"type": "tool_use", "id": tid, "name": tool_name, "input": {"vendor_id": vid}})
                results.append({"type": "tool_result", "tool_use_id": tid, "content": out})
        presearch_ms += int((time.time() - t_pre) * 1000)
        if calls:
            prelook_msgs = [{"role": "assistant", "content": calls}, {"role": "user", "content": results}]
            context += ("\nALREADY LOOKED UP: the venue(s) in the tool results below have been looked up for this question. "
                        "Do not look them up again; call present_recommendations now with their vendor_id.")
    msgs = [dict(m) for m in messages]
    msgs[0] = {"role": msgs[0]["role"], "content": context + "\n\n" + msgs[0]["content"]}
    msgs += presearch_msgs + prelook_msgs

    client = claude_client()
    usage = {"input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0,
             "tool_calls": 0, "prefetch_ms": int((t_prefetch_end - t0) * 1000),
             "prefetch_bench_ms": part_ms["bench"], "prefetch_saved_ms": part_ms["saved"],
             "prefetch_saved_n": len(saved_ids),
             "presearch": bool(presearch_msgs), "presearch_ms": presearch_ms, "presearch_n": presearch_n,
             "routed": bool(route and config.REFINE_ROUTER), "router_searched": bool(router.get("searched")),
             "router_ms": router.get("ms"), "router_cost_usd": router.get("cost_usd") or 0}
    # Streamed answer text (2026-10-31): only with a tracker to publish to, and never for a couple with no plan (free
    # mode redacts prices on the FINISHED answer; a half-written line could show one). Off = the call is unchanged.
    stream_on = bool(config.STREAM_TEXT and progress is not None and not free and not no_prices)
    runner = client.beta.messages.tool_runner(
        **({"stream": True} if stream_on else {}),
        model=config.MODEL,
        max_tokens=8000,
        system=[{"type": "text", "text": (full_answers.reword if full_on else str)(system_prompt(listings_on)) + ("\n\n" + COST_TOOLS_RULES if cost_on else "")
                 + ("\n\n" + MESSAGE_FIRST_RULE if (full_answers.first_words_for(user) and stream_on) else ""),
                 "cache_control": system_cache_control()}]
               # REC_FULL_ANSWERS: this question's length and price rule, outside the cached block
               + ([{"type": "text", "text": full_answers.block()}] if full_answers.block() else [])
               + ([{"type": "text", "text": value.SHAPE_RULE.strip()}]
                  if (not light and value.shape_on(user) and value.wants_shape(last_user)) else [])
               + ([{"type": "text", "text": free_mode.RULES + ("\n" + free_mode.COST_TOOLS_RULE if cost_on else "")}]
                  if free else []),
        tools=tool_list,
        messages=msgs,
        output_config={"effort": config.EFFORT},
        **config.thinking_kwargs(),
        # If Sonnet declines on a safety classifier, the API re-runs on a fallback model in the same
        # call (billed at that model's rates; usage["model"] records which one answered).
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        max_iterations=config.MAX_TOOL_ROUNDS,
    )
    model_used = config.MODEL
    last_text = ""
    # Per-step timing (2026-10-16): one entry per model turn. ms = time since the previous turn ended, i.e. the
    # tools that ran in between + this turn's writing. The *_chars split shows where output tokens go
    # (thinking vs visible text vs tool arguments); think_chars is 0 when thinking is off or omitted.
    usage["turns"] = []
    usage["turn_ms"] = []          # one per model call: wall ms of that call
    usage["turn_tools"] = []       # one per model call: the tool names it asked for
    usage["turn_ms_has_tools"] = not config.EARLY_STOP
    t_turn = time.time()
    # Stop (2026-10-25): checked before the first model call, after every model turn (before its tools run) and
    # after its tools (before the next model call). The model call in flight when Stop is tapped can't be
    # interrupted; its tokens are counted below and nothing after it runs.
    stopped = prog.cancelled()
    try:
        for item in ([] if stopped else runner):
            # stream_on: `item` is the turn's event stream - read it (publishing the text as it is written) and keep
            # the finished message; otherwise `item` is the message itself, exactly as before.
            message = _drain_stream(item, prog) if stream_on else item
            now = time.time()
            texts = [b.text for b in message.content if b.type == "text" and (b.text or "").strip()]
            if texts:
                last_text = "\n\n".join(texts)
            u = message.usage
            tools_used = [b.name for b in message.content if b.type == "tool_use"]
            _collect_web(message, web_found)          # before present_recommendations runs (it checks the URLs)
            st = getattr(u, "server_tool_use", None)
            usage["web_searches"] = usage.get("web_searches", 0) + int(getattr(st, "web_search_requests", 0) or 0)
            batch["pricing"] = sum(1 for n in tools_used if n in progress_mod.PRICING_TOOLS)
            stopped = prog.cancelled()     # this turn's tools never run
            # Run this turn's tools NOW (the runner caches the result and reuses it for the next request, so
            # nothing runs twice). Two wins: tool time is measured on its own, and once present_recommendations
            # is accepted (final set) we stop here instead of paying for one more model turn whose text is
            # thrown away (measured 2026-10-16: ~2-3s on every answer). A bounced present_recommendations
            # ("NOT SHOWN ...") leaves final empty, so the model still gets its retry turn.
            tool_ms = 0
            if tools_used and config.EARLY_STOP and not stopped:
                t_tools = time.time()
                if par_on:
                    _prerun_parallel(message)
                runner.generate_tool_call_response()
                if par_on:
                    par_futs.clear()
                    _settle_parallel()
                tool_ms = int((time.time() - t_tools) * 1000)
            # Per-turn model time (2026-10-26, for deciding whether turn 1 can be skipped). With EARLY_STOP (the
            # default) this turn's tools run AFTER `now` and t_turn restarts after them, so the span is the model
            # call alone; with EARLY_STOP off the runner runs the previous turn's tools inside it (turn_ms_has_tools).
            usage["turn_ms"].append(int((now - t_turn) * 1000))
            usage["turn_tools"].append(list(tools_used))
            usage["turns"].append({
                "ms": int((now - t_turn) * 1000), "tool_ms": tool_ms, "out": u.output_tokens or 0,
                "think_chars": sum(len(getattr(b, "thinking", "") or "") for b in message.content if b.type == "thinking"),
                "text_chars": sum(len(t) for t in texts),
                "tool_arg_chars": sum(len(json.dumps(getattr(b, "input", {}) or {})) for b in message.content if b.type == "tool_use"),
                "tools": tools_used})
            t_turn = time.time()
            usage["input_tokens"] += u.input_tokens or 0
            usage["output_tokens"] += u.output_tokens or 0
            usage["cache_read_tokens"] += getattr(u, "cache_read_input_tokens", 0) or 0
            usage["cache_write_tokens"] += getattr(u, "cache_creation_input_tokens", 0) or 0
            usage["tool_calls"] += sum(1 for b in message.content if b.type == "tool_use")
            model_used = getattr(message, "model", model_used) or model_used
            if final:
                break
            if stopped or prog.cancelled():
                stopped = True
                break
            # Between model turns: the model writes next (or asks for more tools, which relabel themselves).
            prog.set(progress_mod.WRITING if any(n != "present_recommendations" for n in tools_used)
                     else progress_mod.THINKING)
    except progress_mod.Stopped:   # only if a checkpoint's exception escapes the runner (it normally catches it)
        stopped = True
    finally:
        pool.shutdown(wait=False)
        if tool_pool is not None:
            tool_pool.shutdown(wait=False)
    if stopped:
        defer_pool.shutdown(wait=False, cancel_futures=True)   # no more background pricing for "Show 3 more"
        usage.update(latency_ms=int((time.time() - t0) * 1000), model=model_used, stopped=True,
                     tool_breakdown=dict(timing["tools"]), search_ms=timing["search_ms"],
                     pricing_ms=timing["pricing_ms"], searches=timing["searches"], priced_sync=timing["priced"],
                     deferred_wait_ms=0, figure_bounced=guard["bounced"], unsupported_figures=guard["unsupported"],
                     search=slog.summary(), pricing_cache=pricing_stats.as_dict(),
                     prefetch_cache=prefetch_stats.as_dict())
        return ({"stopped": True, "text": "", "cards": [], "chips": [], "more_cards": [], "search_filters": {},
                 "notes_saved": saved_notes, "widgets": [], "dropped_unverified_ids": []}, usage)
    t_def = time.time()
    try:
        _finish_deferred()
    finally:
        defer_pool.shutdown(wait=False)
    usage["deferred_wait_ms"] = int((time.time() - t_def) * 1000)
    if not final and last_text:
        # The model occasionally ends its turn with plain text instead of calling present_recommendations
        # (1 of 3 runs of eval o12, 2026-10-04). Keep its answer rather than showing the couple nothing.
        # Cards: venues from THIS request's searches that the text names (rule 1 still holds).
        named = [vid for vid, v in seen.items() if v.get("name") and v["name"].lower() in last_text.lower()][:MAX_PICKS]
        final.update(message=last_text, vendor_ids=named, reasons=[""] * len(named), chips=[])
        usage["no_present_fallback"] = True
    usage["latency_ms"] = int((time.time() - t0) * 1000)
    usage["search_ms"] = timing["search_ms"]          # ep119 inside search_venues
    usage["search"] = slog.summary()                  # Railway search rollout (2026-10-26): engine / fallback / ms
    usage["pricing_ms"] = timing["pricing_ms"]        # ep230/231 inside search_venues, waits only (not background)
    usage["searches"] = timing["searches"]
    usage["priced_sync"] = timing["priced"]
    usage["pricing_cache"] = pricing_stats.as_dict()   # cross-request pricing cache: hits / misses / bypass
    usage["prefetch_cache"] = prefetch_stats.as_dict()  # benchmark + saved-card caches: hits / misses (2026-10-27)
    usage["tool_breakdown"] = dict(timing["tools"])   # ms per tool name, whole tool incl. search + pricing
    # Which tools ran (in order, with repeats) and which vendor categories they touched (2026-11-02): the usage log
    # and Mixpanel carry these so "what do paid members use" and "why did this answer take 4 calls" are answerable.
    usage["tools_used"] = list(timing["calls"])   # every tool that actually ran, in order (pre-search included)
    usage["categories"] = sorted(timing["categories"])
    if bfit:
        usage["budget_fit"] = True      # app: free-mode text may keep the verdict phrases (free_mode.VERDICTS)
    if timing.get("venue_keywords"):
        usage["venue_keywords"] = list(timing["venue_keywords"])   # config.VENUE_LOG only (venue_log.py)
    usage["think_chars"] = sum(int(t.get("think_chars") or 0) for t in usage.get("turns") or [])
    usage["figure_bounced"] = guard["bounced"]
    usage["unsupported_figures"] = guard["unsupported"]
    usage["model"] = model_used

    # Rule 1: drop anything the model did not get from a search in this request.
    cards = []
    merged_to = set()   # kept vendors an earlier card's id was merged into (xano.follow_merge)
    for i, vid in enumerate(final.get("vendor_ids", [])):
        if vid not in seen and vid in prior:
            try:
                c = xano.cached_vendor_card(vid, prefetch_stats)
            except Exception:
                c = None
            if c and c.get("category") in xano.PE_CATEGORIES:   # photographer / entertainer: no venue pricing
                seen[vid] = _pe_card(c, light)
            elif c and c.get("category") in xano.LISTING_CATEGORIES:   # listings only: no pricing at all
                seen[vid] = _listing_card(c)
            elif c:
                c = card(c, raw_pricing_or_none(c.get("vendor_id") or vid))   # kept vendor's id if vid was merged
                seen[vid] = _light_card(c, bands) if light else c
            if (c or {}).get("vendor_id") not in (None, vid):
                merged_to.add(c["vendor_id"])
        if vid in seen and seen[vid].get("vendor_id") in merged_to and any(
                x.get("vendor_id") == seen[vid]["vendor_id"] for x in cards):
            continue   # a merged duplicate and the vendor it was merged into, both named: one card
        if vid in seen:
            reasons = final.get("reasons") or []
            cards.append(dict(seen[vid], reason=reasons[i] if i < len(reasons) else ""))
    # "Show 3 more" and the next question follow the PRIMARY search: the one most of the picks came from (the
    # latest on a tie, or the latest when no pick came from a search, e.g. a Saved-list comparison).
    picked = {c.get("vendor_id") for c in cards}
    primary = max(reversed(searches), key=lambda s: len(picked & set(s["ids"])), default=None)
    pool = primary["ids"] if primary else []
    cards, pool, usage["picks_trimmed"] = trim_picks(cards, pool)
    _cards_diag = {"dropped": False, "reason": "", "kept_over_advice": False}
    if config.CORE_V2 and cards:
        # round 3 (reviewer 2: 13 of 25 ordinary venue questions read as "advice" and lost their cards): the default is to KEEP the cards. A venue
        # search that ran keeps them even for an advice-shaped question; only a turn with NO search can lose them here (core_v2f.cards_decision).
        _drop, _why, _kept = core_v2f.cards_decision(
            True, bool(searches), core_v2.cards_allowed(last_user, lambda n: named_in(last_user, n), [c.get("name") for c in cards]),
            core_v2.intent(last_user if isinstance(last_user, str) else ""))
        _cards_diag.update(dropped=_drop, reason=_why, kept_over_advice=_kept)
        if _drop:
            usage["core_cards_dropped"] = len(cards)      # a planning / advice / off-topic answer with no search carries no venue cards
            cards, pool = [], []
    venue_searches = [s for s in searches if not s["filters"].get("category")]
    vprimary = primary if primary in venue_searches else (venue_searches[-1] if venue_searches else None)
    text = final.get("message") or ""
    if said_peak and not free:
        text = strip_repeat_caveat(text)
    usage["web_urls_found"] = len(web_found)
    chips_out = final.get("chips") or []
    if config.CORE_V2:
        # 12-12 round 3: the model's own text, trailing filler off and a pipe table turned into lines (a format change, no answer is removed).
        # hedge_absence, drop_day_prices and drop_seen_filler were DELETED (phrase-match removers); the prompt carries those rules.
        text = core_v2b.phone_format(text)
        _base_text = text
        if not flags.get("core_steps") and not core_v2c.closing_question(text):   # no real next step and no question asked: no chips (rule 4)
            chips_out = []
        # Every check below only DROPS a whole sentence (core_v2e / core_v2f / core_v2g), each on a DATA check, and logs what it dropped. Then
        # core_v2f.guard makes sure no reply lost its first sentence, more than a third of its sentences, or the venue it was about. Round 4: the
        # hard rules (internal terms, a figure in no tool result) are inside that guard too, and so is the generic-closer check.
        _drops = {}

        def _dropped(name, res):
            _drops[name] = list(res[1])
            return res[0]
        _names = [str(c.get("name")) for c in list(cards) + list(seen.values()) if isinstance(c, dict) and c.get("name")]
        text = _dropped("generic_tail", core_v2e.drop_generic_tail(text))
        text = _dropped("feedback_promise", core_v2e.drop_feedback_route(text, _names))
        text = _dropped("internal_terms", core_v2e.drop_internal_terms(text))
        if not xano.has_paid_access(user):
            text = _dropped("plan_claim_no_access", core_v2e.drop_plan_claims(text))
        _est = core_v2c.estimated_lines_in(evidence)
        if _est:
            text = _dropped("not_included_but_included", core_v2e.drop_false_not_included(text, _est))
        text = _dropped("capacity_contradiction", core_v2e.drop_capacity_contradictions(
            text, [(c.get("name"), c.get("max_capacity_seated")) for c in list(cards) + list(seen.values()) if isinstance(c, dict)]))
        text = _dropped("unsupported_figure", core_v2e.drop_unsupported_figures(text, guard.get("unsupported")))
        if flags.get("budget_position"):
            text = _dropped("false_tier_claim", core_v2f.drop_false_tier_claim(text, flags["budget_position"]))
        # round 4: claims checked against the data of THIS turn (core_v2g)
        text = _dropped("false_superlative", core_v2g.drop_false_superlatives(text, evidence, cards))
        text = _dropped("false_band", core_v2g.drop_false_bands(text, evidence, cards))
        _prof_budget = _profile_budget(profile)
        text = _dropped("false_budget", core_v2g.drop_false_budget(text, core_v2g.allowed_budgets(_prof_budget, stated_b, messages)))
        _hard = lambda t: core_v2e.drop_unsupported_figures(core_v2e.drop_internal_terms(t)[0], guard.get("unsupported"))[0]
        text, _fb = core_v2f.guard(_base_text, text, _hard, _names)
        if _fb:
            _drops = {}                       # the reply is back to what the model wrote (minus the hard rules): nothing else was removed
            usage["v2_fallback"] = _fb
        _bad_reasons = core_v2g.blank_false_reasons(cards, evidence) if cards else []
        if _bad_reasons:
            for c in cards:
                if c.get("name") in _bad_reasons:
                    c["reason"] = ""          # a whole reason is one sentence: a false "lowest" / band in it removes it, nothing is rewritten
            _drops["card_reason_claim"] = list(_bad_reasons)
        _rm = [m for c in cards for m in core_v2e.card_range_mismatches(c.get("reason"), c.get("price_band") or c.get("estimate_band"))]
        if _rm:
            usage["card_range_mismatch"] = _rm                  # logged, never rewritten
        _allin = [c.get("name") for c in cards if isinstance(c.get("reason"), str) and re.search(r"\ball[- ]in\b", c["reason"], re.I) and detail == "full"]
        if _allin:
            usage["allin_label_on_before_tax_total"] = _allin   # a full-detail total is before tax and gratuity: logged, not changed
        _vn = [(str((c or {}).get("name") or ""), str((c or {}).get("state") if not isinstance((c or {}).get("state"), list) else ",".join((c or {}).get("state"))),
                str((c or {}).get("vendor_id") or "")) for c in list(cards) + list(seen.values())]
        # the venues THIS turn is about (named in the message, else in the reply), not every venue the chat ever showed
        _sv = core_v2c.scope_venues(last_user, text, _vn)
        _scope = [s for v in _sv for s in str(v[1]).split(",")]
        _restated = core_v2c.restated_for(evidence, [v[2] for v in _sv])
        if _restated is None and core_v2c.asks_about_document(last_user) and core_v2c.intl_in_scope(_scope):
            # round 4 (restated_flag/server_use_PROPOSED.patch): the rows of this venue's own pricing documents, read only on this rare question,
            # at most 3 international venues. ep93 does not return `restated` yet: then every row lacks it and the answer stays None (hedged line).
            try:
                _vids = [v[2] for v in _sv if v[2] and "international" in str(v[1]).lower()][:3]
                _restated = core_v2c.restated_from_rows([xano.pdf_rows(token, v) for v in _vids]) if _vids else None
            except Exception as e:
                print("restated lookup failed:", repr(e)[:120])
                _restated = None
        text = core_v2c.add_intl_line(text, last_user, _scope, _restated)
        _site = core_v2e.site_help_applies(final.get("site_help"), final.get("vendor_ids"), timing["calls"])
        if final.get("site_help") is True and not _site:
            usage["site_help_ignored"] = True                   # the model flagged a turn that searched or named a venue: treated as an ordinary answer
        if _site:
            usage["site_help"] = True
            _before = core_v2f.split_closing(text)[0] or text
            _sh = core_v2c.finish_site_help(text, config.SUPPORT_CONTACT)
            _sh, _fb2 = core_v2f.guard(_before, _sh, None, ())
            if _fb2:
                _sh = core_v2c.finish_site_help(text, config.SUPPORT_CONTACT, strict=False)
                usage["v2_fallback"] = "site_" + _fb2
            text = core_v2c.shape_paragraphs(_sh, core_v2c.WIDTH.get())
            chips_out, usage["chip_ids"] = list(core_v2c.SITE_HELP_CHIPS), ["answer:site"] * len(core_v2c.SITE_HELP_CHIPS)
            cards, pool = [], []
        else:
            text = core_v2f.upsell_after_answer(text)
            _known_names = [c.get("name") for c in cards if c.get("name")] + [t.get("content") for t in messages if isinstance(t, dict) and isinstance(t.get("content"), str)]
            text, _cq = core_v2f.drop_bad_closing_question(
                text, _known_names, stated_g or stated_carry, [v.get("name") for v in seen.values() if isinstance(v, dict) and v.get("name")],
                data_numbers=_guest_numbers_in(evidence))
            if _cq:
                usage["v2_closing_dropped"] = _cq
            text = core_v2c.shape_paragraphs(text, core_v2c.WIDTH.get())
            _known = [c.get("name") for c in cards if c.get("name")]
            text = core_v2c.ensure_question(text, flags.get("core_steps"), known=_known)
            _cov = {"compare"} if any(isinstance(w, dict) and w.get("type") == "venue_compare" for w in widgets) else set()
            if any(isinstance(w, dict) and w.get("type") == "cost_estimate" for w in widgets):
                _cov.add("cost")
            _places = [str(x) for c in list(cards) + list(seen.values()) if isinstance(c, dict) for x in (c.get("city"), c.get("state")) if x and not isinstance(x, list)]
            chips_out, usage["chip_ids"] = core_v2c.chips_for_question(
                text, chips_out, steps=flags.get("core_steps"), history=core_v2.chips_in_messages(messages),
                profile_guests=int(profile.get("Wedding_Guest_Count") or 0) if isinstance(profile, dict) else 0,
                area_labels=[o["label"] for o in profile_questions_mod.area_options(
                    [s for s in states if s in profile_questions_mod.CITIES_BY_STATE][:2])] if states else [], covered=_cov, known=_known, places=_places)
            text, _nq = core_v2g.drop_question_without_chips(text, chips_out)      # round 4: no valid chip, no closing question
            if _nq:
                usage["v2_closing_dropped"] = "no_chips"
        if any(_drops.values()):
            usage["dropped_sentences"] = {k: v for k, v in _drops.items() if v}
        usage["v2_diag"] = core_v2f.diag(
            cards_dropped=_cards_diag["dropped"], cards_reason=_cards_diag["reason"], cards_kept_over_advice=_cards_diag["kept_over_advice"],
            dropped={k: len(v) for k, v in _drops.items()}, site_help=bool(usage.get("site_help")), site_help_ignored=bool(usage.get("site_help_ignored")),
            fallback_guard=usage.get("v2_fallback") or "", closing_dropped=usage.get("v2_closing_dropped") or "",
            rule_of_thumb_unlabelled=bool(core_v2f.unlabelled_rule_of_thumb(text)))
        usage["closing_kind"] = core_v2c.question_kind(core_v2c.closing_question(text))
        usage["core_kind"] = flags.get("core_kind")
        usage["core_steps"] = [s.get("id") for s in flags.get("core_steps") or []]
    if share_on and not light:      # REC_BUDGET_SHARE + REC_STATED_GUESTS: price framing recorded (never edited), the minimum line attached by code
        _fr_review = budget_share.framing_matches(text)
        if _fr_review:
            usage["price_framing_for_review"] = _fr_review      # recorded only: this guard never changes the reply
        _orig_text = text
        _would = {}                      # what the rewriters would change; applied only with REC_REPLY_REWRITES (default off), recorded always
        _t = _attach_minimum_notes(text, cards)
        if _t != text:
            _would["minimum_note"] = True
        _t, _sc = _drop_figureless_state_comparisons(_t)
        if _sc:
            _would["state_comparison_removed"] = _sc
        _t, _yn = _neutral_price_lead(_t, last_user, states[0] if states else "")
        if _yn:
            _would["price_judgement_lead_replaced"] = True
        _jd = [i for i, _c in enumerate(cards) if isinstance(_c.get("reason"), str) and _JUDGE_LABEL.search(_c["reason"])]
        if _jd:
            _would["price_label_removed"] = len(_jd)
        _chips_new = _neutral_chips(chips_out, states)
        if _chips_new != chips_out:
            _would["chips_neutralised"] = True
        _t, _lf = _fix_price_order(_t, cards)
        if _lf:
            _would["price_order_reply"] = _lf
        _rg_cards = [dict(c) for c in cards]
        _rg = _fix_reason_claims(_rg_cards)
        if _rg:
            _would["price_order_card_reasons"] = _rg
        if _damaged(_orig_text, _t):
            _would["rewrite_fallback"] = True
        if _would:
            usage["rewrite_would_change"] = _would
        if config.REPLY_REWRITES:
            text = _t
            for i in _jd:
                cards[i]["reason"] = ""
            chips_out = _chips_new
            _fix_reason_claims(cards)
            for _k in ("state_comparison_removed", "price_judgement_lead_replaced", "price_label_removed"):
                if _would.get(_k):
                    usage[_k] = _would[_k]
            if _lf or _rg:
                usage["price_order_corrected"] = {"reply": _lf, "card_reasons": _rg}
            if _would.get("rewrite_fallback"):      # final safety net: a rewrite hurt the reply -> the model's own text, with only the code-built sentence
                text = _attach_minimum_notes(_orig_text, cards)
                _fx = _order_sentence(cards) if _price_claims_false(_orig_text, cards) else ""
                if _fx:
                    text = _insert_before_question(text, _fx)
                usage["rewrite_fallback"] = True
        if bare_n:
            # never state the bare number as a guest count; the one question goes in the budget slot
            _say = re.compile(r"\b%d\s+guests?\b" % bare_n, re.I)
            _kept = "\n".join(" ".join(x for x in _split_sentences(ln) if not _say.search(x)) for ln in str(text or "").split("\n"))
            text = re.sub(r"\n{3,}", "\n\n", _kept).strip() or text
            text, _asked = _end_with_question(text, budget_share.bare_number_ask(bare_n))
            usage["bare_number_question_added"] = True
            chips_out, usage["chip_ids"] = ["$%s budget" % format(bare_n * 1000, ","), "%d guests" % bare_n], ["code:bare"] * 2
        elif bud.get("ask"):
            text, _asked = _end_with_question(text, bud["ask"])
            if _asked:
                usage["unclear_budget_question_added"] = True
                chips_out, usage["chip_ids"] = list(BUDGET_CHIPS), ["code:budget"] * len(BUDGET_CHIPS)     # the answers to THIS question
    if config.CONTEXT_QUESTIONS and venue_searches and (
            context_questions.area_known(profile, known_area, active, searches, messages, memory_notes, user_context) or context_questions.area_asked_before(messages[:-1])):
        # the model (or the next-step line) asked where in the state although the area is known (a city or borough in the profile, a city the
        # couple named, one in this chat's filters) or the chat already asked it: that closing question goes, and its area chips with it
        text, _gone = context_questions.drop_area_question(text)
        if _gone:
            usage["area_question_dropped"] = True
            _ids = list(usage.get("chip_ids") or [])
            _keep = [i for i, c in enumerate(chips_out or []) if i < len(_ids) and str(_ids[i]).startswith("step:") and _ids[i] != "step:area"]
            chips_out = [chips_out[i] for i in _keep]         # the model's chips answered the dropped question: they go with it
            usage["chip_ids"] = [_ids[i] for i in _keep]
    if config.CONTEXT_QUESTIONS and not (share_on and not light and (bud.get("ask") or bare_n)) and venue_searches and cards:
        # ONE closing question added by code (never two): area first. The unclear-budget question above has priority and skips this.
        _cq = context_questions.pick(profile, states, known_area, active, searches, messages, memory_notes, user_context,
                                     profile_questions, cards, text)
        if _cq == "style" and context_questions.model_question_stays(text):
            _cq = ""        # the model closed with its own useful question (widen the area, compare...): it stays; style is asked later
            usage["style_question_deferred"] = True
        if _cq:
            text, _added = _end_with_question(text, context_questions.question_for(_cq, states), context_questions.WORDS[_cq])
            if _added:
                usage[_cq + "_question_added"] = True
                _opts = [o["label"] for o in profile_questions_mod.area_options([s for s in states if s in profile_questions_mod.CITIES_BY_STATE][:2])][:4] if _cq == "area" else list(STYLE_CHIPS)
                chips_out, usage["chip_ids"] = _opts, ["code:" + _cq] * len(_opts)
    if not light:
        # "profile budget" is said only about the profile's own number (chat 3446: a carried $30,000 was called that over a $70,000 profile)
        _mine = lambda t: budget_share.fix_profile_claims(t, _profile_budget(profile), last_user, said_before)
        _fixed = _mine(text)
        if _fixed != text:
            text, usage["profile_budget_claim_corrected"] = _fixed, True
        for _c in cards:
            if isinstance(_c, dict) and isinstance(_c.get("reason"), str):
                _c["reason"] = _mine(_c["reason"])
    result = {"text": text, "cards": cards, "chips": chips_out, "sources": final.get("sources") or [],
              **({"chip_ids": usage.get("chip_ids") or [], "closing_kind": usage.get("closing_kind") or "", "v2_diag": usage.get("v2_diag") or {}} if config.CORE_V2 else {}),
              "more_cards": more_cards(pool, {**extra, **seen}, cards, prior),
              # stored with this answer (hidden) - the chat's active filters from now on
              "search_filters": dict(vprimary["filters"]) if vprimary else dict(active),
              "notes_saved": saved_notes,
              "widgets": list(widgets),
              "dropped_unverified_ids": [v for v in final.get("vendor_ids", []) if v not in seen]}
    if config.GUESTS_TO_TOOLS and stated_carry and not vprimary and result["search_filters"].get("guests", stated_carry) == stated_carry:
        result["search_filters"]["stated_guests"] = stated_carry   # no search this turn: the count still rides with the chat
    if config.PHOTO_FIRST:   # "We don't have X" leads the photo-first line (photo_first.short_line)
        um = unmatched_name(timing, text, last_user, cards)
        if um:
            result["unmatched_name"] = um
    usage["repeat_bounced"] = bool(guard.get("repeat_bounced"))
    usage["repeats_shown"] = guard.get("repeats_shown") or []
    return result, usage
