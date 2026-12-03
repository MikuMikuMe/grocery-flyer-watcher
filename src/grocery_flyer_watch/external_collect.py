"""Bounded public acquisition pilot. Candidates are NEVER verified facts or mail authority."""
from __future__ import annotations
import argparse
from datetime import datetime, date, timezone
from decimal import Decimal, InvalidOperation
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ARCHIVE = 'https://flyers.smartcanucks.ca'
FLIPP = 'https://backflipp.wishabi.com'
GRID = 'https://www.weeklyflyer.com/food-basics'
MARKET = 'Kingston, Ontario, Canada'
# Public store-region lookup, not a personal address or postal code.
QUERY = '?locale=en-ca&postal_code=K7L'
MAX_BYTES = 12_000_000
PILOT = 'food-basics'
SHA = re.compile(r'[a-f0-9]{64}\Z')
PAGE = re.compile(r'/uploads/pages/[0-9]+/[a-zA-Z0-9_-]+-([1-9][0-9]{0,3})\.jpg\Z')
DATES = re.compile(r'\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), ([A-Z][a-z]{2} \d{1,2}, \d{4})\s*[-–]\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), ([A-Z][a-z]{2} \d{1,2}, \d{4})')

class CollectorError(ValueError):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise CollectorError('redirect_refused')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def fetch(url, *, max_bytes=MAX_BYTES, deadline=None, monotonic=time.monotonic):
    p = urllib.parse.urlsplit(url)
    if p.scheme != 'https' or p.netloc not in {'flyers.smartcanucks.ca', 'backflipp.wishabi.com', 'www.weeklyflyer.com'} or p.fragment:
        raise CollectorError('source_not_allowlisted')
    if type(max_bytes) is not int or not 0 < max_bytes <= MAX_BYTES:
        raise CollectorError('invalid_response_limit')
    def remaining():
        left = 15 if deadline is None else deadline - monotonic()
        if left <= 0:
            raise CollectorError('edition_time_budget_exceeded')
        return min(15, left)
    req = urllib.request.Request(url, headers={'User-Agent': 'GroceryFlyerWatcher/1.0 public flyer research', 'Accept': 'application/json,text/html,image/jpeg'})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=remaining()) as response:
        # read1 performs at most one buffered/raw read. Check a slow response
        # between chunks; collection_health also enforces a hard process timeout.
        raw = bytearray()
        while len(raw) <= max_bytes:
            remaining()
            chunk = response.read1(min(64 * 1024, max_bytes + 1 - len(raw)))
            remaining()
            if not chunk:
                break
            raw.extend(chunk)
        if not raw or len(raw) > max_bytes:
            raise CollectorError('invalid_response_size')
        return bytes(raw)


class Links(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.parts = []
        self.feed(raw.decode('utf-8', errors='replace'))

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in {'href', 'src', 'data-src', 'data-original'} and v:
                self.links.append(urllib.parse.urljoin(ARCHIVE, v))

    def handle_data(self, data):
        self.parts.append(data)

    @property
    def text(self):
        return ' '.join(' '.join(self.parts).split())


def discover(raw):
    return list(dict.fromkeys(u for u in Links(raw).links if re.fullmatch(r'https://flyers\.smartcanucks\.ca/canada/food-basics-flyer-[a-z0-9-]+', u)))[:4]


def edition(raw, today):
    m = DATES.search(Links(raw).text)
    if not m:
        raise CollectorError('missing_printed_archive_dates')
    a, b = [datetime.strptime(x, '%b %d, %Y').date() for x in m.groups()]
    if not a <= today <= b or (b-a).days > 8:
        raise CollectorError('not_current_weekly_edition')
    return a.isoformat(), b.isoformat()


def page_urls(raw):
    result = {}
    for u in Links(raw).links:
        p = urllib.parse.urlsplit(u)
        m = PAGE.fullmatch(p.path)
        if p.scheme == 'https' and p.netloc == 'flyers.smartcanucks.ca' and not p.query and not p.fragment and m:
            n = int(m.group(1))
            if n > 64:
                raise CollectorError('excessive_original_pages')
            if n in result and result[n] != u:
                raise CollectorError('conflicting_page_urls')
            result[n] = u
    return result


def ordered_page_urls(raw, archive_url):
    """Number actual original URLs by observed order, not by asset filenames.

    Archives sometimes replace the cover with a newly numbered image. A cover
    named ``-21.jpg`` followed by images ``-2.jpg`` through ``-20.jpg`` is still
    a twenty-page inventory. Never construct a missing URL from either number.
    The legacy suffix-indexed helper above remains available to old callers.
    """
    from . import source_artifacts
    try:
        return source_artifacts.ordered_inventory_urls(raw, archive_url)
    except source_artifacts.ArtifactError as exc:
        raise CollectorError(str(exc)) from exc


def datepart(v):
    if not isinstance(v, str):
        raise CollectorError('missing_date')
    try:
        if 'T' in v:
            d = datetime.fromisoformat(v.replace('Z', '+00:00'))
            if d.tzinfo:
                return d.astimezone(ZoneInfo('America/Toronto')).date().isoformat()
        return date.fromisoformat(v[:10]).isoformat()
    except ValueError as e:
        raise CollectorError('invalid_date') from e


def records(obj, key):
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict) and isinstance(obj.get(key), list):
        return obj[key]
    raise CollectorError('unexpected_json_shape')


def safe_text(v, limit=160):
    if not isinstance(v, str) or len(v) > limit or re.search(r'[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}|https?://|[\x00-\x1f]', v):
        return None
    return v.strip() or None


def price(v):
    if isinstance(v, bool) or not isinstance(v, (int, float, str, Decimal)):
        return None
    try:
        n = Decimal(str(v))
        if not n.is_finite() or not 0 < n < 100000 or n != n.quantize(Decimal('0.01')):
            return None
        return format(n, '.2f')
    except InvalidOperation:
        return None


def extract_candidates(raw, starts, ends):
    out = {}
    for item in records(json.loads(raw), 'items'):
        if not isinstance(item, dict):
            continue
        ident = item.get('id', item.get('item_id'))
        name = safe_text(item.get('name'))
        cash = price(item.get('current_price', item.get('price')))
        if type(ident) is not int or ident <= 0 or not name or not cash:
            continue
        a, b = item.get('valid_from'), item.get('valid_to')
        try:
            a, b = datepart(a) if a else None, datepart(b) if b else None
        except CollectorError:
            continue
        if (a and not starts <= a <= ends) or (b and not starts <= b <= ends) or (a and b and a > b):
            continue
        row = {'item_id': ident, 'name': name, 'price_field_cad': cash, 'valid_from': a, 'valid_to': b}
        for k in ('brand','price_text','pre_price_text','post_price_text','sale_story','description'):
            row[k] = safe_text(item.get(k))
        # This field is not a cash/pack/terms interpretation. Discount-only and
        # multibuy text remains visible for independent review; never auto-authorize.
        if ident in out and out[ident] != row:
            raise CollectorError('conflicting_item_id')
        out[ident] = row
    if not out or len(out) > 2500:
        raise CollectorError('empty_or_excessive_candidates')
    return [out[k] for k in sorted(out)]


def acquire_archive(today, get=fetch, *, artifact_root=None, artifact_dir=None,
                    run_id=None, run_attempt=None, requested_pages=None):
    deadline = None
    if artifact_root is not None:
        from . import source_artifacts
        deadline = time.monotonic() + source_artifacts.MAX_ACQUISITION_SECONDS
        original_get = get
        def bounded_get(url):
            if time.monotonic() >= deadline:
                raise CollectorError('edition_time_budget_exceeded')
            limit = source_artifacts.MAX_PAGE_BYTES if urllib.parse.urlsplit(url).path.endswith('.jpg') else MAX_BYTES
            response = original_get(url, max_bytes=limit, deadline=deadline) if original_get is fetch else original_get(url)
            if time.monotonic() >= deadline:
                raise CollectorError('edition_time_budget_exceeded')
            if not isinstance(response, bytes) or not response or len(response) > limit:
                raise CollectorError('invalid_response_size')
            return response
        get = bounded_get
    index_url = ARCHIVE+'/food-basics-canada'
    index = get(index_url)
    chosen = None
    for url in discover(index):
        raw = get(url)
        try:
            starts, ends = edition(raw, today)
        except CollectorError:
            continue
        chosen = (url, raw, starts, ends)
        break
    if not chosen:
        raise CollectorError('no_current_archive_edition')
    url, raw, starts, ends = chosen
    pages = ordered_page_urls(raw, url)
    # The original archive is independent evidence, not proof of exact local variant.
    if 1 not in pages:
        raise CollectorError('missing_original_page_one')
    image = get(pages[1])
    if not image.startswith(b'\xff\xd8\xff'):
        raise CollectorError('non_jpeg_original')
    evidence = {'format':'external-source-evidence-v1','retailer_id':PILOT,
            'edition':{'starts_on':starts,'ends_on':ends},
            'archive':{'url':url,'sha256':digest(raw),'page_one_url':pages[1],'page_one_sha256':digest(image)},
            'market_verified':False,'coverage_complete':False,'gmail_authorized':False}
    if artifact_root is not None:
        artifact_root = Path(artifact_root).resolve()
        acquired_at = source_artifacts.iso(source_artifacts.utcnow())
        inventory_url = url + '/all'
        if inventory_url not in Links(raw).links:
            raise CollectorError('missing_observed_all_pages_link')
        inventory_raw = get(inventory_url)
        inventory_observed_at = source_artifacts.iso(source_artifacts.utcnow())
        if edition(inventory_raw, today) != (starts, ends):
            raise CollectorError('all_pages_edition_mismatch')
        inventory = ordered_page_urls(inventory_raw, url)
        if inventory.get(1) != pages[1]:
            raise CollectorError('all_pages_original_mismatch')
        try:
            manifest_path, _ = source_artifacts.acquire(
                artifact_root, artifact_dir, archive_url=url, edition=evidence['edition'],
                inventory_url=inventory_url, inventory_raw=inventory_raw,
                inventory_observed_at=inventory_observed_at, urls=inventory,
                page_one_bytes=image, page_one_acquired_at=acquired_at, get=get,
                run_id=run_id, run_attempt=run_attempt, requested=requested_pages,
                deadline=deadline)
        except source_artifacts.ArtifactError as exc:
            raise CollectorError(str(exc)) from exc
        evidence['original_pages'] = {'manifest_path': str(manifest_path.relative_to(artifact_root)),
                                      'manifest_sha256': manifest_path.stem}
    return evidence


def collect_syndicated(today, get=fetch, evidence=None):
    evidence = evidence if evidence is not None else acquire_archive(today, get)
    starts, ends = evidence['edition']['starts_on'], evidence['edition']['ends_on']
    listing_url = FLIPP+'/flipp/flyers'+QUERY
    listing = get(listing_url)
    matches = []
    for f in records(json.loads(listing), 'flyers'):
        if not isinstance(f, dict) or str(f.get('merchant','')).casefold().strip() != 'food basics':
            continue
        try:
            if (datepart(f.get('valid_from')),datepart(f.get('valid_to'))) != (starts,ends):
                continue
        except CollectorError:
            continue
        fid = f.get('id', f.get('flyer_id'))
        if type(fid) is int and fid > 0:
            matches.append(fid)
    matches = sorted(set(matches))
    if len(matches) != 1:
        raise CollectorError('missing_or_ambiguous_syndicated_edition')
    source_url = FLIPP+'/flipp/flyers/'+str(matches[0])+QUERY
    source = get(source_url)
    offers = extract_candidates(source, starts, ends)
    return {'format':'external-candidate-batch-v1','retailer_id':PILOT,'market_lookup':MARKET,
            'edition':{'starts_on':starts,'ends_on':ends},'archive':evidence['archive'],
            'syndicated':{'url':source_url,'sha256':digest(source),'flyer_id':matches[0]},'offers':offers,
            'market_verified':False,'coverage_complete':False,'quality_authorized':False,'publication_authorized':False,'gmail_authorized':False}



class FeaturedGrid(HTMLParser):
    """Keep every visible featured section and its own rows separately."""
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
    EXCLUDED = {'script', 'style', 'template', 'noscript', 'nav', 'header', 'footer', 'aside'}

    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.heading = None
        self.parts = []
        self.section = None
        self.sections = []
        self.current = None
        self.elements = []
        self.feed(raw.decode('utf-8', errors='replace'))
        self.close_row()

    def close_row(self):
        if self.current and self.section is not None:
            self.section['rows'].append(self.current)
            if len(self.section['rows']) > 80:
                raise CollectorError('grid_excessive_rows')
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        blocked = bool(self.elements and self.elements[-1][1]) or tag in self.EXCLUDED or \
            'hidden' in attrs or str(attrs.get('aria-hidden', '')).lower() == 'true' or \
            bool(re.search(r'(?:display\s*:\s*none|visibility\s*:\s*hidden)', attrs.get('style') or '', re.I))
        if tag not in self.VOID:
            self.elements.append((tag, blocked))
            if len(self.elements) > 128:
                raise CollectorError('grid_markup_depth_exceeded')
        if blocked:
            return
        if tag in ('h1', 'h2', 'h3'):
            self.close_row()
            self.heading = tag
            self.parts = []

    def handle_endtag(self, tag):
        blocked = bool(self.elements and self.elements[-1][1])
        for index in range(len(self.elements)-1, -1, -1):
            if self.elements[index][0] == tag:
                del self.elements[index:]
                break
        if blocked:
            return
        if tag == self.heading:
            value = ' '.join(' '.join(self.parts).split())
            if tag in ('h1', 'h2'):
                self.section = None
                if tag == 'h2' and re.match(r'Top\s+20\s+Food\s+Basics\b', value, re.I):
                    self.section = {'title': value, 'rows': []}
                    self.sections.append(self.section)
                    if len(self.sections) > 16:
                        raise CollectorError('grid_excessive_sections')
            elif self.section is not None:
                self.current = {'name':value, 'text':[]}
            self.heading = None

    def handle_data(self, value):
        if self.elements and self.elements[-1][1]:
            return
        if self.heading:
            self.parts.append(value)
        elif self.current:
            self.current['text'].append(value)


MONTH_NAMES = ('January', 'February', 'March', 'April', 'May', 'June', 'July',
               'August', 'September', 'October', 'November', 'December')
MONTHS = {name.lower(): number for number, name in enumerate(MONTH_NAMES, 1)}
MONTHS.update({name[:3].lower(): number for number, name in enumerate(MONTH_NAMES, 1)})
MONTHS['sept'] = 9
GRID_RANGE = re.compile(
    r'(?P<am>[A-Za-z]+)\.?\s+(?P<ad>\d{1,2})(?:(?:,\s*|\s+)(?P<ay>\d{4}))?'
    r'\s*[-–—]\s*'
    r'(?:(?P<bm>[A-Za-z]+)\.?\s+)?(?P<bd>\d{1,2})(?:(?:,\s*|\s+)(?P<by>\d{4}))?\Z'
)


def grid_section_edition(title, starts, ends):
    """Resolve a visible date interval against an independently dated archive.

    Month/day-only headings borrow the nearest unambiguous year from that
    archive context. This supplies a comparison key, never market/date authority.
    An explicit conflicting year is kept and will not match the expected edition.
    """
    expected = date.fromisoformat(starts)
    match = re.search(r'\(([^()]*)\)\s*\Z', title)
    interval = GRID_RANGE.fullmatch(match[1].strip()) if match else None
    if interval is None:
        return None, 'unparseable'
    am = MONTHS.get(interval['am'].lower())
    bm = MONTHS.get((interval['bm'] or interval['am']).lower())
    if am is None or bm is None:
        return None, 'unparseable'
    ad, bd = int(interval['ad']), int(interval['bd'])
    ay, by = interval['ay'], interval['by']
    rollover = int((bm, bd) < (am, ad))
    # An omitted second month cannot establish a month/year rollover.
    if rollover and interval['bm'] is None:
        return None, 'unparseable'
    if ay and by:
        years = [(int(ay), int(by))]
    elif ay:
        years = [(int(ay), int(ay) + rollover)]
    elif by:
        years = [(int(by) - rollover, int(by))]
    else:
        years = [(year, year + rollover) for year in range(expected.year-1, expected.year+2)]
    possible = []
    for first_year, last_year in years:
        try:
            first, last = date(first_year, am, ad), date(last_year, bm, bd)
        except ValueError:
            continue
        if 0 <= (last-first).days <= 8:
            possible.append((abs((first-expected).days), first, last))
    if not possible:
        return None, 'unparseable'
    possible.sort()
    if len(possible) > 1 and possible[0][0] == possible[1][0]:
        return None, 'ambiguous'
    _, first, last = possible[0]
    return {'starts_on':first.isoformat(), 'ends_on':last.isoformat()}, 'parsed'


def grid_rows(section):
    rows = {}
    for r in section['rows']:
        name = safe_text(r['name'])
        if not name:
            continue
        # DOM text order: first displayed standalone absolute price after its own h3.
        # Do not interpret multibuys, discounts, member terms, competing values or
        # post-price text; ambiguous records are excluded, not repaired.
        text = ' '.join(' '.join(r['text']).split())
        hits = list(re.finditer(r'(?<![\w/$])\$([0-9]+\.[0-9]{2})\s*(each|/\s*(?:lb|kg))\b', text, re.I))
        if len(hits) != 1 or not price(hits[0].group(1)) or re.search(r'\b(?:member|loyalty|points|when you buy|with card)\b',text,re.I):
            continue
        h=hits[0]
        description=safe_text(text[:h.start()].strip(),240)
        # Keep the source's printed price string (not a unit-price calculation).
        row={'name':name,'price_field_cad':price(h.group(1)),'price_text':h.group(0),
             'description':description,'valid_from':None,'valid_to':None}
        key=hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
        rows[key]=row
    if not rows or len(rows)>20:
        raise CollectorError('grid_empty_or_unexpected_count')
    return [rows[k] for k in sorted(rows)]


def grid_candidates(raw, starts, ends, *, observe=None):
    first, last = date.fromisoformat(starts), date.fromisoformat(ends)
    if not 0 <= (last-first).days <= 8:
        raise CollectorError('invalid_expected_grid_edition')
    parser = FeaturedGrid(raw)
    expected = {'starts_on': starts, 'ends_on': ends}
    sections = []
    matches = []
    for section in parser.sections:
        interval, status = grid_section_edition(section['title'], starts, ends)
        sections.append({'heading_sha256': digest(section['title'].encode()),
                         'edition': interval, 'date_status': status})
        if interval == expected:
            matches.append(section)
    if observe is not None:
        observe({'source_id':'weeklyflyer_featured_grid', 'url':GRID,
                 'sha256':digest(raw),
                 'observed_at':datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
                 'expected_edition':expected, 'sections':sections})
    if not parser.sections:
        raise CollectorError('grid_heading_missing')
    if not matches:
        if any(s['date_status'] == 'ambiguous' for s in sections):
            raise CollectorError('grid_edition_ambiguous')
        if any(s['date_status'] == 'unparseable' for s in sections):
            raise CollectorError('grid_heading_unparseable')
        raise CollectorError('grid_edition_mismatch')
    # Multiple target sections may be distinct regional variants. Do not choose
    # by DOM order, and do not join partial rows across them. Exact repeats reuse.
    normalized = [json.dumps([{'name': row['name'],
                              'text': ' '.join(' '.join(row['text']).split())}
                             for row in section['rows']], sort_keys=True)
                  for section in matches]
    if len(set(normalized)) != 1:
        raise CollectorError('grid_conflicting_sections')
    return grid_rows(matches[0])


def collect(today, get=fetch, evidence=None, *, candidate_source='legacy-syndicated'):
    # Retain the old Python entry-point behavior for explicit legacy callers.
    # Production main selects the vetted featured grid and does not repeatedly
    # call the unsupported syndicated endpoint. Neither route is quality proof.
    if candidate_source not in ('featured-grid', 'legacy-syndicated'):
        raise CollectorError('unsupported_candidate_source')
    evidence = evidence if evidence is not None else acquire_archive(today, get)
    if candidate_source == 'legacy-syndicated':
        try:
            return collect_syndicated(today,get,evidence)
        except (CollectorError, OSError, ValueError, TypeError) as exc:
            # One fixed fallback for opt-in legacy callers. HTTP code only;
            # never response bodies, credentials, or arbitrary URL logging.
            code = f'HTTP_{exc.code}' if isinstance(exc,urllib.error.HTTPError) else str(exc) if isinstance(exc,CollectorError) else type(exc).__name__
            print(json.dumps({'status':'syndicated_blocked','code':code,'fallback':'weeklyflyer_featured_grid'}),flush=True)
    raw=get(GRID)
    starts,ends=evidence['edition']['starts_on'],evidence['edition']['ends_on']
    offers=grid_candidates(raw,starts,ends,
                           observe=lambda value: evidence.update(candidate_source_observation=value))
    return {'format':'external-candidate-batch-v1','retailer_id':PILOT,'market_lookup':MARKET,
            'edition':evidence['edition'],'archive':evidence['archive'],
            'grid':{'url':GRID,'sha256':digest(raw),'scope':'featured_only_region_unverified'},'offers':offers,
            'market_verified':False,'coverage_complete':False,'quality_authorized':False,'publication_authorized':False,'gmail_authorized':False}

def canonical(batch):
    return (json.dumps(batch,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)+'\n').encode()


def load_record(path):
    raw=path.read_bytes()
    if digest(raw) != path.stem:
        raise CollectorError('immutable_digest_mismatch')
    return json.loads(raw)


def stable_content(batch):
    # Ignore volatile HTML response hashes ONLY for semantic deduplication;
    # preserve the exact first observed hashed evidence bytes on disk. An image,
    # source URL, date, product or terms change creates a new immutable record.
    out=json.loads(canonical(batch))
    for k in ('archive','syndicated','grid'):
        if k in out:
            out[k].pop('sha256',None)
    return out


def persist(batch, root):
    raw = canonical(batch)
    e = batch['edition']
    kind = {'external-candidate-batch-v1':'external-candidates', 'external-source-evidence-v1':'external-source-evidence','external-review-packet-v1':'external-review'}[batch['format']]
    directory = root/'data'/kind/PILOT/(e['starts_on']+'_'+e['ends_on'])
    path = directory/(digest(raw)+'.json')
    directory.mkdir(parents=True,exist_ok=True)
    if path.exists():
        if path.read_bytes()!=raw:
            raise CollectorError('immutable_conflict')
        return path, False
    if kind != 'external-review':
        for previous in sorted(directory.glob('*.json')):
            if stable_content(load_record(previous)) == stable_content(batch):
                return previous, False
    with path.open('xb') as f:
        f.write(raw)
    return path, True


def comparable_key(row):
    # A candidate-level comparison, not a verified price drop. Exclude offers
    # with ambiguous units, missing each-pack size or visibly conditional terms.
    if not isinstance(row, dict):
        return None
    display=row.get('price_text') or ''
    if not isinstance(display, str) or not isinstance(row.get('description'), str) or not isinstance(row.get('name'), str) or (row.get('brand') is not None and not isinstance(row['brand'], str)):
        return None
    m=re.fullmatch(r'\$?(\d+\.\d{2})\s*(each|/\s*(?:lb|kg))',display,re.I)
    if not m or not row.get('description') or not row.get('name') or price(row.get('price_field_cad')) is None:
        return None
    if price(m.group(1)) != price(row.get('price_field_cad')):
        return None
    unit=re.sub(r'\s+','',m.group(2)).lower()
    desc=row['description']
    if unit=='each' and not re.search(r'\b\d+(?:\.\d+)?\s*(?:g|kg|ml|l|lb|pack|ct)\b',desc,re.I):
        return None
    if re.search(r'\b(?:or|member|loyalty|points|when|limit)\b',row['name']+' '+desc,re.I) or any(row.get(k) for k in ('pre_price_text','post_price_text','sale_story')):
        return None
    return (row['name'].casefold(),desc.casefold(),(row.get('brand') or '').casefold(),unit)


def comparable_values(rows, edition=None):
    """Keep competing prices visible until all snapshots have been reconciled."""
    result={}
    for row in rows:
        key=comparable_key(row)
        if key is None:
            continue
        if edition is not None:
            try:
                starts,ends=edition
                a=datepart(row['valid_from']) if row.get('valid_from') is not None else None
                b=datepart(row['valid_to']) if row.get('valid_to') is not None else None
            except CollectorError:
                continue
            if (a and not starts<=a<=ends) or (b and not starts<=b<=ends) or (a and b and a>b):
                continue
        amount=Decimal(price(row['price_field_cad']))
        result.setdefault(key,set()).add(amount)
    return result


def unique_comparables(rows, edition=None):
    return {key:next(iter(values)) for key,values in comparable_values(rows,edition).items() if len(values)==1}


def source_identity(batch):
    # Flyer IDs rotate between weeks, but queries and any stated market/channel
    # provenance must still match. Never equate an unknown or mixed source.
    kinds=[key for key in ('grid','syndicated') if key in batch]
    if len(kinds)!=1 or not isinstance(batch[kinds[0]],dict):
        return None
    kind=kinds[0]; source=batch[kind]; url=source.get('url')
    if not isinstance(url,str) or not url:
        return None
    try:
        parsed=urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme!='https' or not parsed.netloc or parsed.fragment:
        return None
    if kind=='syndicated':
        path=re.sub(r'(/flipp/flyers)/[0-9]+$',r'\1',parsed.path)
        url=urllib.parse.urlunsplit(parsed._replace(path=path))
    fields=('market_lookup','market','region','scope','channel','store_id','store_ids','locale','postal_code')
    scopes={label:{key:value[key] for key in fields if key in value}
            for label,value in (('batch',batch),('source',source),('archive',batch.get('archive',{})))
            if isinstance(value,dict)}
    return kind,url,canonical(scopes)


def candidate_edition(batch):
    if not isinstance(batch,dict) or batch.get('format')!='external-candidate-batch-v1' or batch.get('retailer_id')!=PILOT or not isinstance(batch.get('offers'),list):
        return None
    e=batch.get('edition')
    if not isinstance(e,dict):
        return None
    try:
        a,b=(date.fromisoformat(e[key]) for key in ('starts_on','ends_on'))
    except (KeyError,TypeError,ValueError):
        return None
    if (a.isoformat(),b.isoformat())!=(e['starts_on'],e['ends_on']) or not 0<=(b-a).days<=8:
        return None
    return a.isoformat(),b.isoformat()


def reconcile_candidates(root, snapshots):
    """Union exact candidate identities; quarantine only identities with price conflicts."""
    observations={}
    for path,batch in snapshots:
        for key,values in comparable_values(batch['offers'],candidate_edition(batch)).items():
            for amount in values:
                observations.setdefault(key,{}).setdefault(amount,set()).add(str(path.relative_to(root)))
    agreed={}; conflicts=[]
    for key,prices in sorted(observations.items()):
        if len(prices)==1:
            amount,paths=next(iter(prices.items()))
            agreed[key]=(amount,sorted(paths))
        else:
            conflicts.append({'name':key[0],'description':key[1],'brand':key[2],'unit':key[3],
                              'reason':'conflicting_candidate_prices',
                              'observations':[{'price_cad':format(amount,'.2f'),'candidate_paths':sorted(paths)}
                                              for amount,paths in sorted(prices.items())]})
    return agreed,conflicts


def build_packet(root, candidate_path):
    current=load_record(candidate_path)
    current_edition=candidate_edition(current)
    if current_edition is None:
        raise CollectorError('wrong_candidate_record')
    identity=source_identity(current)
    if identity is None:
        raise CollectorError('missing_or_ambiguous_candidate_source')
    starts=current_edition[0]
    previous=[]
    for p in sorted((root/'data'/'external-candidates'/PILOT).glob('*/*.json')):
        b=load_record(p)
        e=candidate_edition(b)
        if e is not None and e[1]<starts and source_identity(b)==identity:
            previous.append((e[1],p,b))
    recent=[]
    if previous:
        recent=[(p,b) for end,p,b in previous if end==max(x[0] for x in previous)]
    now=unique_comparables(current['offers'],current_edition)
    changes=[]; matched=0; baseline=None; status='initial_candidate_baseline'
    paths=[str(p.relative_to(root)) for p,_ in recent]
    conflicts=[]
    if recent and len({candidate_edition(b) for _,b in recent})==1:
        if len(recent)==1:
            baseline=paths[0]
        old,conflicts=reconcile_candidates(root,recent)
        status='candidate_comparison_only'
        for key in sorted(now.keys() & old.keys()):
            matched+=1
            previous_price,provenance=old[key]
            if now[key]!=previous_price:
                changes.append({'name':key[0],'description':key[1],'brand':key[2],'unit':key[3],
                                'previous_price_cad':format(previous_price,'.2f'),'current_price_cad':format(now[key],'.2f'),
                                'prior_candidate_paths':provenance})
    elif recent:
        status='ambiguous_previous_candidate_edition'
    return {'format':'external-review-packet-v1','retailer_id':PILOT,'edition':current['edition'],
            'candidate_path':str(candidate_path.relative_to(root)),'candidate_sha256':candidate_path.stem,
            'candidate_rows':len(current['offers']),'comparable_rows':len(now),'prior_candidate_path':baseline,
            'prior_candidate_paths':paths,'prior_candidate_conflicts':conflicts,
            'comparison_status':status,'matched_rows':matched,'candidate_price_changes':changes,
            'market_verified':False,'coverage_complete':False,'quality_authorized':False,'publication_authorized':False,'gmail_authorized':False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=Path('.'))
    p.add_argument('--require-source-artifacts',action='store_true')
    p.add_argument('--candidate-source', choices=('featured-grid', 'legacy-syndicated'),
                   default='featured-grid',
                   help='Vetted featured grid by default; unsupported syndicated route is explicit opt-in')
    a=p.parse_args()
    try:
        today=datetime.now(ZoneInfo('America/Toronto')).date()
        runner_temp = os.environ.get('RUNNER_TEMP')
        run_id = os.environ.get('GITHUB_RUN_ID')
        attempt = os.environ.get('GITHUB_RUN_ATTEMPT')
        requested = os.environ.get('SOURCE_PAGES', '')
        if requested and not re.fullmatch(r'[1-9][0-9]?(?:,[1-9][0-9]?){0,3}', requested):
            raise CollectorError('invalid_requested_pages')
        requested_pages = [int(n) for n in requested.split(',')] if requested else None
        actions_context = any((runner_temp, run_id, attempt))
        if (actions_context or a.require_source_artifacts) and (not runner_temp or not run_id or not attempt or not attempt.isdigit()):
            raise CollectorError('original_page_handoff_requires_actions_run')
        evidence = acquire_archive(today, artifact_root=a.root,
                                   artifact_dir=Path(runner_temp)/'food-basics-original-pages',
                                   run_id=run_id, run_attempt=int(attempt), requested_pages=requested_pages) if actions_context else acquire_archive(today)
        try:
            batch=collect(today,evidence=evidence,candidate_source=a.candidate_source)
        finally:
            # Retain complete original evidence even when candidate extraction
            # fails, together with bounded public source date/hash observations.
            ep,en=persist(evidence,a.root)
            print(json.dumps({'status':'source_evidence_ready','path':str(ep),'new':en,'coverage_complete':False,'gmail_authorized':False}),flush=True)
        path,new=persist(batch,a.root)
        print(json.dumps({'status':'candidate_ready','path':str(path),'new':new,'offers':len(batch['offers']),'gmail_authorized':False}),flush=True)
        packet=build_packet(a.root,path)
        pp,pn=persist(packet,a.root)
        print(json.dumps({'status':'review_packet_ready','path':str(pp),'new':pn,'comparison_status':packet['comparison_status'],'matched_rows':packet['matched_rows'],'gmail_authorized':False}),flush=True)
    except (CollectorError, OSError, ValueError, TypeError) as exc:
        # No source body, URL query from arbitrary data, or secret in logs.
        print(json.dumps({'status':'blocked','code':f'HTTP_{exc.code}' if isinstance(exc,urllib.error.HTTPError) else str(exc) if isinstance(exc,CollectorError) else type(exc).__name__,'gmail_authorized':False}))
        return 2
    return 0

if __name__=='__main__':
    raise SystemExit(main())
