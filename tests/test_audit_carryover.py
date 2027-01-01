"""Synthetic daily handoff failures and explicit overlapping release tests."""
from copy import copy, deepcopy
import json
import unittest
from unittest.mock import patch
import test_run_inputs as fixtures
import audit_carryover as audit
import screen_candidates as screen
import publish_snapshot as publish
from publication_view import source_reference
from report_io import file_sha


class CarryoverTests(unittest.TestCase):
    def test_year_boundary_requires_same_day_audited_rescan(self):
        from types import SimpleNamespace
        today = '2027-01-01'
        cutoff = '2026-12-31'
        current = SimpleNamespace(pool=dict(window_start=today, window_end=today, as_of_date=today))
        prior = dict(window_start=cutoff, window_end=cutoff, as_of_date=today)
        evidence = dict(previous_windows={'J': [['2026-12-30', cutoff]]}, blockers=[])
        def joined(p=prior, a=evidence, journal='J'):
            return audit.year_boundary_rescan(current, cutoff, (p, a), journal)
        self.assertTrue(joined())
        self.assertFalse(joined(journal='K'))
        self.assertFalse(joined(dict(prior, as_of_date=cutoff)))
        self.assertFalse(joined(a=dict(evidence, blockers=['unresolved'])))
        self.assertFalse(joined(a=dict(evidence, previous_windows={})))
        self.assertFalse(audit.year_boundary_rescan(current, cutoff, None, 'J'))
        current.pool.update(window_start='2027-01-02', window_end='2027-01-02', as_of_date='2027-01-02')
        self.assertFalse(joined(dict(prior, as_of_date='2027-01-02')))

    def setUp(self):
        self.f = fixtures.RunTests(); self.f.setUp()
        self.root_patch = patch.object(audit,'ROOT',self.f.root); self.root_patch.start()

    def tearDown(self):
        self.root_patch.stop(); self.f.tearDown()

    def seal(self, path, carryover=None):
        w = screen.Workflow(path)
        value = {'version':'flat-publication-1','inventory':source_reference(w),'revisions':[],
                 'authors':{'file':'author-metadata.json',
                    'metadata_sha256':screen.digest(json.loads((path/'author-metadata.json').read_text())),
                    'audit':{'path':(path/'screening-log.jsonl').relative_to(self.f.root).as_posix(),
                             'sha256':file_sha(path/'screening-log.jsonl')}}}
        if carryover:
            value['carryover_audit'] = carryover
        self.f.write(path.relative_to(self.f.root).as_posix()+'/publication.json',value)

    def pair(self, same_doi=False):
        previous = self.f.make_run('previous','10.1/a'); self.seal(previous)
        current = self.f.make_run('current','10.1/a' if same_doi else '10.1/b',
                                  window_start='2026-09-30',window_end='2026-10-01')
        return previous,current

    def test_explicit_historical_window_repairs_gap_without_advancing_cutoff(self):
        old=self.f.make_run('previous','10.1/a');self.seal(old)
        backfill=self.f.make_run('current','10.1/b',category='excluded',
            window_start='2026-09-15',window_end='2026-09-15')
        w=screen.Workflow(backfill)
        self.assertTrue(audit.build_audit(w,[old])['blockers'])
        w.log.add('historical_backfill_requested',{'candidate_sha256':w.input_sha,
            'window':['2026-09-15','2026-09-15'],'reason':'Synthetic late discovery',
            'authorization_source':'Synthetic explicit historical repair request'})
        self.assertEqual(audit.build_audit(w,[old])['blockers'],[])
        self.bind_audit(old,backfill)
        data=publish.build_release([old,backfill])['papers.json']
        self.assertEqual(data['window_end'],'2026-09-30')
        self.assertEqual(len(data['papers']),1)

    def test_historical_request_does_not_cover_gaps_or_wrong_candidate_binding(self):
        old=self.f.make_run('previous','10.1/a');self.seal(old)
        for suffix,start,end,binding in [('wrong','2026-09-15','2026-09-15','wrong'),
                ('outside','2026-08-15','2026-08-15',None)]:
            backfill=self.f.make_run(suffix,'10.1/'+suffix,category='excluded',
                window_start=start,window_end=end)
            w=screen.Workflow(backfill)
            w.log.add('historical_backfill_requested',{'candidate_sha256':binding or w.input_sha,
                'window':[start,end],'reason':'Synthetic repair',
                'authorization_source':'Synthetic request'})
            self.assertTrue(audit.build_audit(w,[old])['blockers'])

    def bind_audit(self, previous, current):
        w = screen.Workflow(current); value = audit.build_audit(w,[previous])
        self.assertEqual(value['blockers'],[])
        (current/'evidence').mkdir()
        self.f.write('reports/current/evidence/cross-run-audit.json',value)
        w.log.add('carryover_audit_completed',{'audit_sha256':screen.digest(value)})
        self.seal(current,{'file':'evidence/cross-run-audit.json',
                           'sha256':file_sha(current/'evidence/cross-run-audit.json')})

    def test_explicit_overlap_preserves_old_inclusion_and_hashes(self):
        old,new = self.pair(); self.bind_audit(old,new)
        before = {p:p.read_bytes() for p in old.rglob('*') if p.is_file()}
        data = publish.build_release([old,new])['papers.json']
        self.assertEqual({p['doi'] for p in data['papers']},{'10.1/a','10.1/b'})
        self.assertEqual(data['candidate_count'],2)
        self.assertEqual(before,{p:p.read_bytes() for p in before})
        self.assertEqual(data['carryover_audits'][0]['counts']['newly_reviewed'],1)
        self.assertEqual(data['latest_update']['newly_included_dois'],['10.1/b'])
        self.assertEqual(data['latest_update']['reviewed_at'],screen.Workflow(new).log.events[-1]['at'])
        with patch.object(publish,'now',return_value='2099-01-01T00:00:00+00:00'):
            rebuilt=publish.build_release([old,new])['papers.json']
        self.assertEqual(rebuilt['latest_update'],data['latest_update'])

    def test_same_doi_requires_explicit_binding_and_never_duplicates(self):
        old,new = self.pair(True)
        with self.assertRaisesRegex(ValueError,'superseded assessment|Conflicting candidate'):
            publish.build_release([old,new])
        self.bind_audit(old,new)
        data = publish.build_release([old,new])['papers.json']
        self.assertEqual(len(data['papers']),1)
        self.assertEqual(data['papers'][0]['date'],'2026-09-30')
        self.assertEqual(data['candidate_count'],1)
        self.assertEqual(data['latest_update']['newly_included_count'],0)
        self.assertEqual(data['latest_update']['newly_included_dois'],[])
        saved = json.loads((new/'evidence/cross-run-audit.json').read_text())
        saved['records'][0]['previous_assessment_sha256']='forged'
        self.f.write('reports/current/evidence/cross-run-audit.json',saved)
        with self.assertRaisesRegex(ValueError,'audit file binding'):
            publish.build_release([old,new])

    def test_out_of_window_registered_only_is_not_reviewed(self):
        record={'doi':'10.1/a','title':'Synthetic','journal':'J','issns':['0000-0001'],
                'date':'2026-09-29','window_membership':'out_of_window'}
        rows,blockers=audit.compare_history({record['doi']:record},{},{},'2026-09-01','2026-10-01')
        self.assertEqual(rows[0]['history_status'],'missing_history')
        self.assertIn('no effective historical assessment',blockers[0]['reason'])
        rows,blockers=audit.compare_history({None:record},{},{},'2026-09-01','2026-10-01')
        self.assertTrue(blockers)

    def test_same_window_refresh_keeps_prior_inventory_and_new_paper(self):
        old = self.f.make_run('previous','10.1/a'); self.seal(old)
        new = self.f.make_run('current','10.1/b')
        # Rebuild only this synthetic, unsealed fixture with both current observations.
        old_w,new_w=screen.Workflow(old),screen.Workflow(new)
        previous_record=old_w.records['10.1/a']
        original_decision=new_w.assessments()[0]
        pool=json.loads((new/'candidates.json').read_text())
        pool['records'].append(previous_record)
        self.f.write('reports/current/candidates.json',pool)
        coverage=json.loads((new/'coverage.json').read_text())
        coverage['journals']['J'].update(window_inventory_count=2,publisher_verified_inventory_count=2)
        self.f.write('reports/current/coverage.json',coverage)
        (new/'screening-log.jsonl').unlink()
        new_w=screen.Workflow(new);new_w.init()
        for decision in [original_decision,old_w.assessments()[0]]:
            new_w.log.add('paper_started',{'doi':decision['doi']});new_w.log.add('assessment',decision)
        metadata=json.loads((new/'author-metadata.json').read_text())
        metadata['candidate_sha256']=new_w.input_sha
        metadata['records']['10.1/a']=json.loads((old/'author-metadata.json').read_text())['records']['10.1/a']
        self.f.write('reports/current/author-metadata.json',metadata)
        new_w.log.add('author_metadata_completed',{'metadata_sha256':screen.digest(metadata)})
        self.bind_audit(old,new)
        data=publish.build_release([old,new])['papers.json']
        self.assertEqual({p['doi'] for p in data['papers']},{'10.1/a','10.1/b'})
        self.assertEqual(data['coverage'][0]['candidate_count'],2)
        self.assertEqual(len(data['coverage'][0]['windows'][0]['observations']),2)

    def test_missing_previously_published_overlap_record_blocks_refresh(self):
        old=self.f.make_run('previous','10.1/a');self.seal(old)
        new=self.f.make_run('current','10.1/b')
        result=audit.build_audit(screen.Workflow(new),[old])
        self.assertTrue(any('absent from current full inventory' in b['reason'] for b in result['blockers']))

    def test_category_change_is_not_a_metadata_update(self):
        old,new = self.pair(True)
        w=screen.Workflow(new)
        w.log.add('assessment_corrected',{**w.assessments()[0],'category':'excluded'})
        result=audit.build_audit(screen.Workflow(new),[old])
        self.assertTrue(any('category change' in b['reason'] for b in result['blockers']))

    def explicit_exclusion(self, old, new):
        previous,w=screen.Workflow(old),screen.Workflow(new)
        d={**w.assessments()[0],'category':'excluded'}
        w.log.add('assessment_corrected',d)
        prior=previous.assessments()[0];doi=d['doi']
        verdict={'doi':doi,'title':w.records[doi]['title'],
                 'record_sha256':screen.digest(w.records[doi]),'candidate_sha256':w.input_sha,
                 'previous_run':old.relative_to(self.f.root).as_posix(),
                 'previous_assessment_sha256':screen.digest(prior),'previous_input_sha256':prior['input_sha256'],
                 'verdict':'exclude','authority':'human user in current conversation',
                 'statement_kind':'explicit_individual_verdict','user_statement':'Exclude this paper'}
        w.log.add('user_editorial_verdict',verdict)
        revision={**{k:verdict[k] for k in ['doi','record_sha256','candidate_sha256','previous_run',
                    'previous_assessment_sha256','previous_input_sha256']},
                  'version':'cross-run-editorial-revision-1',
                  'previous_record_sha256':screen.digest(previous.records[doi]),
                  'current_run':new.relative_to(self.f.root).as_posix(),
                  'assessment_sha256':screen.digest(d),'input_sha256':d['input_sha256'],
                  'verdict_sha256':screen.digest(verdict),'user_verdict':verdict}
        relative='reports/reviews/exclusion/evidence/revision.json'
        (self.f.root/relative).parent.mkdir(parents=True)
        self.f.write(relative,revision)
        w.log.add('carryover_editorial_revision_selected',{'path':relative,'sha256':file_sha(self.f.root/relative)})
        # Author metadata belongs to the current inclusion set, now empty.
        metadata=json.loads((new/'author-metadata.json').read_text())
        metadata['records']={}
        self.f.write('reports/current/author-metadata.json',metadata)
        w.log.add('author_metadata_completed',{'metadata_sha256':screen.digest(metadata)})
        return self.f.root/relative

    def test_explicit_cross_run_exclusion_preserves_sealed_history(self):
        old,new=self.pair(True)
        before={p:p.read_bytes() for p in old.rglob('*') if p.is_file()}
        self.explicit_exclusion(old,new)
        self.bind_audit(old,new)
        self.f.write('config/publication-notes.json',{'categories':[], 'papers':{}})
        data=publish.build_release([old,new])['papers.json']
        self.assertEqual(data['papers'],[])
        self.assertEqual(data['screening_counts']['excluded'],1)
        self.assertEqual(before,{p:p.read_bytes() for p in before})
        saved=json.loads((new/'evidence/cross-run-audit.json').read_text())
        self.assertIn('editorial_revision',saved['records'][0])

    def test_cross_run_revision_rejects_changed_file_and_wrong_verdict_identity(self):
        old,new=self.pair(True)
        path=self.explicit_exclusion(old,new)
        value=json.loads(path.read_text());value['user_verdict']['title']='Wrong title'
        self.f.write(path.relative_to(self.f.root).as_posix(),value)
        with self.assertRaisesRegex(ValueError,'file binding mismatch'):
            audit.build_audit(screen.Workflow(new),[old])
        # Even repinning altered bytes cannot manufacture a matching human event.
        w=screen.Workflow(new)
        w.log.events[-2]['data']['sha256']=file_sha(path)
        with self.assertRaisesRegex(ValueError,'explicit bound user verdict'):
            audit.build_audit(w,[old])

    def test_accepted_transition_is_traced_without_reclassifying(self):
        record={'doi':'10.1/a','title':'Synthetic','journal':'J','issns':['0000-0001'],
                'date':'2026-09-30','window_membership':'in_window'}
        old={'category':'core','input_sha256':'old','hard_checks':{'date':{'basis':'publisher.accepted'}}}
        new={**old,'input_sha256':'new','hard_checks':{'date':{'publication_status':'published'}}}
        rows,blockers=audit.compare_history({'10.1/a':record},{'10.1/a':new},
            {'10.1/a':{'run':'reports/old','record':record,'decision':old}},'2026-09-01','2026-10-01')
        self.assertFalse(blockers)
        self.assertTrue(rows[0]['publication_status_changed'])
        self.assertEqual(rows[0]['previous_assessment_sha256'],screen.digest(old))

    def test_delegated_revision_requires_scoped_authorization_and_abstract(self):
        old,new=self.pair(True)
        path=self.explicit_exclusion(old,new)
        w=screen.Workflow(new)
        decision={**w.assessments()[0],'abstract_sha256':'reviewed-abstract'}
        w.log.add('assessment_corrected',decision)
        authorization={'authority':'human user in current conversation',
            'statement_kind':'explicit_delegation_to_primary_agent',
            'user_statement':'Decide this paper yourself; ask only if unresolved',
            'scope':[decision['doi']]}
        w.log.add('user_delegated_adjudication',authorization)
        value=json.loads(path.read_text())
        value.update(version='cross-run-delegated-revision-1',
            assessment_sha256=screen.digest(decision),
            authorization_sha256=screen.digest(authorization))
        value.pop('user_verdict');value.pop('verdict_sha256')
        review={k:value[k] for k in ['doi','record_sha256','candidate_sha256',
            'assessment_sha256','input_sha256','authorization_sha256']}
        review.update(title=w.records[decision['doi']]['title'],category='excluded',
            material_sha256=decision['material_sha256'],rule_sha256=decision['rule_sha256'],
            reviewer='Actual primary reviewer',reason='Actual abstract establishes non-network scope')
        w.log.add('delegated_scientific_decision',review)
        value['delegated_decision_sha256']=screen.digest(review)
        self.f.write(path.relative_to(self.f.root).as_posix(),value)
        w.log.add('carryover_editorial_revision_selected',{
            'path':path.relative_to(self.f.root).as_posix(),'sha256':file_sha(path)})
        # Exercise the new revision alone; retain the earlier historical fixture event.
        w.log.events=[e for e in w.log.events if e['kind']!='carryover_editorial_revision_selected']+[w.log.events[-1]]
        history={decision['doi']:{'run':old.relative_to(self.f.root).as_posix(),
            'record':screen.Workflow(old).records[decision['doi']],
            'decision':screen.Workflow(old).assessments()[0]}}
        self.assertIn(decision['doi'],audit.editorial_revisions(w,history))
        for change in ['scope','statement_kind','material']:
            with self.subTest(change=change):
                altered=copy(w);altered.log=copy(w.log)
                altered.log.events=deepcopy(w.log.events)
                if change=='material':
                    event=next(e for e in altered.log.events if e['kind']=='delegated_scientific_decision')
                    event['data']['material_sha256']='wrong-material'
                else:
                    event=next(e for e in altered.log.events if e['kind']=='user_delegated_adjudication')
                    event['data'][change]=[] if change=='scope' else 'implicit_permission'
                with self.assertRaisesRegex(ValueError,'scoped user authorization'):
                    audit.editorial_revisions(altered,history)

    def test_gap_or_missing_overlap_does_not_become_complete(self):
        old,new = self.pair()
        w=screen.Workflow(new)
        w.pool=deepcopy(w.pool);w.pool['window_start']='2026-10-01'
        result=audit.build_audit(w,[old])
        self.assertTrue(any('previous cutoff' in b['reason'] for b in result['blockers']))

    def transition_fixture(self, previous_category='core'):
        old={'doi':'10.1/a','category':previous_category,
             'hard_checks':{'date':{'value':'2026-09-02','publication_status':'accepted'}}}
        new={'doi':'10.1/a','category':previous_category,
             'hard_checks':{'date':{'value':'2026-09-30','publication_status':'published'}}}
        histories={'reports/old':{'10.1/a':old},'reports/new':{'10.1/a':new}}
        row={'doi':'10.1/a','publication_status_changed':True,
             'previous_publication_status':'accepted','publication_status':'published',
             'previous_category':previous_category,'category':previous_category,
             'previous_run':'reports/old','previous_assessment_sha256':screen.digest(old),
             'assessment_sha256':screen.digest(new)}
        audits=[{'current_run':'reports/new','records':[row]}]
        papers={'10.1/a':{'publication_status':'published','published_date':'2026-09-30'}}
        return papers,audits,histories

    def test_transition_keeps_original_dates_and_bound_history(self):
        papers,audits,histories=self.transition_fixture()
        transitions=publish.publication_transitions(papers,audits,histories)
        self.assertEqual(papers['10.1/a']['accepted_date'],'2026-09-02')
        self.assertEqual(transitions['10.1/a']['audit_sha256'],screen.digest(audits[0]))
        self.assertEqual(len(papers),1)
        with self.assertRaisesRegex(ValueError,'binding mismatch'):
            histories['reports/old']['10.1/a']['hard_checks']['date']['value']='2026-09-01'
            publish.publication_transitions(papers,audits,histories)

    def test_excluded_transitions_and_unlisted_dois_get_no_badge(self):
        papers,audits,histories=self.transition_fixture('excluded')
        self.assertEqual(publish.publication_transitions(papers,audits,histories),{})
        self.assertNotIn('publication_transition',papers['10.1/a'])
        papers,audits,histories=self.transition_fixture()
        self.assertEqual(publish.publication_transitions({},audits,histories),{})

    def test_invalid_transition_chronology_is_rejected(self):
        papers,audits,histories=self.transition_fixture()
        histories['reports/old']['10.1/a']['hard_checks']['date']['value']='2026-10-01'
        audits[0]['records'][0]['previous_assessment_sha256']=screen.digest(histories['reports/old']['10.1/a'])
        with self.assertRaisesRegex(ValueError,'precedes accepted'):
            publish.publication_transitions(papers,audits,histories)


if __name__=='__main__':
    unittest.main()
