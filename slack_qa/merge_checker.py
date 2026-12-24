r"""Independent merge checker, run by batch.py as its OWN process before and after every merge of a batch. READ-ONLY on Xano.

PORTED from the pilot's checker (data agent's merge_check.py, the copy of 2026-11-25 07:10 UTC, sha256 f14b8eca2b9f974e): every
check below is that file's text. It does not import or read the merge endpoint or any other bot module. What differs:
  1. Xano token and address come from the bot's environment (XANO_METADATA_TOKEN, XANO_META_BASE, XANO_WORKSPACE_ID).
  2. The live rebuild code runs in quickjs (no network, time and memory limits) instead of a local node process, and is read
     from Xano on every run (the original cached it in a file that had to be deleted by hand).
  3. Before anything is checked, that live code must be the copy this file was written against (pins.py, which says how a pin
     is refreshed): fn21 and fn167 (utils/hidden_pdf_ids) are re-implemented here, and fn54/fn61 have their database steps
     re-implemented. Anything else = "can't run" naming every function that differs, never a pass.
  4. Florists can't be checked here (their summary is rebuilt by scripts that aren't in this service): "can't run".
  5. Command line: `run` verbs write one JSON result file; exit 0 PASS, 1 FAIL, 3 can't run. Page views (clicks) are always read
     for verify, as the runbook's extra step did by hand. drain() takes its time limit as an argument.
  6. Added (watched_undo): the couple-row watcher also runs during an undo, so an edit made after the pre-undo snapshot is seen.
     verify_undone itself is the original's text.
  7. Added 2026-11-27 (owner ruling T1-4, extended 11-26): old Planner chat messages (table 43) are judged by t1_4_rule.check_message,
     the independent QA agent's rule (checker_t1_4/rule.py, vendored here unchanged and pinned by T1_4_PIN), in place of the plain
     "ids remapped" comparison. UNCHANGED / ACCEPTED pass; FAIL is a COUPLE_DATA failure, so a batch stops. A rule file that does
     not match the pin = "can't run", never a pass. verify_undone is not changed by this.
"""
import sys, os, json, re, time, hashlib, datetime, argparse, collections
import urllib.request, urllib.error, concurrent.futures as cf
import traceback
import t1_4_rule
import ident
import pins
# sha256 of t1_4_rule.py with CRLF line endings made LF (git may check it out either way). Must equal checker_t1_4/rule.py, 2026-11-26.
T1_4_PIN = 'e5e7b52bf2fa3c9892addcacd4e583a611a56aeebf3b454d7ff167b8b806e479'
META = (os.environ.get('XANO_META_BASE') or 'https://xqtb-2ma7-ijfy.n7e.xano.io/api:meta').rstrip('/') + \
    '/workspace/' + (os.environ.get('XANO_WORKSPACE_ID') or '1')
# sha256[:16] of the live source this file was written against (see pin() and pins.py): {function: pin}
PINS = dict(pins.MERGE_CHECKER)


class CantRun(RuntimeError):
    pass


class CodeDrift(CantRun):
    """A live function is not the copy this checker expects. Affects every merge: nothing can be checked until the bot is updated."""
    def __init__(self, functions):
        self.functions = sorted(functions)
        super().__init__(f'the live Xano function{"s differ" if len(self.functions) > 1 else " differs"} from the copy this '
                         f'checker expects: {pins.describe(self.functions)}')


class PairCantRun(CantRun):
    """This checker can't check THESE listings (other merges are not affected)."""

# ---------------------------------------------------------------- what references a vendor (own inventory, see inventory.md)
# kind: id text | ids text[] | json (deep) | rowid int t11 id.  action: move | derived | keep (history: must NOT change)
REFS = [
    (10, 'Vendor_ID', 'id', 'move'), (36, 'VENDOR_ID', 'id', 'move'), (37, 'Vendor_ID', 'id', 'move'),
    (84, 'Vendor_ID', 'id', 'move'), (85, 'Vendor_ID', 'id', 'move'), (87, 'Vendor_ID', 'id', 'move'),
    (92, 'Vendor_ID', 'id', 'move'), (93, 'Vendor_ID', 'id', 'move'),
    (86, 'venue_vendor_id', 'id', 'move'), (86, 'matched_vendor_id', 'id', 'move'),
    (65, 'vendor_id', 'id', 'move'), (66, 'vendor_id', 'id', 'move'), (66, 'payload', 'json', 'move'),
    (67, 'vendor_id', 'id', 'move'), (70, 'vendor_id', 'id', 'move'), (73, 'vendor_id', 'id', 'move'), (74, 'vendor_id', 'id', 'move'),
    (31, 'vendor_id', 'id', 'move'), (33, 'vendor_id', 'id', 'move'), (90, 'vendor_id', 'id', 'move'),
    (1, 'favorited_vendors', 'ids', 'move'), (1, 'last_viewed_vendor_id', 'id', 'move'), (1, 'pricing_viewed_ctx', 'json', 'move'),
    (43, 'cards', 'json', 'move'),
    (71, 'matched_vendor_id', 'id', 'move'), (71, 'matched_vendor_idx', 'rowid', 'move'),
    (62, 'VENDOR_ID', 'id', 'derived'), (71, 'VENDOR_ID', 'id', 'derived'),
    (91, 'best_vendor_id', 'id', 'keep'), (91, 'alternatives', 'json', 'keep'), (57, 'top_vendor_id', 'rowid', 'keep'),
    (79, 'tools', 'json', 'keep'),
]
ALL_T = sorted({t for t, *_ in REFS})
MOVE_T = sorted({t for t, c, k, a in REFS if a == 'move' and t != 71})
COUPLE_T = {1, 31, 33, 43, 90}
NAME_COLS = {1: ['last_viewed_vendor_name'], 31: ['venue_name'], 33: ['vendor_name'], 90: ['vendor_name'], 65: ['venue_name'],
             74: ['vendor_name'], 71: ['matched_vendor_name', 'matched_category']}

# ---------------------------------------------------------------- EXCLUDED AS LIVE: fixed BEFORE the pilot (AMENDMENT 2). Diffs still print as info.
EXCLUDED = {
    1: {'last_viewed_at', 'last_active_at', 'FreeViewsRemaining', 'total_pdf_views', 'total_vendor_views', 'total_pdf_submissions',
        'total_payments', 'total_amount_paid', 'date_until_access', 'last_emailed', 'token_session', 'token_session_axpires', 'magic_link',
        'bonus_views_at', 'pricing_viewed_at', 'abandon_email_sent_at', 'tours_seen', 'discount_popup_triggered', 'vendor_warning_triggered',
        'paywall_offer_code', 'paywall_offer_expires_at', 'paywall_offer_code_4w', 'forever_access_purchased', 'hub_id', 'hub_key',
        'google_oauth', 'password', 'Wedding_Date', 'Planning_Phase', 'Wedding_Budget', 'Wedding_Location', 'Wedding_Location_Updated',
        'Wedding_Guest_Count', 'onboarding_goals', 'wedding_vibes', 'venue_customization', 'terms_version', 'landing_page', 'first_seen_at',
        'profile_picture', 'role', 'name', 'email'},
    11: {'google_data_cache', 'google_data_last_fetched', 'flt_synced_at', 'flt_fl_synced_at', 'mk_keys_at'},
    62: {'id', 'created_at', 'computed_at'}, 71: {'id', 'computed_at'},
    10: {'enriched_at'}, 70: {'busy_dates', 'busy_count', 'last_sync_at', 'last_sync_status', 'last_sync_error'},
    57: {'top_vendor_id', 'top_vendor_name', 'top_vendor_clicks', 'vendor_count', 'venue_count', 'vendor_count_by_category', 'updated_at'},
}
# Clicks_on_Venue is NOT excluded: a difference is a FAIL the operator must explain (each real page view adds exactly 1).

# PII never reaches disk: for these tables only the listed columns are kept in clear, the rest become a sha256 (still comparable).
CLEAR = {1: {'id', 'favorited_vendors', 'last_viewed_vendor_id', 'last_viewed_vendor_name', 'pricing_viewed_ctx', 'last_active_at'},
         31: {'id', 'created_at', 'vendor_id', 'venue_name', 'Selected'},
         33: {'id', 'created_at', 'user_id', 'vendor_id', 'vendor_name', 'Selected', 'Category'},
         43: {'id', 'created_at', 'chat_id', 'role', 'cards'}, 65: {'id', 'vendor_id', 'venue_name', 'status', 'vendor_account_id'},
         66: {'id', 'vendor_id', 'payload', 'kind', 'status'}, 67: {'id', 'vendor_id'},
         70: {'id', 'vendor_id', 'provider', 'status', 'vendor_account_id'}, 79: {'id', 'tools', 'surface'}}
HASH_11 = {'User_Email', 'google_data_cache'}


def H(v):
    return 'sha:' + hashlib.sha256(json.dumps(v, sort_keys=True, default=str).encode()).hexdigest()[:20]


def redact(t, r):
    if t in CLEAR:
        return {k: (v if k in CLEAR[t] or v in (None, '', [], 0, False) else H(v)) for k, v in r.items()}
    if t == 11:
        return {k: (H(v) if k in HASH_11 and v not in (None, '') else v) for k, v in r.items()}
    return r


# ---------------------------------------------------------------- Xano (GET and POST .../content/search only)
def api(method, path, body=None, t404=False):
    tok = os.environ.get('XANO_METADATA_TOKEN') or ''
    if not tok:
        raise CantRun('XANO_METADATA_TOKEN is not set')
    assert method == 'GET' or (method == 'POST' and path.endswith('/content/search')), 'read-only checker'
    for i in range(7):
        try:
            rq = urllib.request.Request(META + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                        headers={'Authorization': 'Bearer ' + tok, 'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0 merge-check'})
            return json.load(urllib.request.urlopen(rq, timeout=240))
        except urllib.error.HTTPError as e:
            msg = e.read().decode()[:200]
            if e.code == 404 and t404:
                return None
            if e.code in (429, 500, 502, 503, 504) and i < 6:
                time.sleep(2 + 4 * i)
                continue
            raise RuntimeError(f'{e.code} {path} {msg}')
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if i == 6:
                raise
            time.sleep(2 + 4 * i)


def search(t, q, per=250):
    """all rows matching; raises unless every promised row arrived (a silently ignored filter is caught by the exact re-filter in snapshot)."""
    out, p, total = {}, 1, 0
    while True:
        d = api('POST', f'/table/{t}/content/search', {'page': p, 'per_page': per, 'search': q, 'sort': {'id': 'asc'}})
        for r in d['items']:
            out[r['id']] = r
        total = d['itemsTotal']
        if not d.get('nextPage'):
            break
        p += 1
    if len(out) < total:
        raise RuntimeError(f't{t} {q}: got {len(out)} of {total} rows')
    return list(out.values())


def count(t):
    return api('GET', f'/table/{t}/content?per_page=1&page=1')['itemsTotal']


def getrow(t, i):
    return api('GET', f'/table/{t}/content/{i}', t404=True)


# ---------------------------------------------------------------- deep search helpers
def parse(v):
    if isinstance(v, str) and v[:1] in '[{':
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def mentions(v, vids, rids, path=''):
    """every (path, value) in a JSON value that IS a vendor id in vids, or sits under a *vendor_idx key and is a row id in rids. Prose not matched."""
    v = parse(v)
    out = []
    if isinstance(v, dict):
        for k, x in v.items():
            p = f'{path}.{k}'
            if k in vids:
                out.append((path + '.<key>', k))
            if k.endswith('vendor_idx') and isinstance(x, int):
                if x in rids:
                    out.append((p, x))
            else:
                out += mentions(x, vids, rids, p)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            out += mentions(x, vids, rids, f'{path}[{i}]')
    elif isinstance(v, str):
        if v.strip() in vids:
            out.append((path, v.strip()))
        elif re.fullmatch(r'\w+:V\d+', v.strip()) and v.strip().split(':')[1] in vids:
            out.append((path, v.strip()))
    return out


def refs_of(t, r, vids, rids):
    out = []
    for t2, c, k, a in REFS:
        if t2 != t:
            continue
        v = r.get(c)
        if k == 'id' and isinstance(v, str) and v.strip() in vids:
            out.append((c, v.strip(), a))
        elif k == 'ids':
            out += [(c, x, a) for x in (v or []) if x in vids]
        elif k == 'rowid' and isinstance(v, int) and v in rids:
            out.append((c, v, a))
        elif k == 'json':
            out += [(c + p, x, a) for p, x in mentions(v, vids, rids)]
    return out


def remap(v, idmap, ridmap):
    """expected JSON after a merge: ids replaced by value anywhere in the structure (not in prose), vendor_idx by row id."""
    pv = parse(v)
    was_str = isinstance(v, str) and not isinstance(pv, str)

    def go(x, key=''):
        if isinstance(x, dict):
            return {k: go(y, k) for k, y in x.items()}
        if isinstance(x, list):
            o = [go(y) for y in x]
            if o and all(isinstance(y, str) and re.fullmatch(r'V\d+', y) for y in o):
                o = list(dict.fromkeys(o))
            return o
        if isinstance(x, str) and x.strip() in idmap:
            return idmap[x.strip()]
        if key.endswith('vendor_idx') and isinstance(x, int) and x in ridmap:
            return ridmap[x]
        return x
    r = go(pv)
    return json.dumps(r) if was_str else r


# ---------------------------------------------------------------- fresh recompute of derived data (from the moved rows)
uniq = lambda l: list(dict.fromkeys(l))


def hidden_pdf_ids(vid, pdf_ids, t10, merged_in=()):
    """Own port of utils/hidden_pdf_ids (function 167): the ids among pdf_ids with a table-10 row Show_PDF == false on this
    listing or a listing merged into it (merged_in = those Vendor_IDs, direct only, as the function reads them)."""
    ids = uniq([x for x in (str(p).strip() for p in pdf_ids if p is not None) if x])
    if not ids or not str(vid or '').strip():
        return []
    listings, want = {vid, *merged_in}, set(ids)
    return uniq([p['PDF_ID'] for p in t10
                 if p.get('Vendor_ID') in listings and p.get('PDF_ID') in want and p.get('Show_PDF') is False])


def fn21(vid, t10, t36, t37, s11, merged_in=()):
    """Own port of recompute_vendor_filter_aggregates (function 21, v7) + trigger 5's keys. t37 = table-37 rows (any vendor)."""
    prim = {p['PDF_ID'] for p in t10 if p.get('Vendor_ID') == vid and p.get('Current_Assignment') == 'Primary'}
    all_rows = sorted([r for r in t36 if r.get('VENDOR_ID') == vid], key=lambda r: -r['id'])
    mine37 = [r for r in t37 if r.get('Vendor_ID') == vid]
    hidden = set(hidden_pdf_ids(vid, [r.get('PDF_ID') for r in all_rows + mine37], t10, merged_in))
    rows = [r for r in all_rows if r.get('PDF_ID') not in hidden]          # a hidden PDF's prices are off the listing
    n37 = len(mine37) - sum(r.get('PDF_ID') in hidden for r in mine37)
    n = lambda v: v or 0
    price = [r for r in rows if r['PDF_ID'] in prim] or rows
    fee = lambda r: r['Package_Price'] if n(r.get('Package_Price')) > 0 else n(r['Venue_Fee_on_a_Peak_Season_Saturday'])
    pp = lambda r: r['Hourly_Rate'] if n(r.get('Hourly_Rate')) > 0 else n(r['Per_Person_Food_and_Beverage_on_a_Peak_Season_Saturday'])
    fb = lambda r: n(r['Food_and_Beverage_Min_on_a_Peak_Season_Saturday'])
    mm = lambda l: (min(l), max(l)) if l else (0, 0)
    pos = lambda f: mm([f(r) for r in price if f(r) > 0])
    co = lambda r, a, b: r.get(a) or r.get(b) or ''
    off = uniq([x for x in (co(r, 'Coverage_Band', 'Venue_Offering') for r in rows) if x])
    typ = uniq([x for x in (co(r, 'Service_Type', 'Venue_Type') for r in rows) if x])
    raw = [x for x in (co(r, 'Included_Services', 'Venue_Attributes') for r in rows) if x]
    att = uniq([y.strip() for x in raw for y in x.split(';') if y.strip()])
    first = lambda k: next((r[k] for r in rows if r.get(k)), '')
    outdoor = any((r.get('Outside_Ceremony_Space') or '').strip().lower() == 'yes' for r in rows)
    cap = [n(r['Max_Capacity_Seated']) for r in rows]
    F, P, B = mm([fee(r) for r in rows]), mm([pp(r) for r in rows]), mm([fb(r) for r in rows])
    gl = dict(space_count=len(rows), pricing_row_count=n37, pricing_years=uniq([r.get('Pricing_Year') for r in rows]), venue_types=typ,
              venue_offerings=off, venue_attributes=uniq(raw), min_max_capacity_seated=mm(cap)[0], max_max_capacity_seated=mm(cap)[1],
              min_venue_fee_peak_sat=F[0], max_venue_fee_peak_sat=F[1], min_fb_min_peak_sat=B[0], max_fb_min_peak_sat=B[1],
              min_per_person_fb_peak_sat=P[0], max_per_person_fb_peak_sat=P[1], has_outdoor_ceremony=outdoor,
              contact_information=first('Contact_Information'), pdf_description=first('Description'), vendor_category=first('Vendor_Category'))
    f, p, b = pos(fee), pos(pp), pos(fb)
    e = dict(flt_min_venue_fee=f[0], flt_max_venue_fee=f[1], flt_min_ppfb=p[0], flt_max_ppfb=p[1], flt_min_fbmin=b[0], flt_max_fbmin=b[1],
             flt_venue_offerings=off, flt_venue_types=typ, flt_venue_attributes=att, flt_outdoor_ceremony=outdoor,
             flt_space_count=len(rows), flt_glance=gl)
    e['_cap_fill'] = max([n(r['Max_Capacity_Seated']) for r in price] or [0])
    toks = uniq([x.strip() for x in (s11.get('State') or '').split(',') if x.strip()])
    c = (s11.get('Country') or '').strip()
    if c and 'country:' + c not in toks:
        toks.append('country:' + c)
    e['flt_states'], e['mk_name_key'], e['mk_domain'] = toks, name_key(s11.get('Name')), domain(s11.get('Website'))
    return e


TLDS = ['.com', '.net', '.org', '.co', '.us', '.biz', '.info', '.events', '.studio', '.photography', '.io', '.me', '.mx']


def _squash(s):
    o, prev = '', False
    for ch in s:
        if ord(ch) <= 32:
            if not prev and o:
                o += ' '
            prev = True
        else:
            o += ch
            prev = False
    return o.rstrip(' ')


def _noproto(l):
    for p in ('https://', 'http://'):
        if l.startswith(p):
            return l[len(p):]
    return l


def name_key(nm):
    l = _noproto(_squash(str(nm or '')).lower())
    l = (l[4:] if l.startswith('www.') else l).split('/')[0]
    for _ in range(2):
        t = next((t for t in TLDS if len(l) > len(t) and l.endswith(t)), '')
        if not t:
            break
        l = l[:-len(t)]
    return ''.join(c for c in l if c in 'abcdefghijklmnopqrstuvwxyz0123456789')


def domain(n):
    l = _noproto(_squash(str(n or '').lower()))
    if '@' in l:
        l = l[l.index('@') + 1:]
    if l.startswith('www.'):
        l = l[4:]
    for ch in '/?#: ':
        if ch in l:
            l = l[:l.index(ch)]
    l = l.rstrip('.')
    if '.' not in l:
        return ''
    lab = l.split('.')
    if any(not re.fullmatch(r'[a-z0-9-]+', x) for x in lab) or not re.fullmatch(r'[a-z]{2,}', lab[-1]):
        return ''
    keep = 3 if len(lab) >= 3 and lab[-2] in ('co', 'com', 'net', 'org', 'gov', 'edu', 'ac') else 2
    return '.'.join(lab[-keep:]) if len(lab) >= keep else ''


_SRC = {}
_LAM = re.compile(r'code = """\r?\n(.*?)\r?\n\s*"""\s*\r?\n\s*timeout = \d+\s*\r?\n\s*\}\s*as \$(\w+)', re.S)
_GUARD = re.compile(r'(?ms)^[ \t]*// GUARD ([A-Z]) START.*?^(.*?)^[ \t]*// GUARD \1 END')


def source(fid):
    """the live rebuild functions' own source, read from Xano once per run"""
    if fid not in _SRC:
        _SRC[fid] = api('GET', f'/function/{fid}?include_xanoscript=true')['xanoscript']['value']
    return _SRC[fid]


def pin(src, fid):
    """fn21: all of it. fn54/fn61: everything around the lambdas (which rows go in) plus the guard blocks inside them; their maths
    is run as it is. Comments, spacing and commas don't count."""
    g = ''.join(m.group(2) for m in _GUARD.finditer(src)) if fid != 21 else ''
    shell = src if fid == 21 else _LAM.sub(lambda m: f'<lambda {m.group(2)}>', src)
    x = re.sub(r'[\s,]', '', re.sub(r'(?m)^\s*//.*$', '', shell + '\n@GUARD\n' + g))
    return hashlib.sha256(x.encode()).hexdigest()[:16]


def expect_code(fid):
    if pin(source(fid), fid) != PINS[fid]:
        raise CodeDrift([fid])


def known_code():
    """every pinned function, so the answer names all that differ and not only the first"""
    bad = [f for f in PINS if pin(source(f), f) != PINS[f]]
    if bad:
        raise CodeDrift(bad)
    return dict(PINS)


def lambdas(fid):
    expect_code(fid)
    return [m.group(1) for m in _LAM.finditer(source(fid))]


def node(code, var):
    """the lambda with $var = var, in quickjs (name kept from the original, which ran node)"""
    try:
        import quickjs
    except ImportError as e:
        raise CantRun('the JS engine (quickjs-ng) is not installed') from e
    ctx = quickjs.Context()
    ctx.set_memory_limit(256 << 20)
    ctx.set_time_limit(60)
    ctx.eval("function run(body, v) { return JSON.stringify(new Function('$var', body)(JSON.parse(v))); }")
    return json.loads(ctx.get('run')(code, json.dumps(var)))


def fn54(vid, t36, t37, t10, t11row, merged_in=()):
    own = lambda rows, c: [r for r in rows if r.get(c) == vid]
    # fn54's variant merge and label ties depend on the ORDER of the rows it is handed. Live, Xano hands it table 36 newest-id-first
    # (measured 2026-11-29: .claude/joined_rooms_2026-11-29/dryrun.md, 59 of 60 venues; and Aldworth V5343, where oldest-first dropped
    # the room manorandgrounds that the live rebuild keeps). The old checker handed it oldest-first and falsely paused that merge.
    t36_live = sorted(own(t36, 'VENDOR_ID'), key=lambda r: -r['id'])
    mine37 = own(t37, 'Vendor_ID')
    hidden = hidden_pdf_ids(vid, [r.get('PDF_ID') for r in t36_live + mine37], t10, merged_in)
    return node(lambdas(54)[0], dict(vid=vid, t36=t36_live, t37=mine37, pdfs=own(t10, 'Vendor_ID'), existing=[],
                                     vendor_rows=[t11row], hidden_ids=hidden))['rows']


def fn61_parse(vid, t36, t10=(), merged_in=()):
    rows = sorted([r for r in t36 if r.get('VENDOR_ID') == vid], key=lambda r: -r['id'])[:500]
    hidden = set(hidden_pdf_ids(vid, [r.get('PDF_ID') for r in rows], t10, merged_in))
    rows = [r for r in rows if r.get('PDF_ID') not in hidden]
    return node(lambdas(61)[0], dict(rows_v=[{k: r.get(k) for k in ('id', 'PDF_ID', 'Preferred_Vendors')} for r in rows]))


def fn61(vid, par, t11row, dom, nam):
    return node(lambdas(61)[1], dict(vid=vid, parse=par, venue=[t11row], dom_v=dom, name_v=nam, existing=[]))['rows']


# ---------------------------------------------------------------- snapshot
T11_LITE = ('id', 'Vendor_ID', 'Name', 'Category', 'Validated_Data', 'Clicks_on_Venue', 'flt_states', 'mk_domain', 'mk_name_key')


def snapshot(S, L, base=None, full=False, log=print, par=False):
    known_code()
    t0 = time.time()
    ids = [S] + L
    vids = set(ids)
    tables, timing = collections.defaultdict(dict), {}
    s11 = {r['Vendor_ID']: r for r in search(11, {'Vendor_ID|in': ids})}
    if not vids <= set(s11):
        raise PairCantRun(f'missing in t11: {sorted(vids - set(s11))}')
    rid = {v: s11[v]['id'] for v in ids}
    rids = set(rid.values())
    jobs = [(11, {'merged_into|in': ids})]
    for t, c, k, a in REFS:
        if k == 'id':
            jobs.append((t, {f'{c}|in': ids}))
        elif k == 'rowid':
            jobs += [(t, {c: v}) for v in sorted(rids)]
        else:                                   # array / json: substring search is a superset, exact re-filter below
            jobs += [(t, {f'{c}|includes': v}) for v in ids]

    def run(j):
        s = time.time()
        return j, search(*j), time.time() - s
    with cf.ThreadPoolExecutor(4) as ex:
        for (t, q), rows, dt in ex.map(run, jobs):
            key = f't{t}.{list(q)[0]}'
            timing[key] = round(timing.get(key, 0) + dt, 1)
            for r in rows:
                if t == 11 or refs_of(t, r, vids, rids):
                    tables[t][r['id']] = r
    for v in ids:
        tables[11][rid[v]] = s11[v]
    if base:                                    # every base row re-read by id, wherever it points now (None = deleted)
        need = [(int(t), int(i)) for t, rows in base['tables'].items() for i in rows if int(i) not in tables[int(t)]]
        with cf.ThreadPoolExecutor(6) as ex:
            for (t, i), r in zip(need, ex.map(lambda x: getrow(*x), need)):
                if r is not None or t not in (62, 71):
                    tables[t][i] = r
    snap = dict(S=S, L=L, rid=rid, t11_at=t0, taken=datetime.datetime.now(datetime.timezone.utc).isoformat(), tables={},
                counts=_counts(ALL_T + [11], par))
    snap['fresh'] = fresh(S, L, rid, tables, live=True, earlier=earlier_hidden(ids, tables))
    for t, rows in tables.items():
        snap['tables'][str(t)] = {str(i): (redact(t, r) if r else None) for i, r in sorted(rows.items())}
    if full:
        snap['manifest'] = manifest(log)
    snap['secs'], snap['timing'] = round(time.time() - t0, 1), timing
    return json.loads(json.dumps(snap))


def _counts(tables, par=False):
    """{table: row total}. par (MERGE_CHECK_FAST): the 26 one-row reads go four at a time instead of one after another; same values."""
    if not par:
        return {str(t): count(t) for t in tables}
    with cf.ThreadPoolExecutor(4) as ex:
        return {str(t): n for t, n in zip(tables, ex.map(count, tables))}


def merged_into_map(tables):
    """{kept id: [ids merged into it]} from the table-11 rows of the snapshot"""
    out = collections.defaultdict(list)
    for r in tables.get(11, {}).values():
        if r and str(r.get('merged_into') or '').strip():
            out[str(r['merged_into']).strip()].append(r.get('Vendor_ID'))
    return out


def earlier_hidden(ids, tables):
    """hidden table-10 rows still sitting on a listing merged into one of these earlier: they hide prices too (fn167), and the
    snapshot's own table-10 rows are only those of ids"""
    old = sorted({v for k, vs in merged_into_map(tables).items() if k in ids for v in vs if v and v not in ids})
    return [r for r in search(10, {'Vendor_ID|in': old}) if r.get('Show_PDF') is False] if old else []


def fresh(S, L, rid, tables, live, hits=None, earlier=()):
    """fresh derived values for every id, from the rows in this snapshot"""
    T = {t: [r for r in tables.get(t, {}).values() if r] for t in (10, 36, 37)}
    hid10 = T[10] + [r for r in earlier if r.get('id') not in {x.get('id') for x in T[10]}]
    merged = merged_into_map(tables)
    out = {}
    lite = lambda rs: [{k: r[k] for k in T11_LITE} for r in sorted(rs, key=lambda r: r['id'])]
    for v in [S] + L:
        row = tables[11][rid[v]]
        mi = merged.get(v, [])
        e = {'t11': fn21(v, hid10, T[36], T[37], row, mi)}
        e['has_source'] = any(r.get('VENDOR_ID') == v for r in T[36]) or any(r.get('Vendor_ID') == v for r in T[37])
        e['t62'] = fn54(v, T[36], T[37], hid10, row, mi)
        par = fn61_parse(v, T[36], hid10, mi)
        if live:
            many = lambda c, ks: [r for i in range(0, len(ks), 40) for r in search(11, {f'{c}|in': ks[i:i + 40]}, 100)]
            dom, nam = lite(many('mk_domain', par['domains']))[:400], lite(many('mk_name_key', par['keys']))[:800]
        else:
            dom, nam = hits or ([], [])
        e['t71'] = fn61(v, par, row, dom, nam)
        e['hits'] = [dom, nam]
        if row.get('Category') == 'Flowers' and live:
            e['flowers'] = flowers(v)
        out[v] = e
    return out


def flowers(v):
    raise PairCantRun(f'{v} is a florist: its summary is rebuilt by scripts this service does not have')


MANIFEST_T = [10, 36, 37, 84, 85, 86, 87, 92, 93, 65, 66, 67, 70, 73, 74, 31, 33, 90, 91, 1, 43, 71, 62]


def manifest(log):
    """--full: hash of EVERY row (excluded-live columns dropped) so a change to an unrelated row is seen."""
    out = {}
    for t in MANIFEST_T:
        n, m = count(t), {}
        with cf.ThreadPoolExecutor(6) as ex:
            for d in ex.map(lambda p: api('GET', f'/table/{t}/content?per_page=500&page={p}'), range(1, (n + 499) // 500 + 1)):
                for r in d['items']:
                    m[str(r['id'])] = H({k: v for k, v in r.items() if k not in EXCLUDED.get(t, ()) or k == 'id'})[4:16]
        out[str(t)] = m
        log(f'manifest t{t}: {len(m)}/{n}', flush=True)
    return out


# ---------------------------------------------------------------- findings
RULES = ['LEFT_BEHIND', 'LOST_ROW', 'DUP_ROW', 'UNPLANNED_CHANGE', 'ARRAY_DUP', 'COUPLE_DATA', 'COUNTER', 'LOCATION', 'FILL_IF_BLANK', 'OWNER_ONLY',
         'PRIMARY', 'PDF_VISIBLE', 'LOSER_ROW', 'DERIVED_STALE', 'OUTSIDE_ROW', 'HISTORY', 'UNDO_DIFF', 'UNDO_OVERWROTE_EDIT', 'SNAPSHOT']


def _s(v):
    s = json.dumps(v, default=str, ensure_ascii=False)
    return s if len(s) < 260 else s[:257] + '...'


class Rep:
    def __init__(s): s.f, s.w, s.i = [], [], []
    def fail(s, rule, t, row, col, exp, got): s.f.append((rule, t, row, col, 'expected ' + _s(exp), 'got ' + _s(got)))
    def warn(s, *a): s.w.append(' '.join(map(str, a)))
    def info(s, *a): s.i.append(' '.join(map(str, a)))

    def show(s, title):
        print(f'== {title}: {"FAIL" if s.f else "PASS"}  ({len(s.f)} failures, {len(s.w)} warnings, {len(s.i)} info)')
        by = collections.Counter(x[0] for x in s.f)
        for r in RULES:
            print(f'  {"FAIL" if by[r] else "PASS"}  {r}' + (f'  x{by[r]}' if by[r] else ''))
        for x in s.f: print('   FAIL', *x, sep=' | ')
        for x in s.w: print('   WARN |', x)
        for x in s.i[:60]: print('   info |', x)
        return 1 if s.f else 0


blank = lambda v: v in (None, '', [], {}) or (isinstance(v, str) and not v.strip())
blank_place = lambda v: blank(v) or ident.clean(v).lower() in ('', 'n/a', 'na')
same_ident = ident.same_id            # Place_ID / Address compared for merge safety: edges and invisible characters never count (2026-11-29)
num = lambda r, c: (r.get(c) or 0)


WHEN_FORMATS = ('%m/%d/%Y, %I:%M:%S %p', '%m/%d/%Y %I:%M:%S %p', '%m/%d/%Y, %H:%M:%S', '%m/%d/%Y %H:%M:%S', '%m/%d/%Y %H:%M', '%m/%d/%Y',
                '%B %d, %Y at %I:%M %p', '%B %d, %Y at %I:%M:%S %p', '%b %d, %Y at %I:%M %p', '%B %d, %Y', '%b %d, %Y',
                '%Y-%m-%dT%H:%M:%S.%fZ', '%Y-%m-%dT%H:%M:%SZ', '%Y-%m-%d')


def when(s):
    """A table-11 date as a datetime. 2026-11-29: also Airtable's long form "February 5, 2025 at 4:44 PM" (the checker could not read it,
    so it predicted the wrong 'earliest' Time_of_Submission and falsely paused Calamigos V7970->V492 and Canyonwood V17953->V517).
    Same formats as dedupe.parse_when, which mirrors ep578."""
    for f in WHEN_FORMATS:
        try:
            return datetime.datetime.strptime((s or '').strip(), f)
        except ValueError:
            pass


def loc(r):
    """[lat, lng, Coordinates] as one unit; None when the record has no location (0/0 counts as blank)."""
    c, la, ln = r.get('Coordinates'), r.get('lat') or 0, r.get('lng') or 0
    if not la and not ln and blank(c):
        return None
    return [la, ln, None if blank(c) else json.dumps(c, sort_keys=True)]


def same(a, b):
    nb = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
    if nb(a) and nb(b): return abs(a - b) <= 1e-9 * max(1, abs(a))
    if isinstance(a, list) and isinstance(b, list): return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict): return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    return type(a) == type(b) and a == b


def sameset(a, b):
    return isinstance(a, list) and isinstance(b, list) and sorted(map(str, a)) == sorted(map(str, b))


toks = lambda v: uniq([x.strip() for x in re.split(r'[,;|\n]', v or '') if x.strip()])


# ---------------------------------------------------------------- expected survivor t11 (own computation from the written rules)
FILL = ('Website', 'Description', 'Contact_Information', 'Place_ID', 'Address', 'Venue_Type', 'Type_of_Photography', 'Type_of_Entertainment',
        'Type_of_Beauty', 'image', 'image_1', 'image_2', 'image_3', 'Country', 'State')
KEEP_S = ['Name', 'Category', 'scrape_status', 'scrape_last_error', 'User_Email', 'merged_into', 'id', 'Vendor_ID']
DERIVED11 = ['flt_min_venue_fee', 'flt_max_venue_fee', 'flt_min_ppfb', 'flt_max_ppfb', 'flt_min_fbmin', 'flt_max_fbmin', 'flt_venue_offerings',
             'flt_venue_types', 'flt_venue_attributes', 'flt_outdoor_ceremony', 'flt_space_count', 'flt_glance', 'flt_states', 'mk_name_key', 'mk_domain']


def expect_t11(S, Ls):
    e, allr = {}, [S] + Ls
    e['Clicks_on_Venue'] = sum(num(r, 'Clicks_on_Venue') for r in allr)
    e['scrape_cost_usd'] = round(sum(num(r, 'scrape_cost_usd') for r in allr), 6)
    e['Collection'] = uniq([x for r in allr for x in (r.get('Collection') or [])])
    e['Flags'] = uniq([x for r in allr for x in toks(r.get('Flags'))])
    e['Max_Capacity_Seated'] = max(num(r, 'Max_Capacity_Seated') for r in allr)
    present = [r.get('Time_of_Submission') for r in allr if r.get('Time_of_Submission') not in (None, '', 0)]
    ts = [(when(v), v) for v in present]
    if ts and all(d for d, _ in ts):                     # every date readable: the earliest (ties: any of the equal ones)
        e['Time_of_Submission'] = [v for d, v in ts if d == min(g[0] for g in ts)]
    else:                                                # one is unreadable: ep578 and dedupe.counter_plan keep the survivor's value
        e['Time_of_Submission'] = [S.get('Time_of_Submission')]
    sl = [r['scrape_last_attempted_at'] for r in allr if r.get('scrape_last_attempted_at')]
    e['scrape_last_attempted_at'] = max(sl) if sl else S.get('scrape_last_attempted_at')
    vis = [str(r.get('Validated_Data')) for r in Ls]
    e['Validated_Data'] = '1' if '1' in vis and str(S.get('Validated_Data')) != '1' else S.get('Validated_Data')
    fill = {}
    for c in FILL:
        isb = blank_place if c == 'Place_ID' else blank
        o = [r.get(c) for r in Ls if not isb(r.get(c))]
        fill[c] = S.get(c) if not isb(S.get(c)) or not o else o[0]
    return e, fill, (loc(S) or next((loc(r) for r in Ls if loc(r)), None))


def unit(R, sa, recs, S):
    """survivor's Address + map pin + Place_ID must all come from ONE record (coordinator ruling 2026-11-22: FAIL, not WARN)"""
    src = {}
    if loc(sa): src['pin'] = {v for v, r in recs.items() if loc(r) == loc(sa)}
    if not blank(sa.get('Address')): src['Address'] = {v for v, r in recs.items() if same_ident(r.get('Address'), sa.get('Address'))}
    if not blank_place(sa.get('Place_ID')): src['Place_ID'] = {v for v, r in recs.items() if same_ident(r.get('Place_ID'), sa.get('Place_ID'))}
    if src and not set.intersection(*src.values()):
        R.fail('LOCATION', 't11', S, 'Address / lat+lng+Coordinates / Place_ID = one unit', 'all from one record', {k: sorted(v) for k, v in src.items()})


# ---------------------------------------------------------------- verify_applied
def click_views(C, v, t0, t1):
    """(certain, possible) counted page views of v between two snapshots, from the view endpoint's own request log (ep150). 20 s slack at each edge."""
    ev = [e for e in (C or {}).get('events', []) if e['v'] == v]
    return sum(t0 + 20 <= e['ts'] <= t1 - 20 and e['counted'] for e in ev), sum(t0 - 20 <= e['ts'] <= t1 + 20 for e in ev)


def click_trend(C, v):
    n = sum(e['v'] == v for e in (C or {}).get('events', []) if e['ts'] < C['t_before'])
    return f"{v}: {n} views in the {C['hours']:.0f} h before the merge"


def clicks_ok(R, C, label, v_list, expected, got, t0, t1):
    """True when got - expected is fully explained by logged page views. Unexplained = False (caller FAILs)."""
    if same(expected, got):
        n = sum(click_views(C, v, t0, t1)[0] for v in v_list) if C else 0
        if n: R.warn(f'{label}: unchanged although {n} page views were logged (possible lost click)')
        return True
    if not C or not C.get('covers', True): return False
    lo, hi = (sum(click_views(C, v, t0, t1)[k] for v in v_list) for k in (0, 1))
    d = (got or 0) - (expected or 0)
    if lo <= d <= hi and d > 0:
        R.info(f'{label}: {d:+} views since, matching {lo}..{hi} logged page views; trend ' + '; '.join(click_trend(C, v) for v in v_list))
        return True
    R.info(f'{label}: change {d:+} NOT explained by {lo}..{hi} logged page views; trend ' + '; '.join(click_trend(C, v) for v in v_list))
    return False


HISTORY_PAGES = 10      # Xano refuses anything past 1000 request-history rows (400 "narrow the search"); 100 a page


def history_ts(v):
    """created_at of a request-history row in seconds. Xano sends epoch milliseconds (seen 2026-12-22); the older text form is still read."""
    if isinstance(v, (int, float)):
        return v / 1000
    return datetime.datetime.strptime(v[:19], '%Y-%m-%d %H:%M:%S').replace(tzinfo=datetime.timezone.utc).timestamp()


def get_clicks(B, X, hours=48):
    ids, evs, p = set([B['S']] + B['L']), [], 1
    t_b, t_x = B['t11_at'], X['t11_at']
    last, all_ev = {}, []
    while True:
        d = api('GET', f'/request_history?page={p}&per_page=100&query_id=150')
        for x in d['items']:
            ts = history_ts(x['created_at'])
            i = x.get('input') or {}
            if x['status'] == 200: all_ev.append((ts, str(i.get('vendor_id') or '').strip(), H(i.get('id'))))
        if not d.get('nextPage') or not d['items'] or ts < t_b - hours * 3600 or p >= HISTORY_PAGES: break   # capped: `covers` below says if it reaches back far enough
        p += 1
    for ts, v, u in sorted(all_ev):                     # same user viewing the same vendor again right after is not counted by ep150
        if v in ids: evs.append(dict(ts=ts, v=v, counted=last.get(u) not in (None, v)))
        last[u] = v
    first = min([a[0] for a in all_ev] or [t_b])
    return dict(events=evs, t_before=t_b, t_after=t_x, hours=(t_b - first) / 3600, covers=bool(all_ev) and first < t_b, log_from=first)


def years(r):
    """4-digit years 2000-2100 in the stored label (same reading as the live rebuild fn54: '2,025' or 'No date listed' = none)"""
    return [int(x) for x in re.findall(r'(?<!\d)\d{4}(?!\d)', str(r.get('Year_of_Pricing') or '')) if 2000 <= int(x) <= 2100]


is_primary = lambda r: (r.get('Current_Assignment') or '').strip().lower() == 'primary'


def expect_primary(pdfs, S, L, exact=()):
    """AMENDMENT 3 -> (set of acceptable PDF_IDs for the one Primary, note). Stored labels only; a loser's Primary wins only if STRICTLY newer;
    missing/unparseable years and exact/hidden copies keep the survivor's. Survivor without a Primary takes the newest loser Primary."""
    y = lambda r: max(years(r) or [0])
    sp = [r for r in pdfs if r['Vendor_ID'] == S and is_primary(r)]
    lp = [r for r in pdfs if r['Vendor_ID'] in L and is_primary(r) and r['PDF_ID'] not in exact]
    if not sp and not lp: lp = [r for r in pdfs if r['Vendor_ID'] in L and is_primary(r)]
    top = lambda rs: {r['PDF_ID'] for r in rs if y(r) == max(y(q) for q in rs)} if rs else set()
    if not sp: return top(lp), 'survivor had no Primary'
    sy = max(y(r) for r in sp)
    newer = [r for r in lp if sy and y(r) > sy]
    if newer: return top(newer), f'duplicate Primary strictly newer than {sy}'
    return top(sp), f"survivor's stays ({sy or 'no readable year'})"


def ambiguous_years(pdfs, S, L, exact=()):
    """multi-year labels where reading the first/last year would pick a different winner"""
    sp = [r for r in pdfs if r['Vendor_ID'] == S and is_primary(r)]
    lp = [r for r in pdfs if r['Vendor_ID'] in L and is_primary(r) and r['PDF_ID'] not in exact]
    if not any(len(years(r)) > 1 for r in sp + lp) or not sp: return False
    lo, hi = (lambda r: min(years(r) or [0])), (lambda r: max(years(r) or [0]))
    win = lambda f: bool(max(map(f, sp))) and any(f(r) > max(map(f, sp)) for r in lp)
    return win(lo) != win(hi)


def gold_rule(R, recs, S):
    g = [v for v, r in recs.items() if r.get('gold_chip')]
    if len(g) == 1 and g[0] != S: R.fail('OWNER_ONLY', 't11', g[0], 'gold_chip', f'the only gold-chip listing {g[0]} is the one kept', f'{S} kept')


def t1_4_pinned():
    """the vendored rule is the very file the owner accepted, or nothing is checked"""
    path = os.path.join(os.path.dirname(os.path.abspath(t1_4_rule.__file__)), 't1_4_rule.py')
    with open(path, 'rb') as f:
        got = hashlib.sha256(f.read().replace(b'\r\n', b'\n')).hexdigest()
    if got != T1_4_PIN:
        raise CantRun(f't1_4_rule.py is not the accepted T1-4 rule (sha256 {got[:16]}, expected {T1_4_PIN[:16]})')


def t43_rule(R, B, A):
    """every table-43 message read before the merge, judged by t1_4_rule.check_message against the same message after it.
    UNCHANGED / ACCEPTED pass (what the couple now sees differently goes to info); FAIL = COUPLE_DATA."""
    t1_4_pinned()
    S, L, rid = B['S'], B['L'], B['rid']
    retired = {v: rid[v] for v in L}
    for i, r in sorted(B['tables'].get('43', {}).items(), key=lambda x: int(x[0])):
        v = t1_4_rule.check_message(r, A['tables'].get('43', {}).get(i), S, rid[S], retired)
        if not v.ok:
            R.fail('COUPLE_DATA', 't43', i, 'cards', 'T1-4: the venue shown once, by the kept listing, nothing else changed',
                   'T1-4 FAIL: ' + '; '.join(v.reasons))
        elif v.status == 'ACCEPTED':
            R.info(f't43 message {i}: T1-4 ACCEPTED: ' + '; '.join(v.notes))


def verify_applied(B, A, hide=(), journal=None, clicks=None, exact=()):
    R = Rep()
    S, L, rid = B['S'], B['L'], B['rid']
    lset, lr = set(L), {rid[v] for v in L}
    idmap, ridmap = {v: S for v in L}, {rid[v]: rid[S] for v in L}
    if (A['S'], A['L']) != (S, L):
        R.fail('SNAPSHOT', '-', '-', 'ids', [S, L], [A['S'], A['L']])
        return R
    bt, at = (lambda t: B['tables'].get(str(t), {})), (lambda t: A['tables'].get(str(t), {}))
    sb, sa = bt(11)[str(rid[S])], at(11)[str(rid[S])]
    lb = {v: bt(11)[str(rid[v])] for v in L}
    sname = sb['Name']
    pair71 = lambda r: r.get('VENDOR_ID') in [S] + L
    # 1. nothing left pointing at a loser
    for t in ALL_T:
        for i, r in at(t).items():
            for c, x, a in (refs_of(t, r, lset, lr) if r else []):
                if a == 'move' and not (t == 71 and pair71(r)):
                    R.fail('LEFT_BEHIND', f't{t}', i, c, S if isinstance(x, str) else rid[S], x)
                elif a == 'derived':
                    R.fail('DERIVED_STALE', f't{t}', i, c, 'no row for the loser', x)
    # 2. every before row still there; every cell = before value or the planned value
    for t in MOVE_T + [71]:
        refcols = {c for t2, c, *_ in REFS if t2 == t}
        chash = lambda r: H({k: v for k, v in r.items() if k not in ('id', 'created_at', 'PK') and k not in refcols and k not in NAME_COLS.get(t, [])})
        mx = max([int(i) for i in bt(t)] or [0])
        bh = {}
        for i, r in bt(t).items():
            bh.setdefault(chash(r), []).append(i)
        rule = 'COUPLE_DATA' if t in COUPLE_T else 'UNPLANNED_CHANGE'
        for i, r in bt(t).items():
            if t == 71 and pair71(r):
                continue                                              # derived rows: compared by key below
            if t == 43:
                continue                                              # old Planner chat messages: the T1-4 rule, 2b below
            n = at(t).get(i)
            if n is None:
                if t == 71: R.info(f't71 row {i}: other venue rebuilt it (row gone)')
                else: R.fail('COUPLE_DATA' if t in COUPLE_T else 'LOST_ROW', f't{t}', i, '(row)', 'exists', 'missing')
                continue
            moved = bool([x for x in refs_of(t, r, lset, lr) if x[2] == 'move'])
            for c in sorted(set(r) | set(n)):
                o, g = r.get(c), n.get(c)
                kind = next((k for t2, c2, k, a in REFS if t2 == t and c2 == c and a == 'move'), None)
                exp = [o]
                if kind == 'id' and isinstance(o, str): exp = [idmap.get(o.strip(), o)]
                elif kind == 'ids' and any(x in lset for x in (o or [])): 
                    mp = [idmap.get(x, x) for x in o]
                    exp = [uniq(mp), [x for k, x in enumerate(mp) if x != S or S not in mp[:k]]]   # 29 users already hold other duplicate ids: either is fine
                elif kind == 'rowid': exp = [ridmap.get(o, o)]
                elif kind == 'json': exp = [remap(o, idmap, ridmap)]
                if t == 1 and c == 'pricing_viewed_ctx' and isinstance(exp[0], dict) and moved: exp.append({**exp[0], 'vendor_name': sname})
                if c in NAME_COLS.get(t, []) and (moved if t != 1 else r.get('last_viewed_vendor_id') in lset):
                    exp = [o, sb.get('Category') if c == 'matched_category' else sname]
                    if same(g, o) and not same(*exp) and t in (1, 31, 65, 74, 90): R.warn(f't{t} row {i} {c}: kept the old name (NAME_KEYED says it is updated)')
                if t == 10 and c == 'Current_Assignment':
                    continue                                          # PRIMARY below
                if t == 10 and c == 'Show_PDF':
                    e = False if r.get('PDF_ID') in hide else o
                    if g != e: R.fail('PDF_VISIBLE', 't10', i, c, e, g)
                    continue
                if any(same(parse(x), parse(g)) if kind == 'json' else same(x, g) for x in exp):
                    continue
                if c in EXCLUDED.get(t, ()):
                    R.info(f't{t} row {i} {c} changed (excluded-live)')
                    continue
                if kind == 'ids' and set(exp[0] or []) <= set(g or []) and len(g) == len(set(g)):
                    R.info(f't{t} row {i} {c}: couple added {sorted(set(g) - set(exp[0] or []))} since')
                    continue
                if t == 1 and c in ('last_viewed_vendor_id', 'last_viewed_vendor_name', 'pricing_viewed_ctx') and r.get('last_active_at') != n.get('last_active_at') \
                        and not [x for x in refs_of(1, n, lset, lr) if x[0].startswith(c)]:
                    R.info(f't1 row {i} {c}: couple viewed another page since')
                    continue
                R.fail(rule, f't{t}', i, c, exp[0] if len(exp) == 1 else exp, g)
        for i, n in at(t).items():
            if i in bt(t) or not n or (t == 71 and pair71(n)):
                continue
            if t == 71: R.info(f't71 row {i} (venue {n.get("VENDOR_ID")}) matches a pair id, was not matched before (that venue rebuilt since)')
            elif bh.get(chash(n)): R.fail('DUP_ROW', f't{t}', i, '(row)', 'one copy', f'same content as row {bh[chash(n)][0]}')
            elif int(i) <= mx and t not in COUPLE_T: R.fail('UNPLANNED_CHANGE', f't{t}', i, '(row)', 'a row of some other vendor', 'now points at this pair, did not before')
            else: R.info(f't{t} row {i}: new reference since the before snapshot (live activity)')
    # 2b. old Planner chat messages: the owner-accepted T1-4 rule, message by message
    t43_rule(R, B, A)
    # 3. duplicate ids inside arrays / card lists
    for i, n in at(1).items():
        v = (n or {}).get('favorited_vendors') or []
        was = collections.Counter((bt(1).get(i) or {}).get('favorited_vendors') or [])
        dup = [x for x, k in collections.Counter(v).items() if k > 1 and (x == S or k > was[x])]
        if dup: R.fail('ARRAY_DUP', 't1', i, 'favorited_vendors', 'unique ids', dup)
    for i, n in at(43).items():
        cards = [c for c in ((n or {}).get('cards') or []) if isinstance(c, dict)]
        if [c.get('vendor_id') for c in cards].count(S) > 1: R.warn(f't43 message {i}: the survivor is now on 2+ cards')
        for c in cards:
            if c.get('vendor_id') == S and c.get('vendor_idx') not in (None, rid[S]): R.fail('COUPLE_DATA', 't43', i, 'cards.vendor_idx', rid[S], c.get('vendor_idx'))
    # 4. saves seen by the watcher during the merge
    if journal:
        seen = collections.defaultdict(list)
        for l in (journal if isinstance(journal, list) else open(journal, encoding='utf8')):
            j = l if isinstance(l, dict) else json.loads(l)
            seen[(j['t'], str(j['i']))].append(j['row'])
        for (t, i), st in seen.items():
            n = at(t).get(i)
            if n is None: R.fail('COUPLE_DATA', f't{t}', i, '(row)', 'row seen during the merge', 'missing')
            elif t == 1:
                was, now = set(), set(n.get('favorited_vendors') or [])
                for s in st: was |= {idmap.get(y, y) for y in (s.get('favorited_vendors') or [])}
                for x in sorted(was - now): R.fail('COUPLE_DATA', 't1', i, 'favorited_vendors', f'{x} (seen saved during the merge)', sorted(now))
    # 5. survivor t11
    ex, fill, eloc = expect_t11(sb, [lb[v] for v in L])
    for c, e in ex.items():
        g = sa.get(c)
        if c == 'Flags': ok = toks(g) == e
        elif c == 'Time_of_Submission': ok = g in e
        elif c == 'Max_Capacity_Seated': ok = g == e or (e == 0 and g == A['fresh'][S]['t11']['_cap_fill'])
        elif c == 'scrape_cost_usd': ok = abs((g or 0) - e) < 1e-6
        elif c == 'Clicks_on_Venue': ok = clicks_ok(R, clicks, 't11 survivor Clicks_on_Venue', [S] + L, e, g, B.get('t11_at', 0), A.get('t11_at', 0))
        else: ok = same(e, g)
        if not ok: R.fail('COUNTER', 't11', S, c, e, g)
    for c, e in fill.items():
        if not same(e, sa.get(c)): R.fail('FILL_IF_BLANK', 't11', S, c, e, sa.get(c))
    if loc(sa) != eloc: R.fail('LOCATION', 't11', S, "lat/lng/Coordinates (one record's whole triple)", eloc, loc(sa))
    unit(R, sa, {v: (sb if v == S else lb[v]) for v in [S] + L}, S)
    for v in [S] + L:
        o, g = bt(11)[str(rid[v])].get('gold_chip'), at(11)[str(rid[v])].get('gold_chip')
        if o != g: R.fail('OWNER_ONLY', 't11', v, 'gold_chip', o, g)
    d = next((lb[v] for v in L if blank_place(sb.get('Place_ID')) and not blank_place(sa.get('Place_ID')) and same_ident(lb[v].get('Place_ID'), sa.get('Place_ID'))), None)
    if d:
        if not same(d.get('google_data_last_fetched'), sa.get('google_data_last_fetched')): R.fail('COUNTER', 't11', S, 'google_data_last_fetched (with Place_ID)', d.get('google_data_last_fetched'), sa.get('google_data_last_fetched'))
        if d.get('google_data_cache') != sa.get('google_data_cache'): R.warn("t11 Place_ID taken from a loser but google_data_cache is not that loser's (reviews/photos stale until refreshed)")
    known = set(ex) | set(fill) | set(DERIVED11) | {'lat', 'lng', 'Coordinates', 'gold_chip'} | EXCLUDED[11]
    for c in sorted(set(sb) - known):
        if not c.startswith('flt_fl_') and not same(sb.get(c), sa.get(c)): R.fail('UNPLANNED_CHANGE', 't11', S, c, sb.get(c), sa.get(c))
        elif c.startswith('flt_fl_') and sb.get('Category') != 'Flowers' and not same(sb.get(c), sa.get(c)): R.fail('UNPLANNED_CHANGE', 't11', S, c, sb.get(c), sa.get(c))
    # 6. loser t11
    for v in L:
        o, g = lb[v], at(11)[str(rid[v])]
        want = {'merged_into': S, 'Validated_Data': '0', 'Clicks_on_Venue': 0, 'scrape_cost_usd': 0}
        for c in sorted(set(o) - EXCLUDED[11] - {'gold_chip'}):
            if c in want:
                if c == 'Clicks_on_Venue' and clicks_ok(R, clicks, f't11 loser {v} Clicks_on_Venue', [v], 0, g.get(c), B.get('t11_at', 0), A.get('t11_at', 0)): continue
                if not same(want[c], g.get(c)): R.fail('LOSER_ROW', 't11', v, c, want[c], g.get(c))
            elif same(o[c], g.get(c)): pass
            elif c in DERIVED11 or c.startswith('flt_fl_'): R.info(f't11 loser {v} {c} changed (derived)')
            else: R.fail('LOSER_ROW', 't11', v, c, o[c], g.get(c))
    # 7. PDFs
    pb, pa = list(bt(10).values()), [r for r in at(10).values() if r and r.get('Vendor_ID') == S]
    prim = [r['PDF_ID'] for r in pa if is_primary(r)]
    had = any(is_primary(r) for r in pb)
    okp, why = expect_primary(pb, S, L, set(exact) | set(hide))
    if len(prim) > 1: R.fail('PRIMARY', 't10', S, 'Current_Assignment', 'exactly one Primary', prim)
    if had and not prim: R.fail('PRIMARY', 't10', S, 'Current_Assignment', f'one Primary {sorted(okp)}', [])
    if prim and not set(prim) <= okp: R.fail('PRIMARY', 't10', S, 'Current_Assignment', f'{sorted(okp)}: {why}', prim)
    if ambiguous_years(pb, S, L, set(exact) | set(hide)): R.warn('t10 multi-year labels: first-year and last-year readings pick a different Primary; newest listed year used')
    gold_rule(R, {v: (sb if v == S else lb[v]) for v in [S] + L}, S)
    for i, r in bt(10).items():
        n = at(10).get(i)
        o, g = r.get('Current_Assignment'), (n or {}).get('Current_Assignment')
        if not n or o == g: continue
        if not (is_primary(r) and re.fullmatch(r'Past Season PDF [1-9]\d*', g or '')): R.fail('UNPLANNED_CHANGE', 't10', i, 'Current_Assignment', f'{o!r} kept (only a losing Primary may become "Past Season PDF n")', g)
        elif [x for x in pa if x['Current_Assignment'] == g and x['id'] != n['id']]: R.fail('PRIMARY', 't10', i, 'Current_Assignment', 'an unused "Past Season PDF n" label', g)
    if any(r.get('Show_PDF') is True for r in pb) and not any(r.get('Show_PDF') is True for r in pa): R.fail('PDF_VISIBLE', 't10', S, 'Show_PDF', 'at least one visible PDF', 0)
    # 8. derived data
    derived(R, A, S)
    # 9. history rows untouched
    for t in (91, 79):
        for i, r in bt(t).items():
            n = at(t).get(i)
            if n is None or any(not same(r.get(c), n.get(c)) for c in r): R.fail('HISTORY', f't{t}', i, '(row)', 'unchanged', 'changed or missing')
    # 10. everything else in the ref tables (--full on both sides)
    outside(R, B, A, bt, at)
    R.info('row counts (informational): ' + ', '.join(f't{t} {B["counts"][t]}->{A["counts"].get(t)}' for t in B['counts'] if B['counts'][t] != A['counts'].get(t)))
    return R


def outside(R, B, A, bt, at):
    if not (B.get('manifest') and A.get('manifest')):
        R.warn('no --full manifest on both sides: changes to rows that reference neither listing were NOT checked')
        return
    for t, m in B['manifest'].items():
        for i, h in m.items():
            n = A['manifest'].get(t, {}).get(i)
            if i in bt(t) or i in at(t) or n == h: continue
            if int(t) in COUPLE_T | {62, 71, 91}: R.info(f't{t} row {i} changed/removed elsewhere (live table)')
            else: R.fail('OUTSIDE_ROW', f't{t}', i, '(row)', 'unchanged (references neither listing)', 'missing' if n is None else 'changed')
        extra = [i for i in A['manifest'].get(t, {}) if i not in m and i not in at(t)]
        if extra and int(t) not in COUPLE_T | {62, 71, 91, 79}: R.warn(f't{t}: {len(extra)} new unrelated rows since (extraction/uploads running?) {extra[:5]}')


def derived(R, A, v):
    row, fr = A['tables']['11'][str(A['rid'][v])], A['fresh'][v]
    for c in DERIVED11:
        e, g = fr['t11'][c], row.get(c)
        if same(e, g): continue
        if sameset(e, g):
            R.warn(f't11 {v} {c}: same values, different order')
            continue
        if c == 'flt_glance' and isinstance(g, dict):
            bad = [k for k in set(e) | set(g) if not same(e.get(k), g.get(k)) and not sameset(e.get(k), g.get(k))]
            if not bad: continue
            e, g = {k: e.get(k) for k in bad}, {k: g.get(k) for k in bad}
        R.fail('DERIVED_STALE', 't11', v, c, e, g)
    for c, e in (fr.get('flowers') or {}).items():
        if not same(e, row.get(c)): R.fail('DERIVED_STALE', 't11', v, c, e, row.get(c))
    for t, kc, name in ((62, 'space_key', 't62'), (71, 'pv_key', 't71')):
        got = {}
        for i, n in A['tables'].get(str(t), {}).items():
            if n and n.get('VENDOR_ID') == v:
                if n[kc] in got: R.fail('DERIVED_STALE', name, i, kc, 'unique key', n[kc])
                got[n[kc]] = n
        exp = {r[kc]: r for r in fr[name]}
        whole = set(exp) <= {f'{v}|__WHOLE__'}
        if name == 't62' and not got and whole and (not fr['has_source'] or 'venue' not in str(row.get('Category')).lower()): continue   # nothing to show: no row is fine
        for k in sorted(set(exp) | set(got)):
            if k not in got: R.fail('DERIVED_STALE', name, k, '(row)', 'present', 'missing')
            elif k not in exp: R.fail('DERIVED_STALE', name, k, '(row)', 'absent (a fresh rebuild would not write it)', 'present')
            else:
                for c, e in exp[k].items():
                    g = got[k].get(c)
                    if c in EXCLUDED[t] or same(e, g) or sameset(e, g): continue
                    if c in ('space_label', 'chip_label') and str(e).lower() == str(g).lower(): R.warn(f'{name} {k} {c}: capitalisation tie (fn54 reads rows unsorted)')
                    else: R.fail('DERIVED_STALE', name, k, c, e, g)


# ---------------------------------------------------------------- verify_undone
def verify_undone(B, A, U, P=None, conflicts=None, clicks=None):
    """B before, A after apply, U after undo, P just before undo (later edits). No later edit -> every cell == B. A cell edited after the merge keeps
    the edit AND is listed in conflicts; counters move by the delta; saves made after the merge survive. Derived rows compared by key."""
    R = Rep()
    S, L, rid, P = B['S'], B['L'], B['rid'], P or A
    ids = [S] + L
    g = lambda X, t: X['tables'].get(str(t), {})

    def listed(t, i, c):
        row0 = g(B, t).get(i) or {}
        for x in (conflicts or []):
            kk = str(x.get('key', '') if isinstance(x, dict) else x)
            if kk and re.search(rf'\bt?{t}\b', kk) and c in kk and (re.search(rf'\b{i}\b', kk) or (isinstance(x, dict) and str(x.get('row_id')) == str(i))):
                return True
            if isinstance(x, dict) and str(x.get('table', x.get('table_id', x.get('t', '')))).lstrip('t') == str(t) \
                    and str(x.get('row_id', x.get('row', x.get('id', x.get('i', ''))))) == str(i) and x.get('column', x.get('col', c)) == c:
                return True
        return False
    for t in sorted({int(x) for x in B['tables']} | {int(x) for x in P['tables']}):
        if t in (62, 71, 57): continue
        for i, r in g(B, t).items():
            n, p, a = g(U, t).get(i), g(P, t).get(i), g(A, t).get(i)
            if n is None:
                if a is not None and p is None and P is not A: R.info(f't{t} row {i} deleted by its owner after the merge')
                else: R.fail('COUPLE_DATA' if t in COUPLE_T else 'LOST_ROW', f't{t}', i, '(row)', 'restored', 'missing')
                continue
            if a is not None and p is None and P is not A:
                R.fail('COUPLE_DATA' if t in COUPLE_T else 'UNDO_DIFF', f't{t}', i, '(row)', 'stays deleted (removed after the merge)', 're-created')
                continue
            for c in sorted(set(r) | set(n)):
                o, v, pv, av = r.get(c), n.get(c), (p or {}).get(c), (a or {}).get(c)
                if p and a and P is not A and not same(pv, av) and c not in EXCLUDED.get(t, ()) and not (t == 11 and (c in DERIVED11 or c.startswith('flt_fl_'))):
                    if t == 11 and c in ('Clicks_on_Venue', 'scrape_cost_usd'):
                        e = (pv or 0) - (av or 0) + (o or 0)
                        if not same(e, v) and not (c == 'Clicks_on_Venue' and clicks_ok(R, clicks, f't11 row {i} Clicks', [r['Vendor_ID']], e, v, P.get('t11_at', 0), U.get('t11_at', 0))): R.fail('UNDO_DIFF', 't11', i, c, f'{e} (= {pv} - {av} + {o})', v)
                    elif t == 1 and c == 'favorited_vendors':
                        added, removed = set(pv or []) - set(av or []), set(av or []) - set(pv or [])
                        pair = set(ids)
                        if S in removed: removed = removed | pair          # the couple unsaved the kept venue: the retired one must not come back either
                        want = (set(o or []) | added) - removed
                        if any((v or []).count(x) > max(1, (o or []).count(x), (pv or []).count(x)) for x in set(v or [])): R.fail('ARRAY_DUP', 't1', i, c, 'no id twice', v)
                        if not added <= set(v or []): R.fail('UNDO_OVERWROTE_EDIT', 't1', i, c, f'keeps {sorted(added)} saved after the merge', v)
                        elif set(v or []) - pair != want - pair: R.fail('COUPLE_DATA', 't1', i, c, sorted(want), f'{v} (a venue outside this merge changed; a conflict never excuses that)')
                        elif set(v or []) & removed: R.fail('UNDO_OVERWROTE_EDIT', 't1', i, c, f'stays without {sorted(removed)}', v)
                        elif set(v or []) != want and not listed(t, i, c): R.fail('UNDO_DIFF', 't1', i, c, sorted(want), f'{v}, not listed as a conflict')
                    elif not same(pv, v): R.fail('UNDO_OVERWROTE_EDIT', f't{t}', i, c, pv, v)
                    elif not same(v, o) and not same(av, o) and not listed(t, i, c): R.fail('UNDO_DIFF', f't{t}', i, c, o, f'{_s(v)} (later edit kept but not listed as a conflict)')
                    # a column the merge never wrote (after == before) can't be in ep578's list: kept as edited is right
                    continue
                if same(o, v): continue
                if t == 11 and c == 'Clicks_on_Venue' and clicks_ok(R, clicks, f't11 row {i} Clicks', [r['Vendor_ID']], o, v, B.get('t11_at', 0), U.get('t11_at', 0)): continue
                if c in EXCLUDED.get(t, ()):
                    R.info(f't{t} row {i} {c} differs (excluded-live)')
                    continue
                if t == 11 and (c in DERIVED11 or c.startswith('flt_fl_')):
                    fb, fu = B['fresh'].get(r['Vendor_ID'], {}), U['fresh'].get(r['Vendor_ID'], {})
                    val = lambda f: {**f.get('t11', {}), **(f.get('flowers') or {})}.get(c)
                    if (same(val(fu), v) or sameset(val(fu), v)) and (sameset(o, v) or not same(val(fb), o)):      # proven right by a fresh recompute
                        R.warn(f't11 {r["Vendor_ID"]} {c}: stored pre-merge value was stale; after undo it equals a fresh recompute: {_s(o)} -> {_s(v)}')
                        continue
                R.fail('COUPLE_DATA' if t in COUPLE_T else 'UNDO_DIFF', f't{t}', i, c, o, v)
        for i, p in g(P, t).items():                 # rows first seen after the merge (a couple's new save): the undo must not touch them
            if not p or i in g(B, t) or P is A: continue
            n = g(U, t).get(i)
            if n is None:
                R.fail('COUPLE_DATA' if t in COUPLE_T else 'LOST_ROW', f't{t}', i, '(row)', 'kept (made after the merge)', 'missing or not re-read')
                continue
            for c in sorted(set(p) | set(n)):
                if c in EXCLUDED.get(t, ()) or same(p.get(c), n.get(c)): continue
                R.fail('UNDO_OVERWROTE_EDIT', f't{t}', i, c, p.get(c), n.get(c))
    for t, kc, name in ((62, 'space_key', 't62'), (71, 'pv_key', 't71')):
        kb = {r[kc]: r for r in g(B, t).values() if r}
        ku = {}
        for i, r in g(U, t).items():
            if not r: continue
            if r[kc] in ku: R.fail('UNDO_DIFF', name, i, kc, 'unique key', r[kc])
            ku[r[kc]] = r
        fb = {x[kc]: x for v in ids for x in B['fresh'][v][name]}
        fu = {x[kc]: x for v in ids for x in U['fresh'][v][name]}
        for k in sorted(set(kb) | set(ku)):
            if k not in ku:
                if k.split('|')[0] in ids and k not in fb and k not in fu: R.warn(f'{name} {k}: stale pre-merge row (a fresh rebuild never writes it) not restored')
                else: R.fail('UNDO_DIFF', name, k, '(row)', 'restored', 'missing')
            elif k not in kb:
                if ku[k].get('VENDOR_ID') not in ids: R.info(f'{name} {k}: another venue rebuilt since')
                elif k in fb and k in fu and all(c in EXCLUDED[t] or same(e, ku[k].get(c)) or sameset(e, ku[k].get(c)) for c, e in fu[k].items()): R.warn(f'{name} {k}: missing before the merge although a fresh rebuild writes it; present now and equal to a fresh recompute')
                else: R.fail('UNDO_DIFF', name, k, '(row)', 'absent (was not there before the merge)', 'present')
            else:
                for c in kb[k]:
                    o, v = kb[k][c], ku[k].get(c)
                    if c in EXCLUDED[t] or same(o, v): continue
                    if sameset(o, v) and (k not in fu or sameset(fu[k].get(c), v)): R.info(f'{name} {k} {c}: same values, different order')
                    elif k in fb and k in fu and not same(fb[k].get(c), o) and same(fu[k].get(c), v): R.warn(f'{name} {k} {c}: pre-merge value was stale, now fresh: {_s(o)} -> {_s(v)}')
                    else: R.fail('UNDO_DIFF', name, k, c, o, v)
    for v in ids:
        o, n = g(B, 11)[str(rid[v])].get('gold_chip'), g(U, 11)[str(rid[v])].get('gold_chip')
        if o != n: R.fail('OWNER_ONLY', 't11', v, 'gold_chip', o, n)
    outside(R, B, U, lambda t: g(B, t), lambda t: g(U, t))
    return R


# ---------------------------------------------------------------- before a pilot batch
def precheck(B, preview=None, exact=()):
    R = Rep()
    S, L, rid = B['S'], B['L'], B['rid']
    recs = {v: B['tables']['11'][str(rid[v])] for v in [S] + L}
    ex, fill, lo = expect_t11(recs[S], [recs[v] for v in L])
    aft = dict(recs[S], Address=fill['Address'], Place_ID=fill['Place_ID'])
    if lo: aft.update(lat=lo[0], lng=lo[1], Coordinates=json.loads(lo[2]) if lo[2] else None)
    unit(R, aft, recs, S)
    for v, r in recs.items():
        if not blank(r.get('merged_into')): R.fail('SNAPSHOT', 't11', v, 'merged_into', 'blank', r['merged_into'])
        if str(r.get('Validated_Data')) != '1': R.fail('SNAPSHOT', 't11', v, 'Validated_Data', 'visible (hidden listings are held out, AMENDMENT 2)', r.get('Validated_Data'))
        if r.get('Category') != recs[S].get('Category'): R.fail('SNAPSHOT', 't11', v, 'Category', recs[S].get('Category'), r.get('Category'))
        if not blank_place(r.get('Place_ID')) and not blank_place(recs[S].get('Place_ID')) and not same_ident(r['Place_ID'], recs[S]['Place_ID']): R.fail('SNAPSHOT', 't11', v, 'Place_ID', 'not conflicting', [recs[S]['Place_ID'], r['Place_ID']])
    gold_rule(R, recs, S)
    P = [r for r in B['tables'].get('10', {}).values() if r]
    okp, why = expect_primary(P, S, L, exact)
    R.info(f'expected Primary after: {sorted(okp)} - {why}')
    if ambiguous_years(P, S, L, exact): R.fail('PRIMARY', 't10', S, 'Year_of_Pricing', 'one clear pricing year per Primary (hold out of the pilot)', [(r['PDF_ID'], r.get('Year_of_Pricing')) for r in P if is_primary(r)])
    for v in [S] + L:
        q = Rep()
        derived(q, B, v)
        if q.f: R.warn(f'{v}: {len(q.f)} derived values already stale before the merge')
    if preview:
        pset = {(int(re.search(r't?(\d+)', x['key'])[1]), int(x['row_id'])) for x in preview['rows']}
        ls, lr = set(L), {rid[v] for v in L}
        mine = {(int(t), int(i)) for t, rows in B['tables'].items() for i, r in rows.items() if t not in ('62', '11')
                and [x for x in refs_of(int(t), r, ls, lr) if x[2] == 'move'] and not (t == '71' and r['VENDOR_ID'] in [S] + L)}
        for x in sorted(mine - pset): R.fail('LEFT_BEHIND', f't{x[0]}', x[1], '(preview)', 'in the merge plan', 'missing from the plan')
        for x in sorted(pset - mine): R.fail('UNPLANNED_CHANGE', f't{x[0]}', x[1], '(preview)', 'not touched', 'in the merge plan')
        plan = {x['pdf_id']: x['new'] for x in preview.get('t10_plan', []) if x['column'] == 'Current_Assignment'}
        pp = {r['PDF_ID'] for r in P if str(plan.get(r['PDF_ID'], r.get('Current_Assignment'))).strip().lower() == 'primary'}
        if (okp or pp) and not (len(pp) == 1 and pp <= okp): R.fail('PRIMARY', 't10', S, 'Current_Assignment (preview)', sorted(okp), sorted(pp))
        if preview.get('refusals'): R.fail('SNAPSHOT', 'ep578', '-', 'refusals', [], preview['refusals'])
        for x in preview.get('t11_plan', []):
            if x['column'] == 'gold_chip': R.fail('OWNER_ONLY', 't11', x.get('vendor_id'), 'gold_chip (preview)', 'never written', x['new'])
            if x['role'] == 'survivor' and x['column'] in {**ex, **fill}:
                e = {**ex, **fill}[x['column']]
                if not (same(e, x['new']) or (isinstance(e, list) and x['new'] in e) or (x['column'] == 'Flags' and toks(x['new']) == e)): R.fail('COUNTER', 't11', S, x['column'] + ' (preview)', e, x['new'])
    return R


# ---------------------------------------------------------------- drain / watch
def _drain_sig(ids, par):
    reads = [lambda: [(x['id'], x['flt_synced_at'], x['mk_keys_at']) for x in search(11, {'Vendor_ID|in': ids})],
             lambda: [(x['id'], x['computed_at']) for x in search(62, {'VENDOR_ID|in': ids})],
             lambda: [(x['id'], x['computed_at']) for x in search(71, {'VENDOR_ID|in': ids})]]
    if par:                                          # same three reads, at once (a poll costs the slowest one, not the sum)
        with cf.ThreadPoolExecutor(3) as ex:
            return H(list(ex.map(lambda f: f(), reads)))
    return H([f() for f in reads])


def drain(B, quiet=60, maxs=900, poll=5, par=False, trace=None):
    """t36 trigger 3 runs per moved row, async; Xano keeps no trigger history here. Drained = no derived row of the pair rewritten for `quiet` s.
    poll / par / trace (2026-11-29, MERGE_CHECK_FAST): seconds between looks, the three reads of a look in parallel, and a dict that is
    filled with what was seen (looks, seconds waited, seconds since the last rewrite, how many rewrites) so a later change of `quiet`
    rests on measured numbers. With the defaults it waits exactly as before."""
    ids, last, t0, since = [B['S']] + B['L'], None, time.time(), time.time()
    looks = changes = 0
    tr = trace if trace is not None else {}
    tr.update(quiet=quiet, poll=poll)
    while time.time() - t0 < maxs:
        sig = _drain_sig(ids, par)
        looks += 1
        if sig != last:
            if last is not None:
                changes += 1
            last, since = sig, time.time()
        elif time.time() - since >= quiet:
            tr.update(looks=looks, rewrites_seen=changes, waited=round(time.time() - t0, 1), drained=True,
                      last_rewrite_after=round(since - t0, 1))
            print(f'drained: no rebuild write for {quiet}s (waited {time.time() - t0:.0f}s)')
            return 0
        time.sleep(poll)
    tr.update(looks=looks, rewrites_seen=changes, waited=round(time.time() - t0, 1), drained=False,
              last_rewrite_after=round(since - t0, 1))
    print('NOT drained')
    return 1


def watch(B, out, secs):
    ids, vids, rids, t0, last = [B['S']] + B['L'], set([B['S']] + B['L']), set(B['rid'].values()), time.time(), {}
    known = {int(i) for i in B['tables'].get('1', {})}
    with open(out, 'a', encoding='utf8') as f:
        while time.time() - t0 < secs:
            s = time.time()
            with cf.ThreadPoolExecutor(6) as ex:
                rows = [(1, r) for r in ex.map(lambda i: getrow(1, i), sorted(known))]
            for t in (31, 33, 90): rows += [(t, r) for r in search(t, {'vendor_id|in': ids})]
            for t, r in rows:
                if not r: continue
                x = {k: v for k, v in redact(t, r).items() if k in CLEAR.get(t, redact(t, r)) and k != 'last_active_at'}
                if last.get((t, r['id'])) != H(x):
                    last[(t, r['id'])] = H(x)
                    f.write(json.dumps({'ts': time.time(), 't': t, 'i': r['id'], 'row': x}) + '\n')
                    f.flush()
            time.sleep(max(0, 2 - (time.time() - s)))
    return 0


# ---------------------------------------------------------------- added for the bot: edits made while an undo runs
def watched_undo(R, B, P, U, journal):
    """Couple rows the watcher saw between the pre-undo snapshot and the undo's answer. An undo writes before-values only, so a
    value seen that is neither the before nor the pre-undo one is the couple's own edit: the undo must not have put the before
    value over it. Saved lists are compared by venue: what they added stays, what they removed stays removed."""
    seen = collections.defaultdict(list)
    for j in journal:
        seen[(int(j['t']), str(j['i']))].append(j['row'])
    g = lambda X, t, i: X['tables'].get(str(t), {}).get(i)
    pair = set([B['S']] + B['L'])
    for (t, i), states in seen.items():
        b, p, u = g(B, t, i) or {}, g(P, t, i) or {}, g(U, t, i)
        if u is None:
            R.fail('COUPLE_DATA', f't{t}', i, '(row)', 'row seen during the undo', 'missing')
            continue
        for c in sorted({c for s in states for c in s}):
            vals = [s[c] for s in states if c in s]
            if t == 1 and c == 'favorited_vendors':
                now, pre = set(u.get(c) or []), set(p.get(c) or [])
                added = set().union(*[set(v or []) for v in vals]) - pre - pair
                gone = (pre - pair) - set(vals[-1] or [])
                for x in sorted(added - now): R.fail('COUPLE_DATA', 't1', i, c, f'{x} (seen saved during the undo)', sorted(now))
                for x in sorted(gone & now): R.fail('UNDO_OVERWROTE_EDIT', 't1', i, c, f'without {x} (removed during the undo)', sorted(now))
                had, last = bool(pre & pair), bool(set(vals[-1] or []) & pair)
                if had and not last and now & pair: R.fail('UNDO_OVERWROTE_EDIT', 't1', i, c, 'the venue stays unsaved (removed during the undo)', sorted(now))
                if not had and last and not now & pair: R.fail('COUPLE_DATA', 't1', i, c, 'the venue saved during the undo', sorted(now))
                continue
            if c in EXCLUDED.get(t, ()) or not b: continue
            mine = [v for v in vals if not same(v, b.get(c)) and not same(v, p.get(c))]
            if mine and same(u.get(c), b.get(c)) and not same(vals[-1], b.get(c)):
                R.fail('UNDO_OVERWROTE_EDIT', f't{t}', i, c, mine[-1], u.get(c))
            elif mine and same(u.get(c), b.get(c)) and not same(p.get(c), b.get(c)):
                R.fail('UNDO_OVERWROTE_EDIT', f't{t}', i, c, f'{_s(mine[-1])} (edited during the undo)', u.get(c))


# ---------------------------------------------------------------- batch.py calls these verbs, one process each
def _report(R, title):
    """{"ok", "text", "fails", "warns"} - the same findings show() prints, short enough for a Slack message."""
    by = collections.Counter(x[0] for x in R.f)
    text = 'PASS' if not R.f else 'FAIL ' + ', '.join(f'{k} x{n}' for k, n in by.most_common())
    return dict(ok=not R.f, text=f'{title}: {text}', fails=[' | '.join(map(str, x))[:400] for x in R.f[:20]],
                warns=R.w[:20], n_warns=len(R.w))


def lines(f):
    """a journal's whole lines; a half-written last one (the watcher was stopped) is dropped"""
    out = []
    for l in f:
        try:
            out.append(json.loads(l))
        except ValueError:
            pass
    return out


def after_check(B, secs, fast, quiet, put, J, hide, exact):
    """Wait for the rebuild, read the state after the merge, verify it. Unchanged unless `fast` (MERGE_CHECK_FAST, 2026-11-29):
    then the first look waits only `quiet` s without a rebuild write (not 60), polls every 2 s and reads in parallel, and
    ANY FAIL on that look is not reported: the full 60 s window is waited and the state read and verified again, and that
    second answer is the one returned. So a short wait can only cost time (a re-look), never turn a FAIL into a PASS, and
    verify_applied is the same code on both looks. `drain` in the result says what each look saw."""
    trace = {}

    def look(q, poll, par, label):
        tr = trace.setdefault(label, {})
        if drain(B, quiet=q, maxs=secs, poll=poll, par=par, trace=tr):
            raise CantRun('rebuilds were still running when the time was up')
        A = snapshot(B['S'], B['L'], B, par=par)
        put('after.json', A)
        tv = time.time()
        out = _report(verify_applied(B, A, hide, J, get_clicks(B, A), exact), 'after the merge')
        tr['snapshot_s'], tr['verify_s'] = A.get('secs'), round(time.time() - tv, 1)      # where the time of this look went (2026-11-29)
        out['watched'] = bool(J)
        return out
    if not fast:
        out = look(60, 5, False, 'full')
    else:
        out = look(quiet, 2, True, 'fast')
        if not out['ok']:
            out = look(60, 5, True, 'full')
            out['looked_again'] = True
    out['drain'] = trace
    return out


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['before', 'after', 'undone', 'watch', 'pins'])
    ap.add_argument('a', nargs='*')
    ap.add_argument('-o', required=True)
    ap.add_argument('--dir', required=True)
    ap.add_argument('--hide', default='')
    ap.add_argument('--exact', default='')
    ap.add_argument('--preview')
    ap.add_argument('--conflicts')
    ap.add_argument('--of', default='before.json')
    ap.add_argument('--secs', type=int, default=600)
    ap.add_argument('--fast', action='store_true')       # MERGE_CHECK_FAST: parallel reads, short first drain (after) 
    ap.add_argument('--quiet', type=int, default=20)     # the short first drain's quiet seconds (only with --fast)
    x = ap.parse_args(argv)
    p = lambda n: os.path.join(x.dir, n)
    ld = lambda n: json.load(open(p(n), encoding='utf8'))
    ids = lambda s: set(filter(None, s.split(',')))

    def put(n, v):
        with open(p(n) + '.tmp', 'w', encoding='utf8') as f:
            json.dump(v, f)
        os.replace(p(n) + '.tmp', p(n))

    if x.cmd == 'watch':
        name, real, passes = os.path.basename(x.o), search, [0]

        def counted(t, *a, **k):                              # table 90 is the last read of every pass: proof a pass was completed
            out = real(t, *a, **k)
            if t == 90:
                passes[0] += 1
                put(name + '.beat', dict(passes=passes[0], at=time.time()))
            return out
        globals()['search'] = counted
        return watch(ld(x.of), p(name), x.secs)
    t_main = time.time()
    try:
        if x.cmd == 'pins':                       # read-only: are the live functions still the copies expected?
            known_code()
            put(os.path.basename(x.o), dict(ok=True, text='the live functions are the expected copies'))
            return 0
        if x.cmd == 'before':
            B = snapshot(x.a[0], x.a[1:], par=x.fast)
            put('before.json', B)
            pv = json.load(open(x.preview, encoding='utf8')) if x.preview else None
            out = _report(precheck(B, pv, ids(x.exact)), 'before')
        else:
            B = ld('before.json')
            if x.cmd == 'after':
                out = after_check(B, x.secs, x.fast, x.quiet, put, p('journal.jsonl') if os.path.exists(p('journal.jsonl')) else None,
                                  ids(x.hide), ids(x.exact))
            elif drain(B, maxs=x.secs):
                raise CantRun('rebuilds were still running when the time was up')
            if x.cmd == 'undone':
                if not all(os.path.exists(p(f)) for f in ('preundo.json', 'undo_journal.jsonl', 'undo_journal.jsonl.beat')):
                    raise CantRun('the undo was not watched, so an edit made meanwhile could have been lost unseen')
                A, P = ld('after.json'), ld('preundo.json')
                cf_ = json.load(open(x.conflicts, encoding='utf8')) if x.conflicts else None
                base = dict(B, tables={t: {**(P['tables'].get(t) or {}), **(B['tables'].get(t) or {})}
                                   for t in set(B['tables']) | set(P['tables'])})
                U = snapshot(B['S'], B['L'], base)
                put('undone.json', U)
                R, J = verify_undone(B, A, U, P, cf_, get_clicks(B, U)), p('undo_journal.jsonl')
                with open(J, encoding='utf8') as f:
                    watched_undo(R, B, P, U, lines(f))
                out = _report(R, 'after the undo')
                out['watched'] = True
    except Exception as e:  # noqa: BLE001 - "couldn't check" is its own answer, never a pass
        out = dict(ok=False, cant=True, text=f"couldn't check ({type(e).__name__}: {str(e)[:300]})",
                   trace=traceback.format_exc()[-3000:])       # this process's stderr is thrown away; batch_checker logs this
        if isinstance(e, CodeDrift):
            out['drift'] = e.functions            # every merge is affected
        elif isinstance(e, PairCantRun):
            out['pair'] = True                    # only this pair
        put(os.path.basename(x.o), out)
        return 3
    out['timing'] = dict(out.get('timing') or {}, total_s=round(time.time() - t_main, 1), fast=bool(x.fast),
                         **({'snapshot_s': B.get('secs')} if x.cmd == 'before' else {}))
    put(os.path.basename(x.o), out)
    return 0 if out['ok'] else 1


def preundo(dir_):
    """the state right before an undo, so later edits are seen as edits. base = after + before rows"""
    with open(os.path.join(dir_, 'after.json'), encoding='utf8') as f:
        A = json.load(f)
    P = snapshot(A['S'], A['L'], A)
    with open(os.path.join(dir_, 'preundo.json.tmp'), 'w', encoding='utf8') as f:
        json.dump(P, f)
    os.replace(os.path.join(dir_, 'preundo.json.tmp'), os.path.join(dir_, 'preundo.json'))


if __name__ == '__main__':
    if sys.argv[1:2] == ['preundo']:
        try:
            preundo(sys.argv[2])
        except Exception as e:  # noqa: BLE001
            print(f'{type(e).__name__}: {str(e)[:200]}')
            sys.exit(3)
        sys.exit(0)
    sys.exit(main(sys.argv[1:]))
