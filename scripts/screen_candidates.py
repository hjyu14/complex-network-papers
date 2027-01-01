"""One-paper evidence collection; semantic assessments are supplied by the reviewer."""
import argparse
from collections import Counter
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import date, datetime
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import threading
import time
from zoneinfo import ZoneInfo
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from collect_candidates import EventLog, digest, normalized_title, now, plain
from run_inputs import load_inputs
from abstract_cache import doi_directory, material_paths, resolve_reference

ROOT = Path(__file__).resolve().parents[1]
VERSION = 'screening-workflow-1'
PRIVATE = ROOT / '.private/abstract-cache/v9'
OLD_PRIVATE = ROOT.parent / 'papers_of_complex_networks/.private/abstract-cache/v9'
MAX_BYTES = 4 * 1024 * 1024
LIMIT_HEADERS = ['x-api-pool', 'x-rate-limit-limit', 'x-rate-limit-interval',
                 'x-concurrency-limit', 'retry-after', 'x-ratelimit-limit',
                 'x-ratelimit-remaining', 'x-ratelimit-credits-used', 'x-ratelimit-reset']
NON_TARGET_TYPES = {'News', 'Career Column', 'Career Feature', 'News & Views',
                    'News Feature', 'Research Highlight', 'Nature Briefing',
                    'Author Correction', 'Publisher Correction', 'Editorial',
                    'News Q&A', 'Nature Podcast', 'Book Review', 'Obituary',
                    'Career Q&A', 'Career News', 'Retraction', 'News Explainer',
                    'Reply', 'Correction', 'Erratum', 'Muse',
                    'Technology Feature', 'This Week In Pnas', 'Futures',
                    'Expression of Concern'}


def aps_empty_abstract_observed(data, record):
    """Match a successful publisher response or a reviewed, rendered Accepted page."""
    doi = record['doi']
    url = f"https://journals.aps.org/{record['journal'].lower()}/accepted/{doi}"
    meta = data.get('verified_metadata') or {}
    if (data.get('doi') != doi or data.get('source_url') != url
            or data.get('result') != 'no_explicit_abstract'
            or (meta.get('doi') or '').lower() != doi):
        return False
    if data.get('channel') == 'publisher':
        return data.get('http_status') == 200
    if data.get('channel') != 'publisher_browser' or 'http_status' in data:
        return False
    try:
        stamp = datetime.fromisoformat(data['observed_at'].replace('Z', '+00:00'))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    return bool(stamp.utcoffset() is not None and data.get('reviewer')
                and data.get('record_sha256') == digest(record)
                and data.get('page_loaded') is True and data.get('observation')
                and data.get('abstract_section') in {'empty', 'explicit_no_abstract'}
                and meta.get('title') == record['title']
                and meta.get('journal') == record['journal']
                and meta.get('publication_status') == 'accepted'
                and meta.get('accepted_date') == record['date'])


class BufferedLog:
    """Workers buffer public events; only the coordinator appends the shared log."""
    def __init__(self, events):
        self.events = list(events)
        self.pending = []

    def add(self, kind, data):
        e = {'kind': kind, 'at': now(), 'data': data}
        self.events.append(e)
        self.pending.append(e)


def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def safe_url(url):
    p = urlsplit(url)
    if p.scheme != 'https' or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise ValueError('Expected a public HTTPS URL without query or credentials')
    return url


def openalex_api_key():
    """Read only this credential; never execute/interpolate dotenv contents."""
    key = os.environ.get('OPENALEX_API_KEY')
    if key is None:
        path = ROOT / '.env'
        if not path.exists():
            return None
        try:
            lines = path.read_text(encoding='utf-8-sig').splitlines()
        except (OSError, UnicodeError):
            raise ValueError('Cannot read OpenAlex credential configuration') from None
        values = []
        for line in lines:
            match = re.match(r'^\s*(?:export\s+)?OPENALEX_API_KEY\s*=(.*)$', line)
            if not match:
                continue
            value = match[1].strip()
            if value.startswith(('"', "'")):
                quoted = re.fullmatch(r'''(["'])(.*?)\1\s*(?:#.*)?''', value)
                if not quoted:
                    raise ValueError('Invalid OPENALEX_API_KEY configuration')
                value = quoted[2]
            else:
                value = re.split(r'\s+#', value, maxsplit=1)[0].strip()
            values.append(value)
        if not values:
            return None
        if len(values) != 1:
            raise ValueError('Duplicate OPENALEX_API_KEY configuration')
        key = values[0]
    if not re.fullmatch(r'[\x21-\x7e]+', key):
        raise ValueError('Invalid or empty OPENALEX_API_KEY configuration')
    return key


def evidence_request(url, channel):
    request = Request(url, headers={'User-Agent': 'ComplexNetworkPapers/1.0 (bounded scholarly screening)'})
    if channel == 'openalex':
        if urlsplit(url).netloc != 'api.openalex.org' or urlsplit(url).scheme != 'https':
            raise ValueError('Unexpected OpenAlex API origin')
        key = openalex_api_key()
        if key is not None:
            # urllib does not copy unredirected headers to redirected requests.
            request.add_unredirected_header('Authorization', 'Bearer ' + key)
    return request


class OpenAlexUnavailable(Exception):
    """The run-level gate prevented a request, not a missing article/abstract."""


class OpenAlexAccess:
    """One daily preflight, persisted privately and shared by paper workers."""
    def __init__(self, path=None):
        self.path = path
        self.lock = threading.RLock()
        self.result = None

    def save(self, result):
        self.result = result
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix('.tmp')
            temp.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
            temp.replace(self.path)
        return result

    def check(self, log=None, stop=None, *, refresh=False):
        with self.lock:
            day = datetime.fromisoformat(now()).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
            if self.result is None and self.path is not None and self.path.exists():
                saved = json.loads(self.path.read_text(encoding='utf8'))
                allowed = {'version','day','checked_at','source_url','status','authentication','quota','request_limits','http_status'}
                if (not isinstance(saved, dict) or set(saved)-allowed
                        or saved.get('version') != 'openalex-preflight-1'
                        or saved.get('status') not in {'ready','auth_failed','rate_limited','quota_exhausted','quota_unknown','invalid_configuration','unavailable'}
                        or not isinstance(saved.get('quota'), dict)
                        or set(saved['quota'])-{'daily_budget_usd','daily_used_usd','daily_remaining_usd','credits_limit','credits_used','credits_remaining','resets_in_seconds'}
                        or not isinstance(saved.get('request_limits'), dict)
                        or set(saved['request_limits'])-set(LIMIT_HEADERS)):
                    raise ValueError('Invalid private OpenAlex preflight state; no request made')
                self.result = saved
            if refresh and self.result and self.result.get('day')==day and self.result.get('status')=='rate_limited':
                raise ValueError('HTTP 429 stop remains in force for this run/day; do not force a retry')
            if refresh or not self.result or self.result.get('day') != day:
                result = dict(version='openalex-preflight-1', day=day, checked_at=now(),
                              source_url='https://api.openalex.org/rate-limit', status='unavailable',
                              authentication='unknown', quota={}, request_limits={})
                try:
                    request = evidence_request(result['source_url'], 'openalex')
                    result['authentication'] = 'api_key' if request.get_header('Authorization') else 'anonymous'
                    with urlopen(request, timeout=30) as response:
                        body = response.read(MAX_BYTES+1)
                        result['http_status'] = response.status
                        result['request_limits'] = {k:str(response.headers[k])[:100] for k in LIMIT_HEADERS if response.headers.get(k)}
                    if len(body) > MAX_BYTES:
                        raise ValueError('Response exceeds preflight size limit')
                    # /rate-limit also returns api_key. Never save or log the raw response.
                    payload = json.loads(body)
                    quota = payload.get('rate_limit') if isinstance(payload, dict) else None
                    if not isinstance(quota, dict):
                        raise ValueError('Missing quota object')
                    fields = ['daily_budget_usd','daily_used_usd','daily_remaining_usd',
                              'credits_limit','credits_used','credits_remaining','resets_in_seconds']
                    for field in fields:
                        value = quota.get(field)
                        if type(value) in {int,float} and value >= 0 and value < float('inf'):
                            result['quota'][field] = value
                    remaining = result['quota'].get('daily_remaining_usd', result['quota'].get('credits_remaining'))
                    result['status'] = ('quota_unknown' if remaining is None else
                                        'quota_exhausted' if remaining <= 0 else 'ready')
                except HTTPError as exc:
                    result.update(http_status=exc.code, status='auth_failed' if exc.code in {401,403} else
                                  'rate_limited' if exc.code == 429 else 'unavailable')
                    result['request_limits'] = {k:str(exc.headers[k])[:100] for k in LIMIT_HEADERS if exc.headers and exc.headers.get(k)}
                except (URLError, TimeoutError, ValueError, KeyError, UnicodeError, TypeError):
                    # Fixed error category only; credentials and response bodies stay private in memory.
                    result['status'] = 'invalid_configuration' if result['authentication']=='unknown' else 'unavailable'
                self.save(result)
            result = self.result
            if log is not None and not any(e['kind']=='openalex_preflight_checked' and e['data']==result for e in log.events):
                log.add('openalex_preflight_checked', result.copy())
            if result['status']=='rate_limited' and stop is not None:
                stop.set()
            return result

    def read(self, request, log, stop=None):
        # Serialize OpenAlex requests so a runtime authentication failure is latched
        # before another worker can issue the next request.
        with self.lock:
            if self.result['status'] != 'ready':
                raise OpenAlexUnavailable()
            try:
                with urlopen(request, timeout=30) as response:
                    body = response.read(MAX_BYTES+1)
                    headers = {k:str(response.headers[k])[:100] for k in LIMIT_HEADERS if response.headers.get(k)}
                    result = (body, response.status, urlsplit(response.url).hostname, headers)
            except HTTPError as exc:
                if exc.code in {401,403,429}:
                    self.save({**self.result, 'checked_at':now(), 'status':'rate_limited' if exc.code==429 else 'auth_failed',
                               'http_status':exc.code, 'source_url':request.full_url, 'request_limits':{k:str(exc.headers[k])[:100] for k in LIMIT_HEADERS if exc.headers and exc.headers.get(k)}})
                    log.add('openalex_channel_disabled', self.result.copy())
                    if exc.code==429 and stop is not None:
                        stop.set()
                raise
            if headers.get('x-ratelimit-remaining') == '0':
                self.save({**self.result, 'checked_at':now(), 'status':'quota_exhausted', 'source_url':request.full_url, 'request_limits':headers})
                log.add('openalex_channel_disabled', self.result.copy())
            return result


def validate_identity(m, r):
    if m.get('doi', '').lower() != r['doi'].lower():
        raise ValueError('DOI mismatch')
    if normalized_title(m.get('title')) != normalized_title(r['title']):
        raise ValueError('Title mismatch; resolve identity before using abstract')
    if not set(m.get('issns', [])) & set(r['issns']):
        raise ValueError('Whitelist ISSN mismatch')


def validate_short_comment_review(short_review, r, decision):
    doi = r['doi']
    payload = {k:v for k,v in short_review.items() if k != 'evidence_sha256'}
    if digest(payload) != short_review.get('evidence_sha256'):
        raise ValueError('Short comment observation hash mismatch')
    if (short_review.get('doi') != doi or short_review.get('title') != r['title']
            or short_review.get('journal') != r['journal']
            or not set(short_review.get('issns', [])) & set(r['issns'])
            or short_review.get('source_url') not in decision.get('sources', [])
            or decision['hard_checks']['identity'].get('evidence_sha256') != short_review['evidence_sha256']
            or decision['hard_checks']['type'].get('value') != short_review.get('article_type')):
        raise ValueError('Short comment identity, source, type and decision evidence hash must match')
    single_policy_exception = (doi == '10.1126/science.aef7249'
        and short_review.get('article_type') == 'Policy Article'
        and short_review.get('user_authorization') == '允许这篇例外审读'
        and short_review.get('authorization_source') == 'user_message'
        and decision.get('category') == 'excluded')
    if not (short_review.get('full_visible_comment_read') and short_review.get('identity_verified')
            and short_review.get('explicit_abstract_absent')
            and (single_policy_exception or short_review.get('article_type') in {'Commentary','Perspective','Comment','Introduction','Letter','Correspondence','World View','Essay','Opinion','Expert Voices','Policy Forum','Matters Arising','BriefCommunication'})):
        raise ValueError('Short comment exception requires actual complete accessible review and verified identity/type')
    safe_url(short_review['source_url'])


def science_letter_entry(record, protocol):
    """Return an official correspondence candidate for editorial review, never a decision."""
    if ('science_reader_letter' not in protocol or record.get('journal') != 'Science'
            or not record.get('identity_verified') or record.get('issues')
            or not record.get('title') or not record['doi'].startswith('10.1126/science.')):
        return None
    entries = record.get('publisher_records', [])
    if not entries or any(
            p.get('article_type') != 'Letters' or p.get('doi') != record['doi']
            or not p.get('title') or normalized_title(p['title']) != normalized_title(record['title'])
            or p.get('article_url') != 'https://www.science.org/doi/' + record['doi']
            or not (p.get('directory_url') or '').startswith('https://www.science.org/toc/science/')
            for p in entries):
        return None
    return entries[0]


def type_ready_for_review(record, protocol):
    types = {p['article_type'] for p in record.get('publisher_records', []) if p.get('article_type')}
    return (len(types) == 1 and types <= NON_TARGET_TYPES) or science_letter_entry(record, protocol) is not None


def validate_non_target_type(record, events, decision, protocol=''):
    """An absent abstract is never evidence of a non-target article type."""
    types = {p['article_type'] for p in record.get('publisher_records', []) if p.get('article_type')}
    types.update(e['data']['article_type'] for e in events
                 if e['kind'] == 'publisher_type_observed'
                 and e['data'].get('doi') == record['doi'] and e['data'].get('article_type'))
    check = decision['hard_checks']['type']
    if check.get('basis_kind') == 'science_reader_letter':
        entry = science_letter_entry(record, protocol)
        if (not entry or types != {'Letters'} or decision['category'] != 'excluded'
                or decision['hard_checks']['identity'].get('status') != 'verified'
                or check.get('status') != 'verified' or check.get('value') != 'Letters'
                or check.get('scope_unrelated') is not True or not (check.get('basis') or '').strip()
                or entry['article_url'] not in decision.get('sources', [])):
            raise ValueError('Science reader correspondence requires a verified section and individual scope review')
        return
    # Journal-specific headings need an actual, identity-bound interpretation.
    # Do not treat an unfamiliar section name as non-research automatically.
    for event in events:
        mapping = event['data']
        if event['kind'] != 'publisher_type_mapping_reviewed' or mapping.get('doi') != record['doi']:
            continue
        original, canonical = mapping.get('official_type'), mapping.get('article_type')
        if 'science_reader_letter' in protocol and (original or '').casefold() in {'letter', 'letters'}:
            raise ValueError('Letter labels cannot be mapped to a generic non-target type')
        if (mapping.get('record_sha256') != digest(record) or not mapping.get('reason')
                or not mapping.get('reviewer') or canonical not in NON_TARGET_TYPES
                or original not in types):
            raise ValueError('Non-target section mapping needs reviewed record-bound official evidence')
        source = mapping['source_url']
        item_url = mapping.get('item_url')
        directory_entry = next((p for p in record.get('publisher_records', [])
                                if item_url and p.get('directory_url') == source
                                and p.get('article_url') == item_url
                                and p.get('article_type') == original), None)
        # The frozen directory may carry pagination parameters. Bind a
        # directory-based mapping to its clean article URL in that same entry.
        if directory_entry and urlsplit(source).hostname == urlsplit(item_url).hostname:
            safe_url(item_url)
            source = urlsplit(source)._replace(query='').geturl()
        safe_url(source)
        types.remove(original)
        types.add(canonical)
    if (decision['category'] != 'excluded' or len(types) != 1 or not types <= NON_TARGET_TYPES
            or check.get('status') != 'verified' or check.get('value') not in types):
        raise ValueError('Non-target exclusion requires an observed official non-target type and matching verified check')


def validate_material(m, r):
    validate_identity(m, r)
    if m.get('abstract_basis') not in {
            'crossref.abstract', 'publisher.Abstract', 'publisher.Abstract/browser',
            'openalex.abstract_inverted_index', 'arxiv.Abstract/user_authorized_single_record'}:
        raise ValueError('Not an explicit abstract field/section')
    if m.get('abstract_basis') == 'arxiv.Abstract/user_authorized_single_record':
        link = m.get('identity_link', {})
        if (r['doi'] != '10.1103/lvpn-gblk'
                or m.get('source_url') != 'https://arxiv.org/abs/2609.09615v1'
                or link.get('official_source_url') != 'https://journals.aps.org/prl/accepted/10.1103/lvpn-gblk'
                or normalized_title(link.get('source_title')) != normalized_title(r['title'])
                or len(link.get('official_authors', [])) != 13
                or link.get('official_authors') != link.get('source_authors')
                or link.get('authorized_use') != 'scope_exclusion_only'):
            raise ValueError('Author abstract exception is limited to the single authorized DOI and matched author/title record')
    safe_url(m['source_url'])
    if not m.get('retrieved_at'):
        raise ValueError('Missing retrieval time')
    text = m.get('abstract', '')
    if not isinstance(text, str) or not text.strip() or len(text) > 50000:
        raise ValueError('Missing/oversized abstract')
    if text.strip().casefold().rstrip('.') == 'international audience':
        raise ValueError('Repository audience label is not an abstract')
    if text.lstrip().casefold().startswith('data supplement for the publication'):
        raise ValueError('Dataset description is not an article abstract')
    if re.search(r'<(?:html|body|script|p|jats:)\b', text, re.I):
        raise ValueError('Cache must contain plain abstract text only')
    if sha(text) != m.get('abstract_sha256'):
        raise ValueError('Abstract hash mismatch')


def rebuild_abstract(index):
    if not index:
        return None
    words = {}
    for word, positions in index.items():
        for pos in positions:
            if type(pos) is not int or pos < 0 or pos in words:
                raise ValueError('Invalid/duplicate abstract position')
            words[pos] = word
    if sorted(words) != list(range(len(words))):
        raise ValueError('Missing abstract positions')
    return ' '.join(words[pos] for pos in range(len(words))) or None


class AbstractParser(HTMLParser):
    """Only explicit Abstract containers and bibliographic meta; never retain body HTML."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.text, self.meta = [], [], {}
        self.aps_content, self.in_aps_content = [], False
        self.page_title, self.headings, self.visible_dois, self.visible_issns = [], [], set(), set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'meta':
            key = a.get('name', '').lower()
            if key.startswith('citation_') or key in {'dc.type', 'dc.identifier'}:
                self.meta.setdefault(key, []).append(a.get('content', ''))
        if tag in {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
                   'link', 'meta', 'param', 'source', 'track', 'wbr'}:
            return
        explicit = (a.get('data-title', '').lower() == 'abstract'
                    or a.get('id', '').lower() in {'abs1', 'abstract', 'abstract-section'}
                    or 'abstract' in a.get('class', '').split())
        if a.get('id') == 'abstract-section-content':
            self.in_aps_content = True
        blocked = tag in {'script', 'style', 'h2', 'h3', 'dialog'}
        self.stack.append((tag, explicit, blocked, a.get('id') == 'abstract-section-content'))
        if tag == 'h1':
            self.headings.append('')

    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                self.in_aps_content = any(s[3] for s in self.stack)
                break

    def handle_data(self, text):
        if any(s[0] == 'title' for s in self.stack) and any(s[0] == 'head' for s in self.stack):
            self.page_title.append(text)
        if self.headings and any(s[0] == 'h1' for s in self.stack):
            self.headings[-1] += text
        # Retain only explicitly labelled bibliographic values, not surrounding body text.
        if not any(s[1] or s[2] for s in self.stack):
            self.visible_dois.update(re.findall(r'DOI:\s*(?:https://doi.org/)?(10\.\d{4,9}/[^\s<>]+)', text, re.I))
            self.visible_issns.update(re.findall(r'ISSN\s+(\d{4}-[\dXx]{4})', text))
        if any(s[1] for s in self.stack) and not any(s[2] for s in self.stack):
            self.text.append(text)
            if self.in_aps_content and any(s[0] == 'p' for s in self.stack):
                self.aps_content.append(text)

    def material(self, url):
        def first(key):
            return next(iter(self.meta.get(key, [])), '')
        material = {'doi': first('citation_doi').lower(), 'title': first('citation_title'),
                'issns': self.meta.get('citation_issn', []),
                'article_type': first('citation_article_type') or first('dc.type'),
                'published_date': first('citation_online_date') or first('citation_publication_date'),
                'source_url': url, 'abstract_basis': 'publisher.Abstract',
                'abstract': plain(' '.join(self.aps_content if self.aps_content else self.text)), 'retrieved_at': now()}
        # APS accepted pages have no citation meta. Require visible DOI, journal/page
        # title, article heading and footer ISSN together; URL alone is insufficient.
        p = urlsplit(url)
        match = re.fullmatch(r'/(prx|prl|pre|prresearch)/accepted/(10\.1103/[^/]+)', p.path)
        journals = {'prx': 'Physical Review X', 'prl': 'Physical Review Letters',
                    'pre': 'Physical Review E', 'prresearch': 'Physical Review Research'}
        page_title = plain(' '.join(self.page_title))
        headings = [plain(h) for h in self.headings]
        if not material['doi'] and p.hostname == 'journals.aps.org' and match:
            journal, doi = journals[match[1]], match[2].lower()
            prefix = journal+' - Accepted Paper: '
            if page_title.startswith(prefix) and journal in headings and doi in {d.lower() for d in self.visible_dois}:
                # The HTML title may omit math (isotopes/subscripts). Use the
                # actual primary article h1; downstream candidate matching remains mandatory.
                title = headings[1] if len(headings)>1 and headings[0]==journal else ''
                if title and self.visible_issns:
                    material.update(doi=doi, title=title, issns=sorted(self.visible_issns),
                                    identity_basis='APS accepted-page journal/title prefix, visible DOI, primary article h1 and footer ISSN')
        # Regular APS pages omit citation_issn but expose the journal ISSN in
        # their footer. Require the explicit journal metadata and matching DOI/title.
        if not material['issns'] and p.hostname == 'journals.aps.org':
            expected = journals
            part = p.path.split('/')[1] if len(p.path.split('/')) > 1 else ''
            if (first('citation_journal_title') == expected.get(part)
                    and material['doi'] in self.visible_dois
                    and plain(material['title']) in headings and self.visible_issns):
                material.update(issns=sorted(self.visible_issns),
                                identity_basis='Explicit APS citation DOI/title/journal plus visible footer ISSN')
        return material


class Workflow:
    def __init__(self, out):
        self.out = Path(out).resolve()
        self.pool = json.loads((self.out/'candidates.json').read_text(encoding='utf-8'))
        self.records = {r['doi']: r for r in self.pool['records']}
        if len(self.records) != len(self.pool['records']):
            raise ValueError('Duplicate DOI in candidate inventory')
        if not (self.out/'inputs/manifest.json').exists():
            raise ValueError('Run needs frozen inputs from collection before review or publication')
        self.config, protocol, self.run_inputs = load_inputs(self.out)
        self.protocol = protocol
        if [self.pool['window_start'], self.pool['window_end']] != [self.run_inputs['window_start'], self.run_inputs['window_end']]:
            raise ValueError('Candidate window differs from frozen run inputs')
        if any(r['journal'] not in self.run_inputs['journals'] for r in self.records.values()):
            raise ValueError('Candidate journal outside frozen run selection')
        self.input_sha = hashlib.sha256((self.out/'candidates.json').read_bytes()).hexdigest()
        self.rule_sha = digest({'protocol': protocol, 'config': self.config, 'version': VERSION})
        self.log = EventLog(self.out/'screening-log.jsonl')
        # Public Crossref permits one simultaneous request. Four paper workers
        # may still overlap requests to different sources.
        self.crossref_gate = threading.Lock()
        self.crossref_schedule = {'last_started': 0.0}
        if self.log.events:
            start = self.log.events[0]['data']
            expected_rule = next((e['data']['rule_sha256'] for e in reversed(self.log.events)
                                  if e['kind'] == 'rules_revised'), start['rule_sha256'])
            if start['candidate_sha256'] != self.input_sha or expected_rule != self.rule_sha:
                raise ValueError('Fixed input/rules changed; preserve log and create a separate review run')

    def init(self):
        if self.log.events:
            raise ValueError('Run already initialized')
        inside = [r for r in self.records.values() if r['window_membership'] == 'in_window']
        sample = []
        for j in self.config['journals']:
            rows = [r for r in inside if r['journal'] == j['short']]
            if rows:
                sample.append(min(rows, key=lambda r: (r['date'], r['doi']))['doi'])
        self.log.add('run_started', {'version': VERSION, 'candidate_sha256': self.input_sha,
                     'rule_sha256': self.rule_sha, 'window': [self.pool['window_start'], self.pool['window_end']],
                     'eligible_inventory': len(inside), 'batch_dois': sample,
                     'selection': 'Earliest (date, doi) per selected nonempty journal. Not a prevalence sample.',
                     'original_sha256': {name: hashlib.sha256((self.out/name).read_bytes()).hexdigest()
                        for name in ['candidates.json', 'coverage.json', 'collection-log.jsonl']}})

    def active(self):
        if getattr(self, 'collection_doi', None):
            return self.collection_doi
        active = None
        for e in self.log.events:
            if e['kind'] == 'paper_started':
                if active:
                    raise ValueError('Multiple active papers')
                active = e['data']['doi']
            if e['kind'] == 'assessment':
                if e['data']['doi'] != active:
                    raise ValueError('Assessment is not for active paper')
                active = None
        return active

    def next(self):
        if not self.log.events:
            raise ValueError('Initialize run first')
        active = self.active()
        if not active:
            assessed = {e['data']['doi'] for e in self.log.events
                        if e['kind'] in {'assessment', 'material_deferred'}}
            batches = [e['data']['batch_dois'] for e in self.log.events
                       if e['kind'] in {'run_started', 'batch_selected'}]
            active = next((d for batch in batches for d in batch if d not in assessed), None)
            if active:
                self.log.add('paper_started', {'doi': active, 'record_sha256': digest(self.records[active])})
        if not active:
            return {'batch_complete': True, **self.status()}
        r = self.records[active]
        material = self.current_material()
        return {'doi': active, 'title': r['title'], 'journal': r['journal'], 'date': r['date'],
                'date_basis': r['date_basis'], 'issues': r['issues'],
                'publisher_records': r.get('publisher_records', []),
                'material_ready': bool(material), 'abstract': material['abstract'] if material else None,
                'abstract_sha256': material['abstract_sha256'] if material else None}

    def batch(self, size, dois=None):
        if not self.log.events or self.active():
            raise ValueError('Finish the active paper before selecting another batch')
        selected = {d for e in self.log.events if e['kind'] in {'run_started', 'batch_selected'}
                    for d in e['data']['batch_dois']}
        assessed = {e['data']['doi'] for e in self.log.events
                    if e['kind'] in {'assessment', 'material_deferred'}}
        if selected - assessed:
            raise ValueError('Finish the selected batch before adding another')
        if dois:
            if not 1 <= len(dois) <= 100 or len(set(dois)) != len(dois) or any(d in selected or d not in self.records
                   or self.records[d]['window_membership'] != 'in_window' for d in dois):
                raise ValueError('Explicit selection must contain new, distinct, in-window DOIs')
            picked = dois
            basis = 'Explicit targeted DOI selection; not a prevalence sample'
        else:
            if not 1 <= size <= 100:
                raise ValueError('Keep each batch between 1 and 100 papers')
            remaining = [r for r in self.records.values() if r['window_membership'] == 'in_window'
                         and r['doi'] not in selected]
            # One earliest record per journal per round; deterministic and topic-independent.
            queues = [sorted((r for r in remaining if r['journal'] == j['short']),
                             key=lambda r: (r['date'], r['doi'])) for j in self.config['journals']]
            picked = []
            while len(picked) < size and any(queues):
                for q in queues:
                    if q and len(picked) < size:
                        picked.append(q.pop(0)['doi'])
            basis = 'Configured-journal round-robin; earliest remaining (date, doi) within each journal; no topic filter'
        self.log.add('batch_selected', {'batch_dois': picked, 'selection': basis})
        return {'batch_dois': picked, 'selection': basis}

    def prepare_openalex(self, stop=None, *, refresh=False):
        if not hasattr(self, 'openalex_access'):
            path = ROOT/'.private/work'/self.out.name/'openalex-preflight.json' if hasattr(self, 'out') else None
            self.openalex_access = OpenAlexAccess(path)
        self.openalex_access.check(self.log, stop, refresh=refresh)
        return self.openalex_access

    def defer_aps_accepted_paper(self, doi):
        record = self.records[doi]
        if (record.get('window_membership') != 'in_window'
                or record.get('publication_status') != 'accepted'
                or not record.get('identity_verified') or not doi.startswith('10.1103/')):
            return
        url = f"https://journals.aps.org/{record['journal'].lower()}/accepted/{doi}"
        if not any(p.get('article_url') == url and p.get('publication_status') == 'accepted'
                   for p in record.get('publisher_records', [])):
            return
        for event in reversed(self.log.events):
            data = event['data']
            if event['kind'] == 'source_attempt' and aps_empty_abstract_observed(data, record):
                self.log.add('aps_accepted_awaiting_publication', {
                    'doi': doi, 'candidate_sha256': self.input_sha, 'record_sha256': digest(record),
                    'observation_sha256': event['sha256'],
                    'authorization': 'User rule adopted 2026-11-18: APS accepted papers without a usable abstract await formal publication.',
                })
                return

    def collect_batch(self, workers=4):
        if self.active() or not 1 <= workers <= 4:
            raise ValueError('No active single paper; use 1–4 collection workers')
        batch = next(e['data']['batch_dois'] for e in reversed(self.log.events)
                     if e['kind'] in {'run_started', 'batch_selected'})
        done = {e['data']['doi'] for e in self.log.events if e['kind'] in
                {'assessment', 'material_deferred', 'automatic_material_complete'}}
        pending = [d for d in batch if d not in done]
        start = time.monotonic()
        stop = threading.Event()
        if pending:
            self.prepare_openalex(stop)
        self.log.add('automatic_batch_started', {'batch_dois': pending, 'workers': workers,
                     'channels': ['cache', 'crossref', 'publisher', 'openalex'],
                     'browser_policy': 'Deferred; no browser in automatic detection'})
        snapshot = list(self.log.events)

        def collect(doi):
            w = object.__new__(Workflow)
            w.__dict__ = {**self.__dict__, 'log': BufferedLog(snapshot), 'collection_doi': doi,
                          'request_stop': stop}
            t = time.monotonic()
            r = self.records[doi]
            if type_ready_for_review(r, self.protocol):
                return doi, 'type_evidence_ready', time.monotonic()-t, w.log.pending
            try:
                w.fetch_active()
                result = ('abstract_ready' if w.current_material() else
                          'deferred_rate_limit' if stop.is_set() else 'deferred')
            except Exception as e:
                w.log.add('automatic_collection_failed', {'doi': doi, 'error_type': type(e).__name__,
                          'reason': 'Collection failed; no semantic assessment made'})
                result = 'deferred'
            return doi, result, time.monotonic()-t, w.log.pending

        counts = Counter()
        submitted = set()
        remaining = iter(pending)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            active = {}
            def submit():
                if stop.is_set():
                    return
                doi = next(remaining, None)
                if doi is not None:
                    active[executor.submit(collect, doi)] = doi
                    submitted.add(doi)
            for _ in range(workers):
                submit()
            while active:
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for f in done:
                    active.pop(f)
                    doi, result, elapsed, events = f.result()
                    for e in events:
                        self.log.add(e['kind'], {**e['data'], 'observed_at': e['at']})
                    data = {'doi': doi, 'result': result, 'seconds': round(elapsed, 3)}
                    self.log.add('automatic_material_complete', data)
                    if result.startswith('deferred'):
                        self.log.add('material_deferred', {**data, 'subject_scope_status': 'not_assessed',
                                     'reason': ('HTTP 429 stopped this batch before usable material; defer acquisition, not a claim that no abstract exists'
                                                if result == 'deferred_rate_limit' else
                                                'No verified abstract from automatic channels; later browser or user evidence required')})
                    if result == 'deferred' and not stop.is_set():
                        self.defer_aps_accepted_paper(doi)
                    counts[result] += 1
                    print(json.dumps(data, ensure_ascii=False), flush=True)
                    submit()
        for doi in pending:
            if doi not in submitted:
                data = {'doi': doi, 'result': 'not_started_rate_limit', 'seconds': None}
                self.log.add('automatic_material_complete', data)
                self.log.add('material_deferred', {**data, 'subject_scope_status': 'not_assessed',
                             'reason': 'HTTP 429 stopped new submissions; source availability and scientific scope remain unassessed'})
                counts['not_started_rate_limit'] += 1
        result = {'papers': len(pending), 'seconds': round(time.monotonic()-start, 3),
                  'workers': workers, 'results': dict(counts)}
        self.log.add('automatic_batch_completed', result)
        return result

    def review_pack(self, limit=30):
        """Print private material only for actually ready, not-yet-assessed papers."""
        assessed = {d['doi'] for d in self.assessments()}
        selected = [d for e in self.log.events if e['kind'] in {'run_started', 'batch_selected'}
                    for d in e['data']['batch_dois']]
        deferred = {e['data']['doi'] for e in self.log.events if e['kind'] == 'material_deferred'}
        pack = []
        for doi in selected:
            if doi in assessed or doi in deferred:
                continue
            w = object.__new__(Workflow)
            w.__dict__ = {**self.__dict__, 'collection_doi': doi}
            r = self.records[doi]
            m = w.current_material()
            if not m and not type_ready_for_review(r, self.protocol):
                continue
            pack.append({'doi': doi, 'record': r, 'material': m})
            if len(pack) >= limit:
                break
        return pack

    def decide_pack(self, decisions):
        """Persist reviewer-written decisions; no keyword or automatic semantic labels."""
        for d in decisions:
            active = self.next()
            if active.get('doi') != d['doi']:
                raise ValueError('Review decisions must follow the ready-paper selection order')
            self.decide(d)
        return self.status()

    def current_material(self):
        active = self.active()
        rejected = {e['data']['material_sha256'] for e in self.log.events
                    if e['kind'] == 'material_rejected' and e['data']['doi'] == active}
        for e in reversed(self.log.events):
            if e['kind'] == 'material_cached' and e['data']['doi'] == active:
                if e['data']['material_sha256'] in rejected:
                    continue
                path = resolve_reference(PRIVATE, ROOT/e['data']['cache_path'])
                if not path.resolve().is_relative_to(PRIVATE.resolve()):
                    raise ValueError('Cache path escaped private directory')
                m = json.loads(path.read_text(encoding='utf-8'))
                validate_material(m, self.records[active])
                if digest(m) != e['data']['material_sha256']:
                    raise ValueError('Cache version changed')
                return m
        return None

    def cache(self, m, *, reused_from=None):
        r = self.records[self.active()]
        validate_material(m, r)
        folder = doi_directory(PRIVATE, r['doi'])
        folder.mkdir(parents=True, exist_ok=True)
        path = folder/(digest(m)+'.json')
        if not path.exists():
            with path.open('x', encoding='utf-8', newline='\n') as f:
                json.dump(m, f, ensure_ascii=False, indent=2)
                f.write('\n')
        elif digest(json.loads(path.read_text(encoding='utf-8'))) != digest(m):
            raise ValueError('Existing cache version changed')
        self.log.add('material_cached', {'doi': r['doi'], 'cache_path': path.relative_to(ROOT).as_posix(),
                      'material_sha256': digest(m), 'abstract_sha256': m['abstract_sha256'],
                      'source_url': m['source_url'], 'abstract_basis': m['abstract_basis'],
                      'retrieved_at': m['retrieved_at'], 'imported_from': reused_from or m.get('imported_from')})

    def attempt(self, channel, url, result, **extra):
        previous = [e for e in self.log.events if e['kind'] == 'source_attempt' and e['data']['doi'] == self.active()]
        self.log.add('source_attempt', {'doi': self.active(), 'order': len(previous)+1,
                     'channel': channel, 'source_url': url, 'result': result, **extra})

    def fetch(self, channel):
        if not self.active():
            raise ValueError('Run next first')
        r = self.records[self.active()]
        if self.current_material():
            raise ValueError('Material ready: assess before continuing channels')
        previous = [e['data']['channel'] for e in self.log.events
                    if e['kind'] == 'source_attempt' and e['data']['doi'] == r['doi']
                    and e['data'].get('request_made', True)]
        order = ['cache', 'crossref', 'publisher', 'openalex']
        if not getattr(self, 'authorized_supplement_route', False) and (channel in previous or previous != order[:order.index(channel)]):
            raise ValueError('Use each channel once in cache, crossref, publisher, openalex order')
        if channel == 'cache':
            if getattr(self, 'fresh_network', False):
                self.attempt(channel, None, 'benchmark_bypass', next_reason='Fresh-network benchmark: local cache deliberately excluded')
                return {'result': 'benchmark_bypass'}
            paths = material_paths(PRIVATE, r['doi']) + material_paths(OLD_PRIVATE, r['doi'])
            for path in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True):
                try:
                    m = json.loads(path.read_text(encoding='utf-8'))
                    validate_material(m, r)
                except (ValueError, KeyError) as e:
                    self.log.add('cache_rejected', {'doi': r['doi'], 'reason': str(e), 'path': str(path)})
                    continue
                # Reuse is a log event, not a new material version. Keep its hash stable.
                self.cache(m, reused_from=str(path))
                self.attempt(channel, None, 'usable', stop_reason='Verified DOI, title, ISSN and content hash; assess now')
                return self.next()
            self.attempt(channel, None, 'missing', next_reason='No verified per-DOI cache; try Crossref')
            return {'result': 'missing'}
        if channel == 'crossref':
            url = 'https://api.crossref.org/works/'+quote(r['doi'], safe='')
        elif channel == 'openalex':
            url = 'https://api.openalex.org/works/https://doi.org/'+quote(r['doi'], safe='')
        else:
            url = next((x['article_url'] for x in r.get('publisher_records', []) if x.get('article_url')),
                       (r.get('crossref') or {}).get('resource', {}).get('primary', {}).get('URL'))
            if not url:
                self.attempt(channel, None, 'missing_url', next_reason='Try OpenAlex')
                return {'result': 'missing_url'}
        safe_url(url)
        response_limits = {}
        access = self.prepare_openalex(getattr(self, 'request_stop', None)) if channel=='openalex' else None
        if access is not None and access.result['status'] != 'ready':
            self.attempt(channel, url, 'skipped_openalex_preflight', request_made=False,
                         preflight_status=access.result['status'], next_reason='Resolve the run-level OpenAlex preflight; no article availability claim')
            return {'result':'failed'}
        try:
            with self.crossref_gate if channel == 'crossref' and hasattr(self, 'crossref_gate') else nullcontext():
                stop = getattr(self, 'request_stop', None)
                if stop is not None and stop.is_set():
                    self.attempt(channel, url, 'stopped_rate_limit',
                                 next_reason='Shared stop signal: no new HTTP request made')
                    return {'result': 'stopped_rate_limit'}
                if channel == 'crossref' and hasattr(self, 'crossref_schedule'):
                    delay = max(0, .25-(time.monotonic()-self.crossref_schedule['last_started']))
                    if delay and stop is not None and stop.wait(delay):
                        self.attempt(channel, url, 'stopped_rate_limit',
                                     next_reason='Rate-limit stop while waiting; no HTTP request made')
                        return {'result': 'stopped_rate_limit'}
                    if delay and stop is None:
                        time.sleep(delay)
                    self.crossref_schedule['last_started'] = time.monotonic()
                if access is not None:
                    body, code, final_host, response_limits = access.read(evidence_request(url, channel), self.log, stop)
                else:
                    with urlopen(evidence_request(url, channel), timeout=30) as response:
                        body = response.read(MAX_BYTES+1)
                        code = response.status
                        final_host = urlsplit(response.url).hostname
                        response_limits = {k: str(response.headers[k])[:100] for k in
                            LIMIT_HEADERS if response.headers.get(k)}
            if len(body) > MAX_BYTES:
                raise ValueError('Response exceeded 4 MB budget')
            if channel == 'crossref':
                x = json.loads(body)['message']
                m = {'doi': x['DOI'].lower(), 'title': ' '.join(x.get('title', [])),
                     'issns': x.get('ISSN', []), 'source_url': url, 'retrieved_at': now(),
                     'abstract_basis': 'crossref.abstract', 'abstract': plain(x.get('abstract', '')),
                     'transform': 'JATS/HTML tags removed; entities decoded; whitespace collapsed'}
            elif channel == 'openalex':
                x = json.loads(body)
                sources = [a.get('source') or {} for a in x.get('locations', [])]
                m = {'doi': (x.get('doi') or '').removeprefix('https://doi.org/').lower(),
                     'title': x.get('title', ''), 'issns': sorted({s for a in sources for s in a.get('issn', []) or []}),
                     'source_url': url, 'retrieved_at': now(), 'abstract_basis': 'openalex.abstract_inverted_index',
                     'abstract': rebuild_abstract(x.get('abstract_inverted_index')) or ''}
            else:
                parser = AbstractParser()
                parser.feed(body.decode('utf-8'))
                m = parser.material(url)
            if channel == 'publisher' and not m.get('doi'):
                challenged = any(marker in body.lower() for marker in
                                 [b'cf-chl', b'just a moment', '正在进行安全验证'.encode()])
                self.attempt(channel, url, 'access_challenge' if challenged else 'unidentified_response',
                             http_status=code, final_host=final_host,
                             next_reason='Cannot establish article identity; try OpenAlex, then normal browser')
                return {'result': 'access_challenge' if challenged else 'unidentified_response'}
            validate_identity(m, r)
            if not m.get('abstract'):
                self.attempt(channel, url, 'no_explicit_abstract', http_status=code, final_host=final_host,
                             request_limits=response_limits,
                             verified_metadata={k:m.get(k) for k in ['doi','title','issns','article_type','published_date']},
                             next_reason='Try next authorized channel; absence is not scope exclusion')
                return {'result': 'no_explicit_abstract'}
            m['abstract_sha256'] = sha(m['abstract'])
            self.cache(m)
            self.attempt(channel, url, 'usable', http_status=code, final_host=final_host,
                         request_limits=response_limits,
                         abstract_sha256=m['abstract_sha256'], abstract_basis=m['abstract_basis'],
                         stop_reason='Identity-matched explicit abstract cached; assess now')
            return self.next()
        except OpenAlexUnavailable:
            self.attempt(channel, url, 'skipped_openalex_preflight', request_made=False,
                         preflight_status=access.result['status'], next_reason='OpenAlex disabled for this run/day; use independent allowed evidence or explicitly recheck after resolution')
        except HTTPError as e:
            if e.code == 429 and getattr(self, 'request_stop', None) is not None:
                self.request_stop.set()
            self.attempt(channel, url, 'http_error', http_status=e.code,
                         request_limits={k: str(e.headers[k])[:100] for k in
                            LIMIT_HEADERS
                            if e.headers and e.headers.get(k)},
                         next_reason=('HTTP 429: stop batch submissions and subsequent channels'
                                      if e.code == 429 and getattr(self, 'request_stop', None) is not None
                                      else 'Stop this channel; try next authorized source'))
        except (URLError, TimeoutError, ValueError, KeyError, UnicodeError) as e:
            # Do not log raw network exceptions: they may contain redirected URLs.
            self.attempt(channel, url, 'rejected_or_failed', error_type=type(e).__name__,
                         reason=str(e) if isinstance(e, (ValueError, KeyError)) else 'Request failed within budget',
                         next_reason='Try next authorized channel or resolve identity')
        return {'result': 'failed'}

    def import_material(self, path):
        if not self.active() or self.current_material():
            raise ValueError('Import requires an active paper without ready material')
        p = Path(path).resolve()
        if not p.is_relative_to((ROOT/'.private/work').resolve()):
            raise ValueError('Manual material must be staged in new project .private/work')
        m = json.loads(p.read_text(encoding='utf-8'))
        self.cache(m)
        self.attempt('browser', m['source_url'], 'usable', abstract_basis=m['abstract_basis'],
                     abstract_sha256=m['abstract_sha256'], stop_reason='Explicit official Abstract; assess now')
        return self.next()

    def fetch_active(self):
        """Run remaining ordered channels for one active DOI, stopping at usable material."""
        if not self.active():
            raise ValueError('Run next first')
        previous = {e['data']['channel'] for e in self.log.events
                    if e['kind'] == 'source_attempt' and e['data']['doi'] == self.active()
                    and e['data'].get('request_made', True)}
        for channel in ['cache', 'crossref', 'publisher', 'openalex']:
            if getattr(self, 'request_stop', None) is not None and self.request_stop.is_set():
                break
            if self.current_material():
                break
            if channel not in previous:
                self.fetch(channel)
        return self.next()

    def decide(self, decision):
        doi = self.active()
        if decision.get('doi') != doi or not doi:
            raise ValueError('Decision must match active DOI')
        r = self.records[doi]
        m = self.current_material()
        category = decision['category']
        if category not in {'core', 'transferable_application', 'excluded', 'review'}:
            raise ValueError('Invalid assessment category')
        if not decision.get('reason') or not decision.get('evidence_summary') or not decision.get('reviewer'):
            raise ValueError('An actual reviewer, specific reason and evidence summary are required')
        if len(decision['evidence_summary'].split()) > 40:
            raise ValueError('Public evidence must be a brief paraphrase (at most 40 words)')
        for key in ['identity', 'type', 'date']:
            if not decision.get('hard_checks', {}).get(key):
                raise ValueError('Record identity, type and date checks separately')
        editorial = decision.get('editorial_basis')
        verdict = None
        if editorial:
            verdict = next((e['data'] for e in self.log.events
                            if e['kind'] == 'user_editorial_verdict'
                            and digest(e['data']) == editorial.get('verdict_sha256')), None)
            expected = 'include' if category in {'core', 'transferable_application'} else 'exclude' if category == 'excluded' else None
            if (not verdict or verdict.get('doi') != doi or verdict.get('verdict') != expected
                    or verdict.get('authority') != 'human user in current conversation'
                    or not verdict.get('user_statement')
                    or 'user_editorial_verdict' not in self.protocol):
                raise ValueError('Editorial decision needs a matching authorized user verdict event')
        user_exclusion = (category == 'excluded'
                          and decision.get('exclusion_basis') == 'user_editorial_decision')
        # The user excluded these two papers after receiving the explicit missing-
        # material question on 2026-10-30. Preserve that narrow editorial decision
        # without attributing personal abstract review to the user.
        disclosed_group_exclusion = bool(verdict
            and doi in {'10.1103/qrsg-r5nk','10.1103/zhzs-4py9'}
            and verdict.get('statement_kind') == 'explicit_group_verdict'
            and set(verdict.get('scope', [])) == {'10.1103/qrsg-r5nk','10.1103/zhzs-4py9'}
            and verdict.get('exception_scope') == '2026-10-30 PRL two-paper exclusion after disclosed material gap'
            and verdict.get('material_gap_disclosed_before_verdict') is True
            and 'Wang, Zhang, and Nestler Reply' in verdict.get('user_statement','')
            and 'Wetting phenomena: Line tension and gravitational effect' in verdict.get('user_statement','')
            and '不属于我们网站的范畴' in verdict.get('user_statement',''))
        if user_exclusion and not (disclosed_group_exclusion or (verdict and verdict.get('personally_reviewed')
                               and verdict.get('statement_kind') == 'explicit_individual_verdict')):
            raise ValueError('No-abstract editorial exclusion requires explicit personally reviewed user verdict')
        typ = decision['hard_checks']['type']
        if decision.get('exclusion_basis') == 'publisher_non_target_type':
            validate_non_target_type(r, self.log.events, decision, self.protocol)
        if typ.get('basis_kind') == 'explicit_abstract_research_inference':
            declared_types = [p.get('article_type') for p in r.get('publisher_records', [])]
            declared_types.append(m.get('article_type') if m else None)
            declared_types.extend(e['data'].get('article_type') for e in self.log.events
                                  if e['kind'] in {'browser_bibliography_observed', 'publisher_type_observed'}
                                  and e['data'].get('doi') == doi)
            ordinary_or_generic = {'article', 'regular article', 'research article',
                                   'research-article', 'letter', 'journal-article', 'accepted paper'}
            conflicting_type = any(t and t.strip().casefold() not in ordinary_or_generic
                                   for t in declared_types)
            if (not m or 'explicit_abstract_research_inference' not in self.protocol
                    or typ.get('status') != 'verified'
                    or decision['hard_checks']['identity'].get('status') != 'verified'
                    or typ.get('research_nature') != 'original_research'
                    or typ.get('material_sha256') != digest(m)
                    or typ.get('special_type_check') != 'clear'
                    or typ.get('specific_subtype') is not None or typ.get('value') is not None
                    or typ.get('subtype_status') != 'not_required_for_inclusion'
                    or conflicting_type or not typ.get('basis')
                    or m['source_url'] not in typ.get('sources', [])):
                raise ValueError('Research-nature inference needs reviewed matching abstract and explicit provenance, not a fabricated subtype')
        short_review = next((e['data'] for e in reversed(self.log.events)
                             if e['kind'] == 'short_comment_reviewed' and e['data']['doi'] == doi), None)
        if m or category == 'review' or decision.get('exclusion_basis') == 'publisher_non_target_type':
            short_review = None
        if short_review:
            validate_short_comment_review(short_review, r, decision)
        if not m and not (short_review or category == 'review' or
                         user_exclusion or (category == 'excluded' and decision.get('exclusion_basis') == 'publisher_non_target_type')):
            raise ValueError('Topic exclusion/inclusion requires an explicit abstract')
        if m and m.get('abstract_basis') == 'arxiv.Abstract/user_authorized_single_record' and category not in {'excluded', 'review'}:
            raise ValueError('Single author-abstract exception does not authorize inclusion or publication checks')
        if category in {'core', 'transferable_application'}:
            if not decision.get('screening_summary'):
                raise ValueError('Included papers require a screening summary')
            if any(decision['hard_checks'][k]['status'] != 'verified' for k in ['identity', 'type', 'date']):
                raise ValueError('Inclusion requires resolved hard checks')
            from online_date import validate_online_check
            journal = next(j for j in self.config['journals'] if j['short'] == r['journal'])
            validate_online_check(r, journal, decision['hard_checks']['date'])
        allowed = {'doi', 'category', 'reason', 'evidence_summary', 'reviewer', 'hard_checks',
                   'exclusion_basis', 'screening_summary', 'sources', 'needs', 'editorial_basis'}
        if set(decision)-allowed:
            raise ValueError('Unexpected public decision fields')
        if m and m['abstract'] in json.dumps(decision, ensure_ascii=False):
            raise ValueError('Complete abstract cannot enter public log')
        checks = decision['hard_checks']
        effective_date = checks['date'].get('value')
        if effective_date:
            date.fromisoformat(effective_date)
        if category in {'core', 'transferable_application'} and (
                not effective_date or not self.pool['window_start'] <= effective_date <= self.pool['window_end']
                or effective_date > self.pool['as_of_date']):
            raise ValueError('Included paper needs a complete, nonfuture date within the fixed window')
        input_hash = digest({'record': r, 'material_sha256': digest(m) if m else None,
                             'hard_checks': checks, 'rule_sha256': self.rule_sha})
        self.log.add('assessment', {**decision, 'assessed_at': now(), 'workflow_version': VERSION,
                     'rule_sha256': self.rule_sha, 'candidate_sha256': self.input_sha,
                     'record_sha256': digest(r), 'input_sha256': input_hash,
                     'material_sha256': digest(m) if m else None,
                     'abstract_sha256': m['abstract_sha256'] if m else None,
                     'material_source': m['source_url'] if m else None,
                     'review_basis': ('explicit user group scope exclusion after missing materials were disclosed; no assistant abstract review or claim of user personal reading'
                                      if user_exclusion and not m and disclosed_group_exclusion else
                                      'explicit user editorial exclusion after personal review; no abstract obtained or reviewed by assistant'
                                      if user_exclusion and not m else 'official short comment read online under user-authorized no-abstract exception; brief observation retained, no full text stored; assistant screening'
                                      if short_review and not m else 'title, explicit abstract and bibliographic evidence; assistant screening, not full-text expert review'
                                      if m and m.get('abstract_basis') != 'arxiv.Abstract/user_authorized_single_record' else 'user-authorized single-record author abstract; matched title/all authors, accepted-version equivalence unverified; scope exclusion only'
                                      if m else 'title and bibliographic/type evidence only; no abstract reviewed')})
        return self.status()

    def status(self):
        results = self.assessments()
        return {'active_doi': self.active(), 'assessed': len(results),
                'not_assessed': sum(r['window_membership'] == 'in_window' for r in self.records.values())-len(results),
                'deferred_unassessed': len({e['data']['doi'] for e in self.log.events if e['kind'] == 'material_deferred'} - {d['doi'] for d in results}),
                'categories': dict(Counter(r['category'] for r in results)), 'log_sha256': self.log.head}

    def assessments(self):
        latest = {}
        for e in self.log.events:
            if e['kind'] in {'assessment', 'assessment_corrected'}:
                latest[e['data']['doi']] = e['data']
        return list(latest.values())

    def correct_check(self, doi, field, check, reason):
        """Append a metadata correction without rewriting the original assessment."""
        old = next((d for d in self.assessments() if d['doi'] == doi), None)
        if self.active() or not old or old['category'] not in {'excluded', 'review'}:
            raise ValueError('Finish active paper; included papers need a new semantic review')
        if field not in {'identity', 'type', 'date'} or not check.get('status') or not reason:
            raise ValueError('Explicit check and correction reason required')
        r = self.records[doi]
        checks = {**old['hard_checks'], field: check}
        new = {**old, 'hard_checks': checks, 'assessed_at': now(),
               'correction_reason': reason, 'previous_input_sha256': old['input_sha256'],
               'input_sha256': digest({'record': r, 'material_sha256': old['material_sha256'],
                                      'hard_checks': checks, 'rule_sha256': self.rule_sha})}
        if len(json.dumps(check, ensure_ascii=False)) > 3000:
            raise ValueError('Keep metadata correction concise; no source materials')
        self.log.add('assessment_corrected', new)

    def export(self):
        results = self.assessments()
        for d in results:
            r = self.records[d['doi']]
            d = {**d, 'title': r['title'], 'journal': r['journal'],
                 'date': d['hard_checks']['date'].get('value'), 'inventory_date': r['date']}
            print(json.dumps(d, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', type=Path, required=True, help='Explicit review run directory')
    sub = ap.add_subparsers(dest='command', required=True)
    for cmd in ['init', 'next', 'status', 'export', 'fetch-active']:
        sub.add_parser(cmd)
    p = sub.add_parser('preflight')
    p.add_argument('--refresh', action='store_true', help='Explicit recheck after resolving credentials/service failure; never use to bypass 429')
    p = sub.add_parser('batch')
    p.add_argument('--size', type=int, default=10)
    p.add_argument('--doi', action='append')
    p = sub.add_parser('collect-batch')
    p.add_argument('--workers', type=int, default=4)
    p = sub.add_parser('review-pack')
    p.add_argument('--limit', type=int, default=30)
    p = sub.add_parser('decide-pack')
    p.add_argument('path', type=Path)
    p = sub.add_parser('fetch')
    p.add_argument('channel', choices=['cache', 'crossref', 'publisher', 'openalex'])
    p = sub.add_parser('import-material')
    p.add_argument('path', type=Path)
    p = sub.add_parser('decide')
    p.add_argument('path', type=Path, help='Reviewer-written JSON; no abstracts')
    args = ap.parse_args()
    from report_io import run_directory
    args.out = run_directory(args.out, ROOT, writable=args.command not in {'status','export','review-pack'})
    if args.command == 'preflight':
        from report_io import work_directory
        access = OpenAlexAccess(work_directory(args.out, ROOT)/'openalex-preflight.json')
        result = access.check(refresh=args.refresh)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    w = Workflow(args.out)
    if args.command == 'fetch-active' or (args.command == 'fetch' and args.channel != 'cache'):
        w.request_stop = threading.Event()
        w.prepare_openalex(w.request_stop)
    if args.command == 'init':
        w.init()
        result = w.status()
    elif args.command == 'next':
        result = w.next()
    elif args.command == 'batch':
        result = w.batch(args.size, args.doi)
    elif args.command == 'collect-batch':
        result = w.collect_batch(args.workers)
    elif args.command == 'review-pack':
        result = w.review_pack(args.limit)
    elif args.command == 'decide-pack':
        result = w.decide_pack(json.loads(args.path.read_text(encoding='utf-8')))
    elif args.command == 'fetch':
        result = w.fetch(args.channel)
    elif args.command == 'fetch-active':
        result = w.fetch_active()
    elif args.command == 'decide':
        result = w.decide(json.loads(args.path.read_text(encoding='utf-8')))
    elif args.command == 'import-material':
        result = w.import_material(args.path)
    elif args.command == 'export':
        w.export()
        return
    else:
        result = w.status()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
