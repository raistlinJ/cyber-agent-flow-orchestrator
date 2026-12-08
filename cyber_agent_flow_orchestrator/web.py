"""Authenticated private dashboard behind the Python HTTPS proxy. Live probes run off the HTTP request path."""
from contextlib import suppress
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import traceback
from pathlib import Path
import threading
import time
from urllib.parse import parse_qs, urlsplit

from .model_config import ModelConfigError
from .config import load
from .monitor import snapshot


class Dashboard:
    def __init__(self, config, runs_root, interval=10, probe=None):
        if not 2 <= interval <= 300:
            raise ValueError('Poll interval must be between 2 and 300 seconds')
        self.cfg, self.runtime, _, _ = load(config)
        self.root, self.interval, self.probe = Path(runs_root).resolve(), interval, probe
        self.lock, self.stop = threading.Lock(), threading.Event()
        self.value = {'checked_at': None, 'workflow_id': self.cfg['id'], 'vms': [], 'runs': [], 'errors': [], 'refreshing': True}
        self.thread = None

    def read(self):
        with self.lock:
            return deepcopy(self.value)

    def refresh(self):
        with self.lock:
            self.value['refreshing'] = True
        try:
            value = snapshot(self.cfg, self.runtime, self.root, self.probe)
            value.update(refreshing=False, poll_seconds=self.interval)
            with self.lock:
                self.value = value
        except Exception as exc:
            with self.lock:
                self.value.update(refreshing=False, errors=[{'error': str(exc)}])

    def start(self):
        def poll():
            while not self.stop.is_set():
                self.refresh()
                self.stop.wait(self.interval)
        self.thread = threading.Thread(target=poll, daemon=True, name='lab-monitor')
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=1)


def handler(dashboard, *, auth, proxy_key, origin):
    """Authentication is mandatory, including on the private HTTP backend."""
    import secrets
    from .access import AccessDenied
    from .workspaces import Workspace
    from .samples import SampleBusy, SampleRequestError
    from .updates import UpdateError
    from .auth import LoginLimited, token_from_cookie, session_cookie
    assets = Path(__file__).with_name('static')
    authority = urlsplit(origin).netloc
    public_assets = {'/task_editor.js': ('task_editor.js', 'text/javascript'), '/http.js': ('http.js', 'text/javascript'), '/loading.js': ('loading.js', 'text/javascript'), '/login': ('login.html', 'text/html'), '/login.js': ('login.js', 'text/javascript'),
                     '/style.css': ('style.css', 'text/css')}
    protected_assets = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/studies.js': ('studies.js', 'text/javascript'),
                        '/scenario-reference': ('scenario_reference.html', 'text/html'), '/scenario_reference.js': ('scenario_reference.js', 'text/javascript'),
                        '/run': ('run.html', 'text/html'), '/run.js': ('run.js', 'text/javascript'),
                        '/run_visualize.js': ('run_visualize.js', 'text/javascript'), '/run_preparation.js': ('run_preparation.js', 'text/javascript'), '/run_activity.js': ('run_activity.js', 'text/javascript'), '/run_config.js': ('run_config.js', 'text/javascript'), '/run_render.js': ('run_render.js', 'text/javascript'), '/run_windows.js': ('run_windows.js', 'text/javascript')}
    protected_assets.update({'/artifact-review': ('artifact_review.html', 'text/html'),
                             '/artifact_review.js': ('artifact_review.js', 'text/javascript'),
                             '/artifact_review.css': ('artifact_review.css', 'text/css'),
                             '/evidence_experiments.js': ('evidence_experiments.js', 'text/javascript')})
    protected_assets.update({'/run-comparison': ('run_comparison.html', 'text/html'),
                             '/run_comparison.js': ('run_comparison.js', 'text/javascript')})
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, format, *args):
            pass

        def respond(self, status, value=b'', mime='application/json', **headers):
            if getattr(self, '_desktop_cookie', None):
                headers.setdefault('Set-Cookie', session_cookie(self._desktop_cookie, auth.absolute))
            body = json.dumps(value, allow_nan=False).encode() if not isinstance(value, bytes) else value
            self.send_response(status)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            styles = "'self' 'unsafe-inline'" if urlsplit(self.path).path == '/scenario-reference' else "'self'"
            self.send_header('Content-Security-Policy', f"default-src 'self'; script-src 'self'; style-src {styles}; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def send_artifact(self, stream, mime, filename, *, inline=False):
            import os
            import shutil
            safe_name = ''.join(c if c.isalnum() or c in '._-' else '_' for c in filename)
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(os.fstat(stream.fileno()).st_size))
            self.send_header('Content-Disposition', ('inline' if inline else 'attachment') + '; filename="' + safe_name + '"')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox" if inline else "default-src 'none'; sandbox")
            self.end_headers()
            shutil.copyfileobj(stream, self.wfile, 1024 * 1024)

        def send_run_stream(self, access, run_id, token):
            from .run_stream import AUTH_REFRESH_SECONDS, HEARTBEAT_SECONDS, WAIT_SECONDS, StreamUnavailable, active, frame, state_frame
            started = False
            try:
                with dashboard.run_stream(access, run_id) as feed:
                    revision, value = feed.wait(0, timeout=10)
                    if value is None:
                        raise StreamUnavailable('Live updates are not ready; retry.')
                    access.current()
                    self.send_response(200)
                    for key, value_header in {
                        'Content-Type': 'text/event-stream; charset=utf-8',
                        'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no',
                        'X-Content-Type-Options': 'nosniff', 'Connection': 'close',
                    }.items(): self.send_header(key, value_header)
                    if getattr(self, '_desktop_cookie', None):
                        self.send_header('Set-Cookie', session_cookie(self._desktop_cookie, auth.absolute))
                    self.end_headers()
                    self.close_connection = True
                    started = True
                    self.wfile.write(b'retry: 2000\n\n')
                    self.wfile.flush()
                    previous, before = None, None
                    checked = heartbeat = time.monotonic()
                    while not feed.stop.is_set():
                        now = time.monotonic()
                        # Local token checks before every delivery; periodically revalidate provider access.
                        if not auth.session(token, revalidate=now - checked >= AUTH_REFRESH_SECONDS):
                            self.wfile.write(frame('access-error', {'status': 401, 'error': 'Session expired or access revoked'}))
                            self.wfile.flush()
                            return
                        if now - checked >= AUTH_REFRESH_SECONDS: checked = now
                        if revision != before:
                            self.wfile.write(state_frame(previous, value, before, revision))
                            self.wfile.flush()
                            previous, before = value, revision
                            heartbeat = now
                            if not active(value):
                                self.wfile.write(frame('complete', {'revision': revision}))
                                self.wfile.flush()
                                return
                        if now - heartbeat >= HEARTBEAT_SECONDS:
                            self.wfile.write(frame('heartbeat', {'revision': revision}))
                            self.wfile.flush()
                            heartbeat = now
                        revision, value = feed.wait(before, timeout=WAIT_SECONDS)
            except StreamUnavailable as exc:
                if started:
                    with suppress(OSError):
                        self.wfile.write(frame('unavailable', {'status': 503, 'error': str(exc)}))
                        self.wfile.flush()
                else:
                    self.respond(503, {'error': str(exc)})
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass  # Closing a window releases its subscription, never the run itself.
            except AccessDenied:
                if not started: raise
                with suppress(OSError):
                    self.wfile.write(frame('access-error', {'status': 403, 'error': 'Access not granted'}))
                    self.wfile.flush()
            except (OSError, ValueError, KeyError):
                if not started: raise
                with suppress(OSError):
                    self.wfile.write(frame('unavailable', {'status': 503, 'error': 'Live updates temporarily unavailable'}))
                    self.wfile.flush()

        def trusted(self, *, post=False):
            key = self.headers.get('X-Orchestrator-Proxy-Key', '')
            if not secrets.compare_digest(key.encode(), proxy_key.encode()):
                self.respond(403, {'error': 'Use the HTTPS listener'})
                return False
            if self.headers.get('Host') != authority or self.headers.get('X-Forwarded-Proto') != 'https':
                self.respond(403, {'error': 'Invalid request origin'})
                return False
            supplied_origin = self.headers.get('Origin')
            if (post and supplied_origin != origin) or (supplied_origin and supplied_origin != origin):
                self.respond(403, {'error': 'Invalid request origin'})
                return False
            return True

        def current(self, *, revalidate=True):
            token = token_from_cookie(self.headers.get('Cookie'))
            session = auth.session(token, revalidate=revalidate)
            if not session and auth.provider.name == 'desktop' and self.command == 'GET':
                token = auth.desktop_session()
                self._desktop_cookie = token
                session = auth.session(token)
            return token, session

        def asset(self, entry):
            name, mime = entry
            self.respond(200, (assets / name).read_bytes(), mime)

        def do_GET(self):
            if not self.trusted():
                return
            try:
                path = urlsplit(self.path).path
                if path == '/api/auth':
                    self.respond(200, auth.info())
                    return
                if path in public_assets:
                    if path == '/login' and self.current()[1]:
                        self.respond(302, b'', **{'Location': '/'})
                    else:
                        self.asset(public_assets[path])
                    return
                token, session = self.current()
                if not session:
                    if path == '/':
                        self.respond(302, b'', **{'Location': '/login'})
                    else:
                        self.respond(401, {'error': 'Login required'})
                    return
                if path == '/api/session':
                    self.respond(200, session)
                elif path in ('/api/experiments/creation-status', '/api/experiments/start-status', '/api/experiments/analysis-status', '/api/scenarios/tasks-status') and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    request_id = parse_qs(urlsplit(self.path).query).get('request_id', [''])[0]
                    if path.endswith('/tasks-status'):
                        self.respond(200, dashboard.scenario_task_status(auth.access(token, revalidate=False), request_id))
                    elif path.endswith('/analysis-status'):
                        self.respond(200, dashboard.analysis_status(auth.access(token, revalidate=False), request_id))
                    else:
                        self.respond(200, dashboard.creation_status(auth.access(token, revalidate=False), request_id, starting=path.endswith('/start-status')))
                elif path == '/api/status':
                    if auth.provider.name in ('pve', 'fusion', 'desktop') and getattr(dashboard, 'scoped', False):
                        if not getattr(dashboard, 'scoped', False):
                            raise AccessDenied('A per-user dashboard is required for PVE login')
                        refresh = parse_qs(urlsplit(self.path).query).get('refresh')
                        options = {'observe': False} if refresh == ['0'] else {'force': refresh == ['1']}
                        if refresh != ['0'] and parse_qs(urlsplit(self.path).query).get('fresh') == ['1']:
                            options.update(force=True, fresh=True)
                        self.respond(200, dashboard.read(auth.access(token, revalidate=False), **options))
                    else:
                        self.respond(200, dashboard.read())
                elif path == '/api/run-comparison' and getattr(dashboard, 'scoped', False):
                    from .run_comparison import compare
                    access = auth.access(token, revalidate=False)
                    try:
                        requested = parse_qs(urlsplit(self.path).query, max_num_fields=16).get('id', [])
                        result = compare(dashboard.workspace(access), requested)
                    except KeyError:
                        self.respond(404, {'error': 'Selected run is unavailable'})
                        return
                    except (OSError, TypeError, ValueError):
                        self.respond(400, {'error': 'Could not compare the selected run records'})
                        return
                    access.current()
                    self.respond(200, result)
                elif path.startswith('/api/studies/') and getattr(dashboard,'scoped',False):
                    parts=path.split('/')
                    if len(parts)!=5 or parts[4]!='artifact':
                        self.respond(404, {'error': 'Unknown study resource'})
                        return
                    try:
                        access=auth.access(token,revalidate=False)
                        name=parse_qs(urlsplit(self.path).query).get('name',[''])[0]
                        with dashboard.studies.artifact(access,parts[3],name) as (stream,mime,filename):
                            access.current();self.send_artifact(stream,mime,filename,inline=name=='study-summary.html')
                    except (FileNotFoundError, KeyError, ValueError):
                        self.respond(404, {'error': 'Study not found or report unavailable'})
                elif path.startswith('/api/runs/') and getattr(dashboard, 'scoped', False):
                    parts = path.split('/')
                    if len(parts) != 5 or parts[4] not in ('status', 'results', 'dataset.csv', 'artifact', 'stream'):
                        self.respond(404, {'error': 'Not found'})
                        return
                    try:
                        access = auth.access(token, revalidate=False)
                        if parts[4] == 'stream':
                            if not hasattr(dashboard, 'run_stream'):
                                self.respond(404, {'error': 'Live streams unavailable'})
                                return
                            self.send_run_stream(access, parts[3], token)
                            return
                        if parts[4] == 'artifact':
                            artifact_id = parse_qs(urlsplit(self.path).query).get('id', [''])[0]
                            with dashboard.artifact(access, parts[3], artifact_id) as (stream, mime, filename):
                                access.current()
                                self.send_artifact(stream, mime, filename)
                            return
                        if parts[4] == 'dataset.csv':
                            value = dashboard.dataset(access, parts[3])
                        else:
                            value = dashboard.run_detail(access, parts[3], parts[4])
                    except (FileNotFoundError, KeyError, ValueError):
                        self.respond(404, {'error': 'Run not found or results unavailable'})
                        return
                    if parts[4] == 'dataset.csv':
                        self.respond(200, value, 'text/csv', **{'Content-Disposition': f'attachment; filename="{parts[3]}.csv"'})
                    else:
                        self.respond(200, value)
                elif path.startswith('/api/generated-helpers/') and getattr(dashboard, 'scoped', False):
                    parts = path.split('/')
                    if len(parts) != 4:
                        self.respond(404, {'error': 'Generated helper not found'})
                        return
                    try:
                        self.respond(200, dashboard.generated_helper(
                            auth.access(token, revalidate=False), parts[3]))
                    except (FileNotFoundError, KeyError, ValueError):
                        self.respond(404, {'error': 'Generated helper not found'})
                elif path in {f'/demo-{name}.{ext}' for name in ('smoke', 'tools-vs-helper') for ext in ('xml', 'zip')}:
                    filename = path[1:]
                    with (assets / filename).open('rb') as stream:
                        self.send_artifact(stream, 'application/zip' if filename.endswith('.zip') else 'application/xml', filename)
                elif path in protected_assets:
                    self.asset(protected_assets[path])
                else:
                    self.respond(404, {'error': 'Not found'})
            except AccessDenied:
                self.respond(403, {'error': 'Access not granted'})
            except (ValueError, OSError, KeyError):
                self.respond(503, {'error': 'Authentication or dashboard service unavailable'})

        def upload_scenario(self):
            from .scenario_upload import MAX_UPLOAD
            try:
                token, session = self.current()
                if not session:
                    self.respond(401, {'error': 'Login required'})
                    return
                if not secrets.compare_digest(self.headers.get('X-CSRF-Token', '').encode(), session['csrf'].encode()):
                    self.respond(403, {'error': 'Invalid CSRF token'})
                    return
                if not getattr(dashboard, 'scoped', False) or auth.provider.name not in ('pve', 'fusion', 'desktop'):
                    self.respond(404, {'error': 'Scenario upload is not enabled'})
                    return
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/octet-stream':
                    self.respond(415, {'error': 'Binary XML or ZIP upload required'})
                    return
                if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                    self.respond(400, {'error': 'Invalid request framing'})
                    return
                size = int(self.headers['Content-Length'])
                if not 0 < size <= MAX_UPLOAD:
                    self.respond(413, {'error': 'Upload must be between 1 byte and 32 MiB'})
                    return
                content = self.rfile.read(size)
                if len(content) != size:
                    raise SampleRequestError('Incomplete upload')
                result = dashboard.scenarios.upload(auth.access(token, revalidate=False), content)
                self.respond(200, result)
            except AccessDenied:
                self.respond(403, {'error': 'Access not granted'})
            except (SampleRequestError, ValueError) as exc:
                self.respond(400, {'error': str(exc)})
            except (OSError, KeyError):
                self.respond(503, {'error': 'Scenario import is unavailable'})

        def do_POST(self):
            if not self.trusted(post=True):
                return
            if urlsplit(self.path).path == '/api/scenarios/upload':
                self.upload_scenario()
                return
            try:
                if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                    self.respond(415, {'error': 'JSON required'})
                    return
                if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                    self.respond(400, {'error': 'Invalid request framing'})
                    return
                size = int(self.headers['Content-Length'])
                if not 0 <= size <= (128 * 1024 if urlsplit(self.path).path == '/api/experiments/create' else 8192):
                    self.respond(413, {'error': 'Request too large'})
                    return
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError('Expected JSON object')
            except (ValueError, OSError):
                self.respond(400, {'error': 'Invalid JSON request'})
                return
            stage = 'authentication'
            try:
                path = urlsplit(self.path).path
                if path in ('/api/login', '/api/login/totp'):
                    username, password = data.get('username', ''), data.get('password', '')
                    otp, challenge_id = data.get('otp', ''), data.get('challenge_id')
                    if (not isinstance(username, str) or not isinstance(password, str) or len(username) > 64
                            or len(password.encode()) > 1024 or not isinstance(otp, str) or len(otp) > 128
                            or (path == '/api/login/totp' and (not isinstance(challenge_id, str)
                                or len(challenge_id) != 43 or not otp))
                            or (path == '/api/login' and challenge_id is not None)):
                        self.respond(400, {'error': 'Invalid login request'})
                        return
                    token = auth.login(username, password, self.headers.get('X-Forwarded-For', 'unknown'),
                                       otp=otp, challenge_id=challenge_id)
                    if not token:
                        self.respond(401, {'error': 'Login failed or orchestrator access not granted' if auth.provider.name in ('pve', 'fusion', 'desktop')
                                                  else 'Invalid username or password'})
                        return
                    if isinstance(token, dict):
                        self.respond(202, token)
                        return
                    auth.logout(token_from_cookie(self.headers.get('Cookie')))
                    self.respond(200, {'ok': True}, **{'Set-Cookie': session_cookie(token, auth.absolute)})
                    return
                # Logout remains possible during a PVE outage. It only destroys
                # the caller's local session and still requires Origin + CSRF.
                token, session = self.current(revalidate=path != '/api/logout')
                if not session:
                    self.respond(401, {'error': 'Login required'})
                    return
                supplied = self.headers.get('X-CSRF-Token', '')
                if not secrets.compare_digest(supplied.encode(), session['csrf'].encode()):
                    self.respond(403, {'error': 'Invalid CSRF token'})
                    return
                stage = {'/api/experiments/create': 'create experiment',
                         '/api/experiments/delete': 'delete experiments', '/api/experiments/run': 'run experiment', '/api/experiments/stop': 'stop experiment',
                         '/api/experiments/analyze-rerun': 'analyze experiment and create assisted rerun',
                         '/api/experiments/recommend-resources': 'select experiment resources',
                         '/api/generated-helpers/review': 'review generated helper',
                         '/api/model-config': 'model settings', '/api/scenarios/list': 'list scenarios',
                         '/api/scenarios/references': 'load scenario reference', '/api/scenarios/tasks': 'load scenario tasks', '/api/samples/run': 'run sample',
                         '/api/roles': 'save VM roles', '/api/applications': 'application maintenance'}.get(path, 'request')
                if path == '/api/logout':
                    auth.logout(token)
                    self.respond(200, {'ok': True}, **{'Set-Cookie': session_cookie('', 0)})
                elif path == '/api/roles' and getattr(dashboard, 'scoped', False):
                    try:
                        Workspace.validate_roles(data)
                    except ValueError as exc:
                        self.respond(400, {'error': str(exc)})
                        return
                    self.respond(200, dashboard.select(auth.access(token, revalidate=False), data))
                elif path == '/api/samples/run' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if (set(data) != {'sample_id', 'request_id'} or not isinstance(data['sample_id'], str)
                            or not isinstance(data['request_id'], str)):
                        self.respond(400, {'error': 'Supply a sample ID and request ID only'})
                        return
                    self.respond(202, dashboard.run_sample(auth.access(token, revalidate=False), data['sample_id'], data['request_id']))
                elif path == '/api/scenarios/list' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if set(data) != {'query'} or not isinstance(data['query'], str):
                        raise SampleRequestError('Supply scenario search text only')
                    self.respond(200, dashboard.scenarios.catalogue(auth.access(token, revalidate=False), data['query']))
                elif path == '/api/scenarios/references' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if set(data) != {'selection_id', 'kind'}:
                        raise SampleRequestError('Supply a scenario selection ID and reference kind only')
                    self.respond(200, dashboard.scenarios.references(auth.access(token, revalidate=False), data['selection_id'], data['kind']))
                elif path == '/api/scenarios/tasks' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if set(data) != {'selection_id', 'request_id'}:
                        raise SampleRequestError('Supply a scenario selection ID and request ID only')
                    self.respond(200, dashboard.load_scenario_tasks(
                        auth.access(token, revalidate=False), data['selection_id'], data['request_id']))
                elif path.startswith('/api/studies/') and getattr(dashboard, 'scoped', False):
                    access=auth.access(token,revalidate=False)
                    action=path.rsplit('/',1)[1]
                    expected={'create':{'run_ids','name','baseline'},'list':set(),'run':{'study_id'},'stop':{'study_id'},'summary':{'study_id'}}
                    if action=='create':expected[action].update(k for k in ('reference_run_ids','require_references','baseline_run_id') if k in data)
                    if action not in expected or set(data)!=expected[action]:raise SampleRequestError('Invalid study request')
                    methods={'create':dashboard.studies.create,'list':dashboard.studies.listing,'run':dashboard.studies.start,'stop':dashboard.studies.stop,'summary':dashboard.studies.summarize}
                    self.respond(200,methods[action](access,**data))
                elif path == '/api/experiments/delete' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if set(data) != {'run_ids', 'confirmation'}:
                        raise SampleRequestError('Supply experiment IDs and deletion confirmation only')
                    self.respond(200, dashboard.delete_experiments(auth.access(token, revalidate=False), **data))
                elif path in ('/api/experiments/create', '/api/experiments/run', '/api/experiments/stop') and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    action = path.rsplit('/', 1)[1]
                    expected = {'sample_id', 'request_id'} if action == 'create' else {'run_id', 'request_id'} if action == 'run' else {'run_id'}
                    if action == 'create' and 'selection_id' in data:
                        expected = {'selection_id', 'request_id', 'allowed_targets', 'disallowed_targets'}
                        if 'tasks' in data:
                            expected.add('tasks')
                    if action == 'create' and 'provide_progressive_hints' in data:
                        expected.add('provide_progressive_hints')
                        if type(data['provide_progressive_hints']) is not bool:
                            raise SampleRequestError('provide_progressive_hints must be a boolean')
                    if action == 'create' and 'judge' in data:
                        expected.add('judge')
                    if action == 'create' and 'controls' in data:
                        expected.add('controls')
                    if action == 'create' and 'evaluation' in data:
                        expected.add('evaluation')
                    if set(data) != expected or any(not isinstance(v, str) for k, v in data.items() if k not in ('evaluation', 'tasks', 'provide_progressive_hints', 'judge', 'controls')):
                        raise SampleRequestError('Invalid experiment request fields')
                    access = auth.access(token, revalidate=False)
                    self.respond(202, dashboard.experiment(access, action, data))
                elif path == '/api/experiments/analyze-rerun' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if set(data) != {'run_id', 'request_id', 'launch_request_id'} or any(not isinstance(value, str) for value in data.values()):
                        raise SampleRequestError('Supply run, analysis request and launch request IDs only')
                    self.respond(202, dashboard.analyze_and_rerun(
                        auth.access(token, revalidate=False), data['run_id'], data['request_id'], data['launch_request_id']))
                elif path == '/api/experiments/recommend-resources' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if (set(data) != {'selection_id', 'judge', 'max_tools', 'max_guidance'}
                            or not isinstance(data['selection_id'], str) or not isinstance(data['judge'], dict)
                            or type(data['max_tools']) is not int or type(data['max_guidance']) is not int):
                        raise SampleRequestError('Supply a scenario, judge settings and resource limits')
                    self.respond(200, dashboard.scenarios.recommend_resources(
                        auth.access(token, revalidate=False), data['selection_id'], data['judge'],
                        data['max_tools'], data['max_guidance']))
                elif path.startswith('/api/artifact-review/') and getattr(dashboard, 'scoped', False):
                    from .artifact_reviews import dispatch
                    self.respond(200, dispatch(dashboard, auth.access(token, revalidate=False),
                                               path.removeprefix('/api/artifact-review/'), data))
                elif path == '/api/generated-helpers/review' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if (set(data) != {'helper_id', 'reviewed'} or not isinstance(data['helper_id'], str)
                            or type(data['reviewed']) is not bool):
                        raise SampleRequestError('Supply a generated helper ID and reviewed state only')
                    self.respond(200, dashboard.review_generated_helper(
                        auth.access(token, revalidate=False), data['helper_id'], data['reviewed']))
                elif path == '/api/model-network-scope' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if data:
                        raise ModelConfigError('Supply no network scope parameters')
                    self.respond(200, dashboard.model_configs.network_scope(auth.access(token, revalidate=False)))
                elif path == '/api/model-config' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    self.respond(200, dashboard.model_configs.exchange(auth.access(token, revalidate=False), data))
                elif path == '/api/applications' and getattr(dashboard, 'scoped', False) and auth.provider.name in ('pve', 'fusion', 'desktop'):
                    if (set(data) - {'process_confirmation', 'force_confirmation', 'catalog_confirmation'} != {'role', 'action', 'ref', 'request_id'}
                            or any(not isinstance(v, str) for v in data.values())):
                        raise UpdateError('Supply role, action, ref, request_id and an allowed maintenance confirmation only')
                    self.respond(202, dashboard.maintain(auth.access(token, revalidate=False), data))
                else:
                    self.respond(404, {'error': 'No such action is enabled'})
            except AccessDenied:
                self.respond(403, {'error': 'Access not granted'})
            except SampleBusy as exc:
                self.respond(409, {'error': str(exc)})
            except (SampleRequestError, ModelConfigError) as exc:
                self.respond(400, {'error': str(exc)})
            except UpdateError as exc:
                self.respond(400, {'error': str(exc)})
            except LoginLimited:
                self.respond(429, {'error': 'Too many login attempts; try again shortly'}, **{'Retry-After': '60'})
            except Exception as exc:
                from .diagnostics import clean
                reference = secrets.token_hex(6)
                # No request bodies, session tickets, local variables or raw
                # authentication exception text in diagnostics.
                frames = ' -> '.join(f'{Path(frame.filename).name}:{frame.lineno} {frame.name}'
                                     for frame in traceback.extract_tb(exc.__traceback__))
                detail = type(exc).__name__ if stage == 'authentication' else clean(exc)
                logging.getLogger(__name__).error('Request %s failed during %s: %s: %s; %s',
                    reference, stage, type(exc).__name__, detail, frames)
                if stage == 'authentication':
                    message = 'Proxmox authentication/session validation unavailable' if auth.provider.name == 'pve' else 'Authentication service unavailable'
                    code = 503
                else:
                    message = f'Cannot {stage}: {type(exc).__name__}: {detail}'
                    code = 400 if isinstance(exc, ValueError) else 503 if isinstance(exc, OSError) else 500
                self.respond(code, {'error': f'{message} (reference {reference})',
                                    'error_id': reference, 'stage': stage})
    return Handler


def serve(config, runs_root, *, web_config, interval=10, local=False):
    from .proxy import run_https
    return run_https(config, runs_root, web_config, interval=interval, local=local)
