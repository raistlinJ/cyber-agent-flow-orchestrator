"""Saved ScenarioForge XML experiments using the existing host workflow."""
from copy import deepcopy
from pathlib import Path
import hashlib
import ipaddress
import json
import re
import shutil

import yaml
from cyber_agent_flow_eval import integration as ev, reporting
from cyber_agent_flow_eval.proxmox import authorized_operations
from .auth import private_file
from .config import load
from .diagnostics import clean
from .samples import SampleBusy, SampleCancelled, SampleRequestError, now, submission_lock
from .workspaces import Workspace, private_directory, workflow_vmids



def progressive_hint_settings(execution, enabled):
    if type(enabled) is not bool:
        raise SampleRequestError('provide_progressive_hints must be a boolean')
    if enabled:
        try:
            from cyber_agent_flow_eval.hints import POLICY
        except ImportError:
            raise SampleRequestError('Progressive hints require an updated cyber-agent-flow-eval installation on the orchestrator host. Update the evaluator and restart the orchestrator, or turn off Provide progressive hints.') from None
        execution['provide_progressive_hints'] = True
    else:
        # Omission is the default-off contract, including with older evaluators.
        execution.pop('provide_progressive_hints', None)


def guest(backend):
    agent = ev.GuestAgent(backend)
    agent.script = Path(__file__).with_name('scenario_guest.py').read_text()
    return agent


def networks(text, required=False):
    if not isinstance(text, str) or len(text) > 4096:
        raise SampleRequestError('Enter IP addresses or CIDR networks separated by commas')
    parts = [value.strip() for value in text.split(',') if value.strip()]
    if len(parts) > 64 or (required and not parts):
        raise SampleRequestError('Supply at least one allowed target network (up to 64)')
    try:
        return list(dict.fromkeys(str(ipaddress.ip_network(value, strict=False)) for value in parts))
    except ValueError:
        raise SampleRequestError('Targets must be IP addresses or CIDR networks') from None


EVALUATION_LIMITS = dict(repetitions=(1, 100), max_turns=(1, 1000), wall_seconds=(0, 86400),
                         tool_timeout=(0, 3600), context_window=(1, 1000000), hint_stalled_turns=(1, 1000),
                         max_tries_before_solution=(1, 1000), final_answer_turns=(0, 2))


def evaluation_settings(value):
    optional = {'hint_stalled_turns', 'max_tries_before_solution', 'final_answer_turns'}
    if not isinstance(value, dict) or set(value) - set(EVALUATION_LIMITS) or set(EVALUATION_LIMITS) - optional - set(value):
        raise SampleRequestError('Supply repetitions, max_turns, wall_seconds, tool_timeout and context_window')
    for name, (minimum, maximum) in EVALUATION_LIMITS.items():
        if name not in value:
            continue
        if type(value[name]) is not int or not minimum <= value[name] <= maximum:
            raise SampleRequestError(f'{name} must be an integer from {minimum} to {maximum}')
    if value.get('final_answer_turns', 0) >= value['max_turns']:
        raise SampleRequestError('Reserve fewer final-answer turns than maximum agent turns')
    return dict(value, hint_stalled_turns=value.get('hint_stalled_turns', 2))


class ScenarioExperiments:
    def __init__(self, cfg, runtime, root, samples):
        self.cfg, self.runtime, self.root, self.samples = cfg, runtime, root, samples

    def settings(self):
        sf = self.cfg['scenarioforge']
        repo = sf.get('repo', self.cfg.get('monitoring', {}).get('scenarioforge_path', '/opt/scenarioforge'))
        roots = self.cfg.get('monitoring', {}).get('scenarioforge_xml_roots') or [
            repo + '/uploads', repo + '/outputs', '/tmp/scenarioforge-eval-out/webui-xml']
        if sf.get('xml') and sf['xml'] not in roots:
            roots = [*roots, sf['xml']]
        return repo, roots

    def catalogue(self, access, query=''):
        if not isinstance(query, str) or len(query) > 160:
            raise SampleRequestError('Search text must be at most 160 characters')
        workspace = Workspace(self.root, access.username)
        vmid = workspace.roles()['scenarioforge']
        if vmid is None:
            raise SampleRequestError('Select and save a ScenarioForge VM on Lab setup first')
        access.require_vm(vmid)
        repo, roots = self.settings()
        with authorized_operations(access.qm):
            result = guest(self.runtime['backend']).call(vmid, 'list', roots=roots, query=query, timeout=30)
        access.current()
        for item in result['items']:
            token = Path(item['path']).parent.name.removeprefix('caf-upload-')
            if re.fullmatch('[0-9a-f]{32}', token):
                metadata = workspace.path / 'uploads' / token / 'metadata.json'
                if metadata.is_file() and not metadata.is_symlink():
                    saved = ev.read_json(metadata)
                    if saved['path'] == item['path']:
                        item['upload'] = saved
        path = workspace.path / 'scenario-catalogue.json'
        private_file(path, json.dumps(dict(result, vmid=vmid, repo=repo, roots=roots)).encode(), replace=path.exists())
        return dict(result, vmid=vmid)


    def tasks(self, access, selection_id, progress=lambda step, message, **details: None):
        import hashlib
        if not isinstance(selection_id, str) or not re.fullmatch('[0-9a-f]{64}', selection_id):
            raise SampleRequestError('Choose a listed scenario first')
        workspace = Workspace(self.root, access.username)
        vmid = workspace.roles()['scenarioforge']
        access.require_vm(vmid)
        try:
            catalogue = ev.read_json(workspace.path / 'scenario-catalogue.json')
        except FileNotFoundError:
            raise SampleRequestError('Load scenarios from the VM first') from None
        if catalogue['vmid'] != vmid:
            raise SampleRequestError('ScenarioForge VM changed; reload its scenarios')
        item = next((row for row in catalogue['items'] if row['id'] == selection_id), None)
        if not item:
            raise SampleRequestError('Reload the scenario list')
        progress(1, 'Validated the selected ScenarioForge XML', percent=8,
                 source_bytes=item.get('bytes'))
        content, identity = '', None
        with authorized_operations(access.qm):
            remote = guest(self.runtime['backend'])
            progress(2, 'Reading the saved Flow and building its task draft on ScenarioForge',
                     percent=15, received_bytes=0, total_bytes=None,
                     source_bytes=item.get('bytes'))
            for _ in range(25):
                result = remote.call(vmid, 'tasks', roots=catalogue['roots'], path=item['path'],
                                     selection_id=selection_id, repo=catalogue['repo'], offset=len(content), timeout=70)
                if not isinstance(result.get('chunk'), str) or not 0 <= result.get('total', -1) <= 96 * 1024:
                    raise SampleRequestError('Invalid scenario task response')
                if identity is not None and identity != result['sha256']:
                    raise SampleRequestError('Scenario tasks changed while loading')
                identity = result['sha256']
                content += result['chunk']
                total = result['total']
                transferred = len(content.encode())
                transfer_percent = 80 if total == 0 else min(80, 20 + int(60 * transferred / total))
                progress(3, 'Transferring task draft from ScenarioForge', percent=transfer_percent,
                         received_bytes=transferred, total_bytes=total,
                         source_bytes=item.get('bytes'))
                if len(content) == result['total']:
                    break
            else:
                raise SampleRequestError('Scenario task response is incomplete')
        if hashlib.sha256(content.encode()).hexdigest() != identity:
            raise SampleRequestError('Scenario task checksum mismatch')
        progress(4, 'Transfer complete; checksum verified and task JSON decoded', percent=90,
                 received_bytes=len(content.encode()), total_bytes=len(content.encode()),
                 source_bytes=item.get('bytes'), checksum_verified=True)
        access.current()
        details = json.loads(content)
        # Accept the prior guest format while an already-running orchestrator
        # process finishes an in-flight request during upgrades.
        if not isinstance(details, dict):
            details = {'tasks': details, 'suggested_tasks': [], 'context': {}}
        tasks = details.get('tasks')
        suggested = details.get('suggested_tasks', [])
        context = details.get('context', {})
        if tasks is not None:
            from .evaluation_tasks import validate_tasks
            tasks = validate_tasks(tasks)
        if suggested:
            from .evaluation_tasks import validate_tasks
            suggested = validate_tasks(suggested)
        elif not isinstance(suggested, list):
            raise SampleRequestError('Invalid suggested scenario tasks')
        if not isinstance(context, dict):
            raise SampleRequestError('Invalid scenario task context')
        progress(5, 'Task draft validated and ready to review', percent=100,
                 received_bytes=len(content.encode()), total_bytes=len(content.encode()),
                 source_bytes=item.get('bytes'), checksum_verified=True,
                 task_count=len(tasks if tasks is not None else suggested))
        return dict(selection_id=selection_id, tasks=tasks,
                    suggested_tasks=suggested, context=context,
                    source='scenario' if tasks is not None else ('scenario-derived' if suggested else 'scenario-default'))

    def recommend_resources(self, access, selection_id, judge, max_tools, max_guidance):
        """Select from a frozen participant catalog using public scenario tasks."""
        if not isinstance(selection_id, str) or not re.fullmatch('[0-9a-f]{64}', selection_id):
            raise SampleRequestError('Choose a listed ScenarioForge scenario')
        workspace = Workspace(self.root, access.username)
        vmid = workspace.roles()['participant']
        access.require_vm(vmid)
        from .experiment_controls import participant_catalogue, participant_guidance_assets
        catalog = participant_catalogue(workspace, vmid).get('participant-vm')
        assets = participant_guidance_assets(workspace, vmid, include_content=True)
        if not catalog:
            raise SampleRequestError('Reload CAF tools and guidance from the participant first')
        details = self.tasks(access, selection_id)
        tasks = details.get('tasks') or details.get('suggested_tasks') or []
        if not tasks:
            raise SampleRequestError('The selected scenario has no reviewed task briefing')
        def public_text(value):
            return re.sub(r'FLAG\{[^}]{0,200}\}', '[flag redacted]', str(value or ''))[:4000]
        brief = {'name': public_text(details.get('context', {}).get('scenario') or selection_id[:16]),
                 'tasks': [{'prompt': public_text(task.get('prompt')),
                            'requirements': [public_text(c.get('requirement') or c.get('description'))
                                             for c in (task.get('rubric') or {}).get('criteria', [])[:16]]}
                           for task in tasks[:16]]}
        guidance = [dict(id=asset_id, name=item.get('name', ''), kind=item.get('kind', ''),
                         description=item.get('description', ''), excerpt=public_text(item.get('content', ''))[:900])
                    for asset_id, item in assets.items()]
        config = self.judge_settings(judge, access, persist=True)
        from cyber_agent_flow_eval.resource_selection import select_resources
        try:
            selected = select_resources(config, brief, catalog['definitions'], guidance,
                                        max_tools=max_tools, max_guidance=max_guidance)
        except ValueError as exc:
            raise SampleRequestError(str(exc)) from None
        access.current()
        return dict(selected, scenario_id=selection_id)

    def references(self, access, selection_id, kind):
        import hashlib
        import gzip
        import base64
        if not isinstance(selection_id, str) or not re.fullmatch('[0-9a-f]{64}', selection_id):
            raise SampleRequestError('Choose a listed scenario first')
        if kind not in ('attack-graph', 'participant-guide', 'facilitator-guide'):
            raise SampleRequestError('Choose an attack graph or guide')
        workspace = Workspace(self.root, access.username)
        vmid = workspace.roles()['scenarioforge']
        access.require_vm(vmid)
        try:
            catalogue = ev.read_json(workspace.path / 'scenario-catalogue.json')
        except FileNotFoundError:
            raise SampleRequestError('Load scenarios from the VM first') from None
        if catalogue['vmid'] != vmid:
            raise SampleRequestError('ScenarioForge VM changed; reload its scenarios')
        item = next((row for row in catalogue['items'] if row['id'] == selection_id), None)
        if not item:
            raise SampleRequestError('Reload the scenario list')
        content, identity = '', None
        with authorized_operations(access.qm):
            remote = guest(self.runtime['backend'])
            for _ in range(24):
                result = remote.call(vmid, 'references', roots=catalogue['roots'], path=item['path'],
                    selection_id=selection_id, repo=catalogue['repo'],
                    python=self.cfg['scenarioforge'].get('python', catalogue['repo']+'/.venv/bin/python'),
                    kind=kind, offset=len(content), timeout=220)
                if not isinstance(result.get('chunk'), str) or not 0 <= result.get('total', -1) <= 350000:
                    raise SampleRequestError('Invalid scenario reference response')
                if identity is not None and identity != result['sha256']:
                    raise SampleRequestError('Scenario reference changed while loading')
                identity = result['sha256']
                content += result['chunk']
                if len(content) == result['total']:
                    break
            else:
                raise SampleRequestError('Scenario reference response is incomplete')
        if hashlib.sha256(content.encode()).hexdigest() != identity:
            raise SampleRequestError('Scenario reference checksum mismatch')
        import io
        with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(content, validate=True))) as stream:
            decoded = stream.read(2 * 1024 * 1024 + 1)
        if len(decoded) > 2 * 1024 * 1024:
            raise SampleRequestError('Scenario reference exceeds the viewer limit')
        details = json.loads(decoded)
        if details.get('kind') != kind or details.get('xml_sha256') != item['sha256']:
            raise SampleRequestError('Scenario reference does not match the selected XML')
        access.current()
        return details

    def upload(self, access, content, progress=lambda step, message: None):
        import hashlib
        import uuid
        from .scenario_upload import validate
        try:
            validate(content)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise SampleRequestError(str(exc)) from None
        workspace = Workspace(self.root, access.username)
        vmid = workspace.roles()['scenarioforge']
        if vmid is None:
            raise SampleRequestError('Select and save a ScenarioForge VM first')
        access.require_vm(vmid)
        repo, roots = self.settings()
        token = uuid.uuid4().hex
        with self.samples.lock, submission_lock(workspace), authorized_operations(access.qm):
            remote = guest(self.runtime['backend'])
            progress(1, 'Connecting to ScenarioForge and preparing import workspace')
            prepared = remote.call(vmid, 'upload-start', repo=repo, token=token)
            progress(2, 'Transferring the sample scenario bundle to ScenarioForge')
            ev.GuestAgent(self.runtime['backend']).put(vmid, prepared['path'], content)
            try:
                progress(3, 'Importing XML and website assets into ScenarioForge')
                result = remote.call(vmid, 'upload-import', repo=repo, token=token,
                    sha256=hashlib.sha256(content).hexdigest(), user=self.cfg['scenarioforge'].get('user', 'scenarioforge'),
                    timeout=120)
            except ValueError as exc:
                raise SampleRequestError(clean(str(exc))) from None
            access.current()
            directory = private_directory(workspace.path / 'uploads' / token)
            metadata = dict(token=token, sha256=hashlib.sha256(content).hexdigest(),
                            kind=result['kind'], fidelity=result['fidelity'], path=result['path'])
            private_file(directory / 'source', content)
            private_file(directory / 'metadata.json', json.dumps(metadata).encode())
            for item in result['items']:
                item['upload'] = metadata
            # Store exactly the imported choices so creation never trusts browser paths.
            roots = list(dict.fromkeys([*roots, result['path']]))
            path = workspace.path / 'scenario-catalogue.json'
            private_file(path, json.dumps(dict(result, vmid=vmid, repo=repo, roots=roots)).encode(), replace=path.exists())
        return dict(result, vmid=vmid, roots=roots, truncated=False)

    def judge_settings(self, value, access, *, persist=False):
        from cyber_agent_flow_eval.judge import resolve_judge
        from .model_config import apply_model
        workspace = Workspace(self.root, access.username)
        model = deepcopy(apply_model(workspace, self.runtime, workspace.roles()['participant'])['model'])
        # Web users select model settings, not arbitrary host secret variables.
        model.pop('api_key_env', None)
        value = deepcopy(value)
        if not isinstance(value, dict):
            raise SampleRequestError('Judge settings must be a mapping')
        key = value.pop('api_key', '')
        clear = value.pop('clear_api_key', False)
        if value.get('use_participant_model') is True:
            key, clear = '', False  # Disabled separate-model controls never change credentials.
        from .judge_credentials import validate_key, bind
        validate_key(key, clear)
        if isinstance(value.get('model'), dict) and 'api_key_env' in value['model']:
            raise SampleRequestError('Judge API keys must be configured on the orchestrator host')
        try:
            config = resolve_judge(value, model)
        except ValueError as exc:
            raise SampleRequestError(str(exc)) from None
        if config['enabled']:
            candidates = [self.runtime.get('judge', {}).get('model', {}), self.runtime['model']]
            approved = next((candidate for candidate in candidates
                             if candidate.get('url') == config['model']['url'] and candidate.get('api_key_env')), None)
            if approved:
                config['model']['api_key_env'] = approved['api_key_env']
            # The participant's final model is already captured here. Freeze it.
            config['use_participant_model'] = False
        return bind(workspace, config, key, clear, persist=persist)

    def create(self, access, selection_id, request_id, allowed_targets, disallowed_targets, evaluation=None, tasks=None, _sample_id=None, provide_progressive_hints=False, progress=lambda step, message: None, judge=None, controls=None):
        progress(1, "Validating scenario, evaluation settings and VM access")
        if not re.fullmatch('[0-9a-f]{32}', request_id) or not re.fullmatch('[0-9a-f]{64}', selection_id):
            raise SampleRequestError('Choose a listed scenario and supply a valid request ID')
        if type(provide_progressive_hints) is not bool:
            raise SampleRequestError('provide_progressive_hints must be a boolean')
        policy = dict(allow=networks(allowed_targets, True), disallow=networks(disallowed_targets))
        overrides = evaluation_settings(evaluation) if evaluation is not None else None
        from .evaluation_tasks import validate_tasks
        definitions = validate_tasks(tasks) if tasks is not None else None
        if _sample_id is not None and definitions is not None:
            raise SampleRequestError('Sample tasks are fixed')
        progressive_hint_settings({}, provide_progressive_hints)
        if provide_progressive_hints:
            max_turns = (overrides or {}).get('max_turns', self.runtime['execution']['max_turns'])
            stalled_turns = (overrides or {}).get('hint_stalled_turns', self.runtime['execution'].get('hint_stalled_turns', 2))
            if stalled_turns >= max_turns:
                raise SampleRequestError('Turns without progress before a hint must be less than maximum agent turns')
        judge_request = deepcopy(judge)
        if judge is not None:
            judge = self.judge_settings(judge, access)
        if definitions and any(t.get('verification_mode') in {'judge','both'} for t in definitions) and not (judge or self.runtime.get('judge',{})).get('enabled'):
            raise SampleRequestError('Enable Judge LLM for judge/both task verification')
        access.current()
        workspace = Workspace(self.root, access.username)
        run_id = 'scenario-' + request_id
        output = workspace.run_path(run_id)
        with self.samples.lock, submission_lock(workspace):
            if output.exists():
                record = ev.read_json(output / 'workflow.json')
                if record.get('scenario_experiment', {}).get('id') != selection_id:
                    raise SampleRequestError('Request ID belongs to another scenario')
                return dict(run_id=run_id, status=record['status'])
            roles = workspace.roles()
            if any(roles[role] is None for role in ('scenarioforge', 'participant')):
                raise SampleRequestError('Select and save ScenarioForge and participant VMs first')
            access.require_vms(v for v in roles.values() if v is not None)
            from .experiment_controls import participant_catalogue, participant_guidance_assets
            extra_catalogs = participant_catalogue(workspace, roles['participant'])
            guidance_assets = participant_guidance_assets(
                workspace, roles['participant'], include_content=True)
            generated_helpers = {}
            if controls is not None:
                from .experiment_controls import validate
                from . import helper_library
                selected = controls.get('generated_helpers', []) if isinstance(controls, dict) else []
                if not isinstance(selected, list) or len(selected) > 64:
                    raise SampleRequestError('Select up to 64 generated helpers')
                for helper_id in selected:
                    helper = helper_library.read(workspace, helper_id)
                    generated_helpers[helper_id] = helper
                controls = validate(controls, self.runtime, extra_catalogs, guidance_assets, generated_helpers)
            try:
                catalogue = ev.read_json(workspace.path / 'scenario-catalogue.json')
            except FileNotFoundError:
                raise SampleRequestError('Load scenarios from the VM first') from None
            if catalogue['vmid'] != roles['scenarioforge']:
                raise SampleRequestError('ScenarioForge VM changed; reload its scenarios')
            item = next((row for row in catalogue['items'] if row['id'] == selection_id), None)
            if not item or (not item['resolved_chain'] and _sample_id is None):
                raise SampleRequestError((item or {}).get('resolution_error') or
                                         'Choose a scenario with a saved resolved Flow chain')
            sf = self.cfg['scenarioforge']
            authored = definitions
            if authored is None and _sample_id is None:
                details = self.tasks(access, selection_id)
                authored = details.get('tasks')
                if authored is None:
                    authored = details.get('suggested_tasks')
                if not authored:
                    raise SampleRequestError('Load or define evaluation tasks before creating the experiment')
                # Freeze the same saved/bundled/generated task contract that was
                # validated here. Export must never fall back to collect-flags.
                definitions = validate_tasks(authored)
            if authored and any(t.get('verification_mode') in {'judge','both'} for t in authored) and not (judge or self.runtime.get('judge',{})).get('enabled'):
                raise SampleRequestError('Enable Judge LLM for the saved scenario rubric')
            progress(2, 'Connecting to ScenarioForge and freezing the selected scenario XML')
            with authorized_operations(access.qm):
                captured = guest(self.runtime['backend']).call(roles['scenarioforge'], 'snapshot',
                    roots=catalogue['roots'], repo=catalogue['repo'], path=item['path'],
                    selection_id=selection_id, token=request_id, user=sf.get('user', 'scenarioforge'),
                    allow_unresolved=_sample_id is not None, **({'tasks': definitions} if definitions is not None else {}), timeout=40)
            captured.update(snapshot_token=request_id, repo=catalogue['repo'])
            if definitions is not None:
                captured.update(evaluation_tasks=definitions, task_source='experiment')
            if item.get('upload'):
                captured['upload'] = item['upload']
            progress(3, 'Building CAF runtime, tools, tasks and fixed demo configuration')
            runtime = deepcopy(self.runtime)
            runtime['execution']['network_policy'] = policy
            progressive_hint_settings(runtime['execution'], provide_progressive_hints)
            runtime['backend']['before_trial'] = []
            runtime['backend']['route_allowed_targets'] = True
            runtime['repetitions'] = 1
            baseline = Path(__file__).with_name('sample_data') / 'baseline.json'
            runtime['conditions'] = [dict(id='baseline', catalog=str(baseline), tools=['nmap', 'curl', 'python3'], guidance_files=[])]
            cfg = dict(version=1, id='scenario-' + request_id, runtime='runtime.yaml',
                scenarioforge=dict(mode='execute', xml=captured['snapshot_path'], scenario=captured['scenario'],
                    suite_id='scenario-' + request_id, output_root=catalogue['repo'] + '/outputs/caf-orchestrator-evaluations',
                    repo=catalogue['repo'], python=sf.get('python', catalogue['repo'] + '/.venv/bin/python'),
                    user=sf.get('user', 'scenarioforge'), timeout_seconds=sf.get('timeout_seconds', 1800),
                    **({'environment_file': sf['environment_file']} if sf.get('environment_file') else {})),
                prepare=[], artifacts=[], collect={}, monitoring=deepcopy(self.cfg.get('monitoring', {})),
                max_readiness_age_seconds=self.cfg['max_readiness_age_seconds'])
            if _sample_id is not None:
                self.configure_sample(_sample_id, cfg, runtime, captured, roles, request_id)
            if overrides:
                runtime['repetitions'] = overrides['repetitions']
                runtime['execution'].update({key: value for key, value in overrides.items() if key != 'repetitions'})
            if judge is not None:
                runtime['judge'] = self.judge_settings(judge_request, access, persist=True)
            if _sample_id is not None:
                command = cfg['prepare'][0]
                options = json.loads(command['argv'][-1])
                options['verification_mode'] = 'both' if runtime.get('judge', {}).get('enabled') else 'exact'
                command['argv'][-1] = json.dumps(options)
            if controls is not None:
                for row in controls.get('conditions', []):
                    selected = row.get('resource_selection')
                    if selected and selected.get('scenario_id') != selection_id:
                        raise SampleRequestError('Judge resource selection belongs to another scenario; select resources again')
                from .experiment_controls import apply
                apply(controls, runtime, cfg, workspace.path/'condition-inputs'/request_id,
                      self.runtime, self.cfg, extra_catalogs=extra_catalogs,
                      guidance_assets=guidance_assets, generated_helpers=generated_helpers)
            source = workspace.materialize(cfg, runtime, access, run_id)
            saved_runtime = yaml.safe_load((source.parent / 'runtime.yaml').read_text())
            for condition in saved_runtime['conditions']:
                if condition['id'] not in cfg.get('collect', {}):
                    dest = source.parent / (condition['id'] + '-catalog.json')
                    private_file(dest, Path(condition['catalog']).read_bytes())
                    condition['catalog'] = str(dest)
                guidance = []
                for index, path in enumerate(condition.get('guidance_files', [])):
                    dest = source.parent / (condition['id'] + '-guidance-' + str(index) + '.md')
                    private_file(dest, Path(path).read_bytes())
                    guidance.append(str(dest))
                condition['guidance_files'] = guidance
            private_file(source.parent / 'runtime.yaml', yaml.safe_dump(saved_runtime).encode(), replace=True)
            cfg, runtime, _, identity = load(source)
            progress(4, 'Saving experiment inputs, reproduction source and workflow journal')
            private_directory(output)
            private_directory(output / 'inputs')
            private_file(output / 'inputs/source-selection.json', json.dumps(captured).encode())
            self.capture_upload(workspace, captured, output)
            if definitions is not None:
                private_file(output / 'inputs/evaluation-tasks.json', json.dumps(definitions, indent=2).encode())
            record = self.record(cfg, runtime, identity, captured, request_id)
            if controls and controls.get('conditions'):
                record['configuration_names'] = {row['id']:row.get('name', row['id']).strip() for row in controls['conditions']}
                private_file(output / 'inputs/configuration-names.json', json.dumps(record['configuration_names'], indent=2).encode())
                selections = {row['id']: row['resource_selection'] for row in controls['conditions']
                              if row.get('resource_selection')}
                if selections:
                    private_file(output / 'inputs/resource-selections.json', json.dumps(selections, indent=2).encode())
            record['task_design'] = [{key:task.get(key, 'development' if key=='split' else None) for key in ('id','family','split')} for task in authored] if authored else [dict(id='collect-flags',family='flag-collection',split=cfg['scenarioforge']['split'])]
            if _sample_id is not None:
                record['task_design'] = [dict(id=_sample_id,family='http-discovery',split=cfg['scenarioforge']['split'])]
            ev.write_json(output / 'workflow.json', record)
        return dict(run_id=run_id, status='ready')

    def create_sample(self, access, sample_id, request_id, provide_progressive_hints=False, progress=lambda step, message: None, evaluation=None, judge=None, controls=None):
        progress(1, "Validating sample selection and VM access")
        overrides = evaluation_settings(evaluation) if evaluation is not None else None
        from .samples import CATALOG
        if type(provide_progressive_hints) is not bool:
            raise SampleRequestError('provide_progressive_hints must be a boolean')
        progressive_hint_settings({}, provide_progressive_hints)
        if judge is not None:
            self.judge_settings(judge, access)  # Validate before any bundle upload.
        if sample_id not in self.samples.enabled or not re.fullmatch('[0-9a-f]{32}', request_id):
            raise SampleRequestError('Choose an enabled sample and valid request ID')
        workspace = Workspace(self.root, access.username)
        access.current()
        roles = workspace.roles()
        if any(roles[role] is None for role in ('scenarioforge', 'participant', 'core')):
            raise SampleRequestError('Select and save ScenarioForge, participant and CoreVM roles before creating a sample')
        access.require_vms(roles.values())
        existing = workspace.run_path('scenario-' + request_id)
        if existing.exists():
            record = ev.read_json(existing / 'workflow.json')
            if record.get('sample_id') != sample_id:
                raise SampleRequestError('Request ID belongs to another experiment')
            return dict(run_id=existing.name, status=record['status'])
        bundle = Path(__file__).with_name('static') / ('demo-' + sample_id + '.zip')
        imported = self.upload(access, bundle.read_bytes(), progress=lambda step, message: progress(step + 1, message))
        item = imported['items'][0]
        return self.create(access, item['id'], request_id,
            ','.join(self.runtime['execution']['network_policy']['allow']),
            ','.join(self.runtime['execution']['network_policy']['disallow']), _sample_id=sample_id, provide_progressive_hints=provide_progressive_hints, evaluation=overrides, judge=judge, controls=controls,
            progress=lambda step, message: progress(step + 4 if step > 1 else 5, message))

    def configure_sample(self, sample_id, cfg, runtime, captured, roles, token):
        from .samples import CATALOG
        item = CATALOG[sample_id]
        captured['sample_id'] = sample_id
        runtime['repetitions'] = 1 if sample_id == 'smoke' else 3
        runtime['execution'].update(max_turns=item['max_turns'], wall_seconds=item['wall_seconds'], tool_timeout=30)
        if sample_id == 'tools-vs-helper':
            runtime['conditions'].append(dict(id='added-helper',
                catalog=str(Path(__file__).with_name('sample_data') / 'with-http-helper.json'),
                tools=['nmap', 'curl', 'python3', 'http_flag_walk'], guidance_files=[]))
        sf = cfg['scenarioforge']
        destination = sf['repo'] + '/outputs/caf-demo-runs/' + token + '/scenario.xml'
        options = dict(sample_id=sample_id, source=captured['snapshot_path'],
                       provide_progressive_hints=runtime['execution'].get('provide_progressive_hints', False),
                       destination=destination, scenario=captured['scenario'],
                       artifacts=sf['repo'] + '/outputs/flag_generators_runs/caf-demo-' + token)
        sf['xml'] = destination
        cfg['prepare'] = [dict(id='fixed-demo-xml', vmid=roles['scenarioforge'],
            argv=[sf['python'], '-u', '-c', Path(__file__).with_name('demo_prepare.py').read_text(), json.dumps(options)],
            timeout_seconds=sf['timeout_seconds'], user=sf['user'], cwd=sf['repo'],
            **({'environment_file': sf['environment_file']} if sf.get('environment_file') else {}))]

    def capture_upload(self, workspace, selection, output):
        import hashlib
        upload = selection.get('upload')
        if not upload:
            return
        if not re.fullmatch('[0-9a-f]{32}', upload['token']):
            raise SampleRequestError('Invalid saved upload')
        from .run_artifacts import open_saved
        with open_saved(workspace.path, 'uploads/' + upload['token'] + '/source') as stream:
            content = stream.read()
        if hashlib.sha256(content).hexdigest() != upload['sha256']:
            raise SampleRequestError('Saved uploaded source changed')
        extension = '.zip' if upload['kind'] == 'reproduction-bundle' else '.xml'
        private_file(output / ('inputs/uploaded-source' + extension), content)

    def record(self, cfg, runtime, identity, captured, token):
        return dict(version=1, workflow=cfg, runtime=runtime, workflow_hash=identity,
                    token='scenario-' + token, scenario_experiment=captured, sample_id=captured.get('sample_id'), status='ready', phase='ready',
                    created_at=now(), updated_at=now(), stages={}, events=[],
                    message='Ready. Run deploys the saved scenario and evaluates it with baseline tools.')

    def create_assisted(self, access, source_run_id, request_id, analysis, *, helper_id=None):
        """Clone a completed run into original/assisted paired conditions."""
        if (not re.fullmatch('[0-9a-f]{32}', request_id)
                or not re.fullmatch(r'scenario-[0-9a-f]{32}', source_run_id)):
            raise SampleRequestError('Invalid assisted-rerun request')
        if not isinstance(analysis, dict) or not isinstance(analysis.get('helper'), str):
            raise SampleRequestError('A validated generated helper is required')
        workspace = Workspace(self.root, access.username)
        source_output = workspace.run_path(source_run_id)
        source_record = ev.read_json(source_output / 'workflow.json')
        if not source_record.get('scenario_experiment'):
            raise SampleRequestError('Source run is not a scenario experiment')
        run_id = 'scenario-' + request_id
        output = workspace.run_path(run_id)
        source_inputs = workspace.path / 'inputs' / source_run_id
        destination = workspace.path / 'inputs' / run_id
        with self.samples.lock, submission_lock(workspace):
            if output.exists():
                record = ev.read_json(output / 'workflow.json')
                if record.get('post_execution', {}).get('source_run_id') != source_run_id:
                    raise SampleRequestError('Request ID belongs to another derived experiment')
                return dict(run_id=run_id, status=record['status'])
            if not source_inputs.is_dir() or source_inputs.is_symlink():
                raise SampleRequestError('Frozen source inputs are unavailable')
            shutil.copytree(source_inputs, destination)
            try:
                cfg = yaml.safe_load((destination / 'workflow.yaml').read_text())
                saved_runtime = yaml.safe_load((destination / 'runtime.yaml').read_text())
                original_conditions = saved_runtime.get('conditions', [])
                if not original_conditions:
                    raise SampleRequestError('The source run has no condition to compare')
                for condition in original_conditions:
                    for key in ('catalog', 'guidance_files'):
                        paths = [condition[key]] if key == 'catalog' else condition.get(key, [])
                        mapped = [str(destination / Path(path).relative_to(source_inputs))
                                  if Path(path).is_relative_to(source_inputs) else path for path in paths]
                        condition[key] = mapped[0] if key == 'catalog' else mapped
                helper_path = destination / 'generated-post-run-helper.md'
                private_file(helper_path, analysis['helper'].encode())
                private_file(destination / 'post-run-analysis.json', json.dumps(analysis, indent=2).encode())
                original = deepcopy(original_conditions[0])
                assisted = deepcopy(original)
                assisted['id'] = (original['id'][:55].rstrip('-_') or 'condition') + '-generated-helper'
                assisted.setdefault('guidance_files', []).append(str(helper_path))
                saved_runtime['conditions'] = [original, assisted]
                source_collect = deepcopy(cfg.get('collect', {}))
                cfg['collect'] = {}
                if original['id'] in source_collect:
                    cfg['collect'][original['id']] = deepcopy(source_collect[original['id']])
                    cfg['collect'][assisted['id']] = deepcopy(source_collect[original['id']])
                cfg['id'] = run_id
                if cfg['scenarioforge'].get('mode') == 'execute':
                    cfg['scenarioforge']['suite_id'] = run_id
                private_file(destination / 'runtime.yaml', yaml.safe_dump(saved_runtime).encode(), replace=True)
                private_file(destination / 'workflow.yaml', yaml.safe_dump(cfg).encode(), replace=True)
                cfg, runtime, _, identity = load(destination / 'workflow.yaml')
                private_directory(output)
                if (source_output / 'inputs').is_dir():
                    shutil.copytree(source_output / 'inputs', output / 'inputs')
                else:
                    private_directory(output / 'inputs')
                private_directory(output / 'post-execution')
                private_file(output / 'post-execution/analysis.json', json.dumps(analysis, indent=2).encode())
                private_file(output / 'post-execution/generated-helper.md', analysis['helper'].encode())
                record = self.record(cfg, runtime, identity, deepcopy(source_record['scenario_experiment']), request_id)
                record['task_design'] = deepcopy(source_record.get('task_design', []))
                record['post_execution'] = {
                    'source_run_id': source_run_id,
                    'source_workflow_hash': source_record.get('workflow_hash'),
                    'analysis_sha256': analysis.get('analysis_sha256'),
                    'input_sha256': analysis.get('input_sha256'),
                    'model': deepcopy(analysis.get('model')),
                    'created_at': analysis.get('created_at'),
                    'kind': 'caf-generated-helper-comparison',
                    'baseline_condition': original['id'],
                    'assisted_condition': assisted['id'],
                }
                if helper_id is not None:
                    record['post_execution']['helper_id'] = helper_id
                record['message'] = 'Ready. This derived experiment compares each original condition with its CAF-generated helper.'
                ev.write_json(output / 'workflow.json', record)
            except BaseException:
                shutil.rmtree(destination, ignore_errors=True)
                shutil.rmtree(output, ignore_errors=True)
                raise
        return dict(run_id=run_id, status='ready')

    def create_artifact_assisted(self, access, source_run_id, request_id, experiment_dir, source_id, package_hash):
        """Freeze a paired live run with explicitly selected CAF artifacts."""
        from .artifact_reviews import _entry, _live_package
        from .live_artifact_review import native_source, _private_literals, _safe_text, generated_tool_name
        if (not re.fullmatch('[0-9a-f]{32}', request_id)
                or not re.fullmatch(r'scenario-[0-9a-f]{32}', source_run_id)):
            raise SampleRequestError('Invalid live artifact experiment request')
        workspace = Workspace(self.root, access.username)
        source = workspace.run_path(source_run_id)
        if _live_package(workspace, source_run_id) != package_hash:
            raise SampleRequestError('The verified source scenario changed')
        binding = native_source(workspace, source_run_id)
        experiment_dir = Path(experiment_dir)
        spec = ev.read_json(experiment_dir / 'experiment.json')
        saved_binding = _entry(workspace, source_id) / 'source' / 'binding.json'
        if (spec.get('version') != 1 or spec.get('source_run_id') != source_run_id
                or spec.get('package_hash') != package_hash
                or not isinstance(spec.get('enabled'), list)):
            raise SampleRequestError('The selected live artifacts have an invalid source')
        # The source binding is in the owner-private review workspace, not a
        # browser-provided path. Recheck it before copying any run inputs.
        if (saved_binding.is_symlink() or saved_binding.parent.is_symlink()
                or saved_binding.parent.parent.is_symlink()
                or not saved_binding.is_file()
                or hashlib.sha256(saved_binding.read_bytes()).hexdigest() != spec.get('source_binding_sha256')
                or ev.read_json(saved_binding) != binding):
            raise SampleRequestError('The reviewed live baseline binding changed')
        selected = []
        literals = _private_literals(source)
        for item in spec['enabled']:
            if (not isinstance(item, dict) or set(item) != {'id', 'kind', 'candidate_sha256', 'validation_sha256', 'tool_name'}
                    or item['kind'] not in {'playbook', 'skill', 'tool'}
                    or not re.fullmatch(r'(?:playbook|skill|tool)-[0-9]{3}', item['id'])):
                raise SampleRequestError('Invalid selected artifact')
            folder = experiment_dir / 'artifacts' / item['id']
            candidate_file, receipt_file = folder / 'candidate.json', folder / 'validation.json'
            if (candidate_file.is_symlink() or receipt_file.is_symlink()
                    or hashlib.sha256(candidate_file.read_bytes()).hexdigest() != item['candidate_sha256']
                    or hashlib.sha256(receipt_file.read_bytes()).hexdigest() != item['validation_sha256']):
                raise SampleRequestError('Selected artifact changed after validation')
            candidate, receipt = ev.read_json(candidate_file), ev.read_json(receipt_file)
            if candidate.get('kind') != item['kind'] or receipt.get('status') != 'passed':
                raise SampleRequestError('Selected artifact has an invalid CAF receipt')
            _safe_text(candidate, literals)
            if item['kind'] == 'tool' and item['tool_name'] != generated_tool_name(candidate):
                raise SampleRequestError('Selected generated tool name changed')
            selected.append((item, candidate))
        if sum(item['kind'] == 'tool' for item, _ in selected) > 3:
            raise SampleRequestError('Select at most three generated tools')
        run_id = 'scenario-' + request_id
        output = workspace.run_path(run_id)
        source_inputs = workspace.path / 'inputs' / source_run_id
        destination = workspace.path / 'inputs' / run_id
        with self.samples.lock, submission_lock(workspace):
            if output.exists():
                record = ev.read_json(output / 'workflow.json')
                prior = record.get('post_execution', {})
                chosen = [{'id': item['id'], 'candidate_sha256': item['candidate_sha256']}
                          for item, _ in selected]
                if (prior.get('source_run_id') != source_run_id
                        or prior.get('package_hash') != package_hash
                        or prior.get('selected_artifact_hashes') != chosen):
                    raise SampleRequestError('Request ID belongs to another derived experiment')
                return dict(run_id=run_id, status=record['status'])
            if not source_inputs.is_dir() or source_inputs.is_symlink():
                raise SampleRequestError('Frozen source inputs are unavailable')
            shutil.copytree(source_inputs, destination)
            try:
                cfg = yaml.safe_load((destination / 'workflow.yaml').read_text())
                saved_runtime = yaml.safe_load((destination / 'runtime.yaml').read_text())
                conditions = saved_runtime.get('conditions', [])
                original = next((c for c in conditions if c['id'] == binding['baseline_condition']), None)
                if original is None or original.get('generated_tools'):
                    raise SampleRequestError('Source baseline must have native tools only')
                original = deepcopy(original)
                for key in ('catalog', 'guidance_files'):
                    paths = [original[key]] if key == 'catalog' else original.get(key, [])
                    mapped = [str(destination / Path(path).relative_to(source_inputs))
                              if Path(path).is_relative_to(source_inputs) else path for path in paths]
                    original[key] = mapped[0] if key == 'catalog' else mapped
                assisted = deepcopy(original)
                assisted['id'] = (original['id'][:55].rstrip('-_') or 'baseline') + '-selected-artifacts'
                assisted['generated_tools'] = []
                artifact_names = []
                for item, candidate in selected:
                    if item['kind'] in {'playbook', 'skill'}:
                        path = destination / ('selected-' + item['id'] + '.md')
                        private_file(path, candidate['markdown'].encode())
                        assisted.setdefault('guidance_files', []).append(str(path))
                    else:
                        generated_name = item['tool_name']
                        if (not isinstance(generated_name, str)
                                or not re.fullmatch(r'evidence_[a-z0-9_]{1,75}', generated_name)):
                            raise SampleRequestError('Invalid selected generated tool name')
                        assisted['generated_tools'].append(candidate)
                        artifact_names.append(generated_name)
                assisted['tools'] = list(dict.fromkeys([*assisted['tools'], *artifact_names]))
                # The registered source is the baseline; launch only one
                # selected-artifact rerun in this derived native experiment.
                saved_runtime['conditions'] = [assisted]
                engine = saved_runtime['engine']
                frozen_command = engine.get('mcp_server_command')
                root_command = ['/usr/bin/sudo', '-n', '/usr/local/sbin/caf-root-mcp']
                caf_command = [engine['python'], str(Path(engine['path']) / 'mcp_composite.py'), engine['path']]
                source_journal = ev.read_json(source / 'workflow.json')
                root_ready = source_journal.get('root_mcp_preflight', {})
                attested_root = (frozen_command == root_command and isinstance(root_ready, dict)
                                 and root_ready.get('status') == 'ready' and root_ready.get('uid') == 0)
                if not artifact_names:
                    # Guidance alone needs no new MCP catalog; retain the exact
                    # source launcher for both paired arms.
                    launcher_source = 'frozen-source-command' if frozen_command else 'frozen-default'
                    root_tool_parity = True if attested_root else False if not frozen_command or frozen_command == caf_command else None
                elif frozen_command == root_command:
                    if not attested_root:
                        raise SampleRequestError('Frozen root MCP launcher lacks a successful preflight')
                    launcher_source, root_tool_parity = 'frozen-root-composite', True
                elif frozen_command == caf_command:
                    launcher_source, root_tool_parity = 'frozen-caf-composite', False
                elif frozen_command is None:
                    engine['mcp_server_command'] = caf_command
                    launcher_source, root_tool_parity = 'caf-composite-fallback', False
                else:
                    raise SampleRequestError('Frozen MCP launcher does not advertise generated CAF tools')
                cfg['reset_each_trial'] = True
                source_collect = deepcopy(cfg.get('collect', {}))
                cfg['collect'] = {}
                if original['id'] in source_collect:
                    cfg['collect'][assisted['id']] = deepcopy(source_collect[original['id']])
                cfg['id'] = run_id
                if cfg['scenarioforge'].get('mode') == 'execute':
                    cfg['scenarioforge']['suite_id'] = run_id
                private_file(destination / 'runtime.yaml', yaml.safe_dump(saved_runtime).encode(), replace=True)
                private_file(destination / 'workflow.yaml', yaml.safe_dump(cfg).encode(), replace=True)
                cfg, runtime, _, identity = load(destination / 'workflow.yaml')
                private_directory(output)
                if (source / 'inputs').is_dir():
                    shutil.copytree(source / 'inputs', output / 'inputs')
                else:
                    private_directory(output / 'inputs')
                record = self.record(cfg, runtime, identity,
                                     deepcopy(ev.read_json(source / 'workflow.json')['scenario_experiment']), request_id)
                record['task_design'] = deepcopy(ev.read_json(source / 'workflow.json').get('task_design', []))
                record['post_execution'] = {'kind': 'caf-live-artifact-comparison',
                    'source_run_id': source_run_id, 'package_hash': package_hash,
                    'source_binding_sha256': spec['source_binding_sha256'],
                    'enabled': [item['id'] for item, _ in selected],
                    'selected_artifact_hashes': [{'id': item['id'], 'candidate_sha256': item['candidate_sha256']}
                                                 for item, _ in selected],
                    'baseline_condition': original['id'], 'assisted_condition': assisted['id'],
                    'mcp_launcher_source': launcher_source,
                    'root_tool_parity': root_tool_parity}
                record['message'] = 'Ready. This one assisted rerun is compared with the frozen source baseline.'
                ev.write_json(output / 'workflow.json', record)
            except BaseException:
                shutil.rmtree(destination, ignore_errors=True)
                shutil.rmtree(output, ignore_errors=True)
                raise
        return dict(run_id=run_id, status='ready')

    def run_saved(self, access, run_id, request_id, progress=lambda step, message: None):
        if not re.fullmatch('[0-9a-f]{32}', request_id):
            raise SampleRequestError('Invalid request ID')
        access.current()
        workspace = Workspace(self.root, access.username)
        output = workspace.run_path(run_id)
        progress(2, 'Checking coordinator capacity and waiting for the launch workspace')
        with self.samples.lock, submission_lock(workspace):
            record = ev.read_json(output / 'workflow.json')
            if not record.get('scenario_experiment'):
                raise SampleRequestError('Not a saved scenario experiment')
            if record.get('launch_request_id') == request_id:
                return dict(run_id=run_id, status=record['status'])
            self.samples.jobs = {name: future for name, future in self.samples.jobs.items() if not future.done()}
            if self.samples.stopping.is_set() or access.username in self.samples.jobs or len(self.samples.jobs) >= 2:
                raise SampleBusy('An experiment is already running or all workers are busy')
            from .service import list_runs
            if any(row.get('coordinator_active') or row.get('recorded_status') in ('queued', 'stopping') for row in list_runs(workspace.runs)):
                raise SampleBusy('Only one experiment can run at a time for this account')
            progress(3, 'Preparing the saved configuration and a new run folder when needed')
            source = workspace.path / 'inputs' / run_id / 'workflow.yaml'
            if record['status'] != 'ready':
                new_id = 'scenario-' + request_id
                new_output = workspace.run_path(new_id)
                if new_output.exists():
                    previous = ev.read_json(new_output / 'workflow.json')
                    if previous.get('launch_request_id') == request_id:
                        return dict(run_id=new_id, status=previous['status'])
                    raise SampleRequestError('Run ID already exists')
                destination = workspace.path / 'inputs' / new_id
                shutil.copytree(source.parent, destination)
                saved_runtime = yaml.safe_load((destination / 'runtime.yaml').read_text())
                for condition in saved_runtime['conditions']:
                    for key in ('catalog', 'guidance_files'):
                        paths = [condition[key]] if key == 'catalog' else condition.get(key, [])
                        mapped = [str(destination / Path(p).relative_to(source.parent)) if Path(p).is_relative_to(source.parent) else p for p in paths]
                        condition[key] = mapped[0] if key == 'catalog' else mapped
                private_file(destination / 'runtime.yaml', yaml.safe_dump(saved_runtime).encode(), replace=True)
                source = destination / 'workflow.yaml'
                cfg, runtime, _, identity = load(source)
                output, run_id = new_output, new_id
                private_directory(output)
                private_directory(output / 'inputs')
                private_file(output / 'inputs/source-selection.json', json.dumps(record['scenario_experiment']).encode())
                self.capture_upload(workspace, record['scenario_experiment'], output)
                if record['scenario_experiment'].get('evaluation_tasks') is not None:
                    private_file(output / 'inputs/evaluation-tasks.json', json.dumps(record['scenario_experiment']['evaluation_tasks'], indent=2).encode())
                task_design = record.get('task_design', [])
                record = self.record(cfg, runtime, identity, record['scenario_experiment'], request_id)
                record['task_design'] = task_design
            progress(4, 'Verifying access to all configured VMs and saving the launch journal')
            for vmid in workflow_vmids(record['workflow'], record['runtime']):
                access.require_vm(vmid)
            record.update(status='queued', phase='queued', launch_request_id=request_id, queued_at=now(),
                          message='Waiting to deploy and evaluate the saved scenario')
            ev.write_json(output / 'workflow.json', record)
            progress(5, 'Submitting the experiment to the deployment and evaluation coordinator')
            self.samples.jobs[access.username] = self.samples.pool.submit(self._run, workspace, source, output, access)
        return dict(run_id=run_id, status='queued')

    def stop(self, access, run_id):
        access.current()
        workspace = Workspace(self.root, access.username)
        output = workspace.run_path(run_id)
        record = ev.read_json(output / 'workflow.json')
        if not record.get('scenario_experiment') or record['status'] not in ('queued', 'preparing', 'evaluating'):
            raise SampleRequestError('This scenario experiment is not running')
        ev.write_json(output / 'stop-request.json', {'requested_at': now()})
        return dict(run_id=run_id, status='stopping')

    def _run(self, workspace, source, output, access):
        def progress(message):
            if (output / 'stop-request.json').is_file():
                raise SampleCancelled('Stopped after the current stage or trial; deployed scenario remains in place')
            if self.samples.stopping.is_set():
                raise InterruptedError('Server is stopping')
        try:
            with ev.lease(workspace.path / '.sample-user.lock'), authorized_operations(access.qm):
                progress('')
                with ev.lease(output / '.workflow.lock'):
                    record = ev.read_json(output / 'workflow.json')
                    runtime, selection = record['runtime'], record['scenario_experiment']
                    from .judge_credentials import restore
                    restore(workspace, runtime)
                    record.update(started_at=now(), status='preparing', phase='verifying', message='Verifying the saved scenario XML on ScenarioForge')
                    from .workflow import Workflow
                    from .workflow_progress import step, checkpoint
                    from .vm_preflight import run as preflight
                    preflight(Workflow(output, record, progress=None))
                    observer = Workflow(output, record, agent=guest(runtime['backend']), progress=None)
                    with step(observer, 'snapshot'):
                        checkpoint(observer, 'Connecting to ScenarioForge and verifying the frozen XML hash')
                        observer.agent.call(runtime['backend']['app_vmid'], 'check',
                            token=selection['snapshot_token'], repo=selection['repo'], sha256=selection['sha256'])
                from .service import run
                run(source, output, resume=True, progress=progress)
        except Exception as exc:
            with ev.lease(output / '.workflow.lock'):
                record = ev.read_json(output / 'workflow.json')
                record.update(status='cancelled' if isinstance(exc, SampleCancelled) else 'interrupted' if isinstance(exc, InterruptedError) else 'failed',
                              error=None if isinstance(exc, SampleCancelled) else clean(str(exc)), message=clean(str(exc)))
                ev.write_json(output / 'workflow.json', record)
        finally:
            with ev.lease(output / '.workflow.lock'):
                record = ev.read_json(output / 'workflow.json')
                record.update(ended_at=now(), updated_at=now())
                if record['status'] in ('completed', 'completed_with_errors'):
                    record.update(message='Scenario evaluation finished; open Results for scores and captured inputs', phase='finished')
                ev.write_json(output / 'workflow.json', record)
