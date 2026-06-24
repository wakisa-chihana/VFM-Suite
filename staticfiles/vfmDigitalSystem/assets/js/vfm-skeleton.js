/**
 * Reusable skeleton loaders and progressive region helpers for VFM pages.
 */
(function (global) {
  'use strict';

  function line(width, extraClass) {
    return '<div class="vfm-skel vfm-skel-line ' + (extraClass || '') + '" style="width:' + width + '"></div>';
  }

  function lineLg(width) {
    return '<div class="vfm-skel vfm-skel-line-lg" style="width:' + width + '"></div>';
  }

  function btn(width, sm) {
    return '<div class="vfm-skel ' + (sm ? 'vfm-skel-btn-sm' : 'vfm-skel-btn') + ' d-inline-block" style="width:' + width + '"></div>';
  }

  var templates = {
    statsCards: function (count) {
      count = count || 6;
      var cells = '';
      for (var i = 0; i < count; i++) {
        cells +=
          '<div class="col-sm-6 col-lg-2">' +
          '<div class="card border-0 shadow-sm h-100"><div class="card-body text-center py-2">' +
          line('64%', 'mx-auto mb-2') +
          lineLg('42%').replace('vfm-skel-line-lg', 'vfm-skel vfm-skel-line-lg mx-auto') +
          '</div></div></div>';
      }
      return '<div class="row g-2 mb-3 vfm-skel-stats-row">' + cells + '</div>';
    },

    chart: function () {
      return '<div class="vfm-skel vfm-skel-chart w-100" role="presentation" aria-hidden="true"></div>';
    },

    table: function (rowCount) {
      rowCount = rowCount || 8;
      var rows = '';
      for (var i = 0; i < rowCount; i++) {
        rows +=
          '<tr><td class="ps-4 py-3">' + line('76px') + '</td>' +
          '<td class="py-3">' + line('88px') + '</td>' +
          '<td class="py-3">' + line('58%') + '</td>' +
          '<td class="py-3">' + line('80px') + '</td>' +
          '<td class="py-3">' + line('100px') + '</td>' +
          '<td class="text-center py-3">' + btn('128px', true) + '</td></tr>';
      }
      return (
        '<div class="table-responsive"><table class="table table-hover align-middle mb-0">' +
        '<thead class="table-light"><tr>' +
        '<th class="ps-4 small fw-semibold">Ref No.</th><th class="small fw-semibold">Date</th>' +
        '<th class="small fw-semibold">Department</th><th class="small fw-semibold">Status</th>' +
        '<th class="small fw-semibold">Submitted By</th><th class="small fw-semibold text-center">Actions</th>' +
        '</tr></thead><tbody>' + rows + '</tbody></table></div>'
      );
    },

    formSection: function () {
      return (
        '<div class="vfm-skel-form-section">' +
        line('38%').replace('vfm-skel-line', 'vfm-skel vfm-skel-title mb-3') +
        '<div class="row g-3">' +
        '<div class="col-lg-6">' + line('30%').replace('vfm-skel-line', 'vfm-skel vfm-skel-line mb-2') +
        '<div class="vfm-skel vfm-skel-input w-100"></div></div>' +
        '<div class="col-lg-6">' + line('36%').replace('vfm-skel-line', 'vfm-skel vfm-skel-line mb-2') +
        '<div class="vfm-skel vfm-skel-input w-100"></div></div>' +
        '</div></div>'
      );
    },

    formTextBlock: function () {
      return (
        '<div class="mb-3">' +
        line('42%').replace('vfm-skel-line', 'vfm-skel vfm-skel-line mb-2') +
        '<div class="vfm-skel vfm-skel-textarea w-100"></div></div>'
      );
    },

    formActions: function () {
      return (
        '<div class="d-flex gap-2 justify-content-end pt-3 border-top">' +
        btn('72px', true) + btn('96px', true) +
        '</div>'
      );
    },

    cardHeader: function () {
      return (
        '<div class="d-flex align-items-center gap-2">' +
        '<div class="vfm-skel vfm-skel-avatar"></div>' +
        line('180px').replace('vfm-skel-line', 'vfm-skel vfm-skel-line-lg') +
        '</div>'
      );
    }
  };

  function getInner(regionEl) {
    if (!regionEl) return null;
    return regionEl.querySelector('.vfm-region-inner') || regionEl;
  }

  function setContent(regionEl, html) {
    if (!regionEl) return;
    var inner = regionEl.querySelector('.vfm-region-inner');
    if (!inner) {
      regionEl.innerHTML = html;
      return;
    }
    inner.classList.remove('is-visible');
    inner.classList.add('is-entering');
    inner.innerHTML = html;
    global.requestAnimationFrame(function () {
      inner.classList.remove('is-entering');
      inner.classList.add('is-visible');
    });
  }

  function applySkeleton(regionEl, html, swapping) {
    if (!regionEl) return;
    if (swapping !== false) {
      regionEl.classList.add('is-swapping');
    }
    setContent(regionEl, html);
  }

  function finishSwap(regionEl) {
    if (regionEl) regionEl.classList.remove('is-swapping');
  }

  function setError(regionEl, message, onRetry) {
    if (!regionEl) return;
    var target = getInner(regionEl);
    target.innerHTML =
      '<div class="vfm-region-error text-start" role="alert">' +
      '<div class="fw-semibold text-secondary small mb-1">Could not load this section</div>' +
      '<div class="text-muted small mb-2">' + (message || 'Something went wrong.') + '</div>' +
      '<button type="button" class="btn btn-sm btn-outline-primary vfm-skel-retry">Retry</button></div>';
    var btn = target.querySelector('.vfm-skel-retry');
    if (btn && typeof onRetry === 'function') {
      btn.addEventListener('click', onRetry);
    }
    finishSwap(regionEl);
  }

  function progressiveReveal(container, selector, stepMs) {
    stepMs = stepMs || 70;
    if (!container) return;
    var regions = container.querySelectorAll(selector || '.vfm-progressive-region');
    regions.forEach(function (region, index) {
      var inner = region.querySelector('.vfm-region-inner');
      if (!inner) return;
      inner.classList.add('is-entering');
      inner.classList.remove('is-visible');
      global.setTimeout(function () {
        inner.classList.remove('is-entering');
        inner.classList.add('is-visible');
      }, index * stepMs);
    });
  }

  global.VfmSkeleton = {
    templates: templates,
    setContent: setContent,
    applySkeleton: applySkeleton,
    finishSwap: finishSwap,
    setError: setError,
    progressiveReveal: progressiveReveal
  };
})(window);
