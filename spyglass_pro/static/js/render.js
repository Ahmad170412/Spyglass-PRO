/* Result rendering: the renderer registry and one renderer per shape —
social profiles, normalized facts, accounts, each OSINT module, the
cross-tool investigation and the person card. */

/* ── Structured result rendering ── */
/* ── Render registry ──
   Each result type declares how to recognise and render itself, so adding
   a result type is one entry here instead of another branch in a chain
   that every new type has to be threaded through. `matches` is checked in
   order; the first hit wins. Order matters only where two shapes could
   both match, so keep the specific ones above the generic ones. */
var RENDERERS = [
  { name: 'social',     matches: function (d) { return d.platform !== undefined && d.handle !== undefined; },
    render: renderSocial, details: renderSocialDetails },
  { name: 'investigate', matches: function (d, q) {
      return q === 'investigate' || q === 'investigation' ||
             d.entities !== undefined || d.person !== undefined;
    },
    render: renderInvestigate, details: renderInvestigateDetails },
  { name: 'opsec',      matches: function (d) { return d.direct !== undefined && d.recommendations !== undefined; },
    render: renderOpsec },
  { name: 'phone',      matches: function (d) { return d.phonenumbers !== undefined; },
    render: renderPhone },
  { name: 'website',    matches: function (d) {
      return d.whois !== undefined || d.dns_records !== undefined || d.ct !== undefined; },
    render: renderWebsite },
  { name: 'darkweb',    matches: function (d) { return d.ahmia !== undefined; },
    render: renderDarkweb },
  { name: 'username',   matches: function (d) {
      return d.all_4 !== undefined || d.all_3_no_bb !== undefined ||
             d.all_3_no_mg !== undefined || d.all_3_no_sh !== undefined ||
             d.all_3_no_us !== undefined || d.us_only !== undefined ||
             d.sherlock_only !== undefined || d.maigret_only !== undefined;
    },
    render: renderUsername },
  { name: 'email',      matches: function (d) {
      return d.both !== undefined || d.holehe_only !== undefined ||
             d.user_scanner_only !== undefined;
    },
    render: renderEmail }
];

/* Renderers may expose a `details` builder for content that belongs in the
   collapsed Details drawer rather than the result body. `renderResult`
   returns both halves; `renderBody` stays string-only for nested calls
   (investigation sub-results, legacy callers). */
function renderResult(data, qtype) {
  for (var i = 0; i < RENDERERS.length; i++) {
    var entry = RENDERERS[i];
    if (entry.matches(data, qtype)) {
      return {
        body: entry.render(data, qtype) || '',
        details: entry.details ? (entry.details(data, qtype) || '') : ''
      };
    }
  }
  return { body: renderGeneric(data), details: '' };
}

function renderBody(data, qtype) {
  return renderResult(data, qtype).body;
}

/* ── Social (registry-driven, one layout for every platform) ── *//* Mirror of PROFILE_FIELDS in spyglass_pro/social/schema.py — the field
   metadata lives in Python and this is its renderer-side copy. Keep the
   two in step: tests/test_social.py parses this block and fails if it
   drifts from the Python tuple (key order, label and type). */
var SOCIAL_FIELDS = [
  { key: 'display_name', label: 'Name', type: 'text' },
  { key: 'bio', label: 'Bio', type: 'text' },
  { key: 'url', label: 'Profile URL', type: 'link' },
  { key: 'follower_count', label: 'Followers', type: 'count' },
  { key: 'following_count', label: 'Following', type: 'count' },
  { key: 'post_count', label: 'Posts', type: 'count' },
  { key: 'verified', label: 'Verified', type: 'bool' },
  { key: 'private', label: 'Private', type: 'bool' },
  { key: 'joined', label: 'Joined', type: 'date' },
  { key: 'location', label: 'Location', type: 'text' },
  { key: 'website', label: 'Website', type: 'link' },
  { key: 'avatar_url', label: 'Avatar', type: 'image' },
  { key: 'contact_email', label: 'Contact Email', type: 'text' },
  { key: 'external_links', label: 'External Links', type: 'list' }
];

function pluralize(n, one) {
  return n + ' ' + (n === 1 ? one : one + 's');
}

function socialCell(field, value) {
  if (field.type === 'count' && typeof value === 'number') {
    return value.toLocaleString();
  }
  if (field.type === 'date' && value) {
    return escapeHtml(String(value).slice(0, 10));
  }
  if (field.type === 'bool') {
    return value ? 'yes' : 'no';
  }
  if (field.type === 'list') {
    return value.map(function (item) {
      var href = safeHref(item);
      return href ? '<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener">' +
                    escapeHtml(item) + '</a>' : escapeHtml(item);
    }).join(', ');
  }
  if (field.type === 'link' || field.type === 'image') {
    var link = safeHref(value);
    return link ? '<a href="' + escapeHtml(link) + '" target="_blank" rel="noopener">' +
                  escapeHtml(value) + '</a>' : escapeHtml(value);
  }
  return escapeHtml(value);
}

function renderSocial(d) {
  var html = '';

  if (d.error) {
    html += '<p class="res-line">Error: <span class="status-err">' +
            escapeHtml(d.error) + '</span></p>';
  }

  /* Fields the platform can never return are omitted, not shown as empty,
     so a blank cell always means "this run did not retrieve it". */
  var rows = '';
  SOCIAL_FIELDS.forEach(function (field) {
    var value = d[field.key];
    if (value === null || value === undefined || value === '' ||
        (Array.isArray(value) && !value.length) ||
        (field.type === 'bool' && !value)) {
      return;
    }
    rows += '<tr><td class="dim">' + escapeHtml(field.label) + '</td><td>' +
            socialCell(field, value) + '</td></tr>';
  });
  if (rows) {
    html += '<table class="res-table"><tbody>' + rows + '</tbody></table>';
  } else if (!d.error) {
    html += '<p class="dim">No profile fields retrieved.</p>';
  }

  if (d.posts && d.posts.length) {
    html += '<h4>Posts (' + d.posts.length + ')</h4><ul class="post-list">';
    d.posts.slice(0, 12).forEach(function (post) {
      var href = safeHref(post.url || '');
      var caption = escapeHtml(post.caption || '(no caption)');
      var meta = [];
      if (post.likes !== undefined && post.likes !== null) meta.push(pluralize(post.likes, 'like'));
      if (post.comments !== undefined && post.comments !== null) meta.push(pluralize(post.comments, 'comment'));
      if (post.timestamp) meta.push(escapeHtml(String(post.timestamp).slice(0, 10)));
      html += '<li>' + (href ? '<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener">' +
                          caption + '</a>' : caption);
      if (meta.length) html += ' <span class="dim">(' + escapeHtml(meta.join(' · ')) + ')</span>';
      html += '</li>';
    });
    html += '</ul>';
  }
  return html;
}

/* Session state, what the platform refused to return, and collection
   counters: operator diagnostics, not findings. They live in Details. */
function renderSocialDetails(d) {
  if (!d || d.error) return '';
  var html = '';
  /* Logged-out in red reads as failure — but for keyless platforms no
     session can or should exist, so say so plainly instead. */
  var keyless = (typeof SOCIAL_META !== 'undefined') && SOCIAL_META &&
    SOCIAL_META[d.platform] && !SOCIAL_META[d.platform].browser;
  if (d.logged_in) {
    html += renderStatusLine('Session', 'burner logged in', true);
  } else if (keyless) {
    html += '<p class="res-line dim">Session: none needed (keyless)</p>';
  } else {
    html += renderStatusLine('Session', 'logged out', false);
  }
  html += renderStatusLine('Source', d.source || 'n/a', !!d.source);

  /* Walls are the honest counterpart of an empty list. */
  var walls = d.walls || {};
  Object.keys(walls).forEach(function (kind) {
    html += renderStatusLine(walls[kind].label || kind, walls[kind].why || 'unavailable', false);
  });

  if (d.metrics && Object.keys(d.metrics).length) {
    html += '<span class="result-subtitle">Collected</span>';
    Object.keys(d.metrics).sort().forEach(function (name) {
      html += renderStatusLine(name.replace(/_/g, ' '), d.metrics[name], true);
    });
  }

  if (d.notes && d.notes.length) {
    html += '<span class="result-subtitle">Notes</span>';
    d.notes.forEach(function (note) {
      html += '<p class="res-line">' + escapeHtml(note) + '</p>';
    });
  }
  return html;
}

/* ── Platform shortcut tabs: three entries, one shared panel ──
 *
 * The sidebar tab IS the picker — there is no platform dropdown in the
 * panel (it used to duplicate the tabs and disagree with them). The active
 * tab writes its key into the hidden #socialPlatform field and updates the
 * name line; that field is what every later read of "the selected platform"
 * uses. Unknown keys are remembered until the registry answers so an early
 * click never silently runs the wrong platform. */
var pendingSocialPlatform = null;
var SOCIAL_LABELS = {};
var SOCIAL_META = {};
/* Last registry answer, so a social leg added after the fetch resolves can be
   filled without asking the server again. */
var SOCIAL_PLATFORMS = [];
/* The server's own leg cap, from /api/status. 0 means "not told yet": the
   client then adds rows and lets the server refuse, which is honest — a
   hardcoded six here would drift from _MAX_SOCIAL_LEGS the day it changes. */
var SOCIAL_MAX_LEGS = 0;
/* Pre-registry display labels, for the moment between a click and the
   registry fetch resolving. Derived labels (capitalize(key)) read wrong
   for GitHub; this map only ever paints a name, never gates behaviour. */
var SOCIAL_FALLBACK_LABELS = {
  instagram: 'Instagram', mastodon: 'Mastodon', bluesky: 'Bluesky',
  github: 'GitHub', gitlab: 'GitLab', keybase: 'Keybase', x: 'X'
};

function socialLabel(key) {
  return SOCIAL_LABELS[key] || SOCIAL_FALLBACK_LABELS[key] || key;
}

function selectSocialPlatform(key) {
  var sel = document.getElementById('socialPlatform');
  if (!sel) { pendingSocialPlatform = key; return; }
  /* The click wins immediately, registry answered or not: the hidden
     field is what submit reads, so deferring it until the list arrives
     let a fast click run the *previous* platform silently. An unknown
     platform submits too — the server names the gap, honestly. */
  sel.value = key;
  pendingSocialPlatform = null;
  var name = document.getElementById('socialPlatformName');
  if (name) name.textContent = socialLabel(key);
  updateSocialCaps(null);
  /* The tab *is* the dashboard: switching platforms re-resolves that
     platform's tracked target and repaints stats/diff/history. */
  loadSocialDashboard(key);
}

/* ── Platform list (registry-driven) ── */

/* One registry-driven picker for every platform list in the app. `noneLabel`
   adds an empty first option for an optional leg, and a selection the
   operator already made survives the repaint. */
/* A select, by id (the template's own) or by element (a leg added later). */
function fillPlatformSelect(target, noneLabel, list) {
  var el = (target && typeof target !== 'string') ? target
                                                 : document.getElementById(target);
  if (!el) return;
  var keep = el.value;
  var html = list.map(function (p) {
    return '<option value="' + escapeHtml(p.key) + '">' +
      escapeHtml(p.label || p.key) + '</option>';
  }).join('');
  if (noneLabel) {
    html = '<option value="">' + escapeHtml(noneLabel) + '</option>' + html;
  }
  el.innerHTML = html;
  if (keep) el.value = keep;
}

/* The investigation's social legs, read from the rows on the form. A row
   with no handle (or no platform) is not a leg: the server would have to
   invent a target to run it. `rows` is injectable for the suite. */
function socialLegsPayload(rows) {
  var blocks = rows;
  if (!blocks && typeof document.querySelectorAll === 'function') {
    blocks = document.querySelectorAll('#invLegs .leg-block');
  }
  var legs = [];
  Array.prototype.forEach.call(blocks || [], function (block) {
    if (!block || typeof block.querySelector !== 'function') return;
    var sel = block.querySelector('[data-leg="platform"]');
    var input = block.querySelector('[data-leg="handle"]');
    var platform = sel && sel.value ? String(sel.value).trim().toLowerCase() : '';
    var handle = input && input.value ? String(input.value).trim().replace(/^@+/, '') : '';
    if (platform && handle) legs.push({ platform: platform, handle: handle });
  });
  return legs;
}

/* One more leg row. The server owns the cap (SOCIAL_MAX_LEGS, from
   /api/status); the button says so instead of appending a row the server
   would drop. With no cap known, nothing is blocked locally. */
function legCapReached(count) {
  return SOCIAL_MAX_LEGS > 0 && count >= SOCIAL_MAX_LEGS;
}

function addInvestigateLeg() {
  var host = document.getElementById('invLegs');
  if (!host) return;
  var blocks = host.querySelectorAll('.leg-block');
  if (legCapReached(blocks.length)) {
    showToast(SOCIAL_MAX_LEGS + ' social legs is the limit for one investigation',
              'error');
    return;
  }
  var block = document.createElement('div');
  block.className = 'leg-block';
  block.innerHTML =
    '<div class="form-row"><label>Social Platform</label>' +
    '<select data-leg="platform" aria-label="Social platform"></select></div>' +
    '<div class="form-row"><label>Social Handle</label>' +
    '<input type="text" data-leg="handle" aria-label="Social handle" ' +
    'placeholder="second account" /></div>' +
    '<div class="form-row"><label>&nbsp;</label><div class="checkbox-row">' +
    '<button type="button" class="btn btn-sm btn-outline" data-leg-remove>' +
    'Remove this leg</button></div></div>';
  host.appendChild(block);
  fillPlatformSelect(block.querySelector('[data-leg="platform"]'),
                     'No social leg', SOCIAL_PLATFORMS);
}

function loadSocialPlatforms() {
  var sel = document.getElementById('socialPlatform');
  var caps = document.getElementById('socialCaps');
  if (!sel) return;
  /* Returns the chain so a caller (and the suite) can wait for the pickers
     to be filled instead of guessing at a tick. */
  return apiFetch('/api/social/platforms')
    .then(function (r) { return r.json(); })
    .then(function (list) {
      if (!Array.isArray(list) || !list.length) {
        sel.value = '';
        if (caps) caps.textContent = 'No platform importable — the social engine failed to load.';
        return;
      }
      SOCIAL_LABELS = {};
      SOCIAL_META = {};
      list.forEach(function (p) {
        SOCIAL_LABELS[p.key] = p.label || p.key;
        SOCIAL_META[p.key] = { browser: p.browser !== false, login: p.login || 'none' };
      });
      /* The operator's explicit choice wins over any default. When the
         registry does not know that platform (an older server process
         behind this UI, or a broken adapter), the form stays on the
         requested platform and showCaps names the mismatch — falling
         back to another platform's form silently is how Instagram's
         config ends up under a GitHub tab. */
      var want = pendingSocialPlatform || sel.value || 'instagram';
      pendingSocialPlatform = null;
      sel.value = want;
      var name = document.getElementById('socialPlatformName');
      if (name) name.textContent = socialLabel(want);
      showCaps(list, want);
      /* Every platform picker rides the same registry: one source of
         platform truth for the Targets add-form and the investigation's
         optional social leg. The leg's picker keeps a "none" option so the
         investigation stays runnable without one. */
      SOCIAL_PLATFORMS = list;
      fillPlatformSelect('targetPlatform', '', list);
      fillPlatformSelect('invPlatform', 'No social leg', list);
      /* Legs added after the first ride the same registry. */
      var extra = document.querySelectorAll('#invLegs [data-leg="platform"]');
      Array.prototype.forEach.call(extra || [], function (el) {
        if (el && el.id !== 'invPlatform') fillPlatformSelect(el, 'No social leg', list);
      });
    })
    .catch(function () {
      /* A failed registry fetch must not blank the operator's explicit
         choice — the form stays on the selected platform and the caps
         line names why there is no capability header. */
      if (caps) caps.textContent = 'Could not reach the platform registry — capabilities unknown; your selection stays. Check the server, then reload.';
    });
}

function updateSocialCaps(platforms) {
  var caps = document.getElementById('socialCaps');
  var sel = document.getElementById('socialPlatform');
  if (!caps || !sel || !sel.value) return;
  if (!platforms) {
    return apiFetch('/api/social/platforms').then(function (r) { return r.json(); })
      .then(function (list) { showCaps(list, sel.value); })
      .catch(function () {
        /* A tab click that cannot reach the registry must explain itself
           rather than reject into the console — and must not blank the
           operator's selection. */
        var el = document.getElementById('socialCaps');
        if (el) el.textContent = 'Could not reach the platform registry — capabilities unknown; your selection stays.';
      });
  }
  showCaps(platforms, sel.value);
}

function showCaps(platforms, key) {
  var caps = document.getElementById('socialCaps');
  if (!caps) return;
  var match = (platforms || []).filter(function (p) { return p.key === key; })[0];
  /* The registry, not a hardcoded platform list, decides whether there is a
     browser session to configure. An unknown platform hides the row: offering
     collection options for a platform this server does not have would be a
     control that cannot do anything. */
  syncCheckOptions(!!(match && match.browser));
  if (!match) {
    /* A tab this server's registry does not know: say so. An older
       process since an upgrade or a disabled adapter must be readable
       from the panel, not distinguishable from a working tab. */
    caps.textContent = "'" + key + "' is not in this server's registry " +
      "(older process since an upgrade, or a broken adapter) — restart " +
      "the server so every bundled adapter registers.";
    return;
  }
  caps.textContent = 'Can return: ' + match.capabilities.join(', ') +
    (match.login === 'none' ? (match.browser === false ? ' · keyless, no browser needed' : ' · no burner login') : ' · burner login supported');
}

function renderSection(title, inner, tool, badge) {
  if (!inner) return '';
  var badgeHtml = '';
  if (badge && badge.text) {
    badgeHtml = '<span class="person-conf person-conf-' +
      personConfidence(badge.confidence) + '">' + escapeHtml(badge.text) + '</span>';
  }
  return '<div class="res-section"><div class="res-section-head">' +
         '<span class="res-section-title">' + escapeHtml(title) + '</span>' +
         '<span class="res-section-meta">' + badgeHtml +
         (tool ? '<span class="result-tool">' + escapeHtml(tool) + '</span>' : '') +
         '</span></div>' + inner + '</div>';
}

function renderKv(obj, labels) {
  var keys = Object.keys(obj).filter(function (k) {
    var v = obj[k];
    return v !== null && v !== undefined && v !== '' &&
           typeof v !== 'object';
  });
  if (!keys.length) return '';
  var html = '<table class="kv-table"><tbody>';
  keys.forEach(function (k) {
    var label = (labels && labels[k]) || k.replace(/_/g, ' ');
    html += '<tr><th>' + escapeHtml(label) + '</th><td>' + escapeHtml(String(obj[k])) + '</td></tr>';
  });
  return html + '</tbody></table>';
}

function renderChips(items, cap) {
  if (!items || !items.length) return '';
  var rows = items.slice(0, cap || 60);
  var html = '<div class="chip-group">';
  rows.forEach(function (item) {
    html += '<span class="chip">' + escapeHtml(String(item)) + '</span>';
  });
  html += '</div>';
  if (items.length > rows.length) {
    html += '<p class="dim">+ ' + (items.length - rows.length) + ' more in raw JSON</p>';
  }
  return html;
}

/* ── Normalized facts block (spyglass_pro.facts) ──
 *
 * Every engine answers in its own shape; facts.normalize derives one
 * stable entities/facts block per run. This renders it at the top of
 * every result so the skimmable answer no longer hides inside the
 * per-engine sections below. Absent block = render nothing: an errored
 * or pre-facts run must not gain an empty "findings" section.
 * Medium-confidence facts are badged, never hidden — agreement-derived
 * counts are weaker evidence than direct third-party values. */
function renderNormalized(block) {
  if (!block || typeof block !== 'object') return '';
  var facts = Array.isArray(block.facts) ? block.facts : [];
  var entities = Array.isArray(block.entities) ? block.entities : [];
  if (!facts.length && !entities.length) return '';
  var html = '<div class="res-section facts-block"><span class="res-section-title">Key findings</span>';
  if (facts.length) {
    html += '<table class="kv-table facts-table"><tbody>';
    facts.forEach(function (f) {
      if (!f || typeof f !== 'object') return;
      var val = f.value;
      var cell = (typeof val === 'boolean') ? (val ? 'yes' : 'no')
        : (typeof val === 'number' && isFinite(val)) ? val.toLocaleString()
        : escapeHtml(String(val === null || val === undefined ? '—' : val));
      var conf = (f.confidence && f.confidence !== 'high')
        ? ' <span class="fact-conf fact-conf-medium">' + escapeHtml(String(f.confidence)) + '</span>' : '';
      html += '<tr><th>' + escapeHtml(String(f.label || f.key || 'fact')) + '</th><td>' + cell +
              ' <span class="dim">· ' + escapeHtml(String(f.source || '')) + '</span>' + conf + '</td></tr>';
    });
    html += '</tbody></table>';
  } else {
    html += '<p class="dim">No discrete findings — see sections below.</p>';
  }
  if (entities.length) {
    var byKind = {};
    entities.forEach(function (e) {
      if (!e || e.value === undefined) return;
      var kind = String(e.kind || 'other');
      (byKind[kind] = byKind[kind] || []).push(String(e.value));
    });
    html += '<span class="res-section-title">Related entities</span>';
    Object.keys(byKind).sort().forEach(function (kind) {
      var vals = byKind[kind].filter(function (v, i, a) { return a.indexOf(v) === i; });
      html += '<p class="res-line dim">' + escapeHtml(kind) + ' (' + vals.length + ')</p>' +
              renderChips(vals, 24);
    });
  }
  if (block.provenance && block.provenance.engine) {
    html += '<p class="dim">via ' + escapeHtml(String(block.provenance.engine)) + '</p>';
  } else if (block.engine) {
    html += '<p class="dim">via ' + escapeHtml(String(block.engine)) + '</p>';
  }
  return html + '</div>';
}

function renderLinkTable(items, limit) {
  if (!items || !items.length) return '';
  var rows = items.slice(0, limit || 50);
  var html = '<table class="res-table"><thead><tr><th>Platform</th><th>URL</th></tr></thead><tbody>';
  rows.forEach(function (item) {
    var domain = item.domain || item.name || item.url || item;
    var url = item.url || item.link || '';
    var href = url ? safeHref(url) : '';
    var cell;
    if (href) {
      cell = '<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener">' + escapeHtml(url) + '</a>';
    } else if (url) {
      cell = '<span class="dim">' + escapeHtml(url) + '</span>';
    } else {
      cell = '<span class="dim">—</span>';
    }
    html += '<tr><td>' + escapeHtml(domain) + '</td><td>' + cell + '</td></tr>';
  });
  if (items.length > rows.length) {
    html += '<tr><td colspan="2" class="dim">+ ' + (items.length - rows.length) + ' more in raw JSON</td></tr>';
  }
  return html + '</tbody></table>';
}

function renderBreach(b) {
  if (!b || typeof b !== 'object') return '';
  var sources = b.sources || [];
  var fields = b.fields || [];
  var found = b.found;
  if (!sources.length && !fields.length && found === undefined) return '';
  var html = '';
  if (found !== undefined) {
    html += '<p class="res-line"><strong>' + escapeHtml(String(found)) + '</strong> record(s) exposed</p>';
  }
  if (sources.length) {
    html += '<table class="res-table"><thead><tr><th>Source</th><th>Date</th></tr></thead><tbody>';
    sources.forEach(function (s) {
      html += '<tr><td>' + escapeHtml(s.name || String(s)) + '</td><td>' + escapeHtml(s.date || '—') + '</td></tr>';
    });
    html += '</tbody></table>';
  }
  if (fields.length) {
    html += '<p class="res-line dim">Fields exposed:</p>' + renderChips(fields);
  }
  return html;
}

function renderStatusLine(label, value, good) {
  return '<p class="res-line">' + escapeHtml(label) + ': <span class="status-' +
         (good ? 'ok' : 'err') + '">' + escapeHtml(String(value)) + '</span></p>';
}

/* ── Accounts: one table, one row per account, the tool in its own column ──
 *
 * The old renderer split accounts into "user-scanner only", "3 of 4 (no
 * blackbird)" … — a map of which engine ran, not of what was found. What
 * the operator needs is the account and the engine(s) behind it; that is a
 * column, not a section hierarchy. Single-source rows stay visibly
 * single-source so a lone hit never reads like a four-engine agreement. */
function renderAccountTable(rows) {
  var shown = rows.slice(0, 100);
  var html = '<table class="res-table results-table"><thead><tr>' +
             '<th>Account</th><th>URL</th><th>Found by</th>' +
             '</tr></thead><tbody>';
  shown.forEach(function (r) {
    var url = r.url || '';
    var href = url ? safeHref(url) : '';
    var link = href
      ? '<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener">' +
        escapeHtml(url) + '</a>'
      : (url ? '<span class="dim">' + escapeHtml(url) + '</span>'
             : '<span class="dim">—</span>');
    html += '<tr><td>' + escapeHtml(r.domain || '') + '</td><td>' + link +
            '</td><td><span class="result-tool">' + escapeHtml(r.tool || '—') +
            '</span></td></tr>';
  });
  if (rows.length > shown.length) {
    html += '<tr><td colspan="3" class="dim">+ ' + (rows.length - shown.length) +
            ' more in Raw JSON</td></tr>';
  }
  return html + '</tbody></table>';
}

function accountRows(buckets, data) {
  var rows = [];
  buckets.forEach(function (bucket) {
    (data[bucket[0]] || []).forEach(function (a) {
      rows.push({ domain: a.domain || a.name || a.url || '',
                  url: a.url || '',
                  tool: (a.engines && a.engines.length)
                    ? a.engines.join(' + ') : bucket[1] });
    });
  });
  return rows;
}

var EMAIL_BUCKETS = [
  ['both', '2+ engines'],
  ['user_scanner_only', 'user-scanner'],
  ['holehe_only', 'holehe'],
  ['blackbird_only', 'blackbird']
];

/* ── Spyglass-OSINT: email ── */
function renderEmail(d) {
  var rows = accountRows(EMAIL_BUCKETS, d);
  var html = '';
  if (rows.length) {
    html += renderSection('Accounts (' + rows.length + ')',
                          renderAccountTable(rows), 'email engines');
  }
  if (d.breach) html += renderSection('Breach check', renderBreach(d.breach), 'breach');
  return html || renderGeneric(d);
}

/* Bucket key → the exact engines that had to agree for a row to land there.
   Naming all four on an all_4 row is evidence, not decoration. */
var USERNAME_BUCKETS = [
  ['all_4', 'user-scanner + sherlock + maigret + blackbird'],
  ['all_3_no_bb', 'user-scanner + sherlock + maigret'],
  ['all_3_no_mg', 'user-scanner + sherlock + blackbird'],
  ['all_3_no_sh', 'user-scanner + maigret + blackbird'],
  ['all_3_no_us', 'sherlock + maigret + blackbird'],
  ['us+sherlock', 'user-scanner + sherlock'],
  ['us+maigret', 'user-scanner + maigret'],
  ['us+blackbird', 'user-scanner + blackbird'],
  ['sherlock+maigret', 'sherlock + maigret'],
  ['sherlock+blackbird', 'sherlock + blackbird'],
  ['maigret+blackbird', 'maigret + blackbird'],
  ['us_only', 'user-scanner'],
  ['sherlock_only', 'sherlock'],
  ['maigret_only', 'maigret'],
  ['blackbird_only', 'blackbird']
];

/* ── Spyglass-OSINT: username ── */
function renderUsername(d) {
  var rows = accountRows(USERNAME_BUCKETS, d);
  var html = '';
  if (rows.length) {
    html += renderSection('Accounts (' + rows.length + ')',
                          renderAccountTable(rows), 'username engines');
  }
  if (d.breach) html += renderSection('Breach check', renderBreach(d.breach), 'breach');
  return html || renderGeneric(d);
}

/* ── Spyglass-OSINT: phone ── */
function renderPhone(d) {
  var html = '';
  if (d.phonenumbers) {
    html += renderSection('Number analysis', renderKv(d.phonenumbers, {
      valid: 'Valid', country_code: 'Country code', region: 'Region',
      location: 'Location', carrier: 'Carrier', timezone: 'Timezone',
      type: 'Line type', e164: 'E.164', international: 'International',
      national: 'National'
    }), 'phonenumbers');
  }
  if (d.phoneinfoga && Object.keys(d.phoneinfoga).length) {
    html += renderSection('PhoneInfoga', renderKv(d.phoneinfoga), 'PhoneInfoga');
  }
  if (Array.isArray(d.ignorant) && d.ignorant.length) {
    html += renderSection('Web mentions', renderLinkTable(
      d.ignorant.map(function (u) { return { domain: u, url: u }; }), 20), 'ignorant');
  }
  if (d.breach) html += renderSection('Breach check', renderBreach(d.breach), 'breach');
  return html || renderGeneric(d);
}

/* ── Spyglass-OSINT: website (light: owner / DNS / CT) ── */
function renderWebsite(d) {
  var html = '';
  if (d.whois) html += renderSection('WHOIS', renderKv(d.whois), 'whois');
  if (d.dns_records) html += renderSection('DNS records', renderKv(d.dns_records), 'dig');
  if (d.dns_email_security) {
    html += renderSection('DNS email security', renderKv(d.dns_email_security), 'dig');
  }
  if (d.wildcard_dns) html += renderSection('Wildcard DNS', renderKv(d.wildcard_dns), 'dig');
  if (Array.isArray(d.ct) && d.ct.length) {
    html += renderSection('Certificate transparency (' + d.ct.length + ')',
                          renderChips(d.ct), 'crt.sh');
  }
  html += renderGeneric(d, ['whois', 'dns_records', 'dns_email_security',
                            'wildcard_dns', 'ct']);
  return html;
}

/* ── Spyglass-OSINT: darkweb ── */
function renderDarkweb(d) {
  var html = '';
  if (Array.isArray(d.ahmia) && d.ahmia.length) {
    html += renderSection('Ahmia index hits (' + d.ahmia.length + ')',
      renderLinkTable(d.ahmia.map(function (h) {
        return { domain: h.title || h.name || h, url: h.url || h.link || '' };
      }), 20), 'Ahmia');
  } else if (d.ahmia) {
    html += renderSection('Ahmia index',
      renderStatusLine('Result', 'no hits', false), 'Ahmia');
  }
  if (d.breach) html += renderSection('Breach check', renderBreach(d.breach), 'breach');
  if (d.pwned !== undefined) {
    html += renderSection('Have I Been Pwned',
      renderStatusLine('Result', d.pwned ? 'PWNED (' + d.count + ' breaches)' : 'not found',
                       !d.pwned), 'HIBP');
  }
  html += renderGeneric(d, ['ahmia', 'breach', 'pwned', 'count', 'query', 'type']);
  return html;
}

/* ── Spyglass-OSINT: opsec ── */
function renderOpsec(d) {
  var html = '';
  if (d.direct) {
    html += renderSection('Direct connection (no proxy)', renderKv(d.direct), 'opsec');
  }
  if (d.proxy_configured !== undefined) {
    html += renderStatusLine('Proxy configured', d.proxy_configured ? 'yes' : 'no', !!d.proxy_configured);
  }
  if (d.dns_leak) {
    html += renderStatusLine('DNS leak', d.dns_leak, d.dns_leak === 'not_applicable');
  }
  if (Array.isArray(d.recommendations) && d.recommendations.length) {
    html += renderSection('Recommendations',
      '<ul class="res-list">' + d.recommendations.map(function (r) {
        return '<li>' + escapeHtml(r) + '</li>';
      }).join('') + '</ul>', 'opsec');
  }
  html += renderGeneric(d, ['direct', 'proxy_configured', 'dns_leak', 'recommendations']);
  return html;
}

/* ── Cross-tool investigation ──
 *
 * A resolved run leads with the person card: identity, accounts, breaches,
 * links and conflicts. The module payloads, correlator index and social
 * diagnostics move into Details. Legacy stored runs (no `person` block)
 * keep the older entities-first layout.
 *
 * Matches sort first in the legacy layout: they are the verdict, info rows
 * are context. The graph is a summary visual only — center is the queried
 * input, ring nodes are entity kinds with real counts, nothing weighted. */
function renderInvestigate(d) {
  if (d.person && typeof d.person === 'object') return renderPerson(d);
  var html = renderCorrelatorSections(d);
  html += renderModuleSections(d, false);
  html += renderGeneric(d, ['inputs', 'entities', 'correlations', 'results',
                            'ip_recon', 'social', 'progress', 'summary',
                            'person', 'person_error']);
  return html;
}

function renderCorrelatorSections(d, entityLabel, compact) {
  var html = '';
  var matchValues = [];
  (d.correlations || []).forEach(function (c) {
    if (c && c.type === 'match' && c.detail) {
      String(c.detail).split(',').forEach(function (v) {
        v = v.trim();
        if (v && matchValues.indexOf(v) === -1) matchValues.push(v);
      });
    }
  });
  if (d.entities) {
    if (compact) {
      /* Under a person card the graph is already on the face as Accounts
       * and Links; a second diagram in Details just repeats it. Keep the
       * entity index as a compact grid. */
      var entGrid = personIdentityGrid([
        ['Emails', d.entities.emails], ['Domains', d.entities.domains],
        ['IP addresses', d.entities.ips], ['Phones', d.entities.phones],
        ['Organizations', d.entities.orgs], ['ASNs', d.entities.asns],
        ['Regions', d.entities.regions],
      ]);
      if (entGrid) {
        html += renderSection(entityLabel || 'Entities', entGrid, 'correlator');
      }
    } else {
      var entHtml = renderEntityGraph(d);
      [['emails', 'Emails'], ['domains', 'Domains'], ['ips', 'IP addresses'],
       ['phones', 'Phone numbers'], ['orgs', 'Organizations'], ['asns', 'ASNs']].forEach(function (pair) {
        var values = d.entities[pair[0]];
        if (Array.isArray(values) && values.length) {
          entHtml += '<p class="res-line dim">' + pair[1] + ':</p>' + matchChips(values, matchValues);
        }
      });
      html += renderSection(entityLabel || 'Entities', entHtml, 'correlator');
    }
  }
  if (Array.isArray(d.correlations) && d.correlations.length) {
    var corrs = d.correlations.slice().sort(function (a, b) {
      return ((b && b.type === 'match') - (a && a.type === 'match'));
    });
    var matches = corrs.filter(function (c) { return c && c.type === 'match'; }).length;
    var title = 'Correlations (' + corrs.length + (matches ? ', ' + matches + ' match' +
      (matches === 1 ? '' : 'es') : '') + ')';
    if (compact) {
      var rows = corrs.map(function (c) {
        var isMatch = c && c.type === 'match';
        return '<li class="person-link">' +
          '<span class="person-conf ' +
          (isMatch ? 'person-conf-high' : 'person-conf-unconfirmed') + '">' +
          escapeHtml(isMatch ? 'match' : 'info') + '</span>' +
          '<span class="person-link-body"><span class="person-link-desc">' +
          escapeHtml(c.desc || c.type || '') + '</span>' +
          (c.detail ? '<span class="person-link-detail">' +
            escapeHtml(String(c.detail)) + '</span>' : '') +
          '</span></li>';
      }).join('');
      html += renderSection(title, '<ul class="person-links">' + rows + '</ul>', 'correlator');
    } else {
      html += renderSection(title,
        '<ul class="res-list corr-list">' + corrs.map(function (c) {
          var isMatch = c.type === 'match';
          var out = '<li class="' + (isMatch ? 'corr-match' : '') + '">' +
            (isMatch ? '<span class="artifact-kind">match</span> ' : '') +
            '<strong>' + escapeHtml(c.desc || c.type || '') + '</strong>';
          if (c.detail) out += '<br>' + corrDetailChips(String(c.detail), isMatch);
          return out + '</li>';
        }).join('') + '</ul>', 'correlator');
    }
  }
  return html;
}

function renderModuleSections(d, includeSocialDetails) {
  var html = '';
  if (d.results && typeof d.results === 'object') {
    Object.keys(d.results).forEach(function (key) {
      var sub = d.results[key];
      if (!sub || typeof sub !== 'object' || sub.error) return;
      html += renderSection(key, renderBody(sub, key), 'spyglass');
    });
  }
  if (d.social && !d.social.error) {
    var socialLabel = (d.social.platform || 'social').toUpperCase();
    html += renderSection(socialLabel + ' profile', renderBody(d.social, 'social'), 'social');
    if (includeSocialDetails) html += renderSocialDetails(d.social);
  }
  return html;
}

/* ── Person card ──
 *
 * Values carry their source, and confidence is shown, never implied. A
 * website's WHOIS data sits in its own context block because it describes
 * the domain until a value matches an anchor. */
function personConfidence(value) {
  var conf = String(value || 'unconfirmed').toLowerCase();
  return ['high', 'medium', 'possible', 'unconfirmed'].indexOf(conf) !== -1
    ? conf : 'unconfirmed';
}

function personEntryChips(items) {
  if (!Array.isArray(items) || !items.length) return '';
  var html = '<div class="person-values">';
  items.forEach(function (item) {
    var value = item;
    var source = '';
    var confidence = '';
    var context = false;
    if (item && typeof item === 'object') {
      value = item.value;
      source = item.source || '';
      confidence = item.confidence || '';
      context = !!item.context;
    }
    if (value === null || value === undefined || value === '') return;
    var meta = [];
    if (source) meta.push(source);
    if (confidence === 'possible' || confidence === 'medium') meta.push(confidence);
    if (context) meta.push('context');
    html += '<span class="person-value">' +
            '<span class="chip">' + escapeHtml(String(value)) + '</span>' +
            (meta.length ? '<span class="person-source">' +
              escapeHtml(meta.join(' · ')) + '</span>' : '') +
            '</span>';
  });
  return html + '</div>';
}

/* Identity and context share one compact two-column grid. A table here
 * made every value a full-width row with its own provenance line; the
 * grid keeps the same information at roughly half the height. */
function personIdentityGrid(pairs) {
  var html = '';
  pairs.forEach(function (pair) {
    var values = personEntryChips(pair[1]);
    if (!values) return;
    html += '<div class="person-identity-item">' +
            '<span class="person-identity-label">' + escapeHtml(pair[0]) + '</span>' +
            values + '</div>';
  });
  return html ? '<div class="person-identity-grid">' + html + '</div>' : '';
}

function renderPerson(d) {
  var p = d.person || {};
  var confidence = personConfidence(p.confidence);
  var html = '';

  var identity = personIdentityGrid([
    ['Names', p.names], ['Handles', p.handles], ['Emails', p.emails],
    ['Phones', p.phones], ['Locations', p.locations],
    ['Organizations', p.organizations], ['Domains', p.domains],
    ['Websites', p.websites],
  ]);
  if (identity) {
    html += renderSection('Identity', identity, 'correlator', {
      text: confidence,
      confidence: confidence,
    });
  }

  var accounts = Array.isArray(p.accounts) ? p.accounts : [];
  if (accounts.length) {
    var shown = accounts.slice(0, 50);
    var table = '<table class="res-table person-accounts"><thead><tr>' +
                '<th>Account</th><th>Linked by</th><th>Found by</th>' +
                '</tr></thead><tbody>';
    shown.forEach(function (a) {
      var url = String(a.url || '');
      var href = url ? safeHref(url) : '';
      var urlLine = href
        ? '<a class="person-account-url" href="' + escapeHtml(href) +
          '" target="_blank" rel="noopener" title="' + escapeHtml(url) + '">' +
          escapeHtml(url) + '</a>'
        : (url ? '<span class="person-account-url dim" title="' + escapeHtml(url) + '">' +
                 escapeHtml(url) + '</span>' : '');
      var tools = (a.tools || []).map(function (tool) {
        return '<span class="result-tool">' + escapeHtml(tool) + '</span>';
      }).join(' ');
      var evidence = personConfidence(a.confidence);
      table += '<tr><td><div class="person-account-name">' +
               '<span class="person-account-platform">' + escapeHtml(a.platform || '') +
               '</span><span class="person-evidence person-evidence-' + evidence +
               '" title="Account confidence">' +
               escapeHtml(evidence) + '</span></div>' + urlLine + '</td><td>' +
               escapeHtml((a.via || []).join(' + ')) + '</td><td>' +
               (tools || '<span class="dim">—</span>') + '</td></tr>';
    });
    if (accounts.length > shown.length) {
      table += '<tr><td colspan="3" class="dim">+ ' + (accounts.length - shown.length) +
               ' more in Raw JSON</td></tr>';
    }
    table += '</tbody></table>';
    html += renderSection('Accounts (' + accounts.length + ')', table);
  }

  var breaches = Array.isArray(p.breaches) ? p.breaches : [];
  if (breaches.length) {
    var btable = '<table class="res-table person-breaches"><thead><tr>' +
                 '<th>Source</th><th>Date</th><th>Via</th></tr></thead><tbody>';
    breaches.forEach(function (b) {
      var name = String(b.name || 'unknown');
      if (b.count) name += ' (' + b.count + ' records)';
      btable += '<tr><td>' + escapeHtml(name) + '</td><td>' +
                escapeHtml(b.date || '—') + '</td><td>' +
                escapeHtml((b.via || []).join(', ') || '—') + '</td></tr>';
    });
    btable += '</tbody></table>';
    if (Array.isArray(p.exposed_fields) && p.exposed_fields.length) {
      btable += '<p class="person-caption">Exposed fields: ' +
                escapeHtml(p.exposed_fields.join(', ')) + '</p>';
    }
    html += renderSection('Breaches (' + breaches.length + ')', btable, 'breach');
  }

  var links = Array.isArray(p.links) ? p.links : [];
  if (links.length) {
    var confirmed = links.filter(function (l) { return l.confidence === 'high'; }).length;
    var list = '<ul class="person-links">' + links.map(function (l) {
      var conf = personConfidence(l.confidence);
      return '<li class="person-link">' +
        '<span class="person-conf person-conf-' + conf + '">' + escapeHtml(conf) +
        '</span><span class="person-link-body">' +
        '<span class="person-link-desc">' + escapeHtml(l.desc || '') + '</span>' +
        (l.detail ? '<span class="person-link-detail">' +
          escapeHtml(String(l.detail)) + '</span>' : '') +
        '</span></li>';
    }).join('') + '</ul>';
    html += renderSection('Links (' + links.length +
      (confirmed ? ', ' + confirmed + ' confirmed' : '') + ')', list, 'correlator');
  }

  var conflicts = Array.isArray(p.conflicts) ? p.conflicts : [];
  if (conflicts.length) {
    var clist = '<ul class="person-links">' + conflicts.map(function (c) {
      var values = Array.isArray(c.values) ? c.values : [];
      return '<li class="person-link person-conflict-row">' +
        '<span class="person-conf person-conf-possible">' +
        escapeHtml(c.kind || 'conflict') + '</span>' +
        '<span class="person-link-body"><span class="person-link-desc">' +
        escapeHtml(c.desc || '') + '</span>' +
        (values.length ? '<span class="person-link-detail">' +
          escapeHtml(values.join(' · ')) + '</span>' : '') +
        '</span></li>';
    }).join('') + '</ul>';
    html += renderSection('Conflicts (' + conflicts.length + ')', clist, 'correlator');
  }

  var context = p.context || {};
  var contextGrid = personIdentityGrid([
    ['Organizations', context.organizations], ['Names', context.names],
    ['Emails', context.emails], ['Phones', context.phones],
    ['Locations', context.locations],
  ]);
  if (contextGrid) {
    var lead = context.website
      ? 'WHOIS data describes ' + context.website + ', not necessarily the person.'
      : 'WHOIS data describes the domain, not necessarily the person.';
    html += renderSection('Domain context',
      '<p class="person-caption">' + escapeHtml(lead) + '</p>' + contextGrid,
      'whois');
  }

  if (!html) {
    html = '<p class="dim">No identity signals resolved from this run.</p>';
  }
  return html;
}

function renderInvestigateDetails(d) {
  if (!d || !d.person || typeof d.person !== 'object') return '';
  var html = renderCorrelatorSections(d, 'Entity index', true);
  html += renderModuleSections(d, true);
  var notes = Array.isArray(d.person.notes) ? d.person.notes : [];
  if (notes.length) {
    html += '<span class="result-subtitle">Identity notes</span>';
    notes.forEach(function (note) {
      html += '<p class="res-line">' + escapeHtml(note) + '</p>';
    });
  }
  return html;
}

/* Entity chips with cross-leg matches lit up: a value the correlator
 * confirmed gets the accent border plus a title saying so. Exact string
 * match only — near-matches stay plain rather than implying a link. */
function matchChips(values, matchValues) {
  if (!values || !values.length) return '';
  var html = '<div class="chip-group">';
  values.forEach(function (v) {
    var hot = matchValues && matchValues.indexOf(String(v)) !== -1;
    html += hot ? '<span class="chip chip-match" title="confirmed by a cross-leg match">' +
                  escapeHtml(String(v)) + '</span>'
                : '<span class="chip">' + escapeHtml(String(v)) + '</span>';
  });
  return html + '</div>';
}

/* A correlation detail is one value ("x.com") or a joined few — chips
 * either way, capped so a five-address WHOIS dump stays readable. */
function corrDetailChips(detail, isMatch) {
  var parts = detail.split(',').map(function (v) { return v.trim(); })
    .filter(function (v) { return v; });
  if (!parts.length) return '<span class="dim">—</span>';
  var shown = parts.slice(0, 8);
  var html = '<div class="chip-group">' + shown.map(function (v) {
    return '<span class="chip' + (isMatch ? ' chip-match' : '') + '">' +
           escapeHtml(v) + '</span>';
  }).join('') + '</div>';
  if (parts.length > shown.length) {
    html += '<p class="dim">+ ' + (parts.length - shown.length) + ' more</p>';
  }
  return html;
}

/* Summary graph: queried input in the center, entity kinds on a ring
 * with their real counts. Kinds beyond six are listed, not drawn — a
 * seven-spoke SVG stops being readable. No weights, no inference. */
function renderEntityGraph(d) {
  var kinds = Object.keys(d.entities || {}).filter(function (k) {
    return Array.isArray(d.entities[k]) && d.entities[k].length;
  });
  if (kinds.length < 2) return '';
  var shown = kinds.slice(0, 6);
  var inputs = d.inputs && typeof d.inputs === 'object' ? d.inputs : null;
  var center = inputs ? Object.keys(inputs).map(function (k) { return inputs[k]; })
    .filter(function (v) { return v; }).join(', ') : '';
  center = String(center || 'target').slice(0, 28);
  var W = 420, H = 60 + shown.length * 34, cx = W / 2, cy = H / 2;
  var svg = '<div class="entity-graph"><svg viewBox="0 0 ' + W + ' ' + H + '" role="img" ' +
    'aria-label="Entity summary graph">';
  var n = shown.length;
  var pts = shown.map(function (kind, i) {
    var a = (i / n) * Math.PI * 2 - Math.PI / 2;
    return { kind: kind, x: cx + Math.cos(a) * 150, y: cy + Math.sin(a) * (H / 2 - 30) };
  });
  pts.forEach(function (p) {
    svg += '<line x1="' + cx + '" y1="' + cy + '" x2="' + p.x.toFixed(1) +
           '" y2="' + p.y.toFixed(1) + '" class="graph-edge"/>';
  });
  pts.forEach(function (p) {
    var count = d.entities[p.kind].length;
    svg += '<g><rect x="' + (p.x - 62).toFixed(1) + '" y="' + (p.y - 15).toFixed(1) +
           '" width="124" height="30" rx="8" class="graph-node"/>' +
           '<text x="' + p.x.toFixed(1) + '" y="' + (p.y + 4).toFixed(1) +
           '" text-anchor="middle" class="graph-label">' +
           escapeHtml(p.kind) + ' · ' + count + '</text></g>';
  });
  svg += '<g><rect x="' + (cx - 70) + '" y="' + (cy - 16) + '" width="140" height="32" rx="10" ' +
         'class="graph-center"/>' +
         '<text x="' + cx + '" y="' + (cy + 5) + '" text-anchor="middle" class="graph-center-label">' +
         escapeHtml(center) + '</text></g></svg>';
  if (kinds.length > shown.length) {
    svg += '<p class="dim">+ ' + (kinds.length - shown.length) + ' more kinds below</p>';
  }
  return svg + '</div>';
}

/* ── Generic fallback ── */
function renderGeneric(data, skip) {
  skip = skip || [];
  var html = '';
  Object.keys(data).forEach(function (key) {
    if (skip.indexOf(key) !== -1) return;
    /* The normalized block has its own renderer at the top of the card —
       dumping it again as generic key/value rows would double every fact. */
    if (key === 'progress' || key === 'summary' || key === 'artifacts' ||
        key === 'stored_run_id' || key === 'report_dir' || key === 'normalized') return;
    html += renderValue(data[key], key);
  });
  return html;
}

function renderValue(value, key) {
  if (value === null || value === undefined || value === '') return '';
  if (Array.isArray(value)) {
    if (!value.length) return '';
    if (value.every(function (v) { return typeof v === 'object' && v !== null && !Array.isArray(v); })) {
      var cols = Object.keys(value[0]);
      if (cols.length && cols.length <= 6 && cols.every(function (c) {
        return value.every(function (row) {
          var v = row[c];
          return v === null || v === undefined || ['string', 'number', 'boolean'].indexOf(typeof v) !== -1;
        });
      })) {
        return renderSection(key, '<table class="res-table"><thead><tr>' +
          cols.map(function (c) { return '<th>' + escapeHtml(c) + '</th>'; }).join('') + '</tr></thead><tbody>' +
          value.slice(0, 50).map(function (row) {
            return '<tr>' + cols.map(function (c) {
              return '<td>' + escapeHtml(String(row[c] === null || row[c] === undefined ? '—' : row[c])) + '</td>';
            }).join('') + '</tr>';
          }).join('') + '</tbody></table>');
      }
    }
    if (value.every(function (v) { return ['string', 'number', 'boolean'].indexOf(typeof v) !== -1; })) {
      return renderSection(key + ' (' + value.length + ')', renderChips(value.slice(0, 60)));
    }
    return renderSection(key, renderChips(value.slice(0, 20).map(function (v) {
      return typeof v === 'object' ? JSON.stringify(v) : String(v);
    })));
  }
  if (typeof value === 'object') {
    var keys = Object.keys(value);
    if (!keys.length) return '';
    var flat = keys.every(function (k) {
      var v = value[k];
      return v === null || v === undefined || ['string', 'number', 'boolean'].indexOf(typeof v) !== -1;
    });
    if (flat) return renderSection(key, renderKv(value));
    var html = '';
    keys.forEach(function (k) { html += renderValue(value[k], key + ' · ' + k); });
    return renderSection(key, html);
  }
  return renderSection(key, '<p class="res-line">' + escapeHtml(String(value)) + '</p>');
}

function copyResult(containerId, btn) {
  var container = document.getElementById(containerId);
  if (!container) return;
  /* Copy *this card's* raw JSON. The old "last <pre> in the container" picked
     whatever was appended last — often another card's run log. */
  var card = (btn && btn.closest) ? btn.closest('.result-card') : null;
  var pre = (card || container).querySelector('pre[data-raw-json]');
  if (!pre) return;
  if (!navigator.clipboard || !navigator.clipboard.writeText) {
    showToast('Clipboard unavailable — select the text in Raw JSON instead.', 'error');
    return;
  }
  navigator.clipboard.writeText(pre.textContent).then(function () {
    showToast('Copied to clipboard', 'success');
  }).catch(function () {
    /* A denied clipboard permission must say so, not look like a dead button. */
    showToast('Could not copy — select the text in Raw JSON instead.', 'error');
  });
}

function updateOverview(status) {
  if (!status) return;
  var tools = status.tools || {};
  var names = Object.keys(tools);
  var have = names.filter(function (k) { return tools[k]; }).length;
  var e = document.getElementById('statTools');
  if (e) e.textContent = names.length ? have + '/' + names.length : '—';
  var q = document.getElementById('statQueue');
  if (q && status.queue) q.textContent = status.queue.pending + '/' + status.queue.max_queue;
  renderToolGrid();
  apiFetch('/api/cases').then(function (r) { return r.json(); }).then(function (data) {
    var c = document.getElementById('statCases');
    if (c) c.textContent = Array.isArray(data) ? data.length : '—';
  }).catch(function () {});
  apiFetch('/api/settings').then(function (r) { return r.json(); }).then(function (data) {
    SETTINGS_CACHE = data || SETTINGS_CACHE;
    var k = document.getElementById('statKeys');
    if (k && data) k.textContent = (data.configured || 0) + '/' + (data.total || 0);
    renderToolGrid();
  }).catch(function () {});
}

