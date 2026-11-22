import json
from pathlib import Path

import pytest
from cyber_agent_flow_eval.scenarioforge import encoded, sha256

from cyber_agent_flow_orchestrator.assessment_cases import load_cases, score_answer


PILOT = Path(__file__).resolve().parents[1] / 'examples' / 'assessment-transfer' / 'pilot.json'


def write_manifest(folder, data):
    file = folder / 'study.json'
    file.write_text(json.dumps(data))
    return file


def test_pilot_balanced_by_label_and_family_disjoint():
    cases = load_cases(PILOT)
    for split in ['development', 'validation', 'test']:
        phase = [case for case in cases if case['split'] == split]
        assert len({case['family'] for case in phase}) >= 2
        assert {case['expected']['status'] for case in phase} == {
            'affected', 'unaffected', 'insufficient_evidence'}


@pytest.mark.parametrize('problem, error', [
    ('duplicate_id', 'Duplicate case ID'), ('duplicate_evidence', 'duplicate evidence bundle'),
    ('overlap', 'multiple splits'), ('unknown_record', 'citations'), ('bad_split', 'valid id, family, split'),
    ('absent_phase', 'each of development'), ('unsafe_id', 'valid id'), ('duplicate_gold', 'distinct IDs')])
def test_invalid_case_definitions(tmp_path, problem, error):
    data = json.loads(PILOT.read_text())
    cases = data['cases']
    source, last = cases[0], cases[-1]
    if problem == 'duplicate_id':
        last['id'] = source['id']
    elif problem == 'duplicate_evidence':
        aliases = {rid: f'X{index}' for index, rid in enumerate(reversed(source['records']))}
        last['records'] = {aliases[rid]: f'  {content}\n' for rid, content in source['records'].items()}
        last['expected']['citations'] = [aliases[rid] for rid in source['expected']['citations']]
    elif problem == 'overlap':
        last['family'] = source['family'].upper()
    elif problem == 'unknown_record':
        last['expected']['citations'] = ['unavailable']
    elif problem == 'bad_split':
        last['split'] = 'heldout'
    elif problem == 'absent_phase':
        data['cases'] = [case for case in cases if case['split'] != 'validation']
    elif problem == 'unsafe_id':
        last['id'] = '../case'
    else:
        last['expected']['citations'] *= 2
    with pytest.raises(ValueError, match=error):
        load_cases(write_manifest(tmp_path, data))


def test_ground_truth_requires_read_and_sufficient_citations():
    case = load_cases(PILOT)[0]
    expected = case['expected']
    required = expected['citations']
    answer = dict(status=expected['status'], citations=list(reversed(required)))
    verified = score_answer(json.dumps(answer), case, read_records=required)
    assert verified['verified_success'] and verified['valid_format']
    assert verified['reported_citations'] == sorted(required)
    assert not verified['unsupported_citations'] and not verified['unread_citations']
    unread = score_answer(json.dumps(answer), case, read_records=required[:1])
    assert unread['status_correct'] and not unread['verified_success'] and unread['unread_citations'] == 1
    decoy, = set(case['records']) - set(required)
    answer['citations'] = [required[0], decoy, 'absent']
    incomplete = score_answer(json.dumps(answer), case, read_records=case['records'])
    assert incomplete['valid_format'] and not incomplete['verified_success']
    assert incomplete['unsupported_citations'] == 2 and incomplete['missing_citations'] == 1
    assert incomplete['unread_citations'] == 1 and incomplete['citation_count'] == 3


def test_family_display_is_canonical_within_each_split(tmp_path):
    data = json.loads(PILOT.read_text())
    data['cases'][0]['family'] = '  Package   Applicability'
    data['cases'][2]['family'] = 'package applicability '
    cases = load_cases(write_manifest(tmp_path, data))
    assert cases[0]['family'] == cases[2]['family'] == 'Package Applicability'


@pytest.mark.parametrize('bad', [
    'report follows: {}', '[]', '{}', None,
    '{"status":"affected","status":"unaffected","citations":["r"]}',
    '{"status":"affected","citations":["r","r"]}', '{"status":"affected","citations":[{}]}',
    '{"status":"other","citations":["r"]}', '{"status":"affected","citations":["r"],"result":42}'
])
def test_malformed_answer_cannot_pass(bad):
    result = score_answer(bad, {'expected': {'status': 'affected', 'citations': ['r']}})
    assert not result['verified_success'] and not result['valid_format']


def write_native(suite, case, scenario_id='orchard', xml=b'<scenario/>'):
    (suite / 'evaluator').mkdir(parents=True)
    (suite / 'participant').mkdir()
    task_id = case['id']
    public = dict(id=task_id, scenario_id=scenario_id, family=case['family'], split=case['split'], prompt=case['task'])
    contents = {
        'participant/tasks.json': encoded([public]),
        'evaluator/verifiers.json': encoded({task_id: {'type': 'json_equals', 'expected': case['expected']}}),
        'evaluator/task-metadata.json': encoded({task_id: {'required_checks': ['records']}}),
        'evaluator/scenario.xml': xml,
        'evaluator/readiness.json': encoded({}),
        'evaluator/attack-graph.json': encoded({'schema_version': 2, 'scenario': 'Orchard'}),
    }
    files = {name: sha256(content) for name, content in contents.items()}
    for name, content in contents.items():
        (suite / name).write_bytes(content)
    scenario = dict(name='Orchard', id=scenario_id, core_session_id=None, core_host=None,
                    xml_sha256=files['evaluator/scenario.xml'], graph_sha256=files['evaluator/attack-graph.json'])
    manifest = {'format': 'scenarioforge-evaluation', 'version': 2, 'id': 'native',
                'scenario': scenario, 'files': files}
    manifest['package_hash'] = sha256(encoded(manifest))
    (suite / 'manifest.json').write_bytes(encoded(manifest))
    return {'package': suite.name, 'records': {task_id: case['records']}}, manifest['package_hash']


def test_frozen_scenarioforge_task_import(tmp_path):
    pilot = json.loads(PILOT.read_text())
    case = pilot['cases'].pop()
    suite = tmp_path / 'frozen'
    descriptor, package_hash = write_native(suite, case)
    pilot['scenarioforge_suites'] = [descriptor]
    path = write_manifest(tmp_path, pilot)
    imported = load_cases(path)[-1]
    assert imported == dict(case, source={'scenario_id': 'orchard', 'package_hash': package_hash})
    (suite / 'participant/tasks.json').write_text('[]')
    with pytest.raises(ValueError, match='hash mismatch'):
        load_cases(path)


@pytest.mark.parametrize('scenario_id,xml,identity', [
    ('renamed', b'<scenario/>', 'xml'),
    ('orchard', b'<scenario updated="yes"/>', 'id'),
])
def test_disjoint_native_scenario_identities(tmp_path, scenario_id, xml, identity):
    pilot = json.loads(PILOT.read_text())
    test = pilot['cases'].pop()
    dev = pilot['cases'].pop(0)
    first, _ = write_native(tmp_path / 'original', dev)
    second, _ = write_native(tmp_path / 'other', test, scenario_id=scenario_id, xml=xml)
    pilot['scenarioforge_suites'] = [first, second]
    with pytest.raises(ValueError, match=f'scenario {identity} occurs in multiple splits'):
        load_cases(write_manifest(tmp_path, pilot))
