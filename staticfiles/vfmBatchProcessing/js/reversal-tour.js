(() => {
  const configElement = document.getElementById('reversalTourConfig');
  if (!configElement) return;

  const tour = window.driver?.js?.driver;
  if (typeof tour !== 'function') {
    console.error('The reversal guide is unavailable because Driver.js did not load.');
    return;
  }

  const markCompleted = () => {
    const csrfToken = document.cookie
      .split(';')
      .map((cookie) => cookie.trim())
      .find((cookie) => cookie.startsWith('csrftoken='))
      ?.slice('csrftoken='.length);
    fetch(configElement.dataset.seenUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
        'X-CSRFToken': csrfToken || '',
        'X-Requested-With': 'XMLHttpRequest',
      },
      body: new URLSearchParams({ feature_key: configElement.dataset.featureKey }),
      keepalive: true,
    }).then((response) => {
      if (!response.ok) {
        throw new Error(`Could not save feature tour status (HTTP ${response.status}).`);
      }
    }).catch((error) => {
      console.error('Could not record that the reversal tour was seen.', error);
    });
  };

  const startTour = () => {
    const blurPanels = document.createElement('div');
    blurPanels.className = 'vfm-tour-blur-panels';
    blurPanels.setAttribute('aria-hidden', 'true');
    blurPanels.innerHTML = [
      '<div class="vfm-tour-blur-panel" data-panel="top"></div>',
      '<div class="vfm-tour-blur-panel" data-panel="bottom"></div>',
      '<div class="vfm-tour-blur-panel" data-panel="left"></div>',
      '<div class="vfm-tour-blur-panel" data-panel="right"></div>',
    ].join('');
    document.body.appendChild(blurPanels);

    const panels = Object.fromEntries(
      Array.from(blurPanels.children, (panel) => [panel.dataset.panel, panel]),
    );
    const stagePadding = 12;
    let syncFrame = 0;
    let observer;

    const setPanel = (panel, left, top, width, height) => {
      panel.style.left = `${left}px`;
      panel.style.top = `${top}px`;
      panel.style.width = `${Math.max(0, width)}px`;
      panel.style.height = `${Math.max(0, height)}px`;
    };

    const syncBlurPanels = (element) => {
      const rect = element?.getBoundingClientRect();
      if (!rect || rect.width === 0 || rect.height === 0) {
        setPanel(panels.top, 0, 0, window.innerWidth, window.innerHeight);
        setPanel(panels.bottom, 0, 0, 0, 0);
        setPanel(panels.left, 0, 0, 0, 0);
        setPanel(panels.right, 0, 0, 0, 0);
        return;
      }

      const left = Math.max(0, rect.left - stagePadding);
      const top = Math.max(0, rect.top - stagePadding);
      const right = Math.min(window.innerWidth, rect.right + stagePadding);
      const bottom = Math.min(window.innerHeight, rect.bottom + stagePadding);

      setPanel(panels.top, 0, 0, window.innerWidth, top);
      setPanel(panels.bottom, 0, bottom, window.innerWidth, window.innerHeight - bottom);
      setPanel(panels.left, 0, top, left, bottom - top);
      setPanel(panels.right, right, top, window.innerWidth - right, bottom - top);
    };

    const syncActiveElement = () => {
      syncFrame = 0;
      syncBlurPanels(document.querySelector('.driver-active-element'));
    };
    const scheduleSync = () => {
      if (!syncFrame) syncFrame = window.requestAnimationFrame(syncActiveElement);
    };
    const cleanupBlurPanels = () => {
      if (syncFrame) window.cancelAnimationFrame(syncFrame);
      window.removeEventListener('resize', scheduleSync);
      window.removeEventListener('scroll', scheduleSync, true);
      observer?.disconnect();
      blurPanels.remove();
    };

    syncBlurPanels(null);
    window.addEventListener('resize', scheduleSync);
    window.addEventListener('scroll', scheduleSync, true);
    observer = new MutationObserver(() => {
      if (!document.querySelector('.driver-overlay')) cleanupBlurPanels();
    });
    observer.observe(document.body, { childList: true, subtree: true });

    const guide = tour({
      animate: true,
      allowClose: true,
      overlayClickBehavior: 'close',
      overlayColor: '#09090b',
      overlayOpacity: 0.22,
      stagePadding,
      smoothScroll: true,
      disableActiveInteraction: true,
      showProgress: true,
      progressText: 'Step {{current}} of {{total}}',
      popoverClass: 'vfm-reversal-tour',
      nextBtnText: 'Next',
      prevBtnText: 'Back',
      doneBtnText: 'Finish',
      onHighlightStarted: (element) => syncBlurPanels(element),
      onHighlighted: (element) => syncBlurPanels(element),
      onDoneClick: (_element, _step, options) => {
        markCompleted();
        options.driver.destroy();
      },
      steps: [
        {
          popover: {
            title: 'New feature added: Batch reversal',
            description: 'A reversal creates a new batch of opposite payments to cancel the effect of payments in a completed batch. Successful payments are copied with their debit and credit accounts swapped. Your original batch will not change.',
          },
        },
        {
          element: '#batchName',
          popover: {
            title: 'Choose the completed batch',
            description: 'Type @ in the batch name, then search for and select the completed batch you want to undo.',
            side: 'bottom',
            align: 'start',
          },
        },
        {
          element: '#transactionEntryPanel',
          popover: {
            title: 'Review the payments',
            description: 'The system has prepared the reversing payments for you. Check each account, amount, and reference carefully. Correct any details that need attention before you continue.',
            side: 'top',
            align: 'center',
          },
        },
        {
          element: '#submitBtn',
          popover: {
            title: 'Save your work or send it for approval',
            description: 'Choose “Save as Draft” to finish later. When you have checked everything, select the orange button to send the batch for approval.',
            side: 'top',
            align: 'end',
          },
        },
      ],
    });
    guide.drive();
  };

  const startOnFirstVisit = () => {
    if (configElement.dataset.autoStart === 'true') {
      startTour();
    }
  };

  if (window.vfmBatchFormReady) {
    startOnFirstVisit();
  } else {
    window.addEventListener('vfm:batch-form-ready', startOnFirstVisit, { once: true });
  }
})();
