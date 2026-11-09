/* API token handling, the fetch wrapper, result-card helpers and the
section/tab switching every panel uses. */

/* ── API token ── */
/* When SPYGLASS_PRO_TOKEN is set server-side, every /api/*
   call must carry it. A token passed in the URL (?token=...)
   is remembered in localStorage and sent as a Bearer header;
   a 401 prompts for it once. */
var API_TOKEN = null;
(function () {
  var m = /[?&]token=([^&]+)/.exec(window.location.search);
  if (m) {
    try {
      localStorage.setItem('spyglass_token', decodeURIComponent(m[1]));
      window.history.replaceState(null, '', window.location.pathname);
    } catch (e) { /* private mode etc. — token just won't persist */ }
  }
  try { API_TOKEN = localStorage.getItem('spyglass_token'); } catch (e) {}
})();

function apiFetch(url, opts) {
  opts = opts || {};
  opts.headers = opts.headers || {};
  if (API_TOKEN) opts.headers['Authorization'] = 'Bearer ' + API_TOKEN;
  return fetch(url, opts).then(function (r) {
    if (r.status !== 401) return r;
    try { localStorage.removeItem('spyglass_token'); } catch (e) {}
    var t = window.prompt('Spyglass-Pro API token:');
    if (!t) throw new Error('unauthorized');
    API_TOKEN = t;
    try { localStorage.setItem('spyglass_token', t); } catch (e) {}
    opts.headers['Authorization'] = 'Bearer ' + t;
    return fetch(url, opts);
  });
}

/* Only http(s)/mailto links may be rendered as <a href> — scan
   results contain third-party URLs, and a javascript: URL there
   would be stored XSS. Anything else renders as inert text. */
function safeHref(url) {
  try {
    var u = new URL(url);
    if (['http:', 'https:', 'mailto:'].indexOf(u.protocol) === -1) return '';
    return u.href;
  } catch (e) {
    return '';
  }
}

document.addEventListener('DOMContentLoaded', function () {

  /* Copy JSON is delegated: result cards are inserted as HTML and repainted,
     so a listener per button would be lost on every render — and an inline
     onclick cannot work at all, because the response's Content-Security-Policy
     is script-src 'self' with no 'unsafe-inline'. */
  document.addEventListener('click', function (event) {
    var target = event.target;
    var btn = target && target.closest ? target.closest('[data-copy-id]') : null;
    if (btn) { copyResult(btn.getAttribute('data-copy-id'), btn); return; }
    if (target && target.closest && target.closest('#invLegAdd')) {
      addInvestigateLeg();
      return;
    }
    var drop = target && target.closest ? target.closest('[data-leg-remove]') : null;
    if (drop) {
      var block = drop.closest('.leg-block');
      if (block) block.remove();
    }
  });

  /* ── Navigation ── */
  var navItems = document.querySelectorAll('.nav-item');
  var panels = document.querySelectorAll('.panel');

  function activatePanel(panelId) {
    navItems.forEach(function (n) { n.classList.remove('active'); });
    panels.forEach(function (p) { p.classList.remove('active'); });
    var navItem = document.querySelector('.nav-item[data-panel="' + panelId + '"]');
    if (navItem) navItem.classList.add('active');
    var target = document.getElementById('panel-' + panelId);
    if (target) target.classList.add('active');
    var main = document.getElementById('mainContent');
    if (main) main.scrollTop = 0;
    /* Re-read on open: runs stored by another tab or a CLI scan since the
       last load belong in the table too. */
    if (panelId === 'cases') loadCases();
    /* Fresh on open: another tab may have added or checked a target. */
    if (panelId === 'targets') loadTargets();
    if (panelId === 'settings') loadBurnerSettings();
  }

  navItems.forEach(function (item) {
    item.addEventListener('click', function () {
      activatePanel(item.getAttribute('data-panel'));
      /* Platform shortcut tabs share one panel: highlight the clicked tab
         (not the first one for that panel) and preselect its platform. */
      var plat = item.getAttribute('data-platform');
      if (plat) {
        navItems.forEach(function (n) { n.classList.remove('active'); });
        item.classList.add('active');
        selectSocialPlatform(plat);
      }
    });
  });

  /* ── Proxy status (topbar indicator; editing lives in Settings) ── */
  var proxyStatus = document.getElementById('proxyStatus');

  function updateProxyUI(proxy) {
    if (!proxyStatus) return;
    var dot = proxyStatus.querySelector('.dot');
    var label = proxyStatus.querySelector('.proxy-label');
    if (proxy) {
      dot.className = 'dot active';
      label.textContent = proxy;
    } else {
      dot.className = 'dot idle';
      label.textContent = 'No Proxy';
    }
  }

  /* ── Generic run dispatcher ── */
  /* Only forms that declare a data-api are scans; the cases form reuses
     .module-form for styling but drives store queries of its own. */
  document.querySelectorAll('.module-form[data-api]').forEach(function (form) {
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var api = form.getAttribute('data-api');
      var resultsId = form.getAttribute('data-results');
      var targetEl = document.getElementById(form.getAttribute('data-target') || '');
      var target = targetEl ? targetEl.value.trim() : '';
      var qtype = form.getAttribute('data-qtype') || '';

      if (targetEl && !target) {
        showToast('Enter a target', 'error');
        return;
      }

      var btn = form.querySelector('.run-btn');
      setLoading(btn, true);
      var preflightQ = qtype || (api === 'investigate' ? 'investigate' : api);
      showScanning(resultsId, target, false, preflightQ);

      var flags = {};
      form.querySelectorAll('[data-flag]').forEach(function (el) {
        if (el.type === 'checkbox') {
          if (el.checked) flags[el.getAttribute('data-flag')] = '1';
        } else if (el.value) {
          flags[el.getAttribute('data-flag')] = el.value;
        }
      });
      form.querySelectorAll('[data-flag-input]').forEach(function (el) {
        if (el.value) flags[el.getAttribute('data-flag-input')] = el.value;
      });

      if (api === 'investigate') {
        var payload = {};
        form.querySelectorAll('[data-key]').forEach(function (el) {
          payload[el.getAttribute('data-key')] = el.value.trim();
        });
        /* Legs are pairs, not fields: platform + handle, and only when a
           handle was actually named. An empty handle must not become a leg —
           the server would have to invent a target to run it. */
        var legs = socialLegsPayload();
        if (legs.length) payload.social = legs;
        /* The option checkboxes (json/csv/report/store) are flags, not
           target fields — they have to ride along or they do nothing. */
        Object.keys(flags).forEach(function (k) { payload[k] = flags[k]; });
        runAsyncScan({
          url: '/api/investigate/run', method: 'POST', body: payload,
          resultsId: resultsId, target: target, qtype: 'investigate', btn: btn
        });
        return;
      }

      var params = new URLSearchParams();
      if (api === 'spyglass') {
        params.set('module', qtype);
        params.set('target', target);
        Object.keys(flags).forEach(function (k) { params.set(k, flags[k]); });
        runAsyncScan({
          url: '/api/spyglass/run?' + params.toString(), method: 'GET',
          resultsId: resultsId, target: target, qtype: qtype, btn: btn
        });
        return;
      }

      /* Social checks never reach this dispatcher: a check only exists
         against a tracked target, and the TARGETS/CHECK AGAIN flow
         (checkTarget below) owns it. */
      setLoading(btn, false);
      clearScan(resultsId);
      showToast('Unknown API: ' + api, 'error');
    });
  });

  /* ── Load status on startup ── */
  apiFetch('/api/status').then(function (r) { return r.json(); }).then(function (data) {
    if (typeof data.max_social_legs === 'number' && data.max_social_legs > 0) {
      SOCIAL_MAX_LEGS = data.max_social_legs;
    }
    updateProxyUI(data.proxy || '');
    updateEngineTags(data);
    updateOverview(data);
  }).catch(function () {
    showToast('Server unreachable', 'error');
  });

  /* ── Cases: diff / timeline / dossier ── */
  /* The cases form deliberately has no data-api: it is excluded from the
     generic run dispatcher above and drives the store queries instead. */
  var casesForm = document.getElementById('form-cases');
  if (casesForm) {
    casesForm.addEventListener('submit', function (e) { e.preventDefault(); });
  }

  /* Clicking a stored case loads that exact target and query type, so the
     filters can never be left pointing at someone else's target. */
  var casesList = document.getElementById('casesList');
  if (casesList) {
    casesList.addEventListener('click', function (e) {
      /* Delete button first: it lives inside the row, so it must win
         over the row-click timeline loader below. */
      var del = e.target.closest && e.target.closest('[data-del-id]');
      if (del) {
        e.stopPropagation();
        deleteCase(del.getAttribute('data-del-id'), del.getAttribute('data-del-qtype') || '', del);
        return;
      }
      var row = e.target.closest && e.target.closest('tr.case-row');
      if (!row) return;
      /* A legacy Lens run has no timeline in this build — say so instead
         of loading a target that answers "no stored runs". */
      if (row.getAttribute('data-legacy') === '1') {
        showToast('Legacy Lens-Extender case — history is not available in this build.', 'error');
        return;
      }
      var target = row.getAttribute('data-target') || '';
      var qtype = row.getAttribute('data-qtype') || '';
      document.getElementById('casesTarget').value = target;
      var sel = document.getElementById('casesQtype');
      if (sel) sel.value = qtype;
      casesQuery('timeline');
    });
  }

  /* "Search all query types" inside an empty-state message. */
  var casesDetail = document.getElementById('casesDetail');
  if (casesDetail) {
    casesDetail.addEventListener('click', function (e) {
      if (e.target.id === 'casesResetQtype') {
        e.preventDefault();
        var sel = document.getElementById('casesQtype');
        if (sel) sel.value = '';
        casesQuery('timeline');
        return;
      }
      if (e.target.id === 'dossierCopy') { copyDossier(); return; }
      if (e.target.id === 'dossierDl') { downloadDossier(); return; }
    });
  }
  var caseButtons = [
    ['casesDiffBtn', 'diff'],
    ['casesTimelineBtn', 'timeline'],
    ['casesProfileBtn', 'profile']
  ];
  caseButtons.forEach(function (pair) {
    var btn = document.getElementById(pair[0]);
    if (btn) btn.addEventListener('click', function () { casesQuery(pair[1]); });
  });

  /* ── Load cases + platform registry + settings vault ── */
  loadCases();
  loadSocialPlatforms();
  loadSettings();
  var settingsSave = document.getElementById('settingsSave');
  if (settingsSave) settingsSave.addEventListener('click', saveSettings);
  var settingsReload = document.getElementById('settingsReload');
  if (settingsReload) settingsReload.addEventListener('click', loadSettings);
  var settingsGrid = document.getElementById('settingsGrid');
  if (settingsGrid) {
    settingsGrid.addEventListener('click', settingsGridClick);
    settingsGrid.addEventListener('keydown', settingsGridKeydown);
  }
});

/* ── API Helpers ── */
function showToast(msg, type) {
  var container = document.getElementById('toastContainer');
  var toast = document.createElement('div');
  toast.className = 'toast ' + (type || 'info');
  toast.textContent = msg;
  container.appendChild(toast);
  setTimeout(function () { toast.remove(); }, 4000);
}

/* Themed replacement for window.confirm. Resolves true only when the
   operator submits the confirm button; Esc, backdrop clicks and Cancel
   all resolve false. */
function confirmAction(options) {
  var dialog = document.getElementById('confirmDialog');
  if (!dialog || typeof dialog.showModal !== 'function') return Promise.resolve(false);
  if (dialog.open) dialog.close('cancel');
  var opts = options || {};
  document.getElementById('confirmKicker').textContent = opts.kicker || 'Confirm action';
  document.getElementById('confirmTitle').textContent = opts.title || 'Are you sure?';
  document.getElementById('confirmBody').textContent = opts.body || '';
  document.getElementById('confirmCancel').textContent = opts.cancelLabel || 'Cancel';
  var ok = document.getElementById('confirmOk');
  ok.textContent = opts.confirmLabel || 'Confirm';
  ok.className = 'btn btn-sm ' + (opts.danger === false ? 'btn-primary' : 'btn-danger');
  dialog.returnValue = '';
  if (!dialog.dataset.backdropBound) {
    dialog.dataset.backdropBound = '1';
    dialog.addEventListener('click', function (event) {
      if (event.target === dialog) dialog.close('cancel');
    });
  }
  return new Promise(function (resolve) {
    function done() {
      dialog.removeEventListener('close', done);
      resolve(dialog.returnValue === 'confirm');
    }
    dialog.addEventListener('close', done);
    try {
      dialog.showModal();
    } catch (err) {
      dialog.removeEventListener('close', done);
      resolve(false);
      return;
    }
    var cancel = document.getElementById('confirmCancel');
    if (cancel) cancel.focus();
  });
}

/* Optional recon tools (sherlock, maigret, holehe, ignorant, ...) are
   discovered on PATH. A missing one does not fail a scan — the engine
   skips that leg — so without this the UI would present a partial result
   as a complete one. */
var STATUS = null;

function updateEngineTags(data) {
  STATUS = data || null;
  // The topbar engine pills are gone (replaced by the Overview data-source
  // grid), but the partial-recon banner still needs its status snapshot —
  // an early return here once silently killed it. Never gate this on DOM.
  renderMissingNotice();
}

/* A quiet line on the panels whose recon legs are incomplete. */
function renderMissingNotice() {
  var notice = document.getElementById('toolNotice');
  if (!notice || !STATUS) return;
  var degraded = STATUS.degraded || {};
  var lines = [];
  var labels = { email: 'Email', username: 'Username', phone: 'Phone',
                 website: 'Website', metadata: 'Metadata' };
  Object.keys(degraded).forEach(function (qtype) {
    lines.push((labels[qtype] || qtype) + ': no ' + degraded[qtype].join(', '));
  });
  if (!lines.length) {
    notice.innerHTML = '';
    notice.style.display = 'none';
    return;
  }
  notice.style.display = 'block';
  notice.innerHTML = '<span class="tool-notice-title">Partial recon</span> Some optional ' +
    'tools are not installed, so those legs are skipped: ' + escapeHtml(lines.join(' · ')) +
    '. <code>pip install holehe sherlock maigret ignorant</code> or <code>brew install</code> them to enable.';
}

function setLoading(btn, loading) {
  if (!btn) return;
  if (!btn.getAttribute('data-original-text')) {
    btn.setAttribute('data-original-text', btn.textContent);
  }
  if (loading) {
    btn.disabled = true;
    btn.classList.add('loading');
    btn.innerHTML = '<span class="spinner"></span> Running<span class="ellipsis"></span>';
  } else {
    btn.disabled = false;
    btn.classList.remove('loading');
    btn.textContent = btn.getAttribute('data-original-text');
  }
}

