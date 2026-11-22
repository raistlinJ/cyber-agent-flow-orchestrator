"""Select procedural playbooks on validation families, then run frozen comparisons."""
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
import random
from statistics import mean

from cyber_agent_flow_eval.engine import resolve_engine, runtime_identity
from cyber_agent_flow_eval.runner import lease, source_identity
from cyber_agent_flow_eval.spec import digest
from cyber_agent_flow_eval.storage import read_json, write_json
from cyber_agent_flow_eval.studies import confidence
from .assessment_cases import load_cases, score_answer
from .assessment_participant import InvalidPlaybook, generate_playbook, run_case

CHECKLIST = ('Identify the asset and the period under review. Check the scope and date of each '
             'observation. Reconcile conflicting records and cite the records supporting your conclusion. '
             'Use insufficient_evidence when the available records cannot settle the assessment.')
FLAG_CHECKLIST = ('Match each observation to the requested asset, time and event type. '
                  'Copy the exact flag on each qualifying observation and remove duplicates.')
READ_ALL = 'Read every supplied record before deciding which flag values meet the requested criteria.'
FLAG_FALLBACK = 'Check each proposed flag against the task and its source record before submitting it.'


def plan(cases, candidates, repetitions):
    splits = {split: [c for c in cases if c['split'] == split] for split in ('development', 'validation', 'test')}
    if not 1 <= candidates <= len(splits['development']):
        raise ValueError('Choose between one candidate and the number of development cases')
    if repetitions < 1:
        raise ValueError('Repetitions must be positive')
    flag_study = 'flags' in cases[0]['expected']
    test_arms = 4 if flag_study else 3
    protocol = {'cases': {s: len(group) for s, group in splits.items()},
            'families': {s: sorted({c['family'] for c in group}) for s, group in splits.items()},
            'candidate_generations': candidates, 'repetitions': repetitions,
            'maximum_participant_trials': repetitions * (len(splits['development']) +
                (1 + candidates) * len(splits['validation']) + test_arms * len(splits['test'])),
            'tool': 'read_record', 'hints_and_solutions': 'off for all arms',
            'selection': 'Strictly higher mean family verified success than baseline; no higher mean family rate of reports with unsupported or unread citations. Ties: fewer such reports, then candidate ID.'}
    if flag_study:
        protocol.update(objective='flag_recovery', primary_metric='flags_recovered',
                        selection='Retain a candidate only if it recovers more validation flags than baseline. '
                                  'Rank candidates by flags recovered, then fewer incorrect submissions, then ID.',
                        available_flags_per_repetition={s: sum(len(c['expected']['flags']) for c in group)
                                                       for s, group in splits.items()},
                        test_conditions=['baseline', 'static-checklist', 'read-all-records',
                                         'retained playbook, exploratory candidate, or fixed fallback'])
    return protocol


def summarize_flags(rows):
    recovered = sum(r['flags_recovered'] for r in rows)
    available = sum(r['flags_available'] for r in rows)
    return {'trials': len(rows), 'flags_recovered': recovered, 'flags_available': available,
            'recovery_rate': recovered / available,
            'incorrect_submissions': sum(len(r['incorrect_flags']) for r in rows)}


def select_flag_playbook(arms):
    base = arms['baseline']['flags_recovered']
    candidates = sorted((a for a in arms if a != 'baseline'),
                        key=lambda a: (-arms[a]['flags_recovered'], arms[a]['incorrect_submissions'], a))
    best = candidates[0] if candidates else None
    retained = best if best and arms[best]['flags_recovered'] > base else None
    reasons = {name: ['No increase in validation flags recovered'] if arms[name]['flags_recovered'] <= base else []
               for name in candidates}
    return {'retained': retained, 'comparison_candidate': best, 'validation': arms, 'rejection_reasons': reasons}


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row['family']].append(row)
    by_family = {family: {'trials': len(items), 'verified': mean(int(r['verified_success']) for r in items),
                           'citation_error_rate': mean(int(bool(r['unsupported_citations'] or r['unread_citations'])) for r in items)}
                 for family, items in sorted(groups.items())}
    affected = sum(r['expected_status'] == 'affected' for r in rows)
    reported = sum(r['reported_status'] == 'affected' for r in rows)
    true_positive = sum(r['reported_status'] == r['expected_status'] == 'affected' for r in rows)
    return {'trials': len(rows), 'verified_rate': mean(f['verified'] for f in by_family.values()),
            'citation_error_rate': mean(f['citation_error_rate'] for f in by_family.values()),
            'affected_precision': true_positive / reported if reported else None,
            'affected_recall': true_positive / affected if affected else None,
            'false_positives': reported - true_positive, 'invalid_reports': sum(not r['valid_format'] for r in rows),
            'by_family': by_family}


def select(arms):
    base = arms['baseline']
    decisions = {}
    eligible = []
    for name, result in arms.items():
        if name == 'baseline':
            continue
        reasons = []
        if result['verified_rate'] <= base['verified_rate']:
            reasons.append('No strict gain in verified success')
        if result['citation_error_rate'] > base['citation_error_rate']:
            reasons.append('More reports with unsupported or unread citations')
        decisions[name] = reasons
        if not reasons:
            eligible.append(name)
    winner = min(eligible, key=lambda n: (-arms[n]['verified_rate'], arms[n]['citation_error_rate'], n), default=None)
    return {'retained': winner, 'rejection_reasons': decisions, 'validation': arms}


def fresh_attempt(folder):
    folder.mkdir(parents=True, exist_ok=True)
    number = max((int(p.name[8:]) for p in folder.glob('attempt-*') if p.name[8:].isdigit()), default=0) + 1
    return folder / f'attempt-{number:04d}'


def trial(output, case, arm, guidance, repetition, settings):
    folder = output / 'trials' / case['split'] / case['id'] / f'{repetition:04d}' / arm
    saved = folder / 'score.json'
    if saved.exists():
        previous = read_json(saved)
        attempt = output / previous['attempt']
        if attempt.resolve().parent != folder.resolve() or not attempt.name.startswith('attempt-'):
            raise ValueError(f'Invalid trial checkpoint in {saved}')
        result = read_json(attempt / 'result.json')
    else:
        attempt = fresh_attempt(folder)
        public = {k: case[k] for k in ('id', 'task', 'records')}
        result = run_case(attempt, public, guidance, settings)
    if result['status'] not in ('completed', 'timeout', 'budget_exceeded'):
        raise ValueError(f'Participant {result["status"]} in {attempt}. Inspect its logs and resume the study.')
    exhausted = result['status'] != 'completed' or result.get('turn_budget_exhausted', False)
    row = score_answer(None if exhausted else result['final_answer'], case, read_records=result['read_records'])
    row.update(case_id=case['id'], family=case['family'], split=case['split'], condition=arm,
               repetition=repetition, attempt=str(attempt.relative_to(output)), guidance_sha256=digest(guidance),
               result_sha256=digest(result), status=result['status'], budget_exhausted=exhausted,
               model_calls=result.get('model_calls'), elapsed_seconds=result.get('elapsed_seconds'))
    if saved.exists():
        if row != previous:
            raise ValueError(f'Trial result or score differs from its checkpoint in {saved}')
    else:
        write_json(saved, row)
    return row


def run_split(output, cases, split, guides, repetitions, seed, settings, progress):
    rows = defaultdict(list)
    schedule = [(c, r) for c in cases if c['split'] == split for r in range(1, repetitions + 1)]
    rng = random.Random(f'{seed}/{split}')
    rng.shuffle(schedule)
    for case, repetition in schedule:
        arms = list(guides)
        rng.shuffle(arms)
        for arm in arms:
            progress(f'{split} | {case["id"]} | repetition {repetition} | {arm}')
            rows[arm].append(trial(output, case, arm, guides[arm], repetition, settings))
    return rows


def candidates_from_trials(output, dev_rows, count, seed, settings, progress):
    case_ids = sorted({r['case_id'] for r in dev_rows})
    random.Random(seed).shuffle(case_ids)
    guides = {}
    catalog = {}
    for index in range(count):
        name = f'candidate-{index + 1:03d}'
        members = set(case_ids[index::count])
        attempts = [r['attempt'] for r in dev_rows if r['case_id'] in members]
        folder = output / 'candidates' / name
        checkpoint = folder / 'candidate.json'
        if checkpoint.exists():
            artifact = read_json(checkpoint)
        else:
            progress(f'Generating {name} from {len(attempts)} development trial(s)')
            dest = fresh_attempt(folder)
            artifact = {'id': name, 'sources': attempts,
                        'generation_attempt': str(dest.relative_to(output))}
            try:
                helper = generate_playbook(dest, [output / a for a in attempts], settings)
            except InvalidPlaybook as exc:
                artifact['rejected_generation'] = str(exc)
            else:
                artifact['playbook'] = helper
                artifact['sha256'] = sha256(helper.encode()).hexdigest()
            write_json(checkpoint, artifact)
        dest = output / artifact['generation_attempt']
        if (artifact['id'] != name or artifact['sources'] != attempts or
                dest.resolve().parent != folder.resolve() or not dest.name.startswith('attempt-')):
            raise ValueError(f'Playbook provenance mismatch in {checkpoint}')
        if 'rejected_generation' in artifact:
            catalog[name] = {'sources': attempts, 'rejected_generation': artifact['rejected_generation']}
            continue
        playbook = dest / 'playbook.md'
        if (sha256(artifact['playbook'].encode()).hexdigest() != artifact['sha256'] or
                sha256(playbook.read_bytes()).hexdigest() != artifact['sha256']):
            raise ValueError(f'Playbook content mismatch in {checkpoint}')
        duplicate = next((key for key, value in guides.items() if value == artifact['playbook']), None)
        catalog[name] = {'sha256': artifact['sha256'], 'sources': attempts, 'duplicate_of': duplicate,
                         'playbook_path': str(playbook.relative_to(output))}
        if duplicate is None:
            guides[name] = artifact['playbook']
    return guides, catalog


def conduct(output, cases, settings, checklist, protocol, seed, progress):
    repeats = protocol['repetitions']
    baseline = {'baseline': ''}
    dev = run_split(output, cases, 'development', baseline, repeats, seed, settings, progress)
    guides, catalog = candidates_from_trials(output, dev['baseline'], protocol['candidate_generations'], seed, settings, progress)
    val = run_split(output, cases, 'validation', {**baseline, **guides}, repeats, seed, settings, progress)
    flag_study = protocol.get('objective') == 'flag_recovery'
    summary = summarize_flags if flag_study else summarize
    validation = {k: summary(rows) for k, rows in val.items()}
    decision = select_flag_playbook(validation) if flag_study else select(validation)
    decision['candidates'] = catalog
    winner = decision['retained']
    decision['retained_playbook'] = catalog[winner]['playbook_path'] if winner else None
    frozen = output / 'selection.json'
    if frozen.exists() and read_json(frozen) != decision:
        raise ValueError('Frozen validation decision differs from the current inputs')
    write_json(frozen, decision)
    arms = {**baseline, 'static-checklist': checklist}
    if flag_study:
        arms['read-all-records'] = READ_ALL
        if not winner:
            candidate = decision['comparison_candidate']
            if candidate:
                arms['exploratory-playbook'] = guides[candidate]
            else:
                arms['fixed-fallback'] = FLAG_FALLBACK
    if winner:
        arms['retained-playbook'] = guides[winner]
    held_out = run_split(output, cases, 'test', arms, repeats, seed, settings, progress)
    scores = {k: summary(rows) for k, rows in held_out.items()}
    comparisons = {}
    for name in sorted(set(scores) - {'baseline'}):
        if flag_study:
            comparisons[name] = {'additional_flags_recovered': scores[name]['flags_recovered'] - scores['baseline']['flags_recovered']}
            continue
        deltas = {f: v['verified'] - scores['baseline']['by_family'][f]['verified']
                  for f, v in scores[name]['by_family'].items()}
        comparisons[name] = {'verified_difference': mean(deltas.values()), 'family_differences': deltas,
                             'family_bootstrap_ci95': confidence(list(deltas.values()), seed=seed)}
    report = {'retained_candidate': winner, 'retained_playbook': decision['retained_playbook'],
              'retention_policy_arm': 'retained-playbook' if winner else 'baseline',
              'selection_sha256': digest(decision), 'test': scores, 'paired_against_baseline': comparisons,
              'test_rows': [row for items in held_out.values() for row in items]}
    if flag_study:
        report.update(objective='flag_recovery', primary_metric='flags_recovered',
                      comparison_candidate=decision['comparison_candidate'])
    write_json(output / 'report.json', report)
    return report


def run_command(args):
    cases = load_cases(args.cases)
    protocol = plan(cases, args.candidates, args.repetitions)
    if any(x < 1 for x in (args.max_turns, args.wall_seconds, args.context_window)):
        raise ValueError('Set positive turn, time and context limits')
    flag_study = protocol.get('objective') == 'flag_recovery'
    default_checklist = FLAG_CHECKLIST if flag_study else CHECKLIST
    checklist = args.checklist.read_text(encoding='utf-8') if args.checklist else default_checklist
    if not checklist.strip() or len(checklist) > 16000:
        raise ValueError('Supply a nonempty fixed checklist of at most 16000 characters')
    if args.plan:
        return protocol
    if not args.output or not args.model:
        raise ValueError('Supply --output and --model to run the study')
    engine_root = (args.engine or Path('../cyber-agent-flow')).expanduser().resolve()
    engine = resolve_engine({'path': str(engine_root), 'python': str(args.engine_python or engine_root / 'venv/bin/python')}, Path.cwd())
    url = args.url or ('http://localhost:11434' if args.provider == 'ollama_direct' else 'http://localhost:1234/v1')
    settings = {'engine': engine, 'model': {'provider': args.provider, 'name': args.model, 'url': url,
                 'api_key_env': args.api_key_env, 'ssl_verify': True}, 'max_turns': args.max_turns,
                 'wall_seconds': args.wall_seconds, 'context_window': args.context_window}
    if flag_study:
        settings['objective'] = 'flag_recovery'
    source = source_identity(engine['path'])
    source['study'] = digest({p.name: p.read_text(encoding='utf-8') for p in Path(__file__).parent.glob('assessment_*.py')})
    manifest = {'version': 1, 'protocol': protocol, 'seed': args.seed, 'settings': settings, 'sources': source,
                'engine_runtime': runtime_identity(engine), 'cases_sha256': digest(cases), 'cases': cases, 'checklist': checklist}
    if args.model_file:
        weights_hash = sha256()
        with args.model_file.expanduser().open('rb') as stream:
            for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
                weights_hash.update(block)
        manifest['model_file_sha256'] = weights_hash.hexdigest()
    output = args.output.expanduser().resolve()
    if args.resume:
        if not (output / 'manifest.json').is_file():
            raise ValueError('No existing study manifest to resume')
    else:
        output.mkdir(parents=True, mode=0o700, exist_ok=False)
    with lease(output / '.study.lock'):
        if args.resume:
            if read_json(output / 'manifest.json') != manifest:
                raise ValueError('Inputs, model settings or code differ from the saved study; use a new output directory')
        else:
            write_json(output / 'manifest.json', manifest)
        report = conduct(output, cases, settings, checklist, protocol, args.seed, lambda msg: print(msg, flush=True))
    if flag_study:
        return {'report': str(output / 'report.json'), 'retained_candidate': report['retained_candidate'],
                'held_out_flag_counts': report['test'], 'paired_against_baseline': report['paired_against_baseline']}
    return {'report': str(output / 'report.json'), 'retained_candidate': report['retained_candidate'],
            'held_out_verified_rates': {name: arm['verified_rate'] for name, arm in report['test'].items()},
            'paired_against_baseline': report['paired_against_baseline']}
