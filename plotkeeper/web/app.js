/* Plotkeeper's dashboard is intentionally dependency-free. The API adapter below
 * accepts the canonical fields and harmlessly tolerates partial responses while
 * keeping unverified states visible. */
(() => {
  'use strict';

  let selectionVersion = 0;
  const taskById = new Map();
  const childrenByParent = new Map();
  function indexTasks(tasks) {
    taskById.clear(); childrenByParent.clear();
    for (const task of tasks) {
      taskById.set(task.id, task);
      if (!task.parentId) continue;
      if (!childrenByParent.has(task.parentId)) childrenByParent.set(task.parentId, []);
      childrenByParent.get(task.parentId).push(task);
    }
  }
  const state = { runs: [], run: null, contract: null, tasks: [], events: [], reports: [], sessions: [], selected: null, filter: '', selectionRequired: false };
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const text = (value, fallback = '—') => value === null || value === undefined || value === '' ? fallback : String(value);
  const number = (value) => { const n = Number(value); return Number.isFinite(n) ? n : null; };
  const slug = (value) => text(value, 'unknown').toLowerCase().replace(/\s+/g, '_').replace(/[^a-z0-9_-]/g, '');
  const statusLabel = (value) => text(value, 'Unknown').replace(/[_-]+/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
  const statusClass = (value) => `status-${slug(value)}`;
  const asArray = (value) => Array.isArray(value) ? value : [];
  const escape = (value) => text(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const mode = document.body.dataset.mode;
  const viewer = mode === 'checklist';
  const viewKey = viewer ? new URLSearchParams(location.hash.slice(1)).get('view') : null;
  if (mode) {
    $('.goal-copy .eyebrow').textContent = viewer ? 'Local checklist · read only' : 'Demo · read only';
    $('#follow').checked = viewer;
    $('.brand').href = location.href;
  }
  if (viewer) {
    document.title = 'Plotkeeper · Checklist';
    $('.working-copy .eyebrow').textContent = 'Selected task';
    $('.board-toolbar .eyebrow').textContent = 'Local files';
    $('#work-heading').textContent = 'Checklist';
    $$('.summary-grid .label').forEach((label, i) => {
      label.textContent = ['Source', 'How to update', 'Completion'][i];
    });
    $('#pending-only').addEventListener('change', filterTasks);
  }
  function normalizeRun(raw = {}) {
    return { ...raw,
      id: text(raw.run_id ?? raw.id ?? raw.runId, ''),
      title: text(raw.task_label ?? raw.title ?? raw.name ?? raw.project_name ?? raw.goal, 'Untitled run'),
      projectName: text(raw.project_name, 'Unknown project'),
      status: text(raw.status ?? raw.state, 'unknown'), progress: number(raw.progress ?? raw.progress_percent),
      currentTaskId: text(raw.current_task_id ?? raw.currentTaskId, ''), updatedAt: raw.updated_at ?? raw.updatedAt,
      reviewState: raw.review_state ?? raw.reviewState, rootSession: raw.bound_session_id ?? raw.session_id ?? raw.thread_id ?? raw.root_session_id ?? raw.rootSessionId,
      taskId: text(raw.task_id ?? raw.thread_id ?? raw.session_id ?? raw.root_session_id, ''),
    };
  }

  function normalizeTask(raw = {}, index = 0) {
    return { ...raw, id: text(raw.task_id ?? raw.id ?? raw.taskId, `task-${index + 1}`), title: text(raw.title ?? raw.name, 'Untitled task'),
      status: text(raw.status, 'unknown'), progress: number(raw.progress ?? raw.progress_percent), owner: text(raw.owner ?? raw.agent_path ?? raw.assignee, 'Unassigned'),
      parentId: text(raw.parent_task_id ?? raw.parentTaskId, ''), workstream: text(raw.workstream ?? raw.workstream_name ?? raw.phase ?? raw.stage, 'Unassigned work'),
      purpose: text(raw.purpose ?? raw.summary ?? raw.description, 'No purpose or summary attached.'), summary: text(raw.summary ?? raw.description ?? raw.purpose, 'No summary attached.'),
      evidence: asArray(raw.evidence), reports: asArray(raw.reports), preserve: asArray(raw.must_remain_true ?? raw.preserve),
    };
  }

  function setConnection(kind, label) { const node = $('#connection-status'); node.className = `connection ${kind ? `is-${kind}` : ''}`; node.innerHTML = `<span class="connection-dot" aria-hidden="true"></span><span>${escape(label)}</span>`; }
  function setRunHeader(run) {
    if (!run) return;
    $('#run-goal').textContent = run.title;
    const value = run.progress === null ? '—' : `${Math.max(0, Math.min(100, run.progress))}%`;
    $('#run-progress-value').textContent = value;
    $('#run-progress-bar').style.width = run.progress === null ? '0%' : `${Math.max(0, Math.min(100, run.progress))}%`;
    const state = $('#run-state'); state.className = `run-state ${statusClass(run.status)}`; state.textContent = statusLabel(run.status).toUpperCase();
    $('#working-meta').textContent = run.updatedAt ? `Updated ${formatDate(run.updatedAt)}` : `Run ${run.id || 'without an id'}`;
    renderReviewLaunch(run);
  }
  function renderReviewLaunch(run) {
    let strip = $('#review-launch');
    if (!strip) {
      strip = document.createElement('section'); strip.id = 'review-launch'; strip.className = 'review-launch'; strip.setAttribute('aria-label', 'Review launch');
      $('.working-strip').after(strip);
    }
    strip.replaceChildren();
    const launch = run?.review_launch;
    strip.hidden = !launch || launch.status === 'FINISHED';
    if (strip.hidden) return;
    const message = document.createElement('p'); message.setAttribute('role', 'status');
    const label = launch.kind === 'reconstruction' ? 'Plan reconstruction' : 'Review';
    if (launch.status === 'FAILED') {
      message.textContent = `${label} launch failed${launch.returncode === null ? '' : ` (exit ${launch.returncode})`}. ${launch.diagnostic === 'launch_identity_unknown' ? 'Worker identity could not be recovered; verify the orphaned process before recovery. Retry is blocked.' : `Automatic retries are paused. ${statusLabel(launch.diagnostic)}.`}`;
    } else { message.textContent = `${label} ${launch.status === 'STARTING' ? 'is starting' : 'is running'}. This root is reserved until the worker exits.`; }
    strip.appendChild(message);
    if (!mode && launch.retry_available) {
      const button = document.createElement('button'); button.type = 'button'; button.id = 'retry-review'; button.className = 'button button-outline'; button.textContent = 'Retry review';
      button.addEventListener('click', async () => {
        const runId = run.id; button.disabled = true; button.textContent = 'Retrying…';
        try {
          const result = await getJson(`/api/runs/${encodeURIComponent(runId)}/retry-review`, { method: 'POST' });
          if (!result.ok) throw new Error(result.error || 'Retry failed');
          if (state.run?.id === runId) await loadRun(runId);
        } catch (error) {
          if (state.run?.id === runId) { message.textContent = `Review retry was not completed (${error.message}). Refresh to inspect its current status.`; button.textContent = 'Retry review'; button.disabled = false; }
        }
      });
      strip.appendChild(button);
    }
  }
  function renderContract(contract) {
    state.contract = contract;
    const payload = contract?.payload ?? contract;
    const badge = $('#contract-badge');
    if (!payload) {
      $('#contract-goal').textContent = 'No goal contract synced'; $('#contract-id').textContent = '—';
      $('#contract-baseline').textContent = '—'; $('#contract-invariants').innerHTML = '<li>No contract data available.</li>';
      badge.textContent = 'MISSING'; badge.className = 'run-state state-unknown'; return;
    }
    $('#contract-goal').textContent = text(payload.user_goal, 'Goal not recorded');
    $('#contract-id').textContent = text(payload.id ?? contract.contract_id);
    $('#contract-baseline').textContent = text(payload.baseline?.sha ?? contract.baseline_sha);
    const invariants = asArray(payload.invariants);
    $('#contract-invariants').innerHTML = (invariants.length ? invariants : ['No invariants recorded.']).map(item => `<li>${escape(item)}</li>`).join('');
    badge.textContent = statusLabel(payload.status ?? contract.status).toUpperCase(); badge.className = `run-state ${statusClass(payload.status ?? contract.status)}`;
  }
  function formatDate(value) { if (!value) return 'time unknown'; const date = new Date(value); return Number.isNaN(date.valueOf()) ? text(value) : date.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }); }
  function formatProgress(value) { return value === null ? '—' : `${Math.max(0, Math.min(100, value))}%`; }

  async function getJson(url, options) {
    const response = await fetch(url, { headers: { Accept: 'application/json',
      ...(viewKey ? { 'X-Plotkeeper-Viewer': viewKey } : {}) }, redirect: 'error', signal: AbortSignal.timeout(12000), ...options });
    if (!response.ok) throw new Error(`API ${response.status}`);
    return response.json();
  }

  function renderSelectionState(message) {
    selectionVersion++;
    indexTasks([]); state.selected = null;
    state.selectionRequired = true; state.run = null; state.contract = null; state.tasks = []; state.events = []; state.reports = []; state.sessions = [];
    const selector = $('#run-selector');
    let placeholder = selector.querySelector('option[value=""]');
    if (!placeholder) { placeholder = document.createElement('option'); placeholder.value = ''; placeholder.textContent = 'Select an active run…'; placeholder.disabled = true; selector.prepend(placeholder); }
    selector.value = '';
    setPickerValue(null);
    renderBoard([]); $('#board-message').hidden = false; $('#board-message').textContent = message;
    $('#reconstruct-plan').hidden = true;
    renderReviewLaunch(null);
    $('#run-progress-value').textContent = '—'; $('#run-progress-bar').style.width = '0%';
    $('#run-goal').textContent = 'Select an active run'; $('#run-state').textContent = 'SELECTION REQUIRED'; $('#run-state').className = 'run-state state-unknown';
    $('#working-title').textContent = 'No run selected'; $('#working-meta').textContent = 'Plotkeeper will not guess between active tasks.'; $('#check-in').disabled = true;
    renderContract(null); clearDetail();
  }

  function renderRunSelector() {
    const selector = $('#run-selector'); const menu = $('#run-picker-menu'); selector.replaceChildren(); menu.replaceChildren();
    const groups = new Map();
    state.runs.forEach(run => { const key = run.projectName || 'Unknown project'; if (!groups.has(key)) groups.set(key, []); groups.get(key).push(run); });
    groups.forEach((runs, project) => {
      const group = document.createElement('optgroup'); group.label = project;
      const visibleGroup = document.createElement('div'); visibleGroup.className = 'run-picker-group'; visibleGroup.setAttribute('role', 'group'); visibleGroup.setAttribute('aria-label', project);
      const heading = document.createElement('div'); heading.className = 'run-picker-project'; heading.textContent = project; visibleGroup.appendChild(heading);
      runs.forEach(run => {
        const option = document.createElement('option'); option.value = run.id; option.textContent = `${run.title} · ${run.taskId || run.id} · ${statusLabel(run.status)}`; group.appendChild(option);
        const button = document.createElement('button'); button.type = 'button'; button.className = 'run-picker-option'; button.setAttribute('role', 'option'); button.setAttribute('aria-selected', String(state.run?.id === run.id)); button.dataset.runId = run.id; button.title = `${run.title} · ${run.taskId || run.id} · ${statusLabel(run.status)}`;
        const title = document.createElement('span'); title.textContent = run.title; const meta = document.createElement('small'); meta.textContent = `${run.taskId || run.id} · ${statusLabel(run.status)}`; button.append(title, meta); visibleGroup.appendChild(button);
      });
      selector.appendChild(group); menu.appendChild(visibleGroup);
    });
    selector.disabled = !state.runs.length; $('#run-picker-button').disabled = !state.runs.length;
  }

  function setPickerValue(run) {
    $('#run-picker-value').textContent = run ? `${run.projectName} — ${run.title}` : 'Select an active run…';
    $$('.run-picker-option').forEach(option => option.setAttribute('aria-selected', String(option.dataset.runId === run?.id)));
  }

  function setPickerOpen(open, focusOption = false) {
    const menu = $('#run-picker-menu'); const button = $('#run-picker-button'); menu.hidden = !open; button.setAttribute('aria-expanded', String(open));
    if (open && focusOption) (menu.querySelector('[aria-selected="true"]') ?? menu.querySelector('.run-picker-option'))?.focus();
  }

  function boundLocator() {
    const params = new URLSearchParams(window.location.search);
    const runId = params.get('run_id'); const sessionId = params.get('session_id');
    return runId || sessionId ? { runId, sessionId } : null;
  }

  function setBoundUrl(run) {
    if (!run?.id || viewer) return;
    const params = new URLSearchParams(); params.set('run_id', run.id); if (run.rootSession) params.set('session_id', run.rootSession);
    window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`);
  }

  async function loadRuns() {
    const version = selectionVersion;
    try {
      const payload = await getJson('/api/runs');
      if (version !== selectionVersion) return;
      state.runs = asArray(payload?.runs ?? payload).map(normalizeRun).filter(run => run.id);
      setConnection('online', `${state.runs.length} run${state.runs.length === 1 ? '' : 's'}`);
      renderRunSelector();
      const locator = boundLocator();
      if (viewer && locator?.runId) return loadRun(locator.runId);
      if (locator) {
        const query = new URLSearchParams(); if (locator.runId) query.set('run_id', locator.runId); if (locator.sessionId) query.set('session_id', locator.sessionId);
        try {
          const resolved = await getJson(`/api/current?${query.toString()}`); const exact = normalizeRun(resolved?.run ?? resolved);
          if (version !== selectionVersion) return;
          if (!exact.id || (locator.runId && exact.id !== locator.runId)) throw new Error('locator did not resolve a run');
          if (!state.runs.some(run => run.id === exact.id)) state.runs.push(exact);
          renderRunSelector(); $('#run-selector').value = exact.id; setPickerValue(exact); await loadRun(exact.id); return;
        } catch (error) { if (version !== selectionVersion) return; renderSelectionState(`The requested run is unavailable (${error.message}). Choose an active run from the selector.`); return; }
      }
      if (state.runs.length === 1) { $('#run-selector').value = state.runs[0].id; setPickerValue(state.runs[0]); setBoundUrl(state.runs[0]); await loadRun(state.runs[0].id); return; }
      renderSelectionState(state.runs.length ? 'Multiple active runs found. Choose the exact task above.' : 'No active run is available. Plotkeeper will not infer one.');
    } catch (error) {
      if (version !== selectionVersion) return;
      setConnection('error', 'API unavailable');
      $('#board-message').textContent = `Could not load runs (${error.message}).`;
      $('#board-message').classList.add('has-error');
    }
  }

  async function refreshInventory(id, version) {
    try {
      const payload = await getJson('/api/runs');
      if (version !== selectionVersion || state.run?.id !== id || !$('#run-picker-menu').hidden) return;
      const runs = asArray(payload?.runs ?? payload).map(normalizeRun).filter(run => run.id);
      // A directly opened historical run need not appear in the active list.
      const selected = runs.find(run => run.id === id);
      state.runs = selected ? runs : [...runs, state.run];
      renderRunSelector();
      $('#run-selector').value = id;
      setPickerValue(selected || state.run);
      setConnection('online', `${runs.length} active run${runs.length === 1 ? '' : 's'}`);
    } catch (error) {
      if (version === selectionVersion) setConnection('error', 'Run list unavailable');
    }
  }

  let refreshing = false;
  async function refresh() {
    if (refreshing || document.hidden || $('#run-picker-button').getAttribute('aria-expanded') === 'true') return;
    refreshing = true;
    $('#refresh').disabled = true;
    try {
      if (state.run && !viewer) {
        const id = state.run.id;
        await Promise.all([refreshInventory(id, selectionVersion), loadRun(id, true)]);
      } else if (state.run) await loadRun(state.run.id, true);
      else await loadRuns();
    } finally {
      refreshing = false;
      $('#refresh').disabled = false;
    }
  }
  $('#refresh').addEventListener('click', refresh);
  setInterval(() => { if ($('#follow').checked && (state.run || !state.runs.length)) refresh(); }, 4000);

  let lastSnapshot = '';
  async function loadRun(id, updating = false) {
    const runFromList = state.runs.find(run => run.id === id);
    if (!runFromList) { renderSelectionState('That run is not in the active inventory. Choose an active run.'); return; }
    if (!updating) {
      lastSnapshot = '';
      $('#snapshot-status').textContent = '';
      renderSelectionState('Loading this run…');
      $('#run-selector').value = id; setPickerValue(runFromList); setBoundUrl(runFromList);
      $('#check-in').textContent = 'Request check-in'; $('#check-in').classList.remove('is-requested');
      $('#reconstruct-plan').disabled = false; $('#reconstruct-plan').textContent = 'Reconstruct plan';
    }
    const version = selectionVersion;
    try {
      const payload = await getJson(`/api/runs/${encodeURIComponent(id)}`);
      if (version !== selectionVersion) return;
      $('#snapshot-status').textContent = payload.warning || `Checked ${new Date().toLocaleTimeString()}`;
      $('#snapshot-status').classList.toggle('warning', !!payload.warning);
      const snapshot = JSON.stringify(payload);
      if (updating && snapshot === lastSnapshot) return;
      lastSnapshot = snapshot;
      const selected = updating ? taskById.get(state.selected) : null;
      state.run = normalizeRun(payload?.run ?? payload);
      if (!state.run.id || state.run.id !== id) throw new Error('the API returned a different run');
      state.selectionRequired = false; $('#check-in').disabled = false;
      renderContract(payload?.contract ?? null);
      state.tasks = asArray(payload?.tasks ?? payload?.run?.tasks).map(normalizeTask);
      if (viewer) {
        for (const task of state.tasks) {
          task.progress = task.status === 'completed' ? 100 : 0;
          task.purpose = task.source;
          task.preserve = ['Edit the original file and save.', 'Refresh here or enable Follow changes.'];
          task.summary = task.progress ? 'Marked complete in the file.' : 'Use - [x] to mark this task complete.';
        }
      }
      indexTasks(state.tasks);
      state.events = asArray(payload?.events ?? payload?.run?.events);
      state.reports = asArray(payload?.reports ?? payload?.run?.reports);
      state.sessions = asArray(payload?.sessions ?? payload?.run?.sessions);
      const fallback = state.tasks.length === 1 && state.tasks[0].source === 'codex:thread-title';
      $('#reconstruct-plan').hidden = !fallback;
      if (!fallback && state.tasks.length && state.run.progress === null) {
        const done = state.tasks.filter(t => t.status.toLowerCase() === 'completed').length;
        state.run.progress = Math.floor(100 * done / state.tasks.length);
      }
      setRunHeader(state.run); renderBoard(state.tasks);
      const same = selected && taskById.get(selected.id)?.title === selected.title;
      const next = same ? selected.id : state.run.currentTaskId || state.tasks[0]?.id;
      selectTask(viewer ? visibleSelection(next) : next, false);
      $('#board-updated').textContent = state.run.updatedAt ? `Updated ${formatDate(state.run.updatedAt)}` : 'Updated time unknown';
    } catch (error) {
      if (version !== selectionVersion) return;
      $('#snapshot-status').textContent = 'Read failed · refresh to retry';
      renderSelectionState(`Run ${escape(id)} is unavailable (${error.message}). Plotkeeper did not fall back to another run.`);
    }
  }

  function groupTasks(tasks) {
    const groups = new Map();
    tasks.forEach(task => { if (!groups.has(task.workstream)) groups.set(task.workstream, []); groups.get(task.workstream).push(task); });
    return [...groups.entries()].map(([name, group]) => {
      const ids = new Set(group.map(task => task.id));
      return { name, tasks: group.filter(task => !task.parentId || !ids.has(task.parentId)) };
    });
  }
  function childrenOf(task) { return childrenByParent.get(task.id) ?? []; }
  function visibleSelection(id) {
    const rows = $$('.task-row');
    return rows.some(row => row.dataset.taskId === id) ? id : rows[0]?.dataset.taskId;
  }
  function filterTasks() {
    renderBoard(state.tasks);
    if (viewer) selectTask(visibleSelection(state.selected), false);
    else if (state.selected) selectTask(state.selected, false);
  }
  function renderBoard(tasks) {
    const host = $('#workstreams');
    host.replaceChildren();
    const pending = viewer && $('#pending-only').checked;
    const visible = tasks.filter(task => (!pending || task.status !== 'completed') &&
      (!state.filter || `${task.title} ${task.id} ${task.owner} ${task.workstream} ${task.status}`.toLowerCase().includes(state.filter)));
    const groups = groupTasks(visible);
    const count = visible.length === tasks.length ? tasks.length : `${visible.length} of ${tasks.length}`;
    $('#board-count').textContent = `${count} task${tasks.length === 1 ? '' : 's'} · ${groups.length} workstream${groups.length === 1 ? '' : 's'}`;
    $('#board-shell')?.classList.toggle('has-data', Boolean(tasks.length));
    if (!groups.length) { $('#board-message').hidden = false; if (!state.selectionRequired) $('#board-message').textContent = tasks.length ? 'No tasks match this filter.' : 'No tasks are attached to this run.'; return; } $('#board-message').hidden = true;
    groups.forEach((group, groupIndex) => {
      const section = document.createElement('section'); section.className = 'workstream is-open';
      const done = group.tasks.filter(task => /completed|done|closed/i.test(task.status)).length;
      section.innerHTML = `<button class="workstream-head" type="button" aria-expanded="true"><span class="chevron" aria-hidden="true">›</span><span><strong>${escape(group.name)}</strong><small>${group.tasks.length} top-level task${group.tasks.length === 1 ? '' : 's'}</small></span><span class="muted">${done}/${group.tasks.length}</span><span class="muted">${groupIndex + 1}</span></button><div class="workstream-body"></div>`;
      const body = $('.workstream-body', section); $('.workstream-head', section).addEventListener('click', () => { const open = section.classList.toggle('is-open'); $('.workstream-head', section).setAttribute('aria-expanded', String(open)); });
      group.tasks.forEach(task => body.appendChild(renderTask(task))); host.appendChild(section);
    });
  }
  function renderTask(task) {
    const row = document.createElement('article'); row.className = 'task-row'; row.dataset.taskId = task.id;
    const children = childrenOf(task); const current = task.id === state.run?.currentTaskId;
    row.innerHTML = `<button class="task-button" type="button" aria-expanded="${current}" aria-controls="subtasks-${escape(task.id)}"><span class="task-id">${escape(task.id)}</span><span class="task-title">${escape(task.title)}</span><span class="task-owner">${escape(task.owner)}</span><span class="task-status ${statusClass(task.status)}">${escape(statusLabel(task.status))}</span><span class="mini-progress" aria-label="${escape(formatProgress(task.progress))} complete"><span style="width:${task.progress === null ? 0 : Math.max(0, Math.min(100, task.progress))}%"></span></span><span class="chevron" aria-hidden="true">›</span></button><div class="subtasks" id="subtasks-${escape(task.id)}"></div>`;
    const button = $('.task-button', row); button.addEventListener('click', () => { const open = row.classList.toggle('is-open'); button.setAttribute('aria-expanded', String(open)); selectTask(task.id); });
    const subHost = $('.subtasks', row); children.forEach(child => { const sub = document.createElement('button'); sub.type = 'button'; sub.className = 'subtask'; sub.dataset.taskId = child.id; sub.innerHTML = `<span class="subtask-title">${escape(child.id)} · ${escape(child.title)}</span><small>${escape(child.owner)}</small><small class="${statusClass(child.status)}">${escape(statusLabel(child.status))}</small>`; sub.addEventListener('click', () => selectTask(child.id)); subHost.appendChild(sub); });
    if (current) { row.classList.add('is-open'); button.setAttribute('aria-expanded', 'true'); }
    return row;
  }

  function selectTask(id, scroll = true) {
    const task = taskById.get(id); if (!task) { clearDetail(); return; } state.selected = task.id;
    $$('.task-row').forEach(row => {
      const selected = row.dataset.taskId === task.id || row.dataset.taskId === task.parentId;
      row.classList.toggle('is-open', selected);
      $('.task-button', row).setAttribute('aria-expanded', String(selected));
    });
    $$('.subtask').forEach(sub => sub.classList.toggle('is-selected', sub.dataset.taskId === task.id));
    $('#detail-path').textContent = `${task.workstream} · ${task.id}`; $('#detail-heading').textContent = task.title;
    const detailState = $('#detail-status'); detailState.className = `run-state ${statusClass(task.status)}`; detailState.textContent = statusLabel(task.status).toUpperCase();
    $('#working-title').textContent = task.title; $('#working-meta').textContent = viewer ? `${task.source} · ${statusLabel(task.status)}` : `${statusLabel(task.status)} · ${task.owner} · ${formatProgress(task.progress)}`;
    $('#detail-change').textContent = task.purpose; $('#detail-return').textContent = task.summary;
    $('#detail-preserve').innerHTML = (task.preserve.length ? task.preserve : ['Evidence-backed status only.', 'A worker claim does not close the parent run.', 'Unrelated work remains outside this task.']).map(item => `<li>${escape(item)}</li>`).join('');
    renderTimeline(task); renderEvidence(task); renderReports(task); renderAgents(task); if (scroll) document.querySelector('.inspector')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  function clearDetail() {
    for (const key of ['change', 'return', 'preserve', 'timeline', 'evidence', 'reports', 'agents']) {
      $(`#detail-${key}`).replaceChildren();
    }
    state.selected = null;
    if (viewer) $('#working-meta').textContent = '';
    $('#board-updated').textContent = '';
    $('#detail-path').textContent = 'Run detail'; $('#detail-heading').textContent = 'Select a task'; $('#detail-status').textContent = 'UNKNOWN'; $('#detail-status').className = 'run-state state-unknown'; $('#working-title').textContent = 'No active task reported'; }
  function relatedEvents(task) { return state.events.filter(event => !event.task_id || event.task_id === task.id); }
  function renderTimeline(task) { const events = relatedEvents(task); $('#detail-timeline').innerHTML = events.length ? events.map(event => `<li class="timeline-item"><time>${escape(formatDate(event.timestamp ?? event.created_at))}</time><span class="timeline-dot" aria-hidden="true"></span><span>${escape(event.text ?? event.kind ?? 'State changed')}</span><span class="timeline-agent">${escape(event.agent_path ?? event.session_id ?? 'system')}</span></li>`).join('') : '<li class="empty-inline">No timeline events attached to this task.</li>'; }
  function renderEvidence(task) { const evidence = task.evidence.length ? task.evidence : relatedEvents(task).filter(event => event.evidence || event.receipt).map(event => event.evidence ?? event.receipt); $('#detail-evidence').innerHTML = evidence.length ? evidence.map(item => `<div class="detail-card"><strong>${escape(item.name ?? item.kind ?? 'Evidence')}</strong><p>${escape(item.result ?? item.status ?? item.value ?? item.path ?? item)}</p><small>${escape(item.authority ?? item.source ?? 'Authority not recorded')}</small></div>`).join('') : '<p class="empty-inline">No evidence attached. Plotkeeper will not infer success.</p>'; }
  function renderReports(task) { const reports = task.reports.length ? task.reports : state.reports; $('#detail-reports').innerHTML = reports.length ? reports.map(item => `<div class="detail-card"><strong>${escape(item.title ?? item.name ?? item.kind ?? 'Report')}</strong><p>${escape(item.summary ?? item.text ?? item.status ?? item)}</p><small>${escape(item.created_at ?? item.timestamp ?? 'Timestamp unknown')}</small></div>`).join('') : '<p class="empty-inline">No reports attached.</p>'; }
  function renderAgents(task) { const agents = state.sessions; $('#detail-agents').innerHTML = agents.length ? agents.map(agent => `<div class="agent-card"><span class="agent-avatar" aria-hidden="true">${escape(text(agent.agent_path ?? agent.session_id, '?').slice(0, 1).toUpperCase())}</span><span><strong>${escape(agent.agent_path ?? 'Agent identity unknown')}</strong><small>${escape(statusLabel(agent.status))} · session ${escape(agent.session_id ?? 'unknown')}</small></span></div>`).join('') : '<p class="empty-inline">No agent identities attached.</p>'; }

  $$('.tab').forEach(tab => tab.addEventListener('click', () => { $$('.tab').forEach(item => { const active = item === tab; item.classList.toggle('is-active', active); item.setAttribute('aria-selected', String(active)); }); $$('.inspector-panel').forEach(panel => panel.classList.toggle('is-visible', panel.dataset.panel === tab.dataset.tab)); }));
  $('#collapse-all').addEventListener('click', () => { $$('.workstream').forEach(section => { section.classList.remove('is-open'); $('.workstream-head', section)?.setAttribute('aria-expanded', 'false'); }); $$('.task-row').forEach(row => { row.classList.remove('is-open'); $('.task-button', row)?.setAttribute('aria-expanded', 'false'); }); });
  $('#task-filter').addEventListener('input', event => { state.filter = event.target.value.trim().toLowerCase(); filterTasks(); });
  $('#run-selector').addEventListener('change', event => { if (event.target.value) loadRun(event.target.value); });
  $('#pop-out').addEventListener('click', async () => {
    const button = $('#pop-out'); const original = button.innerHTML; button.disabled = true;
    try {
      const result = await getJson('/api/open-browser', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: `${window.location.pathname}${window.location.search}` }) });
      button.innerHTML = result.ok ? '✓ <span>Opened</span>' : original;
    } catch (_error) { button.innerHTML = '! <span>Could not open</span>'; }
    window.setTimeout(() => { button.innerHTML = original; button.disabled = false; }, 1800);
  });
  $('#run-picker-button').addEventListener('click', () => setPickerOpen($('#run-picker-menu').hidden, true));
  $('#run-picker-button').addEventListener('keydown', event => { if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(event.key)) { event.preventDefault(); setPickerOpen(true, true); } });
  $('#run-picker-menu').addEventListener('click', event => { const option = event.target.closest('.run-picker-option'); if (!option) return; setPickerOpen(false); $('#run-selector').value = option.dataset.runId; loadRun(option.dataset.runId); $('#run-picker-button').focus(); });
  $('#run-picker-menu').addEventListener('keydown', event => { const options = $$('.run-picker-option'); const current = options.indexOf(document.activeElement); if (event.key === 'Escape') { event.preventDefault(); setPickerOpen(false); $('#run-picker-button').focus(); return; } if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); document.activeElement.click(); return; } if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return; event.preventDefault(); const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : event.key === 'ArrowDown' ? Math.min(options.length - 1, current + 1) : Math.max(0, current - 1); options[next]?.focus(); });
  document.addEventListener('click', event => { if (!event.target.closest('.run-combobox')) setPickerOpen(false); });
  $('#check-in').addEventListener('click', async event => { const button = event.currentTarget; const version = selectionVersion; if (!state.run?.id) return; button.disabled = true; button.textContent = 'Sending…'; try { await getJson(`/api/runs/${encodeURIComponent(state.run.id)}/check-in`, { method: 'POST' }); if (version !== selectionVersion) return; button.classList.add('is-requested'); button.textContent = 'Check-in requested'; } catch (error) { if (version !== selectionVersion) return; button.disabled = false; button.textContent = 'Request failed'; button.title = error.message; } });
  $('#reconstruct-plan').addEventListener('click', async event => { const button = event.currentTarget; const version = selectionVersion; if (!state.run?.id) return; button.disabled = true; button.textContent = 'Requesting…'; try { const result = await getJson(`/api/runs/${encodeURIComponent(state.run.id)}/reconstruct-plan`, { method: 'POST' }); if (version !== selectionVersion) return; button.textContent = result.already_requested ? 'Reconstruction already requested' : 'Reconstruction requested'; } catch (error) { if (version !== selectionVersion) return; button.disabled = false; button.textContent = 'Reconstruction failed'; button.title = error.message; } });
  loadRuns();
})();
