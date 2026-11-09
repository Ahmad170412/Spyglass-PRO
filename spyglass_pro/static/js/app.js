/* Targets/check wiring, run once the DOM exists. Loaded last: every other
file in this directory precedes it, in the order the template lists them. */

/* ── Wiring (script tag sits at the end of body — the DOM exists here) ── */
(function wireTargetsAndCheckAgain() {
  var addBtn = document.getElementById('targetAddBtn');
  if (addBtn) addBtn.addEventListener('click', addTargetFromForm);
  var handleInput = document.getElementById('targetHandle');
  if (handleInput) {
    handleInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); addTargetFromForm(); }
    });
  }
  var list = document.getElementById('targetsList');
  if (list) {
    list.addEventListener('click', function (e) {
      var check = e.target.closest ? e.target.closest('[data-check-id]') : null;
      if (check) {
        openTargetDashboard(parseInt(check.getAttribute('data-check-id'), 10));
        return;
      }
      var del = e.target.closest ? e.target.closest('[data-del-id]') : null;
      if (del) removeTargetFlow(parseInt(del.getAttribute('data-del-id'), 10), del);
    });
  }
  var checkBtn = document.getElementById('socialCheckBtn');
  if (checkBtn) {
    checkBtn.addEventListener('click', function () { checkTarget(dashboardTarget); });
  }
  var dash = document.getElementById('socialDash');
  if (dash) {
    dash.addEventListener('click', function (e) {
      if (e.target && e.target.id === 'gotoTargets') { openTargetsPanel(); return; }
      /* Timeline card: rewind the main column to that check. */
      var histRow = e.target.closest ? e.target.closest('[data-hist-index]') : null;
      if (histRow) {
        var idx = parseInt(histRow.getAttribute('data-hist-index'), 10);
        if (!isNaN(idx) && dashboardTarget) {
          dashboardIndex = idx;
          var sel = document.getElementById('socialPlatform');
          paintDashboardSelection((sel && sel.value) || dashboardTarget.platform,
                                  dashboardTarget, dashboardDetail || {});
        }
        return;
      }
      /* Media tile: open the viewer. */
      var tile = e.target.closest ? e.target.closest('[data-media-src]') : null;
      if (tile) {
        openMediaLightbox(tile.getAttribute('data-media-src'),
                          tile.getAttribute('data-media-kind'),
                          tile.getAttribute('data-media-caption'));
        return;
      }
      var toggle = e.target.closest ? e.target.closest('[data-toggle]') : null;
      if (!toggle) return;
      var key = toggle.getAttribute('data-toggle');
      if (key === 'posts') {
        var posts = document.getElementById('socialPosts');
        if (posts) posts.style.display = posts.style.display === 'none' ? '' : 'none';
        return;
      }
      var panel = document.querySelector('#socialDiff [data-list="' + key + '"]');
      if (panel) panel.style.display = panel.style.display === 'none' ? '' : 'none';
    });
  }
  var lightbox = document.getElementById('mediaLightbox');
  if (lightbox) {
    lightbox.addEventListener('click', function (e) {
      if (e.target === lightbox) closeMediaLightbox();
    });
  }
  var lightboxClose = document.getElementById('mediaLightboxClose');
  if (lightboxClose) lightboxClose.addEventListener('click', closeMediaLightbox);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') closeMediaLightbox();
  });
  ['settingsBurnerEnabled', 'settingsBurnerUser', 'settingsBurnerPass'].forEach(function (id) {
    var el = document.getElementById(id);
    if (el) el.addEventListener('change', saveBurnerSettings);
  });
})();

/* Preload so the Overview's "Tracked targets" tile is a number, not a
   dash, the moment the dashboard opens. */
loadTargets();
