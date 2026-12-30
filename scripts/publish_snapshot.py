"""Export only current, resolved inclusions to the public website; no network requests."""
import argparse
from collections import Counter
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
from urllib.parse import quote, urlparse
from screen_candidates import digest, now, validate_short_comment_review
from publication_view import awaiting_aps_publication, PublicationView, publication_workflow, publisher_url, verify_original
from report_io import read_bytes

ROOT = Path(__file__).resolve().parents[1]
VERSION = 'newflow-1'


def editorial_reference(decision, record, candidate_sha, events):
    basis = decision.get('editorial_basis')
    if not basis:
        return None
    verdict = next((e['data'] for e in events if e['kind'] == 'user_editorial_verdict'
                    and digest(e['data']) == basis.get('verdict_sha256')), None)
    if (not verdict or verdict.get('doi') != record['doi'] or verdict.get('verdict') != 'include'
            or verdict.get('authority') != 'human user in current conversation'
            or not verdict.get('user_statement')):
        raise ValueError('Inclusion lacks a bound user editorial verdict')
    bindings = {'title': record['title'], 'record_sha256': digest(record), 'candidate_sha256': candidate_sha}
    if any(key in verdict and verdict[key] != value for key, value in bindings.items()):
        raise ValueError('Editorial verdict inventory identity mismatch')
    if basis.get('scope_exception'):
        if (decision['category'] != 'transferable_application' or not verdict.get('scope_exception')
                or not set(bindings) <= set(verdict)
                or basis.get('entry_kind') != 'editorial_related_reading'
                or verdict.get('entry_kind') != basis['entry_kind']
                or not basis.get('not_a_global_scope_rule') or not verdict.get('not_a_global_scope_rule')):
            raise ValueError('Editorial scope exception must remain non-core related reading')
    return verdict


def continued_editorial_reference(decision, record, candidate_sha, events, proof=None):
    """Carry unchanged editorial authority through a verified overlap audit."""
    if proof is None:
        return editorial_reference(decision, record, candidate_sha, events), decision.get('editorial_basis', {})
    try:
        return editorial_reference(decision, record, candidate_sha, events), decision.get('editorial_basis', {})
    except ValueError:
        pass  # Only the independently audited historical path below may recover it.
    row, source = proof['audit'], proof['source']
    old_record = source.records[record['doi']]
    old = next(d for d in source.assessments() if d['doi'] == record['doi'])
    old_basis, basis = old.get('editorial_basis', {}), decision.get('editorial_basis', {})
    # A newly assessed paper, changed classification or different user verdict
    # cannot inherit authority merely by sharing a DOI.
    if (decision.get('doi') != record['doi'] or row.get('doi') != record['doi'] or row.get('record_sha256') != digest(record)
            or row.get('assessment_sha256') != digest(decision)
            or row.get('previous_record_sha256') != digest(old_record)
            or row.get('previous_assessment_sha256') != digest(old)
            or row.get('previous_input_sha256') != old['input_sha256']
            or source.out.relative_to(ROOT).as_posix() != row.get('previous_run')
            or decision['category'] != old['category']
            or record['journal'] != old_record['journal']
            or not set(record['issns']) & set(old_record['issns'])
            or not old_basis.get('verdict_sha256')
            or basis.get('verdict_sha256') != old_basis['verdict_sha256']):
        raise ValueError('Editorial continuation does not match audited historical identity and classification')
    old_binding = source.candidate_binding(old) if isinstance(source, PublicationView) else source.input_sha
    old_events = [e for part in source.sources for e in part.log.events] if isinstance(source, PublicationView) else source.log.events
    verdict, inherited_basis = continued_editorial_reference(old, old_record, old_binding, old_events, proof.get('previous'))
    if not verdict or not any(e['kind'] == 'user_editorial_verdict' and e['data'] == verdict for e in events):
        raise ValueError('Editorial continuation lacks the exact historical user statement')
    if (decision.get('candidate_sha256') != candidate_sha or decision.get('record_sha256') != digest(record)):
        raise ValueError('Editorial continuation has a different current inventory')
    return verdict, inherited_basis


def publication_evidence(w):
    """Read explicitly audited supplemental references; never rewrite frozen coverage flags."""
    path = w.out/'publication-evidence.json'
    if not path.exists():
        if isinstance(w, PublicationView) and w.manifest['version'] == 'editorial-revision-publication-view-1':
            parent = w.sources[0]
            inherited = publication_evidence(parent)
            if inherited:
                return {**inherited, 'source_run': parent.out.relative_to(ROOT).as_posix()}
        return None
    evidence = json.loads(path.read_text(encoding='utf8'))
    if (evidence.get('candidate_sha256') != w.input_sha
            or not any(e['kind'] == 'publication_evidence_selected'
                       and e['data'].get('evidence_sha256') == digest(evidence) for e in w.log.events)):
        raise ValueError('Publication evidence lacks inventory/audit binding')
    for ref in evidence['files']:
        source = w.evidence_path(ref['path']) if hasattr(w,'evidence_path') else (w.out/ref['path']).resolve()
        if (not source.is_relative_to(w.out.resolve())
                or hashlib.sha256(read_bytes(source)).hexdigest() != ref['sha256']):
            raise ValueError('Pinned publication evidence changed')
    if hasattr(w,'evidence_path'):
        return {**evidence, 'storage_files': [
            {**ref, 'path': w.evidence_path(ref['path']).relative_to(w.out).as_posix()} for ref in evidence['files']]}
    return evidence


def merge_coverage(parts, allowed_overlaps=(), verified_dois=None):
    """Deduplicate equal windows; sum only disjoint, contiguous journal inventories."""
    merged = []
    for journal, windows in parts.items():
        ordered = sorted(windows.items())
        previous_end = None
        has_overlap = False
        for (start, end), _ in ordered:
            for previous, _ in ordered:
                if previous >= (start,end):
                    continue
                if start <= previous[1]:
                    if (journal, previous, (start,end)) not in allowed_overlaps:
                        raise ValueError('Journal coverage windows must be disjoint and contiguous: '+journal)
                    has_overlap = True
            if previous_end is not None and date.fromisoformat(start) > date.fromisoformat(previous_end)+timedelta(days=1):
                raise ValueError('Journal coverage windows must be disjoint and contiguous: '+journal)
            previous_end = max(previous_end or end, end)
        rows = [c for _, (c, _) in ordered]
        dois = set().union(*(ds for _, (_, ds) in ordered))
        merged.append({'journal': journal, 'candidate_count': len(dois),
            'publisher_verified_inventory_count': len(verified_dois.get(journal,set())) if has_overlap and verified_dois is not None else sum(c['publisher_verified_inventory_count'] for c in rows),
            'candidate_inventory_complete': all(c['candidate_inventory_complete'] for c in rows),
            'metadata_reconciliation_complete': all(c['metadata_reconciliation_complete'] for c in rows),
            'windows': [{'window_start': key[0], 'window_end': key[1], **c} for key, (c, _) in ordered]})
    return merged


def author_record(row, record):
    if row['doi'] != record['doi'] or row['record_sha256'] != digest(record):
        raise ValueError('Author metadata record mismatch')
    if row['metadata_sha256'] != digest({k: v for k, v in row.items()
            if k not in {'attempts', 'metadata_sha256'}}):
        raise ValueError('Author metadata hash mismatch')
    authors = row['authors']
    if not isinstance(authors, list) or any(not isinstance(a, str) or not a.strip()
            or a.casefold().strip() in {'anonymous', 'unknown', 'author', 'authors', 'et al.', 'et al'} for a in authors):
        raise ValueError('Invalid or placeholder author')
    if row['status'] == 'available':
        if not authors or not row.get('basis') or not row.get('retrieved_at') or urlparse(row.get('source_url', '')).scheme != 'https':
            raise ValueError('Author list lacks source evidence')
    elif row['status'] not in {'unresolved', 'not_started_rate_limit'} or authors:
        raise ValueError('Invalid author metadata status')
    return row



def build_snapshot(out, notes=None, *, _superseded_dois=(), _editorial_history=None):
    w = publication_workflow(out)
    legacy = w.out == (ROOT/'reports/2026-09').resolve()
    if w.active():
        raise ValueError('Finish the active assessment before publishing')
    waiting = awaiting_aps_publication(w)
    status = w.status()
    if status['not_assessed'] > len(waiting) or any(d['category'] == 'review' for d in w.assessments()):
        raise ValueError('Selected run must finish classification before publishing')
    closed = {e['data']['batch_id'] for e in w.log.events if e['kind'] == 'supplement_batch_closed'}
    if any(e['data']['batch_id'] not in closed for e in w.log.events if e['kind'] == 'supplement_batch_started'):
        raise ValueError('Close supplement batch before publishing')
    if not isinstance(w, PublicationView):
        verify_original(w)
    if notes is None:
        notes = json.loads((ROOT/'config/publication-notes.json').read_text(encoding='utf-8'))
    latest = w.assessments()
    included = [d for d in latest if d['category'] in {'core', 'transferable_application'}]
    if set(notes['papers']) != {d['doi'] for d in included} - set(_superseded_dois):
        raise ValueError('Notes must match exactly the current included DOI set')
    author_data = json.loads((w.out/'author-metadata.json').read_text(encoding='utf-8'))
    withdrawn = getattr(w, 'withdrawn_dois', set())
    if author_data['candidate_sha256'] != w.input_sha or set(author_data['records']) != {d['doi'] for d in included} | withdrawn:
        raise ValueError('Author metadata must match the fixed inventory and included DOI set')
    for doi in withdrawn:
        author_record(author_data['records'][doi], w.records[doi])
    author_hash = digest(author_data)
    if not any(e['kind'] == 'author_metadata_completed' and e['data']['metadata_sha256'] == author_hash for e in getattr(w,'author_events',w.log.events)):
        raise ValueError('Author metadata lacks matching audit event')
    evidence_events = w.evidence_events if isinstance(w, PublicationView) else w.log.events
    papers = render_inclusions(w, included, notes, author_data, evidence_events, legacy,
                               _superseded_dois, _editorial_history)
    papers.sort(key=lambda p: (p['date'], p['doi']), reverse=True)
    return snapshot_artifacts(w, papers, notes, author_hash, legacy, waiting, latest)


def render_inclusions(w, included, notes, author_data, evidence_events, legacy=False,
                      _superseded_dois=(), _editorial_history=None, *, original=None):
    history = {digest(e['data']): e['data'] for e in evidence_events
               if e['kind'] in {'assessment', 'assessment_corrected'}}
    theme_ids = {c['id'] for c in notes['categories']}
    journals = {j['short']: j for j in w.config['journals']}
    papers = []
    for d in included:
        r = w.records[d['doi']]
        a = author_record(author_data['records'][d['doi']], r)
        # Only build_release supplies this set after validating an explicit overlap audit.
        if d['doi'] in _superseded_dois:
            continue
        n = notes['papers'][d['doi']]
        if n['assessment_sha256'] != digest(d):
            raise ValueError('Reading note refers to a superseded assessment: '+d['doi'])
        if d['input_sha256'] != digest({'record': r, 'material_sha256': d['material_sha256'],
                'hard_checks': d['hard_checks'], 'rule_sha256': d['rule_sha256']}):
            raise ValueError('Assessment input hash mismatch')
        evidence_kind = n.get('review_evidence_kind', 'abstract')
        if evidence_kind not in {'abstract', 'abstract_excerpt', 'online_short_comment'}:
            raise ValueError('Unknown reviewed evidence kind')
        short_review = None
        if not d['material_sha256']:
            short_review = next((e['data'] for e in reversed(evidence_events)
                if e['kind'] == 'short_comment_reviewed' and e['data']['doi'] == d['doi']), None)
            if not short_review or evidence_kind != 'online_short_comment':
                raise ValueError('Inclusion without an abstract requires a verified online short-comment review')
            validate_short_comment_review(short_review, r, d)
        elif evidence_kind == 'online_short_comment':
            raise ValueError('Do not relabel an abstract assessment as a no-abstract comment review')
        if any(d['hard_checks'][k]['status'] != 'verified'
                for k in ['identity', 'type', 'date']):
            raise ValueError('Inclusion lacks resolved evidence/checks')
        cats = n['categories']
        if not cats or len(cats) != len(set(cats)) or not set(cats) <= theme_ids or ('other' in cats and len(cats) != 1):
            raise ValueError('Invalid topic assignment')
        if not n['note_zh'].strip() or not 8 <= len(n['note_en'].split()) <= 40:
            raise ValueError('Missing or oversized one-sentence reading note')
        check = d['hard_checks']['date']
        value = check['value']
        if not w.pool['window_start'] <= value <= w.pool['window_end'] or value > date.today().isoformat():
            raise ValueError('Invalid inclusion date')
        accepted = check.get('publication_status') == 'accepted' or check.get('basis', '').startswith('publisher.accepted')
        journal = journals[r['journal']]
        from online_date import validate_online_check
        online_observation = validate_online_check(r, journal, check)
        if not set(r['issns']) & set(journal['issns']):
            raise ValueError('Whitelist ISSN mismatch')
        authority = d.get('scope_authority', 'assistant_online_short_comment_screening' if short_review else 'assistant_abstract_screening')
        authority_hash = None
        lineage = d
        scope_basis = d.get('editorial_basis', {})
        visited = set()
        while lineage and digest(lineage) not in visited:
            visited.add(digest(lineage))
            binding = w.candidate_binding(original or lineage) if isinstance(w, PublicationView) else w.input_sha
            proof = (_editorial_history or {}).get(d['doi']) if lineage is d and scope_basis else None
            verdict, inherited_basis = continued_editorial_reference(lineage, r, binding, evidence_events, proof)
            if lineage.get('user_verdict') == 'include' or lineage.get('scope_authority') == 'human user in current conversation':
                authority = 'human user in current conversation'
                authority_hash = digest(lineage)
                break
            if verdict:
                authority = verdict['authority']
                authority_hash = digest(verdict)
                scope_basis = inherited_basis
                break
            previous = history.get(lineage.get('previous_assessment_sha256'))
            if not previous or previous['category'] != d['category'] or previous['material_sha256'] != d['material_sha256']:
                break
            lineage = previous
        evidence_url = short_review['source_url'] if short_review else d['material_source']
        url = publisher_url(r, d)
        papers.append({'doi': d['doi'], 'url': url, 'title': r['title'], 'authors': a['authors'],
            'author_metadata_status': a['status'], 'author_metadata_sha256': a['metadata_sha256'],
            'author_source_url': a.get('source_url'), 'author_retrieved_at': a.get('retrieved_at'),
            'author_basis': a.get('basis'), 'journal': journal['name'],
            'journal_short': journal['short'], 'issns': r['issns'],
            'date': value, 'date_source': 'publisher.accepted' if accepted else n.get('date_source', 'published-online'),
            'date_provenance': check, 'publication_status': 'accepted' if accepted else 'published',
            'accepted_date': value if accepted else None, 'published_date': None if accepted else value,
            'article_type': d['hard_checks']['type'].get('value'),
            'type_provenance': d['hard_checks']['type'], 'categories': cats,
            'scope_class': d['category'], 'note_en': n['note_en'], 'note_zh': n['note_zh'],
            'scope_authority': authority, 'editorial_support_sha256': authority_hash,
            'assessment_sha256': digest(d), 'input_sha256': d['input_sha256'],
            'material_sha256': d['material_sha256'],
            'review_evidence_kind': evidence_kind, 'review_basis': d['review_basis'],
            'review_evidence_sha256': short_review['evidence_sha256'] if short_review else d['material_sha256'], 'rule_sha256': d['rule_sha256'],
            'featured': journal['short'] if journal['short'] in w.config['featured_journals'] else None,
            'evidence': [d['evidence_summary']], 'metadata_url': 'https://api.crossref.org/works/'+quote(d['doi'], safe=''),
            'evidence_url': evidence_url, 'source': 'Crossref and verified publisher/user evidence',
            'retrieved_by': [('Fixed September journal inventory; DOI-bound ' if legacy else 'Explicit journal inventory run; DOI-bound ')+('authorized online short-comment review' if short_review else 'explicit abstract excerpt review' if evidence_kind=='abstract_excerpt' else 'abstract review')],
            'screening_version': VERSION})
        if online_observation:
            papers[-1].update(date_source='publisher.available_online',
                             publication_version=online_observation['publication_version'])
        if scope_basis.get('scope_exception'):
            papers[-1].update(scope_exception=True, entry_kind='editorial_related_reading',
                scope_class_semantics=scope_basis['category_semantics'])
    return papers


def snapshot_artifacts(w, papers, notes, author_hash, legacy, waiting, latest):
    inventory = w
    while isinstance(inventory, PublicationView):
        inventory = inventory.sources[0]
    inventory_out = inventory.out
    coverage = json.loads((inventory_out/'coverage.json').read_text(encoding='utf-8'))
    compact_coverage = [{ 'journal': short,
        'candidate_count': c['window_inventory_count'],
        'publisher_verified_inventory_count': c['publisher_verified_inventory_count'],
        'candidate_inventory_complete': c['candidate_inventory_complete'],
        'metadata_reconciliation_complete': c['metadata_reconciliation_complete']}
        for short, c in coverage['journals'].items()]
    counts = Counter(d['category'] for d in latest)
    deferred = w.status()['deferred_unassessed'] if not waiting else 0
    candidate_count = sum(r['window_membership'] == 'in_window' for r in w.records.values())
    if sum(counts.values()) + deferred + len(waiting) != candidate_count:
        raise ValueError('Candidate accounting incomplete')
    counts.update({'deferred_unassessed': deferred, 'review': counts['review'], 'included': len(papers)})
    if waiting:
        counts['aps_accepted_awaiting_publication'] = len(waiting)
    generated_at = now()
    snapshot = {'generated_at': generated_at, 'window_start': w.pool['window_start'],
        'window_end': w.pool['window_end'],
        'window_days': (date.fromisoformat(w.pool['window_end'])-date.fromisoformat(w.pool['window_start'])).days+1,
        'release_kind': 'reviewed_september_snapshot' if legacy else 'reviewed_journal_snapshot',
        'screening_version': VERSION, 'config_sha256': digest(w.config), 'current_rule_sha256': w.rule_sha,
        'screening_log_sha256': w.log.head, 'reading_notes_sha256': digest(notes),
        'author_metadata_sha256': author_hash,
        'author_available_count': sum(p['author_metadata_status'] == 'available' for p in papers),
        'source': ('Fixed nine-journal September inventory and traced abstract, short-comment and editorial assessments'
                   if legacy else 'Explicit journal inventory and traced screening assessments'),
        'categories': notes['categories'], 'featured_journals': w.config['featured_journals'],
        'journals': [{'name': j['name'], 'short': j['short'], 'issns': j['issns']} for j in w.config['journals']],
        'coverage': compact_coverage, 'candidate_count': candidate_count,
        'screening_counts': dict(counts), 'published_count': sum(p['publication_status']=='published' for p in papers),
        'accepted_count': sum(p['publication_status']=='accepted' for p in papers),
        'candidate_inventory_complete': coverage.get('selected_journal_inventory_complete', coverage.get('nine_journal_inventory_complete', False)),
        'metadata_reconciliation_complete': coverage.get('selected_journal_reconciliation_complete', coverage.get('nine_journal_reconciliation_complete', False)),
        'limitations': (['September 2026 trial, not a current 90-day feed.',
            'Nature Communications directory pagination remains unstable; complete publisher coverage is not established.']
            if legacy else ['Fixed date-window trial, not a current 90-day feed.',
                            'Coverage flags preserve source-relative enumeration limits.'])+ [
            (f'{len(latest)} of {candidate_count} candidates assessed; {len(waiting)} APS accepted papers await publication.'
             if waiting else f'{candidate_count} fixed candidates assessed; {counts["review"]} unresolved and {deferred} unassessed.'),
            'Assistant screening from explicit abstracts/excerpts or authorized online short comments, plus explicit user scope decisions; not full-text expert review.',
            'Author names are supplemented from matched Crossref metadata or explicit official accepted-page bylines; no authors inferred.'], 'papers': papers}
    if isinstance(w, PublicationView):
        snapshot['assessment_sources'] = w.manifest
    extra_evidence = publication_evidence(w)
    if extra_evidence:
        snapshot['publication_evidence'] = extra_evidence
    audit = {k: snapshot[k] for k in ['generated_at', 'window_start', 'window_end', 'screening_version',
        'config_sha256', 'current_rule_sha256', 'screening_log_sha256', 'reading_notes_sha256',
        'author_metadata_sha256', 'author_available_count',
        'screening_counts', 'candidate_count', 'published_count', 'accepted_count',
        'candidate_inventory_complete', 'metadata_reconciliation_complete', 'limitations']}
    if isinstance(w, PublicationView):
        audit['assessment_sources'] = w.manifest
    if extra_evidence:
        audit['publication_evidence'] = extra_evidence
    audit['included_assessments'] = [{k: p[k] for k in ['doi', 'scope_class', 'publication_status',
        'assessment_sha256', 'input_sha256', 'material_sha256', 'review_evidence_kind', 'review_evidence_sha256', 'rule_sha256', 'scope_authority', 'author_metadata_status', 'author_metadata_sha256']} for p in papers]
    status = {'attempted_at': generated_at, 'ok': True, 'operation': 'publish_existing_reviewed_snapshot',
        'new_collection_performed': False, 'candidate_inventory_complete': snapshot['candidate_inventory_complete'],
        'metadata_reconciliation_complete': snapshot['metadata_reconciliation_complete'],
        'pending_material': counts['review'], 'deferred_unassessed': deferred}
    return {'papers.json': snapshot, 'screening-report.json': audit, 'status.json': status}


def selected_runs(selection):
    selected = json.loads(Path(selection).read_text(encoding='utf-8'))
    paths = selected['runs']
    if not paths or len(paths) != len(set(paths)):
        raise ValueError('Release requires distinct, explicitly selected runs')
    runs = [(ROOT/p).resolve() for p in paths]
    for path in runs:
        if not path.is_relative_to((ROOT/'reports').resolve()) or path == (ROOT/'reports').resolve():
            raise ValueError('Release run must be a directory under reports')
    if len(runs) != len(set(runs)):
        raise ValueError('Duplicate resolved run path')
    if 'publication_manifests' in selected:
        if set(selected['publication_manifests'])!=set(paths):
            raise ValueError('Publication manifest selection mismatch')
        for relative,path in zip(paths,runs):
            if hashlib.sha256((path/'publication.json').read_bytes()).hexdigest()!=selected['publication_manifests'][relative]:
                raise ValueError('Selected publication manifest changed')
    return runs


def publication_transitions(papers, audits, histories):
    """Attach only audited transitions from a previously selected inclusion."""
    included = {'core', 'transferable_application'}
    transitions = {}
    for audit in audits:
        for row in audit['records']:
            if not (row.get('publication_status_changed')
                    and row.get('previous_publication_status') == 'accepted'
                    and row.get('publication_status') == 'published'
                    and row.get('previous_category') in included
                    and row.get('category') in included and row['doi'] in papers):
                continue
            previous = histories[row['previous_run']][row['doi']]
            current = histories[audit['current_run']][row['doi']]
            if (digest(previous) != row['previous_assessment_sha256']
                    or digest(current) != row['assessment_sha256']):
                raise ValueError('Publication transition assessment binding mismatch')
            accepted = previous['hard_checks']['date']['value']
            published = current['hard_checks']['date']['value']
            if not accepted <= published:
                raise ValueError('Publication precedes accepted date')
            transitions[row['doi']] = {
                'kind': 'accepted_to_published', 'accepted_date': accepted,
                'published_date': published, 'previous_run': row['previous_run'],
                'source_run': audit['current_run'], 'audit_sha256': digest(audit),
                'previous_assessment_sha256': row['previous_assessment_sha256'],
                'assessment_sha256': row['assessment_sha256']}
    for doi, transition in transitions.items():
        paper = papers[doi]
        if paper['publication_status'] != 'published' or paper['published_date'] != transition['published_date']:
            raise ValueError('Current paper conflicts with publication transition')
        paper['accepted_date'] = transition['accepted_date']
        paper['publication_transition'] = transition
    return transitions


def collection_selection(release, runs):
    pin = json.loads(Path(release).read_text(encoding='utf8')).get('collection_selection')
    if pin is None:
        return None
    path = ROOT/'config/collection-selection.json'
    if pin != {'file': 'config/collection-selection.json', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}:
        raise ValueError('Collection selection pin mismatch')
    scope = json.loads(path.read_text(encoding='utf8'))
    names = [run.relative_to(ROOT).as_posix() for run in runs]
    if (scope['version'] != 'collection-selection-1' or not scope['authorization']
            or scope['baseline_run'] not in names or scope['backfill_run'] not in names
            or names.index(scope['baseline_run']) + 1 != names.index(scope['backfill_run'])):
        raise ValueError('Invalid collection selection baseline')
    protocol = ROOT/scope['backfill_run']/'inputs/screening-protocol.md'
    if hashlib.sha256(protocol.read_bytes()).hexdigest() != scope['protocol_sha256']:
        raise ValueError('Selection protocol mismatch')
    return scope


def verify_selection_baseline(scope, candidates, retired):
    # Evaluate at the original cutoff, before later assessments replace earlier ones.
    baseline = {doi: v for doi, v in candidates.items() if v['decision']
                and v['decision']['category'] in {'core', 'transferable_application'}}
    if digest({doi: digest(v['decision']) for doi, v in baseline.items()}) != scope['baseline_sha256']:
        raise ValueError('Historical selection assessment set changed')
    active = {doi for doi, v in baseline.items() if v['record']['journal'] not in retired}
    if set(scope['decisions']) != active or any(
            row['code'] not in {'A','B','E','X','M'} or not row['reason'].strip()
            for row in scope['decisions'].values()):
        raise ValueError('Incomplete historical selection')


def verify_reader_selection(scope, candidates, retired, *, revision=None, omitted=()):
    """Bind a display change to the exact visible assessments at its own cutoff."""
    if revision is None:
        revision = scope['reader_selection']
    previous = {
        doi: digest(v['decision']) for doi, v in candidates.items()
        if v['decision'] and v['decision']['category'] in {'core', 'transferable_application'}
        and v['record']['journal'] not in retired and doi not in omitted
        and scope['decisions'].get(doi, {}).get('code') not in {'E', 'X', 'M'}
    }
    removed = revision['removed']
    restored = revision.get('restored', {})
    additions = revision.get('inclusions', {})
    for doi, sha in restored.items():
        value = candidates.get(doi)
        if (doi not in omitted or not value or value['record']['journal'] in retired
                or scope['decisions'].get(doi, {}).get('code') in {'E', 'X', 'M'}
                or not value['decision'] or value['decision']['category'] not in {'core', 'transferable_application'}
                or sha != digest(value['decision'])):
            raise ValueError('Restoration lacks a previously hidden inclusion: '+doi)
    for doi in additions:
        value = candidates.get(doi)
        if (not value or not value['decision'] or value['decision']['category'] != 'excluded'
                or value['record']['journal'] in retired or doi in omitted or doi in scope['decisions']):
            raise ValueError('Reader inclusion requires a previously excluded candidate: '+doi)
    retained = (previous.keys() - removed.keys()) | restored.keys() | additions.keys()
    if (not revision['authorization'].strip() or digest(previous) != revision['input_sha256']
            or not removed.keys() <= previous.keys()
            or any(not reason.strip() for reason in removed.values())
            or digest(sorted(retained)) != revision['retained_sha256']):
        raise ValueError('Reader selection does not match reviewed papers')


def reader_inclusion(doi, pin, views, candidate, notes):
    """Apply a signed scope change without modifying the original inventory or evidence."""
    path = (ROOT/pin['file']).resolve()
    if not path.is_relative_to(ROOT/'reports/reviews') or path.parent.name != 'evidence':
        raise ValueError('Invalid reader inclusion path')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin['sha256']:
        raise ValueError('Reader inclusion evidence changed')
    review = json.loads(raw)
    source = views[review['source_run']]
    old, record = candidate['decision'], candidate['record']
    verdict, author, decision = review['verdict'], review['author'], review['assessment']
    if (not isinstance(source, PublicationView)
            or hashlib.sha256(source.manifest_path.read_bytes()).hexdigest() != review['publication_sha256']
            or source.records.get(doi) != record or old not in source.assessments()
            or old['doi'] != doi or old['category'] != 'excluded' or not old['material_sha256']
            or old['record_sha256'] != digest(record) or old['candidate_sha256'] != source.candidate_binding(old)
            or decision['previous_assessment_sha256'] != digest(old)
            or decision['previous_input_sha256'] != old['input_sha256']
            or decision['category'] not in {'core', 'transferable_application'}
            or not decision['reason'].strip() or not decision['assessed_at']
            or decision['editorial_basis'] != {'verdict_sha256': digest(verdict)}
            or not {'title','record_sha256','candidate_sha256'} <= verdict.keys()
            or author['status'] != 'available' or author['title'] != record['title']
            or author['issns'] != record['issns']):
        raise ValueError('Unverified reader inclusion: '+doi)
    # Scope may change, but neither the screened material nor the hard checks can.
    fields = {'category', 'reason', 'assessed_at', 'reviewer', 'editorial_basis',
              'previous_assessment_sha256', 'previous_input_sha256'}
    if {k:v for k,v in decision.items() if k not in fields} != {k:v for k,v in old.items() if k not in fields}:
        raise ValueError('Reader inclusion changed original evidence: '+doi)
    events = [{'kind':'user_editorial_verdict', 'data':verdict}]
    paper, = render_inclusions(source, [decision], notes, {'records':{doi:author}}, events, original=old)
    if paper['editorial_support_sha256'] != digest(verdict) or paper['publication_status'] != 'published':
        raise ValueError('Reader inclusion lacks a verified published article and user decision')
    return paper, decision


def build_release(runs, *, selection=None):
    if not runs or len(runs) != len({Path(p).resolve() for p in runs}):
        raise ValueError('Select distinct runs')
    if len(runs) == 1:
        return build_snapshot(runs[0])
    notes = json.loads((ROOT/'config/publication-notes.json').read_text(encoding='utf-8'))
    display = json.loads((ROOT/'config/sources.json').read_text(encoding='utf-8'))
    retired = {j['short']:j for j in selection['retired']} if selection else {}
    active = {j['short'] for j in display['journals']}
    if selection and (active & retired.keys() or set(display['featured_journals']) != active):
        raise ValueError('Active and retired journal lists disagree with Spotlight')
    papers, candidates, coverage, inputs = {}, {}, {}, []
    coverage_parts = {}
    windows = []
    from audit_carryover import load_audit
    overlap_audits, replacements, superseded, allowed_overlaps, verified_dois = [], {}, {}, set(), {}
    audit_memo, histories, views, editorial_histories = {}, {}, {}, {}
    for index, run in enumerate(runs):
        view = publication_workflow(run)
        views[view.out.relative_to(ROOT).as_posix()] = view
        histories[view.out.relative_to(ROOT).as_posix()] = {d['doi']: d for d in view.assessments()}
        audit = load_audit(view, runs[:index], _memo=audit_memo) if isinstance(view, PublicationView) else None
        if not audit:
            continue
        overlap_audits.append(audit)
        current_run = view.out.relative_to(ROOT).as_posix()
        for row in audit['records']:
            if row.get('assessment_sha256') and row['history_status']=='assessed':
                replacements[(current_run,row['doi'])] = row
                superseded.setdefault(row['previous_run'],set()).add(row['doi'])
                editorial_histories.setdefault(current_run, {})[row['doi']] = {
                    'audit': row, 'source': views[row['previous_run']],
                    'previous': editorial_histories.get(row['previous_run'], {}).get(row['doi'])}
        current_window = (audit['window_start'],audit['window_end'])
        for journal, previous in audit['previous_windows'].items():
            for start,end in previous:
                prior = (start,end)
                if start <= current_window[1] and current_window[0] <= end:
                    a,b = sorted([prior,current_window])
                    allowed_overlaps.add((journal,a,b))
    previously_included = set()
    revisions = iter(selection.get('reader_revisions', []) if selection else [])
    next_revision = next(revisions, None)
    removed = {}
    for run in runs:
        w = publication_workflow(run)
        relative = w.out.relative_to(ROOT).as_posix()
        current_window = (w.pool['window_start'], w.pool['window_end'])
        windows.append(current_window)
        latest = {d['doi']: d for d in w.assessments()}
        own = {doi for doi, d in latest.items() if d['category'] in {'core', 'transferable_application'}}
        newly_included = own - previously_included
        previously_included.update(own)
        hidden = superseded.get(relative,set())
        if not own-hidden <= set(notes['papers']):
            raise ValueError('Missing reading note for selected inclusion')
        scoped = {**notes, 'papers': {doi: notes['papers'][doi] for doi in sorted(own-hidden)}}
        part = build_snapshot(run, scoped, _superseded_dois=hidden,
                              _editorial_history=editorial_histories.get(relative))['papers.json']
        waiting = awaiting_aps_publication(w)
        for doi, record in w.records.items():
            if record['window_membership'] != 'in_window':
                continue
            value = {'record': record, 'decision': latest.get(doi)}
            if doi in waiting:
                value['aps_deferral'] = waiting[doi]
            if doi in candidates and candidates[doi] != value:
                previous = candidates[doi]
                prior_wait = previous.get('aps_deferral')
                if prior_wait:
                    current_audit = next((a for a in overlap_audits if a['current_run'] == relative), {})
                    if not any(row['doi'] == doi and row.get('previous_aps_deferral', {}).get('deferral_sha256')
                               == prior_wait['deferral_sha256'] for row in current_audit.get('records', [])):
                        raise ValueError('Missing APS deferral carryover: '+doi)
                else:
                    target = replacements.get((relative, doi))
                    if (not target or target['previous_record_sha256'] != digest(previous['record'])
                            or target['previous_assessment_sha256'] != digest(previous['decision'])
                            or target['record_sha256'] != digest(record)
                            or target['assessment_sha256'] != digest(value['decision'])):
                        raise ValueError('Conflicting candidate/assessment across runs: '+doi)
            candidates[doi] = value
            if record.get('publisher_records'):
                verified_dois.setdefault(record['journal'],set()).add(doi)
        if selection and relative == selection['baseline_run']:
            if current_window[1] != selection['cutoff']:
                raise ValueError('Selection cutoff mismatch')
            verify_selection_baseline(selection, candidates, retired)
        if selection and relative == selection['backfill_run'] and 'reader_selection' in selection:
            verify_reader_selection(selection, candidates, retired)
            removed.update(dict.fromkeys(selection['reader_selection']['removed'], selection['cutoff']))
        if next_revision and relative == next_revision['run']:
            if (current_window[1] != next_revision['cutoff'] or current_window[1] <= selection['cutoff']
                    or not next_revision['removed'] or len(next_revision['protocol_sha256']) != 64):
                raise ValueError('Invalid reader revision cutoff or evidence')
            verify_reader_selection(selection, candidates, retired, revision=next_revision, omitted=removed)
            for doi in next_revision.get('restored', {}):
                del removed[doi]
            for doi, pin in next_revision.get('inclusions', {}).items():
                paper, decision = reader_inclusion(doi, pin, views, candidates[doi], notes)
                if doi in papers or doi in previously_included:
                    raise ValueError('Duplicate reader inclusion: '+doi)
                papers[doi] = paper
                candidates[doi]['decision'] = decision
                previously_included.add(doi)
            removed.update(dict.fromkeys(next_revision['removed'], current_window[1]))
            next_revision = next(revisions, None)
        for paper in part['papers']:
            doi = paper['doi']
            if doi in papers and papers[doi] != paper:
                raise ValueError('Conflicting inclusion across runs: '+doi)
            papers[doi] = paper
        for c in part['coverage']:
            dois = {doi for doi, r in w.records.items() if r['journal'] == c['journal'] and r['window_membership'] == 'in_window'}
            previous = coverage_parts.setdefault(c['journal'], {}).get(current_window)
            if previous is not None and previous != (c, dois):
                if (c['journal'],current_window,current_window) not in allowed_overlaps:
                    raise ValueError('Conflicting journal coverage across runs: '+c['journal'])
                old_coverage, old_dois = previous
                dois |= old_dois
                observations = old_coverage.get('observations',[old_coverage]) + [c]
                c = {'journal':c['journal'],'candidate_count':len(dois),
                     'publisher_verified_inventory_count':len(verified_dois.get(c['journal'],set())),
                     'candidate_inventory_complete':all(x['candidate_inventory_complete'] for x in observations),
                     'metadata_reconciliation_complete':all(x['metadata_reconciliation_complete'] for x in observations),
                     'observations':observations}
            coverage_parts[c['journal']][current_window] = (c, dois)
        input_manifest = w.manifest_path if isinstance(w, PublicationView) else w.out/'inputs/manifest.json'
        inputs.append({'run': w.out.relative_to(ROOT).as_posix(), 'config_sha256': part['config_sha256'],
                       'window_start': current_window[0], 'window_end': current_window[1],
                       'rule_sha256': w.rule_sha, 'screening_log_sha256': w.log.head,
                       'candidate_sha256': w.input_sha, 'author_metadata_sha256': part['author_metadata_sha256'],
                       'run_manifest_sha256': hashlib.sha256(input_manifest.read_bytes()).hexdigest(),
                       **({'assessment_sources': w.manifest} if isinstance(w, PublicationView) else {}),
                       **({'publication_evidence': part['publication_evidence']} if 'publication_evidence' in part else {}),
                       'candidate_inventory_complete': part['candidate_inventory_complete'],
                       'metadata_reconciliation_complete': part['metadata_reconciliation_complete']})
    if next_revision is not None:
        raise ValueError('Missing or out-of-order reader revision run')
    window = (min(v[0] for v in windows), max(v[1] for v in windows))
    merged_coverage = merge_coverage(coverage_parts,allowed_overlaps,verified_dois)
    # Every displayed journal must span the advertised range, without an uncollected gap.
    for c in merged_coverage:
        if (min(v['window_start'] for v in c['windows']),
                max(v['window_end'] for v in c['windows'])) != (
                    window[0], selection['cutoff'] if c['journal'] in retired else window[1]):
            raise ValueError('Journal coverage does not span the release window: '+c['journal'])
    coverage = {c['journal']: c for c in merged_coverage}
    if set(notes['papers']) != set(papers):
        raise ValueError('Notes must match exactly the selected release inclusion union')
    journals = {**retired, **{j['short']: j for j in display['journals']}}
    used = {v['record']['journal'] for v in candidates.values()} | set(coverage)
    if not used <= set(journals):
        raise ValueError('Selected release journal missing from display whitelist')
    if selection and set(coverage) != set(journals):
        raise ValueError('Missing selected journal coverage')
    for p in papers.values():
        j = journals[p['journal_short']]
        if not set(p['issns']) & set(j['issns']) or p['journal'] != j['name']:
            raise ValueError('Display journal conflicts with frozen identity')
        p['featured'] = j['short'] if j['short'] in display['featured_journals'] else None
        p['retrieved_by'] = ['Explicitly selected journal inventories; DOI-bound reviewed evidence']
    transitions = publication_transitions(papers, overlap_audits, histories)
    # All frozen inputs, authors, notes and transitions have been checked above.
    # This is a display decision, never a replacement scientific assessment.
    archived = []
    if selection:
        coverage = {k:v for k,v in coverage.items() if k in active}
        for doi,p in list(papers.items()):
            code = ('retired' if p['journal_short'] in retired else
                    'E' if doi in removed else
                    selection['decisions'].get(doi, {}).get('code'))
            if code in {'retired','E','X','M'}:
                keys = ('doi','journal_short','assessment_sha256','publication_status','accepted_date',
                        'published_date','publication_transition','scope_authority','scope_class',
                        'editorial_support_sha256','entry_kind','scope_exception','article_type',
                        'review_evidence_kind','review_evidence_sha256','material_sha256')
                archived.append({'reason_code': code, **{k:p[k] for k in keys if k in p}})
                if doi in removed and removed[doi] != selection['cutoff']:
                    archived[-1]['selection_cutoff'] = removed[doi]
                del papers[doi]
        newly_included &= papers.keys()
    latest_transitions = sorted(doi for doi, value in transitions.items()
                                if value['source_run'] == relative and doi in papers)
    latest_update = {'run': relative, 'reviewed_at': w.log.events[-1]['at'],
                     'newly_included_count': len(newly_included),
                     'newly_included_dois': sorted(newly_included),
                     'accepted_to_published_count': len(latest_transitions),
                     'accepted_to_published_dois': latest_transitions}
    rows = sorted(papers.values(), key=lambda p: (p['date'], p['doi']), reverse=True)
    if selection and relative == selection['backfill_run']:
        latest_update['kind'] = 'historical_backfill'
    counts = Counter(v['decision']['category'] for v in candidates.values() if v['decision'] is not None)
    for row in archived:
        counts[row['scope_class']] -= 1
        counts['outside_selection'] += 1
    waiting = sorted(doi for doi, value in candidates.items() if 'aps_deferral' in value)
    if waiting:
        counts['aps_accepted_awaiting_publication'] = len(waiting)
        latest_update['aps_accepted_awaiting_publication_dois'] = waiting
    counts.update({'review': 0, 'deferred_unassessed': 0, 'included': len(rows)})
    generated = now()
    complete = all(i['candidate_inventory_complete'] for i in inputs)
    reconciled = all(i['metadata_reconciliation_complete'] for i in inputs)
    snapshot = {'generated_at': generated, 'window_start': window[0], 'window_end': window[1],
        'window_days': (date.fromisoformat(window[1])-date.fromisoformat(window[0])).days+1,
        'release_kind': 'reviewed_multi_run_snapshot', 'screening_version': VERSION,
        'config_sha256': digest(display), 'current_rule_sha256': None,
        'screening_log_sha256': None, 'reading_notes_sha256': digest(notes),
        'author_metadata_sha256': digest([i['author_metadata_sha256'] for i in inputs]),
        'run_inputs': inputs, 'author_available_count': sum(p['author_metadata_status']=='available' for p in rows),
        'source': 'Explicit journal inventory runs and traced screening decisions',
        'categories': notes['categories'], 'featured_journals': display['featured_journals'],
        'journals': [{k: j[k] for k in ['name','short','issns']} for j in display['journals'] if j['short'] in used],
        'coverage': list(coverage.values()), 'candidate_count': len(candidates), 'screening_counts': dict(counts),
        'published_count': sum(p['publication_status']=='published' for p in rows),
        'accepted_count': sum(p['publication_status']=='accepted' for p in rows),
        'latest_update': latest_update,
        'candidate_inventory_complete': complete, 'metadata_reconciliation_complete': reconciled,
        'limitations': ['Fixed date-window trial, not a current 90-day feed.',
            'Coverage flags preserve original source-relative enumeration limits; separately pinned supplemental evidence is retained in run_inputs.',
            'Assistant screening of authorized evidence and explicit user decisions; not full-text expert review.'],
        'papers': rows}
    if selection:
        snapshot['collection_selection'] = {'cutoff':selection['cutoff'], 'sha256':digest(selection),
            'outside_selection':dict(Counter(p['reason_code'] for p in archived))}
    if overlap_audits:
        snapshot['carryover_audits'] = [{k:a[k] for k in ['current_run','candidate_sha256',
            'previous_publications','counts','limitations']} | {'audit_sha256':digest(a)} for a in overlap_audits]
    audit = {k:v for k,v in snapshot.items() if k not in {'papers','categories','journals','coverage','featured_journals','source'}}
    if selection:
        audit['archived_assessments'] = sorted(archived, key=lambda p:p['doi'])
    audit['included_assessments'] = [{k:p[k] for k in ['doi','scope_class','publication_status',
        'assessment_sha256','input_sha256','material_sha256','review_evidence_kind','review_evidence_sha256',
        'rule_sha256','scope_authority','author_metadata_status','author_metadata_sha256']} for p in rows]
    status = {'attempted_at': generated, 'ok': True, 'operation': 'publish_existing_reviewed_snapshot',
        'new_collection_performed': False, 'candidate_inventory_complete': complete,
        'metadata_reconciliation_complete': reconciled, 'pending_material': 0, 'deferred_unassessed': 0}
    return {'papers.json': snapshot, 'screening-report.json': audit, 'status.json': status}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', default='site/data')
    parser.add_argument('--release', default='config/release.json', help='Explicit list of completed run directories')
    parser.add_argument('--check', action='store_true', help='Verify public snapshot matches the audited inputs without rewriting it')
    args = parser.parse_args()
    runs = selected_runs(ROOT/args.release)
    artifacts = build_release(runs, selection=collection_selection(ROOT/args.release, runs))
    from daily_suggestions import attach_suggestions
    artifacts = attach_suggestions(artifacts, ROOT/'config/daily-suggestions.json', ROOT,
                                   as_of=artifacts['papers.json']['window_end'])
    from review_collection import attach_reviews
    artifacts = attach_reviews(artifacts)
    target = ROOT/args.out
    if args.check:
        for name, value in artifacts.items():
            saved = json.loads((target/name).read_text(encoding='utf-8'))
            for key in ['generated_at', 'attempted_at']:
                value.pop(key, None); saved.pop(key, None)
            if value != saved:
                raise ValueError('Public artifact is stale or inconsistent: '+name)
        print('Public snapshot verified against latest decisions, notes and original inputs.')
    else:
        target.mkdir(parents=True, exist_ok=True)
        # Validation finishes before any public file is replaced.
        for name, value in artifacts.items():
            (target/name).write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf-8', newline='\n')
        print('Exported '+str(len(artifacts['papers.json']['papers']))+' reviewed papers.')

if __name__ == '__main__':
    main()
