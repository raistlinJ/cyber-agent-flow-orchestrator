"""Bounded transcript views from owner-scoped host files; never poll guests."""
import json
import math
from cyber_agent_flow_eval import reporting
from .diagnostics import clean

TAIL_BYTES = 2 * 1024 * 1024
HEAD_BYTES = 64 * 1024
MAX_EVENTS = 80
MAX_JUDGE_AUDIT_BYTES = 512 * 1024
PRIORITY_EVENTS = frozenset(('prompt', 'response', 'reasoning'))
MAX_PRIORITY_EVENTS = 40


def select_events(events):
    """Keep model exchanges visible even when tool status updates flood the log."""
    priority = [index for index, event in enumerate(events)
                if event['type'] in PRIORITY_EVENTS][-MAX_PRIORITY_EVENTS:]
    statuses = [index for index, event in enumerate(events)
                if event['type'] == 'status'][-4:]
    tool_statuses = [index for index, event in enumerate(events)
                     if event['type'] == 'tool_status'][-2:]
    selected = set(priority + statuses + tool_statuses)
    for index in range(len(events) - 1, -1, -1):
        if len(selected) >= MAX_EVENTS:
            break
        if events[index]['type'] not in ('tool_status', 'context_usage'):
            selected.add(index)
    return [events[index] for index in sorted(selected)]


def build(evaluation, row, active, *, judge=False):
    result = {'events': [], 'live': bool(active and row['status'] == 'running'),
              'truncated': False, 'bytes': 0}
    try:
        attempt = reporting.within(evaluation, evaluation / row['attempt_path'])
        if judge:
            paths = sorted(attempt.glob('progress-checks/turn-*/judge-events.jsonl'))[-8:]
            paths.append(attempt/'judge-events.jsonl')
        else:
            final = reporting.within(evaluation, attempt / 'guest-output/events.jsonl')
            paths = [final if final.is_file() else attempt / 'live-events.jsonl']
        for path in paths:
            if judge:
                prompt = read_judge_prompt(evaluation, path.with_name('judge.json'))
                if prompt:
                    result['events'].append(prompt)
            part = read_file(evaluation, path, result['live'])
            result['bytes'] += part['bytes']
            result['truncated'] |= part['truncated']
            result['events'].extend(part['events'])
            if part.get('updated_at'): result['updated_at'] = part['updated_at']
            if part.get('warning'): result['warning'] = part['warning']
        result['source'] = 'judge' if judge else 'collected' if paths[0].name=='events.jsonl' else 'live'
        result['truncated'] |= len(result['events']) > MAX_EVENTS or any(
            event['truncated'] for event in result['events'])
        result['events'] = select_events(result['events'])
    except (OSError, ValueError, KeyError):
        result['warning'] = 'Transcript unavailable; retry or inspect the run bundle.'
    return result


def read_judge_prompt(root, path):
    """Expose the saved judge input without loading unbounded audit content."""
    try:
        path = reporting.within(root, path)
        if not path.is_file() or path.stat().st_size > MAX_JUDGE_AUDIT_BYTES:
            return None
        audit = json.loads(path.read_text())
        messages = audit.get('messages', [])
        if not isinstance(messages, list):
            return None
        parts = []
        for message in messages[:2]:
            if not isinstance(message, dict) or message.get('role') not in ('system', 'user'):
                continue
            content = message.get('content')
            if isinstance(content, str):
                parts.append(message['role'].title() + ':\n' + content)
        if not parts:
            return None
        text = json.dumps({'text': '\n\n'.join(parts)}, ensure_ascii=False)
        return {'type': 'prompt', 'elapsed_seconds': None,
                'text': clean(text, 8000), 'truncated': len(text) > 8000}
    except (OSError, ValueError, TypeError, KeyError):
        return None


def read_file(root, path, active):
    result = {'events':[], 'live':bool(active), 'truncated':False, 'bytes':0}
    try:
        path = reporting.within(root, path)
        if not path.is_file(): return result
        with path.open('rb') as stream:
            stream.seek(0,2)
            size = stream.tell()
            start = max(0,size-TAIL_BYTES)
            head = b''
            if start:
                stream.seek(0)
                head = stream.read(HEAD_BYTES)
            stream.seek(start)
            content = stream.read(TAIL_BYTES)
        result.update(bytes=size,truncated=bool(start))
        lines = content.split(b'\n')[1:] if start else content.split(b'\n')
        records = []
        for line in lines:
            try: event = json.loads(line)
            except (ValueError,UnicodeDecodeError): continue
            if not isinstance(event,dict): continue
            # Join adjacent streamed fragments before rendering/redacting so
            # tokens form readable text rather than a card per chunk.
            if (records and event.get('type') in ('response','reasoning') and
                    all(event.get(k)==records[-1].get(k) for k in ('type','turn','purpose')) and
                    isinstance(event.get('text'),str) and isinstance(records[-1].get('text'),str)):
                records[-1]['text'] += event['text']
                records[-1]['at'] = event.get('at')
            else: records.append(event)
        if head:
            initial = []
            for line in head.split(b'\n')[:-1]:
                try: event = json.loads(line)
                except (ValueError,UnicodeDecodeError): continue
                if isinstance(event,dict) and event.get('type') == 'prompt':
                    initial.append(event)
            records = initial + records
        if records and records[-1].get('at'): result['updated_at'] = records[-1]['at']
        for event in records:
            elapsed = event.get('_eval_elapsed_seconds')
            elapsed = elapsed if type(elapsed) in (float,int) and math.isfinite(elapsed) else None
            fields = {k:v for k,v in event.items() if k not in ('type','_eval_elapsed_seconds')}
            text = json.dumps(fields,indent=2,ensure_ascii=False)
            result['events'].append({'type':clean(event.get('type','event'),80),
                'elapsed_seconds':elapsed,'text':clean(text,8000),'truncated':len(text)>8000})
        result['truncated'] |= len(result['events']) > MAX_EVENTS
        result['events'] = select_events(result['events'])
    except (OSError,ValueError,KeyError):
        result['warning'] = 'Transcript unavailable; retry or inspect the run bundle.'
    return result
