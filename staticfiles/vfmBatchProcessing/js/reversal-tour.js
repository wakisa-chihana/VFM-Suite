(() => {
  const button = document.getElementById('reversalTourButton');
  if (!button) return;

  const tour = window.driver?.js?.driver;
  if (typeof tour !== 'function') {
    button.title = 'The reversal guide could not be loaded. Reload the page to try again.';
    console.error('The reversal guide is unavailable because Driver.js did not load.');
    return;
  }

  button.disabled = false;
  button.removeAttribute('aria-disabled');
  button.title = 'Take a quick, step-by-step tour of batch reversal.';

  const markShown = () => {
    const csrfToken = document.cookie
      .split(';')
      .map((cookie) => cookie.trim())
      .find((cookie) => cookie.startsWith('csrftoken='))
      ?.slice('csrftoken='.length);
    fetch(button.dataset.seenUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
        'X-CSRFToken': csrfToken || '',
        'X-Requested-With': 'XMLHttpRequest',
      },
      body: new URLSearchParams({ feature_key: button.dataset.featureKey }),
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
      smoothScroll: true,
      disableActiveInteraction: true,
      showProgress: true,
      progressText: 'Step {{current}} of {{total}}',
      popoverClass: 'vfm-reversal-tour',
      nextBtnText: 'Next',
      prevBtnText: 'Back',
      doneBtnText: 'Finish',
      steps: [
        {
          element: '.reversal-feature-callout',
          popover: {
            title: 'New: reverse a completed batch',
            description: 'This creates a new draft from the source batch’s successful transactions and swaps the debit and credit accounts. The original batch is not changed. Review the draft before submitting it.',
            side: 'bottom',
            align: 'start',
          },
        },
        {
          element: '#batchName',
          popover: {
            title: 'Find the source batch',
            description: 'Type @ in the batch name. Search for the completed batch you need, then select it from the suggestions.',
            side: 'bottom',
            align: 'start',
          },
        },
        {
          element: '#chooseReversalSourceBtn',
          popover: {
            title: 'Pick or change the source',
            description: 'Use this button to open the source-batch picker instead. If this draft already has transactions, you’ll be asked to confirm before they are replaced.',
            side: 'bottom',
            align: 'end',
          },
        },
        {
          element: '#transactionEntryPanel',
          popover: {
            title: 'Check the new transactions',
            description: 'Each successful transaction is reversed by switching its debit and credit accounts. Check the account names, amounts, and references carefully before continuing.',
            side: 'top',
            align: 'center',
          },
        },
        {
          element: '#submitBtn',
          popover: {
            title: 'Save or submit for approval',
            description: 'Save as a draft if you need more time. When the details are correct, submit the reversal through the usual approval process.',
            side: 'top',
            align: 'end',
          },
        },
      ],
    });

    guide.drive();
    markShown();
  };

  button.addEventListener('click', startTour);

  const startOnFirstVisit = () => {
    if (button.dataset.autoStart === 'true') {
      startTour();
    }
  };

  if (window.vfmBatchFormReady) {
    startOnFirstVisit();
  } else {
    window.addEventListener('vfm:batch-form-ready', startOnFirstVisit, { once: true });
  }
})();
