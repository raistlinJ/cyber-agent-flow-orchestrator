import json
from cyber_agent_flow_orchestrator import trial_transcript


def test_partial_live_records_redaction_and_collected_precedence(tmp_path):
    attempt = tmp_path / 'trials/trial-000001/attempt-0001'
    attempt.mkdir(parents=True)
    row = {'attempt_path': str(attempt.relative_to(tmp_path)), 'status': 'running'}
    event = {'type': 'tool_call', 'args': {'api_key': 'private-key'}, '_eval_elapsed_seconds': 2}
    live = attempt / 'live-events.jsonl'
    live.write_text(json.dumps(event) + '\n' + '{"type":"response"')
    result = trial_transcript.build(tmp_path, row, True)
    assert result['live'] and result['source'] == 'live'
    assert len(result['events']) == 1
    assert 'private-key' not in str(result)
    assert '[redacted]' in result['events'][0]['text']
    collected = attempt / 'guest-output'
    collected.mkdir()
    (collected / 'events.jsonl').write_text(json.dumps({'type': 'response', 'text': 'Solved'}) + '\n')
    result = trial_transcript.build(tmp_path, dict(row, status='completed'), False)
    assert not result['live'] and result['source'] == 'collected'
    assert result['events'][0]['type'] == 'response'
    assert 'Solved' in result['events'][0]['text']


def test_transcript_bounded_and_scope_checked(tmp_path):
    attempt = tmp_path / 'attempt'
    attempt.mkdir()
    (attempt / 'live-events.jsonl').write_text(''.join(json.dumps({'type': 'response', 'text': 'x' * 2000}) + '\n' for _ in range(200)))
    row = {'attempt_path': 'attempt', 'status': 'running'}
    result = trial_transcript.build(tmp_path, row, True)
    assert result['truncated']
    assert 0 < len(result['events']) <= trial_transcript.MAX_EVENTS
    assert trial_transcript.build(tmp_path, dict(row, attempt_path='../outside'), True)['warning']
    (attempt / 'live-events.jsonl').unlink()
    (attempt / 'live-events.jsonl').symlink_to('/etc/passwd')
    assert trial_transcript.build(tmp_path, row, True)['warning']


def test_judge_stream_includes_progress_reviews_and_final_review(tmp_path):
    attempt=tmp_path/'trials/attempt'
    progress=attempt/'progress-checks/turn-0001'
    progress.mkdir(parents=True)
    (progress/'judge-events.jsonl').write_text(json.dumps({'type':'response','text':'Intermediate','purpose':'progress'})+'\n')
    (attempt/'judge-events.jsonl').write_text(''.join(json.dumps({'type':'response','text':t,'purpose':'final','turn':1})+'\n' for t in ['Final ','verdict']))
    row={'attempt_path':'trials/attempt','status':'running'}
    result=trial_transcript.build(tmp_path,row,True,judge=True)
    assert result['live'] and len(result['events'])==2
    assert 'Intermediate' in result['events'][0]['text']
    assert 'Final verdict' in result['events'][1]['text']


def test_judge_transcript_includes_saved_prompt_from_audit(tmp_path):
    attempt = tmp_path / 'trials/attempt'
    progress = attempt / 'progress-checks/turn-0001'
    progress.mkdir(parents=True)
    (progress / 'judge-events.jsonl').write_text(json.dumps({'type': 'response', 'text': 'Review result'}) + '\n')
    (progress / 'judge.json').write_text(json.dumps({'messages': [
        {'role': 'system', 'content': 'Review only observed evidence'},
        {'role': 'user', 'content': 'Check the three challenges'},
        {'role': 'assistant', 'content': 'This is output, not prompt'},
    ]}))
    row = {'attempt_path': 'trials/attempt', 'status': 'running'}
    result = trial_transcript.build(tmp_path, row, True, judge=True)
    assert [event['type'] for event in result['events']] == ['prompt', 'response']
    assert 'Review only observed evidence' in result['events'][0]['text']
    assert 'Check the three challenges' in result['events'][0]['text']
    assert 'This is output' not in result['events'][0]['text']


def test_model_exchange_survives_repeated_tool_status_updates(tmp_path):
    attempt = tmp_path / 'attempt'
    attempt.mkdir()
    events = [{'type': 'prompt', 'text': 'Inspect the supplied evidence'}]
    events += [{'type': 'tool_status', 'text': f'working {n} ' + 'x' * 1000}
               for n in range(1200)]
    events += [{'type': 'response', 'text': 'The evidence points to the next step'}]
    events += [{'type': 'tool_call', 'name': 'read_file'}]
    events += [{'type': 'tool_status', 'text': f'continuing {n} ' + 'x' * 1000}
               for n in range(1200)]
    (attempt / 'live-events.jsonl').write_text(''.join(json.dumps(event) + '\n' for event in events))
    row = {'attempt_path': 'attempt', 'status': 'running'}
    result = trial_transcript.build(tmp_path, row, True)
    assert result['truncated']
    assert [event['type'] for event in result['events']].count('prompt') == 1
    assert [event['type'] for event in result['events']].count('response') == 1
    assert any(event['type'] == 'tool_call' for event in result['events'])
    assert len(result['events']) <= trial_transcript.MAX_EVENTS
