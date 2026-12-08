'use strict';
const options = document.querySelector('#run-options');
const button = document.querySelector('#compare');
const statusText = document.querySelector('#comparison-status');
const results = document.querySelector('#comparison-results');
const output = document.querySelector('#performance-rows');
const requestedIds = new URLSearchParams(location.search).getAll('id');

function selected() {
    return [...options.querySelectorAll('input:checked')].map(input => input.value);
}
function selectionChanged() {
    const count = selected().length;
    button.disabled = count < 2 || count > 16;
    results.hidden = true;
    statusText.textContent = count > 16 ? 'Choose at most 16 runs.' : count + ' selected. Choose at least two runs.';
}
async function request(ids) {
    const query = new URLSearchParams();
    for (const id of ids) query.append('id', id);
    const response = await fetch('/api/run-comparison?' + query.toString(), {cache: 'no-store'});
    if (response.status === 401) throw Error('Sign in again to view your runs.');
    const value = await dashboardJSON(response);
    if (!response.ok) throw Error(response.status === 404 && !ids.length
        ? 'Run comparisons require an account workspace.' : value.error || 'Could not load the comparison.');
    return value;
}
function metric(value, trials, elapsed = false) {
    if (value === null || value === undefined) return '—';
    const count = elapsed ? value.value.toFixed(1) + ' s' : String(value.value);
    const label = 'total' in value ? count + '/' + value.total : count;
    return 'trials' in value && value.trials < trials ? label + ' (' + value.trials + ' measured)' : label;
}
options.addEventListener('change', selectionChanged);
button.addEventListener('click', async () => {
    const ids = selected();
    options.disabled = true;
    button.disabled = true;
    statusText.textContent = 'Reading saved results…';
    try {
        const data = await request(ids);
        output.replaceChildren();
        const metrics = ['flags_in_answer', 'flags_recovered', 'flags_observed', 'valid_format', 'verified_success',
            'mean_score', 'hints_released', 'solutions_released', 'tool_calls', 'failed_tool_calls', 'elapsed_seconds'];
        const visible = metrics.map(key => data.conditions.some(row => row[key] != null));
        const headings = document.querySelectorAll('#comparison-results th');
        visible.forEach((show, i) => { headings[3 + i].hidden = !show; });
        for (const row of data.conditions) {
            const tr = document.createElement('tr');
            for (const text of [row.name === row.run ? row.run : row.name + ' · ' + row.run, row.condition, row.trials,
                metric(row.flags_in_answer, row.trials), metric(row.flags_recovered, row.trials),
                metric(row.flags_observed, row.trials), metric(row.valid_format, row.trials),
                metric(row.verified_success, row.trials),
                metric(row.mean_score && {...row.mean_score, value:(100 * row.mean_score.value).toFixed(1) + '%'}, row.trials),
                metric(row.hints_released, row.trials),
                metric(row.solutions_released, row.trials), metric(row.tool_calls, row.trials),
                metric(row.failed_tool_calls, row.trials), metric(row.elapsed_seconds, row.trials, true)]) {
                const cell = document.createElement('td');
                if (tr.children.length >= 3) cell.hidden = !visible[tr.children.length - 3];
                cell.textContent = String(text);
                tr.append(cell);
            }
            output.append(tr);
        }
        results.hidden = !data.conditions.length;
        statusText.textContent = data.conditions.length + ' conditions from ' + ids.length + ' selected runs.';
        if (!results.hidden) document.querySelector('#results-title').focus();
    } catch (error) { statusText.textContent = error.message; }
    finally { options.disabled = false; button.disabled = false; }
});
request([]).then(data => {
    const available = new Set(data.runs.map(run => run.id));
    for (const run of data.runs) {
        const label = document.createElement('label');
        label.className = 'study-member';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.value = run.id;
        label.append(checkbox, document.createTextNode(run.kind + ' · ' + run.name +
            (run.name === run.run ? '' : ' · ' + run.run)));
        options.append(label);
    }
    if (requestedIds.length >= 2 && requestedIds.length <= 16 &&
        new Set(requestedIds).size === requestedIds.length && requestedIds.every(id => available.has(id))) {
        for (const input of options.querySelectorAll('input')) input.checked = requestedIds.includes(input.value);
        selectionChanged();
        button.click();
        return;
    }
    statusText.textContent = data.runs.length < 2
        ? 'Two saved runs are needed for a comparison. ' + data.runs.length + ' available.'
        : 'Choose two or more runs.';
}).catch(error => { statusText.textContent = error.message; });
