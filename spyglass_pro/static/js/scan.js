/* A running scan: the live engine log, the pre-flight power check,
the async job stream and result-card chrome. */

/* ── In-progress scanning card: live engine log, not theater ──
 *
 * The radar/bar only mean "the server is working" (indeterminate). The
 * live log lines below them are REAL — pushed by the engine as each leg
 * runs, via /api/stream/<job_id> (SSE), with /api/job/<id> polling as
 * fallback when streams are full. The rotating fake verbs are gone. */
var activeScans = {};

function fmtElapsed(ms) {
  var s = Math.floor(ms / 1000);
  if (s < 60) return s + 's';
  return Math.floor(s / 60) + 'm ' + (s % 60) + 's';
}

function clearScan(resultsId) {
  var scan = activeScans[resultsId];
  if (scan) {
    scan.cancelled = true;
    clearInterval(scan.timer);
    if (scan.pollTimer) clearTimeout(scan.pollTimer);
    if (scan.abort) { try { scan.abort.abort(); } catch (e) {} }
    delete activeScans[resultsId];
  }
  var card = document.getElementById('scanning-' + resultsId);
  if (card) card.remove();
}

function showScanning(resultsId, target, append, qtype) {
  clearScan(resultsId);
  var container = document.getElementById(resultsId);
  if (!container) return;
  var start = Date.now();
  var safeTarget = target ? String(target).slice(0, 120) : '';
  var html = '<div class="result-card scan-card" id="scanning-' + resultsId + '">' +
    '<div class="scan-radar"><span></span><span></span><span></span><i></i></div>' +
    '<div class="scan-title">Scan in progress</div>' +
    (safeTarget ? '<div class="scan-target">' + escapeHtml(safeTarget) + '</div>' : '') +
    '<div class="preflight" id="preflight-' + resultsId + '">' + preflightHtml(qtype || '') + '</div>' +
    '<div class="scan-status"><span class="live-dot"></span><span class="scan-live">Connecting to live log…</span></div>' +
    '<div class="scan-bar"><span></span></div>' +
    '<div class="scan-log" id="scanlog-' + resultsId + '"><div class="scan-log-lines"></div></div>' +
    '<div class="scan-timer">0s elapsed</div>' +
    '</div>';
  if (append) container.insertAdjacentHTML('afterbegin', html);
  else container.innerHTML = html;
  var card = document.getElementById('scanning-' + resultsId);
  var timerEl = card ? card.querySelector('.scan-timer') : null;
  activeScans[resultsId] = {
    timer: setInterval(function () {
      if (timerEl) timerEl.textContent = fmtElapsed(Date.now() - start) + ' elapsed';
    }, 1000),
    cancelled: false,
    lines: 0
  };
  // Fresh tool status in the background: the pre-flight line above renders
  // from cache instantly, then corrects itself if anything changed.
  refreshPreflight(resultsId, qtype || '');
}

function appendScanLog(resultsId, line) {
  var scan = activeScans[resultsId];
  var box = document.getElementById('scanlog-' + resultsId);
  if (!box) return;
  var lines = box.querySelector('.scan-log-lines');
  if (!lines) return;
  var div = document.createElement('div');
  div.className = 'run-log-line';
  div.textContent = line;
  lines.appendChild(div);
  while (lines.children.length > 40) lines.removeChild(lines.firstChild);
  box.scrollTop = box.scrollHeight;
  if (scan) {
    scan.lines += 1;
    var card = document.getElementById('scanning-' + resultsId);
    var live = card ? card.querySelector('.scan-live') : null;
    if (live) live.textContent = 'Live · ' + scan.lines + ' line' + (scan.lines === 1 ? '' : 's');
  }
}

/* ── Pre-flight power check ──
 *
 * Rendered from the cached /api/status (+ vault snapshot) before every
 * scan: which legs will actually run and which are skipped. A partial
 * result must never look like a complete one, so the scan says so up
 * front instead of after. */
var PREFLIGHT_TOOLS = {
  email: ['holehe', 'user-scanner', 'blackbird'],
  username: ['user-scanner', 'sherlock', 'maigret', 'blackbird'],
  phone: ['ignorant', 'phoneinfoga'],
  website: ['dig', 'whois'],
  metadata: ['exiftool'],
  opsec: [],
  social: []
};
var PREFLIGHT_KEYS = {
  darkweb: [['intelx_api_key', 'IntelX'], ['hibp_api_key', 'HIBP']],
  email: [['hibp_api_key', 'HIBP']],
  username: [['hibp_api_key', 'HIBP']],
  phone: [['hibp_api_key', 'HIBP']]
};
/* What each missing key would actually unlock, in the operator's words
 * from the vault — so PARTIAL POWER names the upgrade, not just the gap.
 * Phrases mirror the Settings help text; adding a key here without the
 * engine honoring it would be a lie, so keep the two in step. */
var PREFLIGHT_WHY = {
  intelx_api_key: 'paste + breach archive',
  hibp_api_key: 'authoritative breach list'
};
var SETTINGS_CACHE = null;

function settingsKeySet(key) {
  if (!SETTINGS_CACHE || !SETTINGS_CACHE.keys) return null;
  for (var i = 0; i < SETTINGS_CACHE.keys.length; i++) {
    if (SETTINGS_CACHE.keys[i].key === key) return !!SETTINGS_CACHE.keys[i].configured;
  }
  return null;
}

function preflightHtml(qtype) {
  var tools = (STATUS && STATUS.tools) || {};
  var degraded = (STATUS && STATUS.degraded) || {};
  var needed = PREFLIGHT_TOOLS[qtype];
  var keySpecs = PREFLIGHT_KEYS[qtype];
  // Investigation spans every leg: summarise across all tool groups.
  if (qtype === 'investigate') {
    var all = [];
    Object.keys(PREFLIGHT_TOOLS).forEach(function (k) {
      (PREFLIGHT_TOOLS[k] || []).forEach(function (t) { if (all.indexOf(t) === -1) all.push(t); });
    });
    needed = all;
  }
  var bits = [];
  var full = true;
  if (needed && needed.length) {
    var have = needed.filter(function (t) { return tools[t]; });
    var missing = needed.filter(function (t) { return !tools[t]; });
    if (missing.length) full = false;
    bits.push(have.length + '/' + needed.length + ' tools detected' +
      (missing.length ? ' — missing ' + missing.join(', ') : ' — ' + needed.join(', ')));
  } else if (qtype === 'social') {
    /* No CLI legs and no keys: the panel is the registry. A healthy
       social scan adds NO detail line — the platform roll-call is
       documentation, not scan status, and it added a line of noise to
       every run. The badge alone is the answer; only a dead engine
       speaks. */
    var nplats = ((STATUS && STATUS.platforms) || []).length;
    if (!nplats) {
      full = false;
      bits.push('social engine failed to load');
    }
  } else if (degraded[qtype]) {
    full = false;
    bits.push('missing ' + degraded[qtype].join(', '));
  }
  if (keySpecs) {
    var haveK = keySpecs.filter(function (spec) { return settingsKeySet(spec[0]); });
    var unknown = keySpecs.some(function (spec) { return settingsKeySet(spec[0]) === null; });
    if (haveK.length < keySpecs.length) full = false;
    bits.push('enrichment ' + haveK.length + '/' + keySpecs.length + ' keys' +
      (haveK.length ? ' (' + haveK.map(function (s) { return s[1]; }).join(', ') + ')' : '') +
      (unknown ? ' — open Settings to check' : ''));
    /* Name the upgrade, not just the gap: each missing key with what it
       unlocks on this run. Only when the vault state is known — a null
       cache must not present guesses as missing keys. */
    if (!unknown) {
      var missingK = keySpecs.filter(function (spec) { return !settingsKeySet(spec[0]); });
      if (missingK.length) {
        bits.push('add ' + missingK.map(function (spec) {
          var why = PREFLIGHT_WHY[spec[0]];
          return spec[1] + (why ? ' (' + why + ')' : '');
        }).join(' + ') + ' in Settings');
      }
    }
  }
  if (!bits.length) {
    if (!STATUS) return '<span class="power-badge partial">CHECKING TOOLS…</span>';
    if (qtype === 'social') return '<span class="power-badge full">FULL POWER</span>';
    return '<span class="power-badge full">FULL POWER</span><span class="preflight-detail">keyless legs + breach data</span>';
  }
  return '<span class="power-badge ' + (full ? 'full' : 'partial') + '">' +
    (full ? 'FULL POWER' : 'PARTIAL POWER') + '</span>' +
    '<span class="preflight-detail">' + escapeHtml(bits.join(' · ')) + '</span>';
}

function refreshPreflight(resultsId, qtype) {
  apiFetch('/api/status').then(function (r) { return r.json(); }).then(function (data) {
    if (typeof data.max_social_legs === 'number' && data.max_social_legs > 0) {
      SOCIAL_MAX_LEGS = data.max_social_legs;
    }
    updateProxyUI(data.proxy || '');
    updateEngineTags(data);
    var el = document.getElementById('preflight-' + resultsId);
    if (el) el.innerHTML = preflightHtml(qtype);
  }).catch(function () {});
}

/* ── Async scan engine: submit non-blocking, stream the live log ── */
function sseHeaders() {
  var headers = {};
  if (API_TOKEN) headers['Authorization'] = 'Bearer ' + API_TOKEN;
  return headers;
}

function runAsyncScan(opts) {
  var url = opts.url, method = opts.method || 'GET';
  var resultsId = opts.resultsId, qtype = opts.qtype || '';
  var btn = opts.btn || null, append = !!opts.append;
  var fetchOpts = { headers: sseHeaders() };
  if (method === 'POST') {
    var body = opts.body || {};
    body.async = '1';
    fetchOpts.method = 'POST';
    fetchOpts.headers['Content-Type'] = 'application/json';
    fetchOpts.body = JSON.stringify(body);
  } else {
    url += (url.indexOf('?') === -1 ? '?' : '&') + 'async=1';
  }
  apiFetch(url, fetchOpts).then(function (r) { return r.json(); }).then(function (data) {
    if (data && data.job_id) {
      streamJob(data.job_id, opts);
    } else {
      // Synchronous answer (queue rejection, validation error, …).
      setLoading(btn, false);
      displayResults(resultsId, data, append, qtype, opts.target);
      if (opts.onDone) opts.onDone(data);
    }
  }).catch(function (err) {
    var scan = activeScans[resultsId];
    if (scan && scan.cancelled) return;
    setLoading(btn, false);
    clearScan(resultsId);
    /* A request-level failure never reaches onDone — tell the caller so
       a scan-mode UI can restore itself instead of hiding forever. */
    if (opts.onFail) opts.onFail(err);
    showToast('Error: ' + err.message, 'error');
  });
}

function finishAsyncScan(opts, result) {
  var scan = activeScans[opts.resultsId];
  if (scan && scan.cancelled) return;
  setLoading(opts.btn || null, false);
  displayResults(opts.resultsId, result, !!opts.append, opts.qtype || '', opts.target);
  if (opts.onDone) opts.onDone(result);
}

function streamJob(jobId, opts) {
  var resultsId = opts.resultsId;
  var scan = activeScans[resultsId];
  if (!scan) return;
  var controller = null;
  try { controller = new AbortController(); scan.abort = controller; } catch (e) {}
  var streamUrl = '/api/stream/' + encodeURIComponent(jobId);
  var headers = sseHeaders();
  fetch(streamUrl, { headers: headers, signal: controller ? controller.signal : undefined })
    .then(function (resp) {
      if (!resp.ok || !resp.body) { pollJob(jobId, opts, 0); return null; }
      var reader = resp.body.getReader();
      var decoder = new TextDecoder();
      var buf = '';
      var finished = false;
      function pump() {
        return reader.read().then(function (chunk) {
          var cur = activeScans[resultsId];
          if (!cur || cur.cancelled) { try { reader.cancel(); } catch (e) {} return; }
          if (chunk.done) {
            if (!finished) pollJob(jobId, opts, cur.lines);
            return;
          }
          buf += decoder.decode(chunk.value, { stream: true });
          var frames = buf.split('\n\n');
          buf = frames.pop();
          frames.forEach(function (frame) {
            var event = null, payload = null;
            frame.split('\n').forEach(function (ln) {
              if (ln.indexOf('event:') === 0) event = ln.slice(6).trim();
              else if (ln.indexOf('data:') === 0) payload = ln.slice(5).trim();
            });
            if (!event || payload === null) return; // : ping keep-alive
            if (event === 'log') {
              try { appendScanLog(resultsId, JSON.parse(payload).line); } catch (e) {}
            } else if (event === 'done') {
              finished = true;
              try { reader.cancel(); } catch (e) {}
              var result = {};
              try { result = JSON.parse(payload); } catch (e) {}
              finishAsyncScan(opts, result);
            } else if (event === 'error') {
              finished = true;
              try { reader.cancel(); } catch (e) {}
              pollJob(jobId, opts, (activeScans[resultsId] || {}).lines || 0);
            }
          });
          return pump();
        });
      }
      return pump();
    }).catch(function () {
      var cur = activeScans[resultsId];
      if (cur && !cur.cancelled) pollJob(jobId, opts, cur.lines || 0);
    });
}

function pollJob(jobId, opts, seen) {
  var resultsId = opts.resultsId;
  var scan = activeScans[resultsId];
  if (!scan || scan.cancelled) return;
  apiFetch('/api/job/' + encodeURIComponent(jobId)).then(function (r) { return r.json(); }).then(function (job) {
    var cur = activeScans[resultsId];
    if (!cur || cur.cancelled) return;
    cur.pollFails = 0;
    if (job.error && job.error.indexOf('unknown job') === 0) {
      finishAsyncScan(opts, { error: job.error });
      return;
    }
    var lines = job.progress || [];
    for (var i = seen; i < lines.length; i++) appendScanLog(resultsId, lines[i]);
    if (job.status === 'done') {
      finishAsyncScan(opts, job.result || { error: job.error || 'empty result' });
      return;
    }
    cur.pollTimer = setTimeout(function () { pollJob(jobId, opts, lines.length); }, 1500);
  }).catch(function (err) {
    var cur = activeScans[resultsId];
    if (!cur || cur.cancelled) return;
    /* A server restart mid-scan used to retry forever: the card sat on
       "scan in progress" with a ticking timer and lines that would never
       come. Bounded now — a minute of refused connections means the
       server is gone, so say so instead of pretending to still scan. */
    cur.pollFails = (cur.pollFails || 0) + 1;
    if (cur.pollFails > 20) {
      finishAsyncScan(opts, { error: 'connection to the server was lost — ' +
        'this check may have finished on the server side; reload the page to see it' });
      return;
    }
    cur.pollTimer = setTimeout(function () { pollJob(jobId, opts, seen); }, 3000);
  });
}

/* ── Result card chrome ──
 *
 * A finished card answers two questions and nothing else: what was found,
 * and which tool found it. Everything else a run carries — the progress
 * log, derived findings, module diagnostics, artifacts, the raw payload —
 * sleeps behind a disclosure until asked for. A result that needs its log
 * read to be understood is not a result. */
var RESULT_KIND = {
  email: 'Email', username: 'Username', phone: 'Phone', website: 'Website',
  darkweb: 'Dark web', investigate: 'Investigation', investigation: 'Investigation',
  opsec: 'OPSEC', metadata: 'Metadata', social: 'Social'
};

function resultKind(data, qtype) {
  if (data && data.platform) return String(data.platform);
  return RESULT_KIND[qtype] || (qtype ? String(qtype) : 'Result');
}

function socialHandle(value) {
  var v = String(value || '');
  return v.charAt(0) === '@' ? v : '@' + v;
}

function resultTarget(data, qtype, fallback) {
  if (fallback) return qtype === 'social' ? socialHandle(fallback) : fallback;
  if (data && data.target) return String(data.target);
  if (data && data.handle) return socialHandle(data.handle);
  if (data && data.query) return String(data.query);
  if (data && data.inputs && typeof data.inputs === 'object') {
    return Object.keys(data.inputs).map(function (k) { return data.inputs[k]; })
      .filter(function (v) { return v; }).join(' · ');
  }
  return '';
}

function resultHead(data, qtype, target) {
  var html = '<div class="result-head"><span class="result-kind">' +
             escapeHtml(resultKind(data, qtype)) + '</span>';
  var t = resultTarget(data, qtype, target);
  if (t) html += '<span class="result-target">' + escapeHtml(t) + '</span>';
  return html + '</div>';
}

/* One collapsed drawer. The summary is the only visible part — it reads as
   a small tab, and opening it claims the full card width. */
function resultTab(label, inner, count) {
  if (!inner) return '';
  var n = (count === undefined || count === null) ? '' : ' (' + count + ')';
  return '<details class="result-tab"><summary>' + escapeHtml(label) + n +
         '</summary><div class="result-tab-body">' + inner + '</div></details>';
}

function runLogHtml(lines) {
  var html = '<div class="run-log">';
  lines.forEach(function (line) {
    html += '<div class="run-log-line">' + escapeHtml(line) + '</div>';
  });
  return html + '</div>';
}

function artifactsHtml(items) {
  var html = '<div class="artifact-list">';
  items.forEach(function (a) {
    html += '<div class="artifact-item"><span class="artifact-kind">' +
            escapeHtml(a.kind) + '</span><code>' + escapeHtml(a.path) +
            '</code></div>';
  });
  return html + '</div>';
}

function displayResults(containerId, data, append, qtype, target) {
  clearScan(containerId);
  var container = document.getElementById(containerId);
  if (!container) return;

  var html;
  if (!data || (typeof data === 'object' && Object.keys(data).length === 0)) {
    html = '<div class="result-card"><p class="dim">No results returned.</p></div>';
  } else if (data.error) {
    html = '<div class="result-card">' + resultHead(data, qtype, target) +
           '<p class="status-err">Error: ' + escapeHtml(data.error) + '</p></div>';
  } else {
    var result = renderResult(data, qtype || '');
    html = '<div class="result-card">';
    html += resultHead(data, qtype, target);
    if (data.summary) {
      html += '<p class="result-summary">' + escapeHtml(data.summary) + '</p>';
    }
    html += '<div class="result-body">' + result.body + '</div>';

    /* Everything the card deliberately does not show on its face. */
    var details = '';
    if (data.normalized) details += renderNormalized(data.normalized);
    if (result.details) details += result.details;
    if (Array.isArray(data.artifacts) && data.artifacts.length) {
      details += '<span class="result-subtitle">Artifacts</span>' +
                 artifactsHtml(data.artifacts);
    }
    if (data.stored_run_id) {
      details += '<div class="artifact-list"><span class="result-subtitle">Stored</span>' +
                 '<div class="artifact-item"><span class="artifact-kind">case</span>' +
                 '<code>run #' + escapeHtml(String(data.stored_run_id)) +
                 ' — visible under Stored Cases</code></div></div>';
    }
    if (data.artifact_error) {
      details += '<p class="status-err">Export error: ' + escapeHtml(data.artifact_error) + '</p>';
    }
    if (data.facts_error) {
      details += '<p class="status-err">Findings error: ' + escapeHtml(data.facts_error) + '</p>';
    }

    var tabs = '';
    if (details) tabs += resultTab('Details', details);
    if (Array.isArray(data.progress) && data.progress.length) {
      tabs += resultTab('Run log', runLogHtml(data.progress), data.progress.length);
    }
    var raw = typeof data === 'object' ? JSON.stringify(data, null, 2) : String(data);
    tabs += resultTab('Raw JSON', '<pre data-raw-json>' + escapeHtml(raw) + '</pre>');
    html += '<div class="result-tabs">' + tabs + '</div>';
    html += '<div class="export-btns">';
    html += '<button type="button" class="btn btn-sm btn-outline" data-copy-id="' +
            escapeHtml(containerId) + '">Copy JSON</button>';
    html += '</div></div>';
  }

  if (append) {
    container.insertAdjacentHTML('beforeend', html);
  } else {
    container.innerHTML = html;
  }

  /* A stored run changes the Cases table — refresh it in place so the
     newest scan shows up without a page reload. */
  if (data && data.stored_run_id) {
    loadCases();
  }
}

