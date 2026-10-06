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
    const guide = tour({
      animate: true,
      allowClose: true,
      overlayClickBehavior: 'close',
      overlayColor: '#09090b',
      overlayOpacity: 0.34,
      smoothScroll: true,
      disableActiveInteraction: true,
      showProgress: true,
      progressText: 'Step {{current}} of {{total}}',
      popoverClass: 'vfm-reversal-tour',
      nextBtnText: 'Next',
      prevBtnText: 'Back',
      doneBtnText: 'Finish',
      onDoneClick: (_element, _step, options) => {
        markCompleted();
        options.driver.destroy();
      },
      steps: [
        {
          popover: {
            title: 'Create a reversal',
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
            description: 'The app has prepared the reversing payments for you. Check each account, amount, and reference carefully. Correct any details that need attention before you continue.',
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
