import json
from pathlib import Path

import pytest
from cyber_agent_flow_eval.storage import read_json, write_json
from cyber_agent_flow_orchestrator import assessment_study as study
from cyber_agent_flow_orchestrator.__main__ import main

PILOT = Path(__file__).resolve().parents[1] / 'examples/assessment-transfer/pilot.json'


@pytest.mark.parametrize('gain,expected_arm', [(True, 'candidate-001'), (False, None)])
def test_cli_freezes_selection_before_holdout_and_resumes(tmp_path, monkeypatch, gain, expected_arm):
    cases = {c['id']: c for c in study.load_cases(PILOT)}
    output = tmp_path / 'study'
    calls = []
    authors = []

    def participant(directory, case, guidance, settings):
        assert set(case) == {'id', 'task', 'records'}
        c = cases[case['id']]
        if c['split'] == 'test':
            assert read_json(output / 'selection.json')['retained'] == expected_arm
        calls.append((c['split'], guidance))
        answer = c['expected'] if guidance.startswith('Generated') and gain else {}
        result = dict(status='completed', final_answer=json.dumps(answer), read_records=list(case['records']))
        write_json(directory / 'result.json', result)
        return result

    def generate(directory, traces, settings):
        assert traces and all(path.relative_to(output).parts[:2] == ('trials', 'development') for path in traces)
        assert not (output / 'trials' / 'validation').exists()
        assert not (output / 'trials' / 'test').exists()
        authors.append(traces)
        directory.mkdir()
        helper = 'Generated candidate ' + str(len(authors))
        (directory / 'playbook.md').write_text(helper, encoding='utf-8')
        return helper

    monkeypatch.setattr(study, 'resolve_engine', lambda *args: {'path': '/mock', 'python': '/mock/python'})
    monkeypatch.setattr(study, 'source_identity', lambda *args: {'engine': 'fixture'})
    monkeypatch.setattr(study, 'runtime_identity', lambda *args: {})
    monkeypatch.setattr(study, 'generate_playbook', generate)
    monkeypatch.setattr(study, 'run_case', participant)
    args = ['assessment-study', str(PILOT), '--output', str(output), '--model', 'fixture', '--candidates', '2']
    assert main(args) == 0
    assert len(authors) == 2 and set(authors[0]).isdisjoint(authors[1])
    report = read_json(output / 'report.json')
    assert report['retained_candidate'] == expected_arm
    if expected_arm:
        assert (output / report['retained_playbook']).read_text() == 'Generated candidate 1'
    assert ('retained-playbook' in report['test']) is gain
    assert report['test']['baseline']['trials'] == 3
    assert {r['split'] for r in report['test_rows']} == {'test'}
    attempts = len(calls)
    assert main(args + ['--resume']) == 0
    assert len(calls) == attempts and len(authors) == 2
    assert main(args + ['--resume', '--seed', '10']) == 2
    row = report['test_rows'][0]
    result = output / row['attempt'] / 'result.json'
    write_json(result, dict(read_json(result), elapsed_seconds=99))
    assert main(args + ['--resume']) == 2


def test_rejected_generation_counts_once_and_produces_no_validation_arm(tmp_path, monkeypatch):
    calls = []
    def generate(directory, traces, settings):
        directory.mkdir()
        calls.append(traces)
        raise study.InvalidPlaybook('Answer-only candidate')
    monkeypatch.setattr(study, 'generate_playbook', generate)
    development = [{'case_id': 'example', 'attempt': 'trials/development/example/attempt-0001'}]
    for _ in range(2):
        guides, catalog = study.candidates_from_trials(tmp_path, development, 1, 42, {}, lambda msg: None)
        assert not guides
        assert catalog['candidate-001']['rejected_generation'] == 'Answer-only candidate'
    assert len(calls) == 1


def test_selection_blocks_unsupported_claims():
    arms = {'baseline': dict(verified_rate=0.4, citation_error_rate=0.2),
            'candidate-001': dict(verified_rate=0.6, citation_error_rate=0.3),
            'candidate-002': dict(verified_rate=0.5, citation_error_rate=0.1)}
    decision = study.select(arms)
    assert decision['retained'] == 'candidate-002'
    assert decision['rejection_reasons']['candidate-001']


def test_plan_needs_no_worker_and_budget_failures_are_scored(tmp_path, monkeypatch):
    assert main(['assessment-study', str(PILOT), '--plan']) == 0
    case = study.load_cases(PILOT)[0]
    def timeout(path, public, guide, settings):
        result = dict(status='timeout', final_answer=json.dumps(case['expected']), read_records=list(public['records']))
        write_json(path / 'result.json', result)
        return result
    monkeypatch.setattr(study, 'run_case', timeout)
    row = study.trial(tmp_path, case, 'baseline', '', 1, {})
    assert row['budget_exhausted'] and not row['verified_success']
    assert row == study.trial(tmp_path, case, 'baseline', '', 1, {})


@pytest.mark.parametrize('gain, expected_arm', [(True, 'retained-playbook'), (False, 'exploratory-playbook')])
def test_flag_study_selects_by_count_and_reports_partial_credit(tmp_path, monkeypatch, gain, expected_arm):
    fixture = PILOT.with_name('flag-recovery.json')
    keys = {c['id']: c['expected']['flags'] for c in study.load_cases(fixture)}
    output = tmp_path / 'study'

    def participant(directory, case, guidance, settings):
        assert set(case) == {'id', 'task', 'records'}
        assert settings['objective'] == 'flag_recovery'
        if 'test' in directory.relative_to(output).parts:
            decision = read_json(output / 'selection.json')
            assert bool(decision['retained']) == gain
        limit = 2 if guidance.startswith('Generated') and gain else 1
        answer = keys[case['id']][:limit] * 2
        result = dict(status='completed', final_answer='\n'.join(answer), read_records=list(case['records']))
        write_json(directory / 'result.json', result)
        return result

    def generate(directory, sources, settings):
        directory.mkdir()
        helper = 'Generated procedural guidance for reviewing dates and asset scope.'
        (directory / 'playbook.md').write_text(helper)
        return helper

    monkeypatch.setattr(study, 'resolve_engine', lambda *args: {'path': '/mock', 'python': '/mock/python'})
    monkeypatch.setattr(study, 'source_identity', lambda *args: {})
    monkeypatch.setattr(study, 'runtime_identity', lambda *args: {})
    monkeypatch.setattr(study, 'generate_playbook', generate)
    monkeypatch.setattr(study, 'run_case', participant)
    args = ['assessment-study', str(fixture), '--output', str(output), '--model', 'fixture']
    assert main(args) == 0
    report = read_json(output / 'report.json')
    assert report['primary_metric'] == 'flags_recovered'
    assert set(report['test']) == {'baseline', 'static-checklist', 'read-all-records', expected_arm}
    assert report['test']['baseline']['flags_recovered'] == 1
    assert report['test']['baseline']['flags_available'] == 4
    assert report['test'][expected_arm]['flags_recovered'] == (2 if gain else 1)
    assert report['paired_against_baseline'][expected_arm]['additional_flags_recovered'] == int(gain)
    monkeypatch.setattr(study, 'run_case', lambda *args: pytest.fail('Resume reran a case'))
    assert main([*args, '--resume']) == 0
