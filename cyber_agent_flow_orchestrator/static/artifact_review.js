'use strict';
const byId = id => document.getElementById(id);
const query = new URLSearchParams(location.search);
const kinds = ['playbook', 'tool', 'skill', 'lora_suggestion'];
let requestToken, sourceId, item, candidates = [], busy = false;
const terminalNativeStates = new Set(['completed', 'completed_with_errors', 'failed', 'interrupted', 'cancelled']);
const resultRefreshIntervalMs = 30000;
const maxResultRefreshes = 2160; // 18 hours at the interval above.
let resultRecordId = null, resultRefreshTimer = null, resultRefreshes = 0, resultLoading = false;

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}
function notice(text) { byId('review-status').textContent = text; }
async function request(action, body) {
  const response = await fetch('/api/artifact-review/' + action, {
    method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': requestToken},
    body: JSON.stringify(body)
  });
  const data = await dashboardJSON(response);
  if (!response.ok) throw Error(data.error || 'Request failed');
  return data;
}
function setBusy(value) {
  busy = value;
  document.querySelectorAll('form button, #execute, #analyze, #prepare-live, #select-top').forEach(b => b.disabled = value);
}
function show(id) { byId(id).hidden = false; }
function paragraphs(target, lines) {
  byId(target).replaceChildren(...lines.map(line => element('p', line)));
}
function showAnalysis(lines) {
  show('analysis');
  paragraphs('analysis-text', lines.length ? lines : ['The saved run has no model analysis yet.']);
}
function linkTo(id, name) {
  const a = element('a', name);
  a.href = '/artifact-review?id=' + encodeURIComponent(id);
  return a;
}
function showCandidates(rows) {
  candidates = rows;
  const eligibleCount = rows.filter(c => c.eligible && c.kind !== 'lora_suggestion').length;
  byId('keep-top').max = String(eligibleCount);
  byId('keep-top').value = String(Math.min(3, eligibleCount));
  byId('candidate-list').replaceChildren(...rows.map(c => {
    const div = element('div', '');
    const label = element('label', '');
    label.className = 'candidate-choice';
    const choice = document.createElement('input');
    choice.type = 'checkbox'; choice.value = c.id;
    choice.disabled = !c.eligible || c.kind === 'lora_suggestion';
    label.append(choice, element('strong', c.name || c.id), element('span', c.kind + ' · ' + c.status));
    div.append(label, element('p', c.description || ''));
    if (c.preview) {
      const detail = element('details', ''); detail.append(element('summary', 'Preview'), element('pre', c.preview));
      div.append(detail);
    }
    return div;
  }));
  if (!rows.length) paragraphs('candidate-list', ['No candidates were accepted. You can save a baseline-only experiment.']);
}
function selectTopCandidates() {
  const count = Number(byId('keep-top').value);
  const available = candidates.filter(c => c.eligible && c.kind !== 'lora_suggestion');
  if (!Number.isInteger(count) || count < 0 || count > available.length) {
    failure(Error('Choose a valid number of artifacts to enable.')); return;
  }
  const eligible = available.slice(0, count);
  const chosen = new Set(eligible.map(c => c.id));
  for (const input of byId('candidate-list').querySelectorAll('input[type=checkbox]')) input.checked = chosen.has(input.value);
  notice(eligible.length + ' validated artifact' + (eligible.length === 1 ? '' : 's') + ' selected. Review the previews before saving.');
}
function score(summary) {
  return summary && Number.isInteger(summary.flags_recovered) && Number.isInteger(summary.flags_available)
    ? summary.flags_recovered + ' of ' + summary.flags_available + ' flags credited' : 'Score unavailable';
}
function scheduleResultRefresh(status) {
  clearTimeout(resultRefreshTimer);
  if (!resultRecordId || terminalNativeStates.has(status) || resultRefreshes >= maxResultRefreshes) return;
  resultRefreshTimer = setTimeout(() => refreshResult(), resultRefreshIntervalMs);
}
async function refreshResult() {
  if (!resultRecordId || resultLoading) return;
  resultLoading = true;
  clearTimeout(resultRefreshTimer);
  byId('refresh-result').disabled = true;
  try {
    resultRefreshes++;
    await openRecord(resultRecordId);
    byId('review-error').hidden = true;
  } catch (error) {
    byId('native-result-status').textContent = 'Could not refresh this run: ' + error.message;
    scheduleResultRefresh('running');
  } finally {
    resultLoading = false;
    byId('refresh-result').disabled = false;
  }
}
async function openRecord(id) {
  const data = await request('open', {id});
  item = data.item; const view = data.view;
  byId('review-title').textContent = item.name;
  notice([item.provenance, item.venue && 'Rerun on ' + item.venue].filter(Boolean).join(' · '));
  const liveResult = item.type === 'result' && Boolean(view.native_run_id);
  if (['source','result','review'].includes(item.type) && !liveResult) {
    sourceId = item.type !== 'review' || item.operation === 'analyze' ? id : item.base;
    showAnalysis(view.analysis || []);
    if (view.baseline) byId('analysis-text').prepend(element('p', 'Baseline · ' + score(view.baseline)));
    if (item.type !== 'review' && !view.analysis_complete) show('analyze');
    if (item.type !== 'review' || item.operation === 'analyze') show('generation');
    if (item.type === 'review') {
      show('choices'); showCandidates(view.candidates || []);
      byId('experiment-name').value = item.name + ' comparison';
    }
  } else if (item.type === 'experiment') {
    show('saved');
    byId('experiment-info').textContent = 'Enabled artifacts: ' + (item.enabled.join(', ') || 'none (baseline)') + '.';
  }
  if (item.type === 'result') {
    show('scores'); paragraphs('score-text', [
      'Baseline · ' + score(view.baseline), 'Selected artifacts · ' + score(view.confirmation)
    ]);
    if (view.native_run_id) {
      resultRecordId = id;
      const status = view.status || 'queued';
      const statusNode = byId('native-result-status');
      statusNode.textContent = 'Native comparison: ' + status.replaceAll('_', ' ') + '.';
      statusNode.hidden = false;
      show('refresh-result');
      const link = byId('native-run-link');
      const complete = terminalNativeStates.has(status);
      link.href = '/run?view=' + (complete ? 'results' : 'progress') + '&run=' + encodeURIComponent(view.native_run_id);
      link.textContent = complete ? 'Open run results' : 'Open run progress';
      link.hidden = false;
      const comparison = byId('compare-runs-link');
      comparison.hidden = !complete;
      if (complete && view.source_run_id) {
        const ids = new URLSearchParams();
        ids.append('id', 'run:' + view.source_run_id);
        ids.append('id', 'run:' + view.native_run_id);
        comparison.href = '/run-comparison?' + ids.toString();
      }
      scheduleResultRefresh(status);
    }
  }
}
async function poll(jobId) {
  while (true) {
    const job = await request('job', {id:jobId});
    if (job.status === 'complete') {
      location.replace('/artifact-review?id=' + encodeURIComponent(job.result.id)); return;
    }
    if (job.status !== 'working') {
      failure(Error(job.error || 'The stage did not finish'));
      const retry = element('button', 'Retry stage');
      retry.type = 'button';
      retry.onclick = async () => {
        retry.disabled = true;
        try {
          await request('retry', {id:jobId});
          byId('review-error').hidden = true;
          await poll(jobId);
        } catch (e) { failure(e); }
      };
      byId('review-error').append(' ', retry);
      return;
    }
    notice(({'prepare-native':'Preparing the live run for artifact review…', generate:'Generating and testing artifacts…', analyze:'Analyzing the recorded session…',
      save:'Saving the experiment…', run:'Queueing one selected-artifact rerun…'})[job.action]);
    await new Promise(resolve => setTimeout(resolve, 1600));
  }
}
async function action(name, values) {
  if (busy) return;
  const id = values.id;
  const requestId = crypto.randomUUID().replaceAll('-', '');
  let launched = false;
  setBusy(true); byId('review-error').hidden = true;
  try {
    const job = await request(name, {...values, request_id:requestId});
    launched = true;
    history.replaceState(null, '', '/artifact-review?job=' + encodeURIComponent(job.job_id));
    await poll(job.job_id);
  } catch (error) {
    if (!launched) setBusy(false);
    failure(error);
    if (launched && id) byId('review-error').append(' ', linkTo(id, 'Return to the source'));
  }
}
function failure(error) {
  notice(''); show('review-error'); byId('review-error').textContent = error.message;
}
async function init() {
  const session = await fetch('/api/session');
  const account = await dashboardJSON(session);
  if (!session.ok) throw Error(account.error || 'Sign in to open this run');
  requestToken = account.csrf;
  if (query.has('job')) { setBusy(true); await poll(query.get('job')); return; }
  if (query.has('run')) {
    const runId = query.get('run');
    const data = await request('native', {run_id:runId});
    byId('review-title').textContent = data.name; notice('Completed scenario execution'); showAnalysis(data.analysis);
    show('linked');
    if (data.sources.length) {
      byId('linked-items').replaceChildren(...data.sources.map(s => {
        const p = element('p', ''); p.append(linkTo(s.id, s.name), ' · ' + s.provenance); return p;
      }));
    } else {
      paragraphs('linked-items', [data.can_prepare_live
        ? 'Prepare an artifact study from this completed live run, then review its analysis and choose what to generate.'
        : data.unavailable_reason || 'No artifact study is available for this execution. A completed verified ScenarioForge flag assessment is required.']);
    }
    if (data.can_prepare_live && !data.sources.length) {
      show('prepare-live');
      byId('prepare-live').onclick = () => action('prepare-native', {run_id:runId});
    }
    return;
  }
  if (!query.has('id')) throw Error('Open Analysis from an experiment.');
  await openRecord(query.get('id'));
}
byId('generate-form').addEventListener('submit', ev => {
  ev.preventDefault();
  const counts = Object.fromEntries(kinds.map(k => [k, Number(byId('n-' + k).value)]));
  action('generate', {id:sourceId, counts});
});
byId('analyze').onclick = () => action('analyze', {id:sourceId});
byId('select-top').onclick = selectTopCandidates;
byId('save-form').addEventListener('submit', ev => {
  ev.preventDefault();
  const enabled = [...byId('candidate-list').querySelectorAll('input:checked')].map(c => c.value);
  action('save', {id:item.id, name:byId('experiment-name').value, enabled});
});
byId('execute').onclick = () => action('run', {id:item.id});
byId('refresh-result').onclick = refreshResult;
window.addEventListener('pagehide', () => clearTimeout(resultRefreshTimer));
init().catch(failure);
