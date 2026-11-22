/* Completed sources, human-reviewed candidates and prepared experiments for the signed-in account. */
(() => {
  const target = document.getElementById('evidence-list');
  let loading = false;
  async function refresh() {
    if (location.hash !== '#experiments' || loading) return;
    loading = true;
    try {
      const session = await fetch('/api/session');
      if (!session.ok) return;
      const auth = await dashboardJSON(session);
      const response = await fetch('/api/artifact-review/list', {method:'POST',
        headers:{'Content-Type':'application/json','X-CSRF-Token':auth.csrf}, body:'{}'});
      if (response.status === 404) return;
      const data = await dashboardJSON(response);
      if (!response.ok) throw Error(data.error || 'Evidence experiments unavailable');
      const section = document.getElementById('evidence-section');
      section.hidden = false;
      const notice = document.getElementById('evidence-notice'); notice.replaceChildren();
      if (!data.items.length && !data.jobs.length) {
        notice.textContent = 'Register a completed CAF evidence run for this account to review artifacts and save an experiment.';
      }
      data.jobs.forEach(job => {
        const link = document.createElement('a'); link.href = '/artifact-review?job=' + encodeURIComponent(job.id);
        link.textContent = job.action + ' · ' + job.status; notice.append(link, document.createTextNode(' '));
      });
      target.replaceChildren(...data.items.map(item => {
        const row = document.createElement('tr');
        const stage = {source:'Completed source', review:'Artifact review', experiment:'Runnable', result:'Completed comparison'};
        [item.name, stage[item.type], item.venue || 'CAF host'].forEach(value => {
          const cell = row.insertCell(); cell.textContent = value;
        });
        const link = document.createElement('a'); link.href = '/artifact-review?id=' + encodeURIComponent(item.id);
        link.textContent = {source:'Analysis',review:'Review artifacts',experiment:'Open to run',result:'View results'}[item.type];
        row.insertCell().append(link); return row;
      }));
    } catch (e) {
      document.getElementById('evidence-section').hidden=false;
      document.getElementById('evidence-notice').textContent=e.message;
    } finally { loading = false; }
  }
  document.getElementById('reload-evidence-list').addEventListener('click', refresh);
  window.addEventListener('hashchange', refresh); window.addEventListener('pageshow', refresh);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
})();
