"""Fixed QGA model configuration operations. Secrets enter on stdin, never leave."""
import ast
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import uuid

LOCK = Path('/run/caf-application-maintenance.lock')
SECRETS = Path('/var/lib/caf-model-config')
ROUTE_HELPER = Path('/usr/local/sbin/update-llm-destination')

ENV_KEYS = dict(provider='CORETG_AI_PROVIDER', url='CORETG_AI_BASE_URL', model='CORETG_AI_MODEL', ssl_verify='CORETG_AI_VERIFY_SSL')


def validate(role, value):
    if role not in ('participant', 'scenarioforge') or not isinstance(value, dict) or set(value) != {'provider', 'url', 'model', 'ssl_verify'}:
        raise ValueError('Supply provider, URL, model and TLS verification only')
    allowed = ('ollama_direct', 'openai', 'litellm', 'claude') if role == 'participant' else ('ollama', 'openai', 'litellm')
    if value['provider'] not in allowed or type(value['ssl_verify']) is not bool:
        raise ValueError('Invalid provider or TLS setting')
    for key in ('url', 'model'):
        if not isinstance(value[key], str) or not 1 <= len(value[key]) <= 2048 or any(ord(c) < 32 for c in value[key]):
            raise ValueError('URL and model must be nonempty single-line values')
    parsed = urlsplit(value['url'])
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Use an HTTP(S) base URL without credentials, query or fragment')
    return dict(value)


def env_values(text):
    result = {}
    for line in text.splitlines():
        match = re.match(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$', line)
        if not match:
            continue
        key, value = match.groups()
        if value.startswith(('"', "'")):
            try: value = str(ast.literal_eval(value))
            except (ValueError, SyntaxError): raise ValueError('Unsupported quoted environment value') from None
        else:
            value = value.split(' #', 1)[0].rstrip()
        result[key] = value
    return result


def replace_env(text, changes):
    remaining = dict(changes)
    lines = []
    for line in text.splitlines():
        match = re.match(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=', line)
        key = match.group(1) if match else None
        if key in changes:
            if key in remaining:
                lines.append(key + '=' + json.dumps(str(remaining.pop(key))))
        else: lines.append(line)
    lines.extend(key + '=' + json.dumps(str(value)) for key, value in remaining.items())
    return '\n'.join(lines) + '\n'


def atomic(path, content, owner, mode=0o600):
    fd, temporary = tempfile.mkstemp(prefix='.caf-model-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), owner.st_uid, owner.st_gid)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def upgrade_route_helper(source):
    """Replace only an installed legacy utility during an authorized model save."""
    if not isinstance(source, str) or not 1 <= len(source.encode()) <= 65536:
        raise ValueError('Invalid bundled participant routing helper')
    compile(source, 'bundled participant routing helper', 'exec')
    owner = ROUTE_HELPER.lstat()
    if not stat.S_ISREG(owner.st_mode) or owner.st_uid != os.geteuid() or owner.st_mode & 0o022:
        raise ValueError('Unsafe participant routing helper; refusing automatic replacement')
    backup = ROUTE_HELPER.with_name(ROUTE_HELPER.name + '.caf-model-' + uuid.uuid4().hex + '.bak')
    atomic(backup, ROUTE_HELPER.read_bytes(), owner)
    atomic(ROUTE_HELPER, source.encode(), owner, mode=0o755)
    return str(backup)


def route_service_failure_details():
    """Read bounded route-service diagnostics without retrying or changing routes."""
    try:
        result = subprocess.run(
            ['journalctl', '-u', 'scenarioforge-llm-route.service', '-n', '20',
             '--no-pager', '-o', 'cat'], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    if result.returncode or not result.stdout.strip():
        return ''
    # This service logs route/lease failures, never dump model configuration.
    text = re.sub(r'(?i)((?:api[_-]?key|password|token|secret)\s*[=:]\s*)[^\s,;]+',
                  r'\1[REDACTED]', result.stdout)
    text = re.sub(r'(https?://)[^/\s@]+@', r'\1[REDACTED]@', text)
    return '\nRoute service journal: ' + text.strip()[-1600:]


def synchronize_endpoint(path, values, helper_source=None):
    """Reuse the provisioner's route/policy transaction; never pass credentials."""
    if not ROUTE_HELPER.is_file():
        return dict(status='unmanaged', message='Provisioner route helper is not installed; routes were unchanged')
    backup = None
    command = [str(ROUTE_HELPER), '--url', values['url'], '--cli-config', str(path), '--json']
    try:
        process = subprocess.run(command, capture_output=True, text=True, timeout=90)
        if process.returncode and 'unrecognized arguments' in process.stderr and helper_source is not None:
            # The old argparse command rejected the request before changing
            # routes. Upgrade once, under the existing guest maintenance lock.
            backup = upgrade_route_helper(helper_source)
            process = subprocess.run(command, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError('Participant route update failed or timed out; model settings were not saved') from None
    if process.returncode:
        message = process.stderr.strip()[-1000:]
        if 'unrecognized arguments' in message:
            raise ValueError('Update the participant routing helper from the ScenarioForge provisioner before saving model settings')
        if 'scenarioforge-llm-route.service' in message:
            message += route_service_failure_details()
        prefix = ('Participant routing helper updated (backup: ' + backup + '); ') if backup else ''
        raise ValueError(prefix + 'Participant route update failed: ' + message)
    try:
        result = json.loads(process.stdout)
        if result.get('status') != 'updated' or not result.get('destination'):
            raise ValueError()
    except (ValueError, AttributeError):
        raise ValueError('Participant routing helper returned an invalid result') from None
    if backup:
        result.update(helper_updated=True, helper_backup=backup)
    return result


def check_endpoint(values, route):
    endpoint = urlsplit(values['url'])
    port = endpoint.port or (443 if endpoint.scheme == 'https' else 80)
    host = route.get('destination') or endpoint.hostname
    try:
        with socket.create_connection((host, port), timeout=5):
            pass
        return dict(status='reachable', host=endpoint.hostname, port=port,
                    message='Model endpoint TCP connection succeeded; authentication and model availability were not tested')
    except OSError:
        return dict(status='unreachable', host=endpoint.hostname, port=port,
                    message=f'Model endpoint {endpoint.hostname}:{port} is unreachable from the participant; check the server, port and VPN')


def network_scope(url, config):
    """Resolve on the participant and protect only provider/next-hop hosts."""
    endpoint = urlsplit(url)
    if endpoint.scheme not in ('http', 'https') or not endpoint.hostname or endpoint.username or endpoint.password:
        raise ValueError('Invalid applied model endpoint')
    addresses, gateways, warnings = set(), set(), []
    try:
        addresses.add(str(ipaddress.ip_address(endpoint.hostname)))
    except ValueError:
        try:
            addresses.update(str(ipaddress.ip_address(item[4][0])) for item in
                             socket.getaddrinfo(endpoint.hostname, endpoint.port or (443 if endpoint.scheme == 'https' else 80), type=socket.SOCK_STREAM))
        except OSError:
            warnings.append('Provider DNS could not be resolved on the participant.')
    # Use the installed route utility's destination when DNS is unavailable,
    # but only for the same endpoint. Never carry a previous provider forward.
    same_endpoint = urlsplit(config.get('url', '')).hostname == endpoint.hostname
    if not addresses and same_endpoint and config.get('llm_route_destination'):
        try:
            addresses.add(str(ipaddress.ip_address(config['llm_route_destination'])))
        except ValueError:
            pass
    for address in sorted(addresses):
        try:
            result = subprocess.run(['ip', '-j', '-6' if ':' in address else '-4', 'route', 'get', address],
                                    capture_output=True, text=True, timeout=5, check=True)
            for route in json.loads(result.stdout):
                if route.get('gateway'):
                    gateways.add(str(ipaddress.ip_address(route['gateway'])))
        except (OSError, ValueError, subprocess.SubprocessError):
            warnings.append('Route lookup unavailable for ' + address + '.')
            if same_endpoint and address == config.get('llm_route_destination') and config.get('llm_route_gateway'):
                try:
                    gateways.add(str(ipaddress.ip_address(config['llm_route_gateway'])))
                except ValueError:
                    pass
    return dict(provider_host=endpoint.hostname, provider_ips=sorted(addresses), gateways=sorted(gateways),
                excluded_targets=sorted(addresses | gateways), warnings=warnings)


_ASSET_LABELS = {
    'tool_guide': 'Tool guide',
    'playbook': 'Markdown playbook',
    'markdown': 'Markdown document',
    'skill': 'Agent skill',
    'rag_document': 'RAG document',
    'template': 'Reusable template',
    'structured_data': 'Structured data',
}
_ASSET_FILES = {
    'markdown': {'document.md'},
    'skill': {'SKILL.md'},
    'rag_document': {'document.md', 'metadata.json', 'chunks.jsonl'},
    'template': {'TEMPLATE.md', 'README.md'},
    'structured_data': {'data.json', 'README.md'},
}
_ASSET_FILE_LIMIT = 256 * 1024
_ASSET_TOTAL_LIMIT = 2 * 1024 * 1024


def _safe_text(path, root, limit=_ASSET_FILE_LIMIT):
    """Read a bounded regular UTF-8 file contained by root, without symlinks."""
    root = root.resolve()
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
        raise ValueError('CAF plugin artifact contains an unsafe file path')
    with path.open('rb') as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError('CAF plugin artifact file exceeds 256 KiB')
    try:
        return content.decode('utf-8')
    except UnicodeError:
        raise ValueError('CAF plugin artifacts must be UTF-8 text') from None


def _tool_doc_map(root):
    """Read CAF's literal tool-to-guide mapping without importing the application."""
    path = root / 'mcp_client.py'
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        return {}
    try:
        tree = ast.parse(_safe_text(path, root, 2 * 1024 * 1024))
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(target, ast.Name) and target.id == '_TOOL_DOC_MAP' for target in targets):
                    value = ast.literal_eval(node.value)
                    if isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
                        return value
    except (OSError, SyntaxError, ValueError):
        pass
    return {}


def _artifact_content(kind, name, files):
    sections = [f'# Cyber Agent Flow { _ASSET_LABELS[kind] }: {name}']
    for filename, content in files:
        language = 'json' if filename.endswith(('.json', '.jsonl')) else 'markdown' if filename.endswith('.md') else 'text'
        sections.append(f'## {filename}\n\n```{language}\n{content.rstrip()}\n```')
    return '\n\n'.join(sections).rstrip() + '\n'


def guidance_assets(root, tool_names=None):
    """Snapshot the guidance and document assets visible in CAF's Plugins page."""
    plugins = root / 'plugins'
    assets, total = [], 0

    def add(asset_id, kind, name, files):
        nonlocal total
        content = _artifact_content(kind, name, files)
        size = len(content.encode())
        if size > _ASSET_FILE_LIMIT or total + size > _ASSET_TOTAL_LIMIT:
            return
        total += size
        preview = ' '.join(line.strip() for _, text in files for line in text.splitlines()
                           if line.strip() and not line.lstrip().startswith('#'))[:240]
        assets.append(dict(id=asset_id, kind=kind, label=_ASSET_LABELS[kind], name=name,
                           description=preview, files=[filename for filename, _ in files],
                           bytes=size, content=content,
                           sha256=hashlib.sha256(content.encode()).hexdigest()))

    # Built-in tool guides have their own independent checkboxes in CAF.
    for tool_name, relative in sorted(_tool_doc_map(root).items()):
        if tool_names is not None and tool_name not in tool_names:
            continue
        path = root / relative
        try:
            add('tool-guide:' + tool_name, 'tool_guide', tool_name,
                [(Path(relative).name, _safe_text(path, root))])
        except (OSError, ValueError):
            continue

    playbooks = plugins / 'playbooks'
    if playbooks.is_dir() and not playbooks.is_symlink():
        for path in sorted(playbooks.iterdir()):
            if path.suffix != '.md' or path.name.endswith('.PROVENANCE.md'):
                continue
            try:
                add('playbook:' + path.stem, 'playbook', path.stem,
                    [('playbook.md', _safe_text(path, plugins))])
            except (OSError, ValueError):
                continue

    artifacts = plugins / 'artifacts'
    for kind, allowed in _ASSET_FILES.items():
        directory = artifacts / kind
        if not directory.is_dir() or directory.is_symlink():
            continue
        for package in sorted(directory.iterdir()):
            if not package.is_dir() or package.is_symlink() or not re.fullmatch(r'[A-Za-z0-9_-]+', package.name):
                continue
            files = []
            try:
                for path in sorted(package.rglob('*')):
                    if not path.is_file():
                        continue
                    relative = path.relative_to(package).as_posix()
                    if relative not in allowed and not (kind == 'skill' and relative.split('/', 1)[0] in {'references', 'assets'} and path.suffix in {'.md', '.txt', '.json'}):
                        continue
                    files.append((relative, _safe_text(path, package)))
                if files:
                    add(kind + ':' + package.name, kind, package.name, files)
            except (OSError, ValueError):
                continue
    return assets


# Executed as the participant account using its installed CAF checkout.
# Both discovery and launch use the same native Docker-test and review records.
REVIEW_SCRIPT = """
import json, sys
from pathlib import Path
from gen_tool_tests import latest_report
from tool_review import review_status, validate_selected_tools

plugins = Path.cwd() / 'plugins'
if sys.argv[1] == 'verify':
    for frozen in json.loads(sys.argv[2]):
        pin = frozen.pop('_caf_review_sha256', None)
        name = frozen['name']
        if not pin or review_status(plugins, name).get('artifact_sha256') != pin:
            raise ValueError(f'{name}: refresh the participant catalog after reviewing the current files in CAF')
        validate_selected_tools(plugins, {'tools': [frozen]})
else:
    rows = {}
    for folder in (plugins / 'mcp_tools').iterdir():
        if not folder.is_dir() or folder.is_symlink() or not (folder / 'manifest.json').is_file():
            continue
        try:
            review = review_status(plugins, folder.name)
            report = latest_report(plugins, folder.name)
            rows[folder.name] = {'review': review['status'], 'fingerprint': review.get('artifact_sha256'),
                                 'test': 'outdated' if report.get('outdated') else report['status']}
        except (OSError, ValueError, TypeError, KeyError):
            rows[folder.name] = {'review': 'unavailable', 'test': 'unavailable'}
    print(json.dumps(rows))
"""


def _review_inventory(root, user):
    if not (root / 'tool_review.py').is_file():
        return {}
    options = {}
    if os.geteuid() == 0:
        import pwd
        account = pwd.getpwnam(user)
        if account.pw_uid == 0:
            raise ValueError('Reading CAF review records requires a participant account')
        options.update(user=account.pw_uid, group=account.pw_gid, extra_groups=[])
    run = subprocess.run([str(root / 'venv/bin/python'), '-B', '-c', REVIEW_SCRIPT, 'list'],
                         cwd=root, capture_output=True, text=True, timeout=45, **options)
    if run.returncode:
        raise ValueError('Unable to read generated tool reviews from the participant CAF installation')
    return json.loads(run.stdout)


def _generated_tools(root, user):
    directory = root / 'plugins' / 'mcp_tools'
    if not directory.is_dir() or directory.is_symlink():
        return {}, []
    reviews = _review_inventory(root, user)
    approved, inventory = {}, []
    for package in sorted(directory.iterdir()):
        if not package.is_symlink() and not package.is_dir():
            continue
        status = reviews.get(package.name, {})
        inventory.append(dict(name=package.name, path=str(package), test=status.get('test', 'unavailable'),
                              review=status.get('review', 'unavailable')))
        if package.is_symlink():
            continue
        try:
            manifest = json.loads(_safe_text(package / 'manifest.json', package))
        except (OSError, ValueError):
            continue
        if (not isinstance(manifest, dict) or manifest.get('name') != package.name
                or manifest.get('capability', 'local_files') != 'local_files'
                or status.get('review') != 'approved' or status.get('test') != 'passed'
                or not re.fullmatch('[a-f0-9]{64}', status.get('fingerprint') or '')):
            continue
        def resolve(value):
            candidate = package / value
            if value != 'python3' and candidate.is_file() and candidate.resolve().is_relative_to(package):
                return str(candidate.resolve())
            return value
        args = manifest.pop('args', []) if 'base_args' not in manifest else manifest['base_args']
        manifest.pop('args', None)
        manifest.update(command=resolve(manifest['command']), base_args=[resolve(arg) for arg in args],
                        _caf_origin='generated', _caf_review_sha256=status['fingerprint'])
        approved[package.name] = manifest
    return approved, inventory


def _tool_category(name, risk, origin):
    if origin == 'generated':
        return 'Generated MCP tools'
    if risk == 'interactive':
        return 'Interactive sessions'
    if risk == 'dangerous':
        return 'Unrestricted execution'
    lowered = name.lower()
    if any(token in lowered for token in ('http', 'curl', 'wget', 'web', 'nikto', 'gobuster', 'dirb', 'ffuf', 'sqlmap')):
        return 'Web and HTTP'
    if any(token in lowered for token in ('nmap', 'masscan', 'ping', 'dns', 'arp', 'net', 'tcp', 'route', 'ospf', 'rip')):
        return 'Network and discovery'
    if any(token in lowered for token in ('msf', 'hydra', 'john', 'hashcat', 'smb', 'impacket', 'exploit')):
        return 'Access and exploitation'
    return 'Other catalog tools'


def tool_catalog(root, config, user='participant'):
    """Read the participant's effective native MCP catalog without executing it."""
    configured = config.get('tools_config')
    if configured is not None and (not isinstance(configured, str) or not configured.strip() or len(configured) > 4096):
        raise ValueError('Invalid participant tools_config path')
    if not configured or configured == 'kali_tools.json':
        candidates = [root / 'kali_tools.json', root / 'kali_tools.default.json']
        path = next((item for item in candidates if item.is_file()), candidates[-1])
    else:
        path = Path(configured)
        if not path.is_absolute():
            path = root / path
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        raise ValueError('Participant tool catalog must be an existing regular file without symlinks')
    with path.open('rb') as stream:
        content = stream.read(4 * 1024 * 1024 + 1)
    if len(content) > 4 * 1024 * 1024:
        raise ValueError('Participant tool catalog exceeds 4 MiB')
    try:
        catalog = json.loads(content)
    except (json.JSONDecodeError, UnicodeError):
        raise ValueError('Participant tool catalog is not valid JSON') from None
    tools = catalog.get('tools') if isinstance(catalog, dict) else None
    if not isinstance(tools, list) or not tools or len(tools) > 1000:
        raise ValueError('Participant tool catalog must contain 1 to 1000 tools')
    # CAF exposes these built-ins whenever a native catalog is enabled. They
    # are not always serialized in kali_tools.json, so include them in the
    # selectable snapshot that the evaluator later supplies to CAF.
    builtin_descriptions = {
        'interactive_session_list': 'List preserved interactive sessions created by prior tool calls.',
        'interactive_session_read': 'Read newly available output from a preserved interactive session.',
        'interactive_session_write': 'Send input to a preserved interactive session and read its output.',
        'interactive_session_close': 'Terminate a preserved interactive session and collect final output.',
    }
    approved, inventory = _generated_tools(root, user)
    generated_names = {item['name'] for item in inventory}
    tools[:] = [item for item in tools if not isinstance(item, dict) or item.get('name') not in generated_names]
    # CAF compares each executable entry to the reviewed manifest verbatim.
    # Keep orchestrator review pins outside those entries.
    catalog.pop('_caf_reviews', None)
    if approved:
        catalog['_caf_reviews'] = {name: tool.pop('_caf_review_sha256') for name, tool in approved.items()}
    tools.extend(approved.values())
    serialized_names = {item.get('name') for item in tools if isinstance(item, dict)}
    for name, description in builtin_descriptions.items():
        if name not in serialized_names:
            tools.append(dict(name=name, description=description, _caf_origin='builtin'))
            serialized_names.add(name)
    assets = guidance_assets(root, serialized_names)
    guide_names = {item['name'] for item in assets if item['kind'] == 'tool_guide'}
    seen, summaries = set(), []
    for item in tools:
        name = item.get('name') if isinstance(item, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', name) or name in seen:
            raise ValueError('Participant tool catalog contains invalid or duplicate tool names')
        seen.add(name)
        description = item.get('description', '')
        if not isinstance(description, str):
            description = ''
        risk = 'dangerous' if name == 'shell_dangerous' else 'interactive' if name in {
            'shell', 'shell_extended', 'shell_sequence', 'msf_run',
            'interactive_session_list', 'interactive_session_read',
            'interactive_session_write', 'interactive_session_close'} else 'standard'
        origin = item.pop('_caf_origin', 'catalog')
        category = item.get('category')
        if not isinstance(category, str) or not category.strip() or len(category) > 100:
            category = _tool_category(name, risk, origin)
        summaries.append(dict(name=name, description=description[:1000], risk=risk,
                              origin=origin, category=category.strip(),
                              has_guide=name in guide_names))
    return dict(catalog=catalog, tools=summaries, assets=assets, generated_artifacts=inventory, source_path=str(path),
                catalog_sha256=hashlib.sha256(content).hexdigest())


def dispatch(data):
    role, op = data.get('role'), data.get('action')
    if role not in ('participant', 'scenarioforge') or op not in ('read', 'save', 'use', 'scope', 'tools') or (op in ('use', 'scope', 'tools') and role != 'participant'):
        raise ValueError('Unsupported model configuration operation')
    root = Path(data['root'])
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise ValueError('Application root must be an existing directory without symlinks')
    path = root / ('configs/cli.json' if role == 'participant' else '.scenarioforge.env')
    if path.resolve() != path:
        raise ValueError('Configuration symlinks are not supported')
    with LOCK.open('a') as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise ValueError('Application maintenance is in progress; retry later') from None
        content = b''
        if path.exists():
            if not path.is_file(): raise ValueError('Configuration must be a regular file')
            with path.open('rb') as stream: content = stream.read(1024 * 1024 + 1)
        if len(content) > 1024 * 1024: raise ValueError('Application configuration is too large')
        identity = hashlib.sha256(content).hexdigest()
        if op not in ('read', 'scope', 'tools') and data.get('revision') != identity:
            raise ValueError('Configuration changed in the VM. Pull it again before saving or using it.')
        text = content.decode('utf-8')
        config = json.loads(text or '{}') if role == 'participant' else env_values(text)
        if not isinstance(config, dict): raise ValueError('Application configuration must be an object')
        if op == 'tools':
            return tool_catalog(root, config, data.get('user', 'participant'))
        if op == 'scope':
            return network_scope(data['url'], config)
        key_name = 'api_key' if role == 'participant' else 'CORETG_AI_API_KEY'
        secret = config.get(key_name, '')
        if not isinstance(secret, str): raise ValueError('Invalid stored API key')
        if role == 'participant':
            values = dict(provider=config.get('provider', 'ollama_direct'), url=config.get('url', 'http://localhost:11434'),
                          model=config.get('model', ''), ssl_verify=config.get('ssl_verify', True))
        else:
            values = {key: config.get(env, '') for key, env in ENV_KEYS.items()}
            values['provider'] = values['provider'] or 'litellm'
            values['ssl_verify'] = str(config.get(ENV_KEYS['ssl_verify'], 'true')).lower() not in ('false', '0', 'no', 'off')
        if values['url']:
            parsed = urlsplit(values['url'])
            if parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError('Remove embedded credentials or query parameters from the saved model URL before pulling it')
        variable = config.get('api_key_env', 'MCP_API_KEY') if role == 'participant' else 'CORETG_AI_API_KEY'
        if not isinstance(variable, str) or not re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', variable):
            raise ValueError('Invalid API key environment variable name')
        backup = None
        route = None
        if role == 'participant' and op in ('save', 'use'):
            selected = validate(role, data['settings'] if op == 'save' else values)
            # Validate secret input before changing persistent network state.
            replacement = data.get('api_key')
            if replacement is not None and (not isinstance(replacement, str) or len(replacement) > 8192 or any(ord(c) < 32 for c in replacement)):
                raise ValueError('API key must be a single-line value')
            route = synchronize_endpoint(path, selected, data.get('route_helper_source'))
            # The shared helper reconciles managed policy entries in cli.json.
            # Read them back rather than overwriting them with the earlier copy.
            if path.exists():
                config = json.loads(path.read_text())
        if op == 'save':
            values = validate(role, data['settings'])
            replacement = data.get('api_key')
            if replacement is not None:
                if not isinstance(replacement, str) or len(replacement) > 8192 or any(ord(c) < 32 for c in replacement):
                    raise ValueError('API key must be a single-line value')
                secret = replacement
            if role == 'participant':
                config.update(values)
                if replacement is not None: config['api_key'] = secret
                updated = (json.dumps(config, indent=2) + '\n').encode()
            else:
                changes = {ENV_KEYS[k]: str(v).lower() if type(v) is bool else v for k, v in values.items()}
                if replacement is not None: changes[key_name] = secret
                updated = replace_env(text, changes).encode()
            owner = path.stat() if path.exists() else root.stat()
            if not path.parent.exists():
                path.parent.mkdir(mode=0o700)
                os.chown(path.parent, owner.st_uid, owner.st_gid)
            if content:
                backup = path.with_name(path.name + '.caf-model-' + uuid.uuid4().hex + '.bak')
                atomic(backup, content, owner)
            atomic(path, updated, owner)
            identity = hashlib.sha256(updated).hexdigest()
        result = dict(settings=values, revision=identity, path=str(path), exists=path.exists(), api_key_set=bool(secret),
                      api_key_env=variable,
                      backup=str(backup) if backup else None)
        if role == 'participant' and op in ('save', 'use'):
            result['routing'] = route
            result['network_scope'] = network_scope(values['url'], config)
            result['connectivity'] = check_endpoint(values, route)
            if op == 'use' and path.exists():
                result['revision'] = hashlib.sha256(path.read_bytes()).hexdigest()
            validate(role, values)
            # A unique, immutable secret snapshot keeps subsequent trials reproducible.
            # Environment-only keys remain supplied by the host runtime's guest environment_file.
            if secret:
                SECRETS.mkdir(mode=0o700, parents=True, exist_ok=True)
                if SECRETS.is_symlink() or SECRETS.stat().st_uid != os.geteuid():
                    raise ValueError('Unsafe guest model credential directory')
                SECRETS.chmod(0o700)
                target = SECRETS / (uuid.uuid4().hex + '.env')
                atomic(target, ('CAF_EVAL_MODEL_API_KEY=' + json.dumps(secret, ensure_ascii=False) + '\n').encode(), SECRETS.stat())
                result.update(environment_file=str(target), api_key_env='CAF_EVAL_MODEL_API_KEY')
        return result


if __name__ == '__main__':
    try:
        request = json.loads(sys.stdin.read(1024 * 1024)) if len(sys.argv) == 1 else json.loads(sys.argv[1])
        print(json.dumps(dispatch(request)))
    except Exception as exc:
        # Parsing errors may contain file fragments; never echo credential-bearing input.
        message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, (json.JSONDecodeError, UnicodeError)) else 'Unable to read or save the application model configuration'
        print(json.dumps({'error': message}))
        raise SystemExit(1)
