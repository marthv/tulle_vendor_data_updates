r"""T1-4 rule: may a merge change an old Planner chat message (Xano table 43)? Standalone, read-only, no Xano calls.

Written 2026-11-25 by the independent QA agent (did not build the merge bot). See RULE.md for the plain-English version.

check_message(before_row, after_row, kept_id, kept_rowid, retired)  ->  Verdict(status, reasons, notes)

status:
  UNCHANGED  after == before exactly (no listing of this merge on any card, or nothing touched)
  ACCEPTED   the ONLY change is the owner-accepted one (T1-4): cards of the merged venue were collapsed/repointed so the
             venue is shown by exactly one card, that card IS the kept listing (vendor_id = kept, vendor_idx = kept row
             id or absent) and is an untouched copy of one of the venue's own cards from before (ids repointed, nothing
             else edited); every other card is identical and in the same order; every other column is identical.
  FAIL       anything else.

A "card of the merged venue" = a dict card whose vendor_id is the kept id or a retired id, or whose vendor_idx is the
kept or a retired row id. Matching is by key only (never by name or prose), the same way the merge itself matches.

Non-venue cards (the compare widget, sources, the search-filter card ...) may have ids nested inside them (e.g. a widget
row's vendor_id). Added 2026-11-26 (message 4434, Mouzon House merge): those ids may be repointed from a retired listing
to the kept one, at any depth, matched by id key only (ID_KEYS, or a key ending in vendor_idx). Everything else in the
card must be byte-identical: same rows, same order, same figures, same names. A retired id left anywhere in any card
after the merge is a FAIL, even when the message is otherwise untouched.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

ID_KEYS = ('vendor_id', 'best_vendor_id', 'matched_vendor_id', 'venue_vendor_id')


@dataclass
class Verdict:
    status: str                      # UNCHANGED | ACCEPTED | FAIL
    reasons: list = field(default_factory=list)   # why it FAILED (empty unless FAIL)
    notes: list = field(default_factory=list)     # what the couple now sees differently (for ACCEPTED)

    @property
    def ok(self):
        return self.status in ('UNCHANGED', 'ACCEPTED')


def _parse(v):
    if isinstance(v, str) and v[:1] in '[{':
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _canon(v):
    return json.dumps(_parse(v), sort_keys=True, ensure_ascii=False)


def _is_group(card, ids, rowids):
    if not isinstance(card, dict):
        return False
    if any(isinstance(card.get(k), str) and card[k].strip() in ids for k in ID_KEYS):
        return True
    return any(k.endswith('vendor_idx') and isinstance(x, int) and not isinstance(x, bool) and x in rowids
               for k, x in card.items())


def _repoint(card, idmap, ridmap):
    """the card as it would read if only its ids were moved to the kept listing (keys only, never prose)"""
    out = {}
    for k, x in card.items():
        if k in ID_KEYS and isinstance(x, str) and x.strip() in idmap:
            out[k] = idmap[x.strip()]
        elif k.endswith('vendor_idx') and isinstance(x, int) and not isinstance(x, bool) and x in ridmap:
            out[k] = ridmap[x]
        else:
            out[k] = x
    return out


def _repoint_deep(x, idmap, ridmap):
    """x with every id-key value moved from a retired listing to the kept one, at any depth (keys only, never prose)"""
    if isinstance(x, list):
        return [_repoint_deep(v, idmap, ridmap) for v in x]
    if not isinstance(x, dict):
        return x
    out = {}
    for k, v in x.items():
        if k in ID_KEYS and isinstance(v, str) and v.strip() in idmap:
            out[k] = idmap[v.strip()]
        elif k.endswith('vendor_idx') and isinstance(v, int) and not isinstance(v, bool) and v in ridmap:
            out[k] = ridmap[v]
        else:
            out[k] = _repoint_deep(v, idmap, ridmap)
    return out


def _retired_refs(x, rids, rrowids, path='cards'):
    """paths of every id key, at any depth, that still holds a retired id or retired row id"""
    found = []
    if isinstance(x, list):
        for i, v in enumerate(x):
            found += _retired_refs(v, rids, rrowids, f'{path}[{i}]')
    elif isinstance(x, dict):
        for k, v in x.items():
            p = f'{path}.{k}'
            if k in ID_KEYS and isinstance(v, str) and v.strip() in rids:
                found.append(f'{p}={v}')
            elif k.endswith('vendor_idx') and isinstance(v, int) and not isinstance(v, bool) and v in rrowids:
                found.append(f'{p}={v}')
            else:
                found += _retired_refs(v, rids, rrowids, p)
    return found


def _same(expected, actual):
    return _canon(expected) == _canon(actual)


def check_message(before, after, kept_id, kept_rowid, retired):
    """before/after: the table-43 row (dict) read before and after the merge. retired: {retired Vendor_ID: table-11 row id}."""
    fails, notes = [], []
    if before is None or after is None:
        return Verdict('FAIL', ['message row missing ' + ('before' if before is None else 'after') + ' the merge'])
    ids = {kept_id, *retired}
    rowids = {kept_rowid, *retired.values()}
    idmap = {r: kept_id for r in retired}
    ridmap = {rid: kept_rowid for rid in retired.values()}

    # 1. every column except cards must be byte-for-byte the same (text, chips, role, chat, timestamps ...)
    for c in sorted(set(before) | set(after)):
        if c == 'cards':
            continue
        if _canon(before.get(c)) != _canon(after.get(c)):
            fails.append(f'column {c!r} changed')

    bc, ac = _parse(before.get('cards')), _parse(after.get('cards'))
    # 1b. no card, at any depth, may still point at a retired listing after the merge (even if nothing else changed)
    left = _retired_refs(ac, set(retired), set(retired.values()))
    if left:
        fails.append('a retired id is still in the message after the merge: ' + ', '.join(left[:5])
                     + (f' (+{len(left) - 5} more)' if len(left) > 5 else ''))
    if _canon(bc) == _canon(ac):
        return Verdict('FAIL', fails) if fails else Verdict('UNCHANGED')
    if not isinstance(bc, list) or not isinstance(ac, list):
        return Verdict('FAIL', fails + ['cards is not a list on both sides'])

    group_before = [c for c in bc if _is_group(c, ids, rowids)]
    group_after = [c for c in ac if _is_group(c, ids, rowids)]

    # 2. the venue must still be shown, by exactly one card, and that card must be the kept listing
    if group_before and not group_after:
        fails.append('the merged venue disappeared from the message (no kept card left)')
    if len(group_after) > 1:
        fails.append(f'the merged venue is on {len(group_after)} cards after the merge (must be exactly one)')
    for c in group_after:
        if c.get('vendor_id') != kept_id:
            fails.append(f'a card of the merged venue still points at {c.get("vendor_id")!r}, not the kept {kept_id}')
        if 'vendor_idx' in c and c.get('vendor_idx') not in (None, kept_rowid):
            fails.append(f'kept card has vendor_idx {c.get("vendor_idx")!r}, expected {kept_rowid}')

    # 3. after must be: the before list, ids repointed, with only cards of the merged venue removed, same order.
    #    Non-venue cards may only have their nested id keys repointed (retired -> kept); nothing else in them changes.
    #    Non-venue cards (and the meta/search card) can never equal a venue card, so a greedy walk is exact.
    rb = [_repoint(c, idmap, ridmap) if _is_group(c, ids, rowids) else _repoint_deep(c, idmap, ridmap) for c in bc]
    j, dropped, lost = 0, [], []
    for orig, c in zip(bc, rb):
        if j < len(ac) and _same(c, ac[j]):
            j += 1
        elif _is_group(orig, ids, rowids):
            dropped.append(orig)
        else:
            lost.append(c)
    if lost:
        for c in lost:
            label = (c.get('name') or c.get('vendor_id') or c.get('meta')) if isinstance(c, dict) else c
            fails.append(f'a card of an unrelated venue was lost or edited: {label!r}')
    if j != len(ac):
        fails.append(f'{len(ac) - j} card(s) after the merge are new, edited or out of order')

    if fails:
        return Verdict('FAIL', fails)

    # 4. accepted: say plainly what the couple now sees differently
    surv = group_after[0] if group_after else {}
    for d in dropped:
        lost_fields = sorted(k for k in d if k not in ID_KEYS and not k.endswith('vendor_idx')
                             and _canon(d.get(k)) != _canon(surv.get(k)))
        msg = f'dropped duplicate card {d.get("vendor_id")}'
        if not d.get('more') and surv.get('more'):
            msg += ' (it was a featured pick; the venue now shows only as a "more" card)'
        if lost_fields:
            msg += '; fields the couple no longer sees from it: ' + ', '.join(lost_fields)
        notes.append(msg)
    for o, c in zip(bc, rb):
        if _is_group(o, ids, rowids) and _canon(o) != _canon(c) and o not in dropped:
            notes.append(f'card {o.get("vendor_id")} repointed to {kept_id}')
    for i, (o, c) in enumerate(zip(bc, rb)):
        if not _is_group(o, ids, rowids) and _canon(o) != _canon(c):
            moved = _retired_refs(o, set(retired), set(retired.values()), f'cards[{i}]')
            label = o.get('meta') if isinstance(o, dict) else None
            notes.append(f'{label or "non-venue"} card: {len(moved)} id(s) repointed to {kept_id} '
                         f'({", ".join(moved)}); nothing else in it changed')
            ckept = len(_retired_refs(c, {kept_id}, {kept_rowid}))      # id keys holding the kept id, by key only
            if ckept > 1:
                notes.append(f'{label or "non-venue"} card now lists the kept listing {ckept} times '
                             '(it listed both duplicates before the merge)')
    return Verdict('ACCEPTED', [], notes)
