/* Stored cases: the merged table, diff, timeline and dossier. */

/* ── Cases: diff / timeline / dossier ──
   Read-only queries against the store's entity index, so they answer
   inline instead of going through the scan job pool. */

function deleteCase(runId, qtype, btn) {
  if (!runId) return;
  var kind = qtype || 'unknown type';
  confirmAction({
    kicker: 'Delete stored run',
    title: 'Delete case #' + runId + '?',
    body: 'The ' + kind + ' run and its entities leave the index. This cannot be undone.',
    cancelLabel: 'Keep case',
    confirmLabel: 'Delete case'
  }).then(function (ok) {
    if (!ok) return;
    if (btn) btn.disabled = true;
    apiFetch('/api/cases/run?id=' + encodeURIComponent(runId) + '&qtype=' + encodeURIComponent(qtype || ''), {
      method: 'DELETE'
    }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
      .then(function (res) {
        if (!res.ok) {
          if (btn) btn.disabled = false;
          showToast('Error: ' + (res.data.error || 'delete failed'), 'error');
          return;
        }
        showToast('Case deleted — run #' + runId, 'success');
        loadCases();
      }).catch(function (err) {
        if (btn) btn.disabled = false;
        showToast('Error: ' + err.message, 'error');
      });
  });
}

function casesQuery(kind) {
  var target = (document.getElementById('casesTarget') || {}).value || '';
  var qtype = (document.getElementById('casesQtype') || {}).value || '';
  var out = document.getElementById('casesDetail');
  if (!out) return;
  target = target.trim();
  if (!target) {
    out.innerHTML = '<p class="dim">Enter a stored target first.</p>';
    return;
  }
  var url = '/api/cases/' + kind + '?target=' + encodeURIComponent(target);
  if (qtype) url += '&qtype=' + encodeURIComponent(qtype);
  out.innerHTML = '<p class="dim">Loading ' + kind + '…</p>';
  apiFetch(url)
    .then(function (r) { return r.json(); })
    .then(function (data) {
      if (data && data.error) {
        out.innerHTML = '<p class="res-line">Error: <span class="status-err">' +
                        escapeHtml(data.error) + '</span></p>';
        return;
      }
      if (kind === 'diff') out.innerHTML = renderCaseDiff(data, qtype);
      else if (kind === 'timeline') out.innerHTML = renderCaseTimeline(data, qtype);
      else out.innerHTML = renderCaseProfile(data, qtype);
    })
    .catch(function (err) {
      out.innerHTML = '<p class="dim">Could not load ' + kind + '.</p>';
      showToast('Error: ' + err.message, 'error');
    });
}

/* "No results" has to say *why*. A stale Query Type filter looks exactly
   like a broken feature otherwise, so name the filter and offer the way
   out instead of a bare "no runs". */
function emptyCases(d, qtype, kind) {
  var target = (d && d.target) || '';
  var html = '<p class="dim">No ' + escapeHtml(kind === 'diff' ? 'comparable ' : '') +
             'stored runs match <strong>' + escapeHtml(target) + '</strong>' +
             (qtype ? ' with query type <strong>' + escapeHtml(qtype) + '</strong>' : '') +
             '.</p>';
  if (qtype) {
    html += '<p class="dim">The Query Type filter is narrowing this search. ' +
            '<a href="#" id="casesResetQtype">Search all query types</a>.</p>';
  }
  return html;
}

function entityList(title, items, cls) {
  if (!items || !items.length) {
    return '<p class="res-line">' + escapeHtml(title) + ': <span class="dim">none</span></p>';
  }
  var html = '<p class="res-line">' + escapeHtml(title) + ' (' + items.length + ')</p>';
  html += '<table class="res-table"><tbody>';
  items.forEach(function (item) {
    html += '<tr><td class="' + (cls || '') + '">' + escapeHtml(item) + '</td></tr>';
  });
  return html + '</tbody></table>';
}

function renderCaseDiff(d, qtype) {
  if (!d) return '<p class="dim">No data.</p>';
  var html = '<h3>Entity diff — ' + escapeHtml(d.target || '') +
             (d.qtype ? ' (' + escapeHtml(d.qtype) + ')' : '') + '</h3>';
  if (d.error) {
    if (!qtype && /need at least two/.test(d.error)) {
      return html + emptyCases(d, qtype, 'diff');
    }
    return html + '<p class="res-line">' + escapeHtml(d.error) + '</p>' +
           (qtype ? '<p class="dim">The Query Type filter is narrowing this search. ' +
                   '<a href="#" id="casesResetQtype">Search all query types</a>.</p>' : '');
  }
  html += '<p class="res-line">Comparing <span class="status-ok">' +
          escapeHtml(fmtRunAt(d.old_run || '?')) + '</span> → <span class="status-ok">' +
          escapeHtml(fmtRunAt(d.new_run || '?')) + '</span></p>';
  html += entityList('Added', d.added, 'status-ok');
  html += entityList('Removed', d.removed, 'status-err');
  return html;
}

function renderCaseTimeline(d, qtype) {
  var runs = (d && d.runs) || [];
  if (!runs.length) return emptyCases(d, qtype, 'timeline');
  var html = '<h3>Timeline — ' + escapeHtml(d.target || '') +
             ' (' + runs.length + ' run' + (runs.length === 1 ? '' : 's') + ')</h3>';
  html += '<table class="res-table"><thead><tr><th>Run</th><th>Type</th><th>Entities</th></tr></thead><tbody>';
  runs.slice().reverse().forEach(function (run) {
    var ents = run.entities || [];
    html += '<tr><td>' + escapeHtml(fmtRunAt(run.run_at)) + '</td><td>' + escapeHtml(run.qtype) +
            '</td><td>' + ents.length + '</td></tr>';
    /* Per-run entities inline: counts alone forced a second query to see
       what actually changed, which is what the diff view is for. Cap the
       chips so a 400-entity website run stays readable. */
    if (ents.length) {
      var shown = ents.slice(0, 12);
      html += '<tr class="case-ents-row"><td colspan="3"><div class="chip-group">';
      shown.forEach(function (e) {
        html += '<span class="chip">' + escapeHtml(e) + '</span>';
      });
      html += '</div>';
      if (ents.length > shown.length) {
        html += '<p class="dim">+ ' + (ents.length - shown.length) + ' more</p>';
      }
      html += '</td></tr>';
    }
  });
  html += '</tbody></table>';
  return html;
}

/* The last dossier payload, kept for the Copy / Download buttons below.
   Set on every profile render; never read when a profile failed. */
var lastDossier = null;

function renderCaseProfile(d, qtype) {
  if (!d) return '<p class="dim">No data.</p>';
  var results = d.results || {};
  if (!Object.keys(results).length && qtype) return emptyCases(d, qtype, 'profile');
  lastDossier = d;
  var html = '<h3>Dossier — ' + escapeHtml(d.target || '') + '</h3>';
  html += '<p class="res-line">Generated <span class="status-ok">' +
          escapeHtml(d.generated || '') + '</span> · schema v' +
          escapeHtml(String(d.schema_version === undefined ? '' : d.schema_version)) +
          ' · engine ' + escapeHtml(d.spyglass_version || '') + '</p>';
  var types = Object.keys(results);
  html += '<p class="res-line">Query types stored: <span class="status-ok">' +
          (types.length ? escapeHtml(types.join(', ')) : 'none') + '</span></p>';
  if (types.length) {
    html += '<div class="export-btns">' +
            '<button type="button" class="btn btn-sm btn-outline" id="dossierCopy">Copy dossier JSON</button>' +
            '<button type="button" class="btn btn-sm btn-outline" id="dossierDl">Download dossier</button></div>';
  }
  var entities = d.entities || {};
  Object.keys(entities).forEach(function (kind) {
    html += entityList(kind, entities[kind]);
  });
  if (!Object.keys(entities).length) {
    html += '<p class="dim">No entities extracted for this target.</p>';
  }
  return html;
}

function dossierFilename() {
  var t = (lastDossier && lastDossier.target) || 'dossier';
  var safe = String(t).toLowerCase().replace(/[^a-z0-9._+-]+/g, '_').slice(0, 60)
    .replace(/\.{2,}/g, '_').replace(/^[._-]+/, '');
  if (!safe) safe = 'dossier';
  return 'dossier-' + safe + '.json';
}

function copyDossier() {
  if (!lastDossier) return;
  var text = JSON.stringify(lastDossier, null, 2);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(function () {
      showToast('Dossier copied', 'success');
    }).catch(function (err) {
      showToast('Error: ' + err.message, 'error');
    });
  } else {
    showToast('Clipboard unavailable in this browser', 'error');
  }
}

function downloadDossier() {
  if (!lastDossier) return;
  var blob = new Blob([JSON.stringify(lastDossier, null, 2)], { type: 'application/json' });
  var a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = dossierFilename();
  document.body.appendChild(a);
  a.click();
  setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 100);
}

function escapeHtml(str) {
  if (!str) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/* ══════════════════════════════════════════════════════════════
   Targets + CHECK AGAIN — the tracked-target flow.

   Targets are managed entities (the TARGETS tab): added once, removed
   explicitly, rendered as rows. A social platform tab never configures
   a target — it resolves the one tracked for its platform and becomes
   its CHECK AGAIN dashboard: identity band, stat deltas, the diff, new
   posts, and the history rail.

   Honesty rule: every change claim on this screen comes from the
   server's diff engine (social/diff.py) via the target detail's
   ``last_diff`` — re-derived with the same engine the check used. This
   file only renders it. A second, client-side diff implementation is
   how the UI starts claiming things the engine would refuse.
   ══════════════════════════════════════════════════════════════ */

var TARGETS_CACHE = [];            // last GET /api/social/targets
var dashboardTarget = null;        // target the social panel is showing
var pendingDashboardTarget = null; // explicit pick from a Targets row
var dashboardHasTarget = false;     // a target resolved on the visible tab
var dashboardHistory = [];         // newest-first snapshots for this tab
var dashboardIndex = 0;            // snapshot the main column is showing
var dashboardDetail = null;        // last target-detail response

var WHEN_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                   'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/* "28 Oct · 08:29" — one date dialect for the whole flow. */
function fmtWhen(stamp) {
  if (!stamp) return '';
  var d = new Date(stamp);
  if (isNaN(d.getTime())) return String(stamp).slice(0, 19);
  var hh = d.getHours() < 10 ? '0' + d.getHours() : '' + d.getHours();
  var mm = d.getMinutes() < 10 ? '0' + d.getMinutes() : '' + d.getMinutes();
  return d.getDate() + ' ' + WHEN_MONTHS[d.getMonth()] + ' · ' + hh + ':' + mm;
}

function findTargetById(id) {
  for (var i = 0; i < TARGETS_CACHE.length; i++) {
    if (TARGETS_CACHE[i].id === id) return TARGETS_CACHE[i];
  }
  return null;
}

function socialFieldLabel(key) {
  if (typeof SOCIAL_FIELDS !== 'undefined' && SOCIAL_FIELDS) {
    for (var i = 0; i < SOCIAL_FIELDS.length; i++) {
      if (SOCIAL_FIELDS[i].key === key) return SOCIAL_FIELDS[i].label;
    }
  }
  return key;
}

function socialFieldType(key) {
  if (typeof SOCIAL_FIELDS !== 'undefined' && SOCIAL_FIELDS) {
    for (var i = 0; i < SOCIAL_FIELDS.length; i++) {
      if (SOCIAL_FIELDS[i].key === key) return SOCIAL_FIELDS[i].type;
    }
  }
  return null;
}

