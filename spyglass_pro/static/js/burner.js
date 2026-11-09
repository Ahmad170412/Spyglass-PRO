/* The burner login kept in Settings — account config, not a target. */

/* ── The burner account lives in Settings (account config, not target
   config), kept in this browser and attached to a check payload only
   for platforms whose registry entry declares a login. ── */
function loadBurnerConfig() {
  try {
    var raw = localStorage.getItem('spyglass_burner');
    return raw ? JSON.parse(raw) : null;
  } catch (e) { return null; }
}

function loadBurnerSettings() {
  var enabled = document.getElementById('settingsBurnerEnabled');
  var user = document.getElementById('settingsBurnerUser');
  var pass = document.getElementById('settingsBurnerPass');
  if (!enabled && !user && !pass) return;
  var cfg = loadBurnerConfig() || {};
  if (enabled) enabled.checked = !!cfg.enabled;
  if (user) user.value = cfg.username || '';
  if (pass) pass.value = cfg.password || '';
}

function saveBurnerSettings() {
  var enabled = document.getElementById('settingsBurnerEnabled');
  var user = document.getElementById('settingsBurnerUser');
  var pass = document.getElementById('settingsBurnerPass');
  var cfg = {
    enabled: !!(enabled && enabled.checked),
    username: user ? user.value.trim() : '',
    password: pass ? pass.value : ''
  };
  var empty = !cfg.enabled && !cfg.username && !cfg.password;
  try {
    if (empty) localStorage.removeItem('spyglass_burner');
    else localStorage.setItem('spyglass_burner', JSON.stringify(cfg));
  } catch (e) {
    showToast('Browser storage unavailable — the burner login cannot be kept here.', 'error');
    return;
  }
  if (empty) { showToast('Burner login cleared', 'info'); return; }
  if (cfg.enabled && !cfg.username) {
    showToast('Burner enabled — enter the username before running a check.', 'error');
    return;
  }
  showToast('Burner login saved in this browser', 'success');
}

