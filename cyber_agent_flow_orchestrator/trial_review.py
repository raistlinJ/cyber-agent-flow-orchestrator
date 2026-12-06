"""Check selected CAF plug-ins against their current participant-side approval."""
import json
from pathlib import Path
from uuid import uuid4

import yaml
from cyber_agent_flow_eval.runner import PreparationError

from .guest_model_config import REVIEW_SCRIPT


def selected_plugins(condition):
    selected = set(condition['tools'])
    catalog = json.loads(Path(condition['catalog']).read_text())
    pins = catalog.get('_caf_reviews', {})
    plugins = []
    for tool in catalog['tools']:
        if tool.get('name') not in selected:
            continue
        # Earlier snapshots carry the resolved package path but no review pin.
        args = [tool.get('command'), *(tool.get('base_args') or tool.get('args') or [])]
        if tool['name'] in pins or any(
                '/plugins/mcp_tools/' in '/' + arg for arg in args if isinstance(arg, str)):
            plugins.append(dict(tool, _caf_review_sha256=pins.get(tool['name'])))
    return plugins


def with_review(wf, frozen_path, reset=None):
    runtime = yaml.safe_load(frozen_path.read_text())
    selections = {row['id']: selected_plugins(row) for row in runtime['conditions']}
    if not any(selections.values()):
        return reset

    def prepare(directory, trial):
        audit = reset(directory, trial) if reset else {'passed': True}
        selected = selections[trial['condition_id']]
        if not selected:
            return audit
        backend, engine = runtime['backend'], runtime['engine']
        vmid = backend['participant_vmid']
        if any(not tool.get('_caf_review_sha256') for tool in selected):
            raise PreparationError('Generated tool selection predates fingerprint review. Refresh the CAF catalog and create a new experiment.')
        unit = 'caf-eval-hook-' + uuid4().hex
        log_path = '/tmp/' + unit + '.log'
        try:
            result = wf.agent.call(vmid, 'hook', unit=unit, log_path=log_path,
                                   seconds=60, timeout=100, user=backend['user'], cwd=engine['path'],
                                   argv=[engine['python'], '-B', '-c', REVIEW_SCRIPT, 'verify', json.dumps(selected)])
            if result['exitcode']:
                raise PreparationError('A selected CAF tool failed its manifest, Docker test or approval check. Review the files in CAF and refresh the experiment.')
        finally:
            try:
                wf.agent.call(vmid, 'stop', unit=unit, timeout=30)
            finally:
                wf.agent.call(vmid, 'unlink', path=log_path)
        return dict(audit, reviewed_caf_tools={t['name']: t['_caf_review_sha256'] for t in selected})

    return prepare
