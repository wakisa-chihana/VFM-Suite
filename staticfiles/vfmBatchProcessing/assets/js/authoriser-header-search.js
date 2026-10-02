(() => {
  const wrapper = document.getElementById('topbarPageSearchWrapper');
  const input = document.querySelector('[data-search-completion-input="header"]') || document.getElementById('topbarPageSearchInput');
  const panel = document.getElementById('topbarPageSearchResults');
  const main = document.getElementById('authoriserMainContent');
  if (!wrapper || !input || !panel || !main) return;

  const minChars = Number(wrapper.dataset.minChars || 2);
  let timer = null;
  let marks = [];
  let markIndex = -1;
  let filtered = [];
  let emptyRows = [];
  let currentQuery = '';
  let searchStartScrollTop = null;
  let userNavigatedMatches = false;

  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'TEXTAREA', 'INPUT', 'SELECT', 'OPTION', 'MARK', 'SVG', 'PATH']);

  function escapeHtml(value) {
    return String(value || '').replace(/[&<>'"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[ch]));
  }
  function showPanel() { panel.classList.remove('hidden'); input.setAttribute('aria-expanded', 'true'); }
  function hidePanel() { panel.classList.add('hidden'); input.setAttribute('aria-expanded', 'false'); }
  function normalize(value) { return String(value || '').toLowerCase().replace(/\s+/g, ' ').trim(); }

  function getScrollableContainer() {
    return main.closest('.overflow-y-auto') || document.scrollingElement || document.documentElement;
  }

  function clearMarks() {
    marks.forEach((mark) => {
      if (!mark.parentNode) return;
      const text = document.createTextNode(mark.textContent || '');
      mark.replaceWith(text);
      text.parentNode && text.parentNode.normalize();
    });
    marks = [];
    markIndex = -1;
  }

  function clearEmptyRows() {
    emptyRows.forEach((row) => row.remove());
    emptyRows = [];
  }

  function clearFiltered() {
    filtered.forEach(({ element, previousHidden, previousAriaHidden }) => {
      element.hidden = previousHidden;
      if (previousAriaHidden === null) element.removeAttribute('aria-hidden');
      else element.setAttribute('aria-hidden', previousAriaHidden);
      element.removeAttribute('data-header-search-hidden');
    });
    filtered = [];
    clearEmptyRows();
  }

  function resetSearch({ keepInput = false } = {}) {
    currentQuery = '';
    clearMarks();
    clearFiltered();
    hidePanel();
    wrapper.removeAttribute('data-search-active');
    if (userNavigatedMatches && searchStartScrollTop !== null) {
      requestAnimationFrame(() => { getScrollableContainer().scrollTop = searchStartScrollTop; });
    }
    searchStartScrollTop = null;
    userNavigatedMatches = false;
    if (!keepInput) input.value = '';
  }

  function getCandidates() {
    const tables = Array.from(main.querySelectorAll('table')).filter((table) => table.offsetParent !== null);
    const rows = tables.flatMap((table) => Array.from(table.querySelectorAll('tbody tr')).filter((row) => normalize(row.innerText)));
    if (rows.length) return { mode: 'table', elements: rows };

    const explicit = Array.from(main.querySelectorAll('[data-page-search-item], [data-search-card], article, .batch-row, .card')).filter((el) => normalize(el.innerText));
    if (explicit.length) return { mode: 'card', elements: explicit };

    const sections = Array.from(main.children).filter((el) => normalize(el.innerText));
    return { mode: 'text', elements: sections };
  }

  function hideElement(element) {
    if (element.hasAttribute('data-header-search-hidden')) return;
    filtered.push({
      element,
      previousHidden: element.hidden,
      previousAriaHidden: element.getAttribute('aria-hidden'),
    });
    element.hidden = true;
    element.setAttribute('aria-hidden', 'true');
    element.setAttribute('data-header-search-hidden', '1');
  }

  function addEmptyRowsForTables(query) {
    const tables = Array.from(main.querySelectorAll('table'));
    tables.forEach((table) => {
      const tbody = table.querySelector('tbody');
      if (!tbody) return;
      const visibleRows = Array.from(tbody.querySelectorAll('tr')).filter((row) => !row.hasAttribute('data-header-search-empty') && row.style.display !== 'none');
      if (visibleRows.length) return;
      const colCount = Math.max(1, table.querySelectorAll('thead th').length || 1);
      const row = document.createElement('tr');
      row.setAttribute('data-header-search-empty', '1');
      row.innerHTML = `<td colspan="${colCount}" class="px-4 py-8 text-center text-xs text-zinc-500 dark:text-zinc-400">No rows match <span class="font-mono font-semibold">${escapeHtml(query)}</span> on this page.</td>`;
      tbody.appendChild(row);
      emptyRows.push(row);
    });
  }

  function filterVisibleContent(query) {
    clearFiltered();
    const { mode, elements } = getCandidates();
    if (mode === 'text') return { mode, total: 0, visible: 0 };

    const q = normalize(query);
    let visible = 0;
    elements.forEach((element) => {
      if (normalize(element.innerText).includes(q)) visible += 1;
      else hideElement(element);
    });
    if (mode === 'table') addEmptyRowsForTables(query);
    return { mode, total: elements.length, visible };
  }

  function highlightText(query) {
    clearMarks();
    const escaped = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const regex = new RegExp(escaped, 'gi');
    const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const parent = node.parentElement;
        if (!parent || SKIP_TAGS.has(parent.tagName)) return NodeFilter.FILTER_REJECT;
        if (parent.closest('[data-header-search-hidden="1"], [data-header-search-empty="1"]')) return NodeFilter.FILTER_REJECT;
        regex.lastIndex = 0;
        return regex.test(node.nodeValue || '') ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      }
    });

    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.slice(0, 200).forEach((node) => {
      const text = node.nodeValue || '';
      const fragment = document.createDocumentFragment();
      let last = 0;
      regex.lastIndex = 0;
      text.replace(regex, (match, offset) => {
        fragment.appendChild(document.createTextNode(text.slice(last, offset)));
        const mark = document.createElement('mark');
        mark.dataset.headerSearchMark = '1';
        mark.className = 'header-search-mark bg-yellow-200 text-zinc-950 rounded px-0.5 ring-1 ring-yellow-300';
        mark.textContent = match;
        fragment.appendChild(mark);
        last = offset + match.length;
        return match;
      });
      fragment.appendChild(document.createTextNode(text.slice(last)));
      node.replaceWith(fragment);
    });
    marks = Array.from(main.querySelectorAll('mark[data-header-search-mark]'));
    return marks.length;
  }

  function focusMark(nextIndex, { scroll = true } = {}) {
    if (!marks.length) return;
    marks.forEach((mark) => mark.classList.remove('ring-2', 'ring-orange-500', 'bg-orange-200'));
    if (markIndex < 0) {
      nextIndex = nextIndex < 0 ? marks.length - 1 : 0;
    }
    markIndex = (nextIndex + marks.length) % marks.length;
    const mark = marks[markIndex];
    mark.classList.add('ring-2', 'ring-orange-500', 'bg-orange-200');
    if (scroll) {
      userNavigatedMatches = true;
      mark.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
    }
    const counter = panel.querySelector('[data-match-counter]');
    if (counter) counter.textContent = `${markIndex + 1}/${marks.length}`;
  }

  function renderPanel(query, stats, markCount) {
    const filteredMode = stats.mode !== 'text' && stats.total > 0;
    const title = filteredMode ? 'Page filtered' : 'Page searched';
    const suggestions = getCandidates().elements
      .filter((element) => normalize(element.innerText).includes(normalize(query)))
      .slice(0, 5);
    const summary = filteredMode
      ? `${stats.visible} of ${stats.total} ${stats.mode === 'table' ? 'row' : 'item'}(s) visible`
      : `${markCount} text match(es) highlighted`;
    const emptyHint = filteredMode && stats.visible === 0 ? '<div class="mt-2 rounded-md bg-red-50 dark:bg-red-950/20 px-2 py-1.5 text-[9px] text-red-600 dark:text-red-300">No visible results on this page. Clear the search to restore all records.</div>' : '';
    const suggestionList = suggestions.length ? `
      <div class="mt-2 border-t border-zinc-100 pt-1 dark:border-zinc-700">
        ${suggestions.map((element, index) => {
          const text = String(element.innerText || '').replace(/\s+/g, ' ').trim();
          return `<button type="button" data-header-search-suggestion="${index}" data-search-value="${escapeHtml(text)}" class="block w-full cursor-pointer rounded px-2 py-1.5 text-left text-[10px] text-zinc-600 hover:bg-orange-50 hover:text-orange-700 dark:text-zinc-300 dark:hover:bg-orange-950/20 dark:hover:text-orange-300">${escapeHtml(text.length > 100 ? `${text.slice(0, 97)}...` : text)}</button>`;
        }).join('')}
      </div>` : '';

    panel.innerHTML = `
      <div class="p-2.5 bg-white dark:bg-zinc-800">
        <div class="flex items-start gap-2">
          <div class="w-6 h-6 rounded-md bg-orange-100 dark:bg-orange-950/40 text-orange-600 dark:text-orange-300 flex items-center justify-center shrink-0"><i class="ph ph-magnifying-glass text-xs"></i></div>
          <div class="min-w-0 flex-1">
            <div class="flex items-center justify-between gap-2">
              <div class="text-[11px] font-extrabold text-zinc-900 dark:text-zinc-100">${title}</div>
              <span class="rounded bg-zinc-100 dark:bg-zinc-700 px-1.5 py-0.5 text-[8px] font-bold text-zinc-500 dark:text-zinc-300">Current page</span>
            </div>
            <div class="text-[9px] text-zinc-500 dark:text-zinc-400 mt-0.5 flex items-center justify-between gap-2"><span>${escapeHtml(summary)}</span>${markCount ? `<span data-match-counter class="font-mono text-[8px] text-orange-600 dark:text-orange-300">0/${markCount}</span>` : ''}</div>
            <div class="text-[9px] text-zinc-400 dark:text-zinc-500 mt-1 truncate">Search: <span class="font-mono">${escapeHtml(query)}</span></div>
            ${emptyHint}
            ${suggestionList}
          </div>
        </div>
        <div class="flex items-center justify-end gap-1.5 mt-2">
          <button type="button" data-prev-match title="Previous match" aria-label="Previous match" class="h-7 w-7 inline-flex items-center justify-center rounded-md text-zinc-600 dark:text-zinc-300 disabled:opacity-30 hover:bg-zinc-100 dark:hover:bg-zinc-700 hover:text-zinc-950 dark:hover:text-white" ${markCount ? '' : 'disabled'}><i class="ph-fill ph-caret-up text-[18px] leading-none font-bold"></i></button>
          <button type="button" data-next-match title="Next match" aria-label="Next match" class="h-7 w-7 inline-flex items-center justify-center rounded-md text-zinc-600 dark:text-zinc-300 disabled:opacity-30 hover:bg-zinc-100 dark:hover:bg-zinc-700 hover:text-zinc-950 dark:hover:text-white" ${markCount ? '' : 'disabled'}><i class="ph-fill ph-caret-down text-[18px] leading-none font-bold"></i></button>
          <button type="button" data-clear-search title="Clear search" aria-label="Clear search" class="h-7 w-7 inline-flex items-center justify-center rounded-md text-zinc-600 dark:text-zinc-300 hover:bg-red-50 dark:hover:bg-red-950/30 hover:text-red-600 dark:hover:text-red-300"><i class="ph-bold ph-x text-[17px] leading-none font-bold"></i></button>
        </div>
      </div>`;
    panel.querySelector('[data-prev-match]')?.addEventListener('click', (event) => { event.preventDefault(); event.stopPropagation(); focusMark(markIndex - 1, { scroll: true }); });
    panel.querySelector('[data-next-match]')?.addEventListener('click', (event) => { event.preventDefault(); event.stopPropagation(); focusMark(markIndex + 1, { scroll: true }); });
    panel.querySelector('[data-clear-search]')?.addEventListener('click', () => resetSearch());
    panel.querySelectorAll('[data-header-search-suggestion]').forEach((button) => {
      button.addEventListener('mousedown', (event) => {
        event.preventDefault();
        input.value = button.dataset.searchValue || '';
      });
      button.addEventListener('click', () => {
        const suggestion = suggestions[Number(button.dataset.headerSearchSuggestion)];
        if (!suggestion) return;
        input.value = button.dataset.searchValue || String(suggestion.innerText || '').replace(/\s+/g, ' ').trim();
        runSearch(input.value.trim());
      });
    });
    showPanel();
  }

  function runSearch(query) {
    currentQuery = query;
    if (!query) { resetSearch({ keepInput: true }); return; }
    if (query.length < minChars) {
      clearMarks(); clearFiltered();
      panel.innerHTML = `<div class="px-3 py-3 text-[11px] text-zinc-500 dark:text-zinc-400">Type at least ${minChars} characters to filter this page.</div>`;
      showPanel();
      return;
    }
    wrapper.setAttribute('data-search-active', '1');
    if (searchStartScrollTop === null) {
      searchStartScrollTop = getScrollableContainer().scrollTop;
    }
    const stats = filterVisibleContent(query);
    const markCount = highlightText(query);
    if (markCount) markIndex = -1;
    renderPanel(query, stats, markCount);
    if (markCount) focusMark(0, { scroll: false });
  }

  input.addEventListener('input', () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => runSearch(input.value.trim()), 140);
  });

  input.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') { event.preventDefault(); resetSearch(); return; }
    if (event.key === 'Enter' && marks.length) { event.preventDefault(); focusMark(markIndex + 1, { scroll: true }); return; }
    if (event.key === 'F3' && marks.length) { event.preventDefault(); focusMark(event.shiftKey ? markIndex - 1 : markIndex + 1, { scroll: true }); }
  });

  input.addEventListener('focus', () => {
    if (input.value.trim()) runSearch(input.value.trim());
  });

  document.addEventListener('click', (event) => { if (!wrapper.contains(event.target)) hidePanel(); });
  window.addEventListener('beforeunload', () => resetSearch());
})();
