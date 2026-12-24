"""Recommendation history must not duplicate papers or drift from reviewed evidence."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from daily_suggestions import attach_suggestions, digest, validate_suggestions


class SuggestionTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        self.config = json.loads((root/'config/daily-suggestions.json').read_text(encoding='utf-8'))
        # Keep this historical revision fixture independent of subsequent daily entries.
        self.config['entries'] = [e for e in self.config['entries'] if e['recommended_on'] == '2026-10-06']
        self.config['revisions'] = [e for e in self.config['revisions'] if e['recommended_on'] == '2026-10-06']
        e = self.config['entries'][0]
        self.papers = {e['doi']: {'assessment_sha256': e['assessment_sha256'],
            'title': 'Cross-order induced behaviors in contagion dynamics on higher-order networks',
            'publication_status': 'published', 'published_date': '2026-10-05',
            'input_sha256': e['input_sha256'], 'review_evidence_kind': e['review_evidence_kind'],
            'review_evidence_sha256': e['evidence_sha256']}}
        self.sources = {(e['source_run'], e['assessment_sha256']): {'publication_sha256': e['publication_sha256'],
            'decision': {'doi': e['doi'], 'category': 'core', 'input_sha256': e['input_sha256'],
                         'material_sha256': e['evidence_sha256'],
                         'hard_checks': {'date': {'status': 'verified', 'value': '2026-10-05',
                             'publication_status': 'published', 'basis': 'published-online'}}}}}

    def check(self, config=None):
        return validate_suggestions(config or self.config, self.papers, self.sources, as_of='2026-10-06')

    def test_valid_and_duplicate_history(self):
        self.assertEqual(len(self.check()), 1)
        self.assertEqual(self.check()[0]['review_evidence_kind'], 'fulltext')
        wrong = deepcopy(self.config); wrong['entries'].append(deepcopy(wrong['entries'][0]))
        with self.assertRaisesRegex(ValueError, 'once'): self.check(wrong)

    def test_pre_withdrawal_reading_requires_same_decision_in_both_publications(self):
        entry=deepcopy(self.config['entries'][0])
        decision=next(iter(self.sources.values()))['decision']
        entry['assessment_sha256']=digest(decision)
        self.papers[entry['doi']]['assessment_sha256']=digest(decision)
        with TemporaryDirectory() as directory, patch('daily_suggestions.publication_workflow') as load:
            root=Path(directory)
            path=root/entry['source_run']
            path.mkdir(parents=True)
            (path/'publication.json').write_bytes(b'{}')
            config=root/'suggestions.json'
            config.write_text(json.dumps({**self.config,'entries':[entry],'revisions':[]}))
            view=load.return_value
            view.assessments.return_value=[decision]
            prior={entry['publication_sha256']:{digest(decision)}}
            view.previous_publications=prior
            def attach():
                data={'papers.json':{'papers':[dict(p,doi=k) for k,p in self.papers.items()]},
                      'screening-report.json':{}}
                return attach_suggestions(data,config,root,as_of=entry['recommended_on'])
            self.assertEqual(attach()['papers.json']['daily_suggestions'],[entry])
            view.previous_publications={entry['publication_sha256']:set()}
            with self.assertRaisesRegex(ValueError,'Pinned recommendation'):attach()
            view.previous_publications=prior
            view.assessments.return_value=[dict(decision,category='excluded')]
            with self.assertRaisesRegex(ValueError,'Pinned recommendation'):attach()

    def test_historical_selection_keeps_original_checks_and_blocks_new_archived_picks(self):
        def selected(cutoff):
            return validate_suggestions(self.config, {}, self.sources, as_of='2026-10-06',
                                        archived=set(self.papers), cutoff=cutoff)
        self.assertEqual(selected('2026-10-06'), [])
        with self.assertRaisesRegex(ValueError, 'outside'):
            selected('2026-10-05')
        self.sources.clear()
        with self.assertRaises(ValueError):
            selected('2026-10-06')

    def test_later_archive_cutoff_is_specific_to_the_removed_doi(self):
        doi = next(iter(self.papers))
        def check(cutoffs):
            return validate_suggestions(self.config, {}, self.sources, as_of='2026-10-07',
                                        archived={doi}, cutoff='2026-10-05', archive_cutoffs=cutoffs)
        self.assertEqual(check({doi:'2026-10-07'}), [])
        with self.assertRaisesRegex(ValueError, 'outside'):
            check({'another':'2026-10-07'})

    def test_cutoff_day_replacement_requires_archived_original_and_exact_binding(self):
        prior = self.config['revisions'][-1]
        replacement = deepcopy(prior)
        new = '10.1234/replacement'
        replacement.update(doi=new, assessment_sha256='a'*64, supersedes_sha256=digest(prior))
        replacement['fulltext_review']['doi'] = new
        self.config['revisions'].append(replacement)
        source = deepcopy(next(iter(self.sources.values())))
        source['decision']['doi'] = new
        self.sources[(prior['source_run'], replacement['assessment_sha256'])] = source
        papers = {new: dict(self.papers[prior['doi']], assessment_sha256=replacement['assessment_sha256'])}

        def selected(archived, cutoff='2026-10-06'):
            return validate_suggestions(self.config, papers, self.sources, as_of='2026-10-06',
                                        archived=archived, cutoff=cutoff)

        self.assertEqual(selected(set(self.papers)), [replacement])
        with self.assertRaisesRegex(ValueError, 'archived cutoff-day'):
            selected(set())
        with self.assertRaisesRegex(ValueError, 'archived cutoff-day'):
            selected(set(self.papers), '2026-10-05')
        replacement['supersedes_sha256'] = digest(self.config['entries'][0])
        with self.assertRaisesRegex(ValueError, 'predecessor'):
            selected(set(self.papers))

    def test_accepted_unknown_and_future_publication_rejected(self):
        source = next(iter(self.sources.values()))['decision']['hard_checks']['date']
        original = deepcopy(source)
        for change in [{'publication_status': 'accepted'}, {'publication_status': None},
                       {'basis': 'publisher.accepted'}, {'status': 'unresolved'},
                       {'value': '2026-10-07'}, {'published_date': None}]:
            source.clear(); source.update(original); source.update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'formally published'):
                self.check()

    def test_current_publication_status_and_date_are_verified(self):
        paper = next(iter(self.papers.values()))
        for change in [{'publication_status': 'accepted'}, {'published_date': None},
                       {'published_date': '2026-10-07'}]:
            original = deepcopy(paper); paper.update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'published status and date'):
                self.check()
            paper.clear(); paper.update(original)

    def test_revision_must_bind_preserved_history(self):
        wrong = deepcopy(self.config)
        wrong['revisions'][0]['supersedes_sha256'] = '0'*64
        with self.assertRaisesRegex(ValueError, 'predecessor'): self.check(wrong)
        wrong = deepcopy(self.config)
        wrong['entries'][0]['question']['zh'] = 'Rewritten history'
        with self.assertRaisesRegex(ValueError, 'predecessor'): self.check(wrong)

    def test_fulltext_identity_and_private_fields_rejected(self):
        for change in [{'doi': '10.1234/wrong'}, {'title': 'Wrong paper'},
                       {'sha256': 'wrong'}, {'pages': 0}, {'reviewed_at':'2026-10-07T00:00:00+08:00'},
                       {'source_url': 'file:///private/paper.pdf'}, {'file': '.private/paper.pdf'}]:
            wrong = deepcopy(self.config)
            wrong['revisions'][0]['fulltext_review'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError): self.check(wrong)

    def test_rereading_and_screening_bindings_are_independent(self):
        wrong = deepcopy(self.config)
        wrong['revisions'][0]['evidence_sha256'] = wrong['revisions'][0]['fulltext_review']['sha256']
        with self.assertRaisesRegex(ValueError, 'assessment/evidence'): self.check(wrong)
        wrong = deepcopy(self.config)
        wrong['revisions'][0]['reading_comment']['zh'] = []
        with self.assertRaisesRegex(ValueError, 'paragraphs'): self.check(wrong)

    def test_current_evidence_change_requires_reread(self):
        self.papers[next(iter(self.papers))]['review_evidence_sha256'] = 'changed'
        with self.assertRaisesRegex(ValueError, 'evidence has changed'): self.check()

    def test_source_corruption_missing_current_and_future_dates(self):
        for change in [{'evidence_sha256': 'wrong'}, {'publication_sha256': 'wrong'},
                       {'recommended_on': '2026-10-07'}, {'abstract': 'do not export'}]:
            wrong = deepcopy(self.config); wrong['entries'][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError): self.check(wrong)
        self.papers.clear()
        with self.assertRaisesRegex(ValueError, 'public paper list'): self.check()

    def test_future_rereading_and_incomplete_translation_rejected(self):
        for change in [{'reviewed_at': '2026-10-07T00:01:00+08:00'}, {'question': {'en': 'Missing Chinese'}}]:
            wrong = deepcopy(self.config); wrong['entries'][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError): self.check(wrong)
