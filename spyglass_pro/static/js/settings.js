/* Settings: the per-tool data-source grid and the masked vault. */

/* ── Overview: per-tool data-source grid ──
 *
 * One coarse "engines online" number hides that each module leans on a
 * different set of tools — email needs 3, username 4, metadata 1. This
 * lists every module's actual legs with on/off dots, from the same
 * /api/status + vault snapshot the pre-flight check reads. */
var TOOL_ROWS = [
  { label: 'Email', tools: ['holehe', 'user-scanner', 'blackbird'], note: '+ breach data' },
  { label: 'Username', tools: ['user-scanner', 'sherlock', 'maigret', 'blackbird'], note: '+ breach data' },
  { label: 'Phone', tools: ['ignorant', 'phoneinfoga'], note: '+ breach data' },
  { label: 'Website', tools: ['dig', 'whois'], note: 'light: owner / DNS / CT' },
  { label: 'Dark web', keys: [['intelx_api_key', 'IntelX'], ['hibp_api_key', 'HIBP']], note: 'Ahmia + breach keyless' },
  { label: 'Metadata', tools: ['exiftool'] },
  { label: 'Social', platforms: true }
];

function renderToolGrid() {
  var grid = document.getElementById('toolGrid');
  if (!grid) return;
  var tools = (STATUS && STATUS.tools) || {};
  var platforms = (STATUS && STATUS.platforms) || [];
  grid.innerHTML = TOOL_ROWS.map(function (row) {
    var dots = '', frac = '';
    if (row.platforms) {
      var n = platforms.length;
      dots = '<span class="tool-dots"><i class="' + (n ? 'on' : 'off') + '" title="' + n + ' platform(s) registered"></i></span>';
      frac = n + ' platform' + (n === 1 ? '' : 's');
    } else if (row.tools) {
      var have = row.tools.filter(function (t) { return tools[t]; });
      dots = '<span class="tool-dots">' + row.tools.map(function (t) {
        return '<i class="' + (tools[t] ? 'on' : 'off') + '" title="' + escapeHtml(t) + (tools[t] ? ' detected' : ' missing') + '"></i>';
      }).join('') + '</span>';
      frac = have.length + '/' + row.tools.length;
    } else if (row.keys) {
      var known = row.keys.filter(function (spec) { return settingsKeySet(spec[0]) !== null; });
      var set = row.keys.filter(function (spec) { return settingsKeySet(spec[0]); });
      dots = '<span class="tool-dots">' + row.keys.map(function (spec) {
        var st = settingsKeySet(spec[0]);
        return '<i class="' + (st ? 'on' : 'off') + '" title="' + escapeHtml(spec[1]) + (st ? ' key set' : (st === null ? ' — open Settings' : ' key missing')) + '"></i>';
      }).join('') + '</span>';
      frac = known.length ? set.length + '/' + row.keys.length + ' keys' : '—';
    }
    return '<div class="tool-row"><span class="tool-row-name">' + escapeHtml(row.label) +
      (row.note ? ' <span class="tool-note">' + escapeHtml(row.note) + '</span>' : '') +
      '</span>' + dots + '<span class="tool-frac">' + escapeHtml(frac) + '</span></div>';
  }).join('');
}

/* ── Settings vault: masked read, write-only keys ── */
function loadSettings() {
  var grid = document.getElementById('settingsGrid');
  var status = document.getElementById('settingsStatus');
  if (!grid) return;
  if (status) status.innerHTML = '<span class="dot active"></span><span>Loading vault…</span>';
  apiFetch('/api/settings').then(function (r) { return r.json(); }).then(function (data) {
    SETTINGS_CACHE = data || null;
    renderToolGrid();
    var keys = (data && data.keys) || [];
    grid.innerHTML = keys.map(function (item) {
      return '<div class="settings-field' + (item.configured ? ' configured' : '') + '">' +
        '<div class="settings-meta"><label>' + escapeHtml(item.label) + '</label>' +
        '<span class="key-state">' + (item.configured ? '● set ' + escapeHtml(item.hint || '') : '○ not set') + '</span>' +
        '<span class="key-help">' + escapeHtml(item.help || '') + '</span></div>' +
        '<input type="password" data-key="' + escapeHtml(item.key) + '" placeholder="' +
        (item.configured ? '•••••• — enter new to replace' : 'paste key') + '" autocomplete="off" spellcheck="false" />' +
        '<div class="settings-row-actions">' +
        '<button type="button" class="btn btn-sm btn-primary" data-save-key="' + escapeHtml(item.key) + '">Save key</button>' +
        (item.configured ? '<button type="button" class="btn btn-sm btn-outline" data-clear-key="' + escapeHtml(item.key) + '">Clear</button>' : '') +
        '</div></div>';
    }).join('');
    var proxy = document.getElementById('settingsProxy');
    if (proxy && data) proxy.value = data.proxy || '';
    if (status) {
      status.innerHTML = '<span class="dot idle"></span><span>' +
        escapeHtml(String(data.configured || 0)) + ' of ' + escapeHtml(String(data.total || keys.length)) +
        ' keys configured — blank fields are left untouched</span>';
    }
    var k = document.getElementById('statKeys');
    if (k && data) k.textContent = (data.configured || 0) + '/' + (data.total || 0);
  }).catch(function () {
    if (status) status.innerHTML = '<span class="dot error"></span><span>Could not load vault.</span>';
  });
}

function postSettings(payload, btn, busyText) {
  var original = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = busyText || 'Saving…'; }
  return apiFetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
    .then(function (res) {
      if (btn) { btn.disabled = false; btn.textContent = original; }
      if (!res.ok) { showToast('Error: ' + (res.data.error || 'save failed'), 'error'); return res; }
      loadSettings();
      apiFetch('/api/status').then(function (r) { return r.json(); }).then(function (s) {
        updateProxyUI(s.proxy || '');
        updateEngineTags(s);
        updateOverview(s);
      }).catch(function () {});
      return res;
    }).catch(function (err) {
      if (btn) { btn.disabled = false; btn.textContent = original; }
      showToast('Error: ' + err.message, 'error');
      throw err;
    });
}

/* Per-row delegation: the grid is re-rendered on every load, so one
   listener on the container outlives the buttons inside it. */
function settingsGridClick(e) {
  var saveBtn = e.target.closest ? e.target.closest('[data-save-key]') : null;
  var clearBtn = e.target.closest ? e.target.closest('[data-clear-key]') : null;
  if (saveBtn) {
    var key = saveBtn.getAttribute('data-save-key');
    var grid = document.getElementById('settingsGrid');
    var input = grid ? grid.querySelector('input[data-key="' + key + '"]') : null;
    var val = input ? input.value.trim() : '';
    if (!val) { showToast('Paste a key first', 'error'); return; }
    var payload = {};
    payload[key] = val;
    postSettings(payload, saveBtn, 'Saving…').then(function (res) {
      if (res && res.ok) showToast('Key saved', 'success');
    });
    return;
  }
  if (clearBtn) {
    var ckey = clearBtn.getAttribute('data-clear-key');
    var cpayload = {};
    cpayload[ckey] = '';
    postSettings(cpayload, clearBtn, 'Clearing…').then(function (res) {
      if (res && res.ok) showToast('Key cleared', 'info');
    });
  }
}

function settingsGridKeydown(e) {
  if (e.key !== 'Enter') return;
  var input = e.target.closest ? e.target.closest('input[data-key]') : null;
  if (!input) return;
  e.preventDefault();
  var grid = document.getElementById('settingsGrid');
  var btn = grid ? grid.querySelector('[data-save-key="' + input.getAttribute('data-key') + '"]') : null;
  if (btn) btn.click();
}

function saveSettings() {
  var grid = document.getElementById('settingsGrid');
  var payload = {};
  if (grid) {
    grid.querySelectorAll('input[data-key]').forEach(function (el) {
      // Only send touched fields: blank = leave untouched (not clear).
      if (el.value && el.value.trim()) payload[el.getAttribute('data-key')] = el.value.trim();
    });
  }
  var proxy = document.getElementById('settingsProxy');
  if (proxy) payload.proxy = proxy.value.trim();
  if (!Object.keys(payload).length) { showToast('Nothing to save — paste a key first', 'error'); return; }
  var btn = document.getElementById('settingsSave');
  postSettings(payload, btn, 'Saving…').then(function (res) {
    if (res && res.ok) showToast('Settings saved (' + (res.data.configured || 0) + ' keys set)', 'success');
  }).catch(function () {});
}

/* Two stores, two timestamp dialects (spyglass seconds, lens
   microseconds+tz) — trim to whole seconds so runs read uniformly. */
function fmtRunAt(stamp) {
  return String(stamp || '').slice(0, 19);
}

/* One stored run as a table row.
 *
 * Legacy Lens-Extender runs live in their own store: they can be listed
 * and deleted, but the timeline/diff/dossier readers query the Spyglass
 * store only. Those rows are marked, so a click says the history is not
 * available instead of loading a target that answers "no stored runs"
 * for a row that is right there. */
function caseRowHtml(c) {
  var legacy = String(c.qtype || '').indexOf('lens_') === 0;
  var title = legacy
    ? 'Legacy Lens-Extender run — history is not available in this build'
    : 'Load this target\'s timeline';
  return '<tr class="case-row' + (legacy ? ' case-row-legacy' : '') +
         '" data-target="' + escapeHtml(c.target) +
         '" data-qtype="' + escapeHtml(c.qtype) +
         '"' + (legacy ? ' data-legacy="1"' : '') +
         ' title="' + escapeHtml(title) + '"><td>' + escapeHtml(c.target) +
         '</td><td>' + escapeHtml(c.qtype) + '</td><td>' + c.id + '</td><td>' +
         escapeHtml(fmtRunAt(c.run_at)) + '</td>' +
         '<td class="case-del-cell"><button type="button" class="case-del" data-del-id="' + c.id +
         '" data-del-qtype="' + escapeHtml(c.qtype) +
         '" title="Delete this stored run">✕</button></td></tr>';
}

function loadCases() {
  var container = document.getElementById('casesList');
  if (!container) return;
  apiFetch('/api/cases')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      if (!data || data.length === 0) {
        container.innerHTML = '<p class="dim">No stored cases yet. Run a query with "Store in Cases" enabled.</p>';
        return;
      }
      var html = '<table><thead><tr><th>Target</th><th>Type</th><th>Run ID</th><th>Time</th><th></th></tr></thead><tbody>';
      data.forEach(function (c) { html += caseRowHtml(c); });
      html += '</tbody></table>';
      container.innerHTML = html;
    })
    .catch(function () {
      container.innerHTML = '<p class="dim">Could not load cases.</p>';
    });
}

