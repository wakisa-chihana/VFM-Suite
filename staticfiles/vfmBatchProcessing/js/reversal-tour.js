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
    const isReversalEdit = configElement.dataset.isReversalEdit === 'true';
    const blurLayer = document.createElement('div');
    blurLayer.className = 'vfm-reversal-tour-blur';
    document.body.appendChild(blurLayer);

    let highlightedElement = null;
    const updateBlurCutout = () => {
      const width = window.innerWidth;
      const height = window.innerHeight;
      const padding = 14;
      const rect = highlightedElement?.getBoundingClientRect();
      const x = rect ? Math.max(0, rect.left - padding) : 0;
      const y = rect ? Math.max(0, rect.top - padding) : 0;
      const right = rect ? Math.min(width, rect.right + padding) : width;
      const bottom = rect ? Math.min(height, rect.bottom + padding) : height;
      const cutout = rect
        ? `<rect x="${x}" y="${y}" width="${right - x}" height="${bottom - y}" rx="8" fill="black"/>`
        : '';
      const mask = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><mask id="m" mask-type="luminance"><rect width="100%" height="100%" fill="white"/>${cutout}</mask><rect width="100%" height="100%" fill="white" mask="url(#m)"/></svg>`;
      const maskUrl = `url("data:image/svg+xml,${encodeURIComponent(mask)}")`;
      blurLayer.style.maskImage = maskUrl;
      blurLayer.style.webkitMaskImage = maskUrl;
    };
    const setHighlightedElement = (element) => {
      highlightedElement = element || null;
      updateBlurCutout();
    };
    const handleViewportChange = () => updateBlurCutout();
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('scroll', handleViewportChange, true);

    const guide = tour({
      animate: true,
      allowClose: true,
      overlayClickBehavior: 'close',
      overlayColor: 'transparent',
      overlayOpacity: 0,
      stagePadding: 12,
      smoothScroll: true,
      disableActiveInteraction: false,
      onHighlightStarted: setHighlightedElement,
      onHighlighted: setHighlightedElement,
      onDestroyed: () => {
        markCompleted();
        window.removeEventListener('resize', handleViewportChange);
        window.removeEventListener('scroll', handleViewportChange, true);
        blurLayer.remove();
      },
      showProgress: true,
      progressText: 'Step {{current}} of {{total}}',
      popoverClass: 'vfm-reversal-tour',
      nextBtnText: 'Next',
      prevBtnText: 'Back',
      steps: [
        {
          popover: {
            title: 'New feature added: Batch reversal',
            description: 'A reversal creates a new batch of opposite payments to cancel the effect of a completed batch. Your original batch stays unchanged. Here is how to create and review a reversal.',
          },
        },
        {
          element: '#batchName',
          popover: {
            title: isReversalEdit ? 'Reversal batch selected' : 'Choose the completed batch',
            description: isReversalEdit
              ? 'This draft was created from a completed batch. Review the reversal payments below and confirm the batch details before submitting.'
              : 'Type @ in the batch name to find and select the completed batch you want to reverse.',
            side: 'bottom',
            align: 'start',
          },
        },
        {
          element: '#manualTransactionsContainer',
          popover: {
            title: 'Review the payments',
            description: 'The reversal payments appear in this Batch Transactions section. Check the accounts, amounts, and references before continuing.',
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
            nextBtnText: 'Finish',
            onNextClick: (_element, _step, options) => {
              options.driver.destroy();
            },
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
