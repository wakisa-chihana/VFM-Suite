/**
 * Page-specific top bar search registry.
 * Pages register a handler; header delegates to it before falling back to generic DOM search.
 */
(function (global) {
  'use strict';

  var handlers = [];
  var debounceMs = 300;
  var debounceTimer = null;

  function findHandler() {
    var path = global.location.pathname;
    for (var i = 0; i < handlers.length; i++) {
      if (handlers[i].matcher(path)) {
        return handlers[i];
      }
    }
    return null;
  }

  global.VfmPageSearch = {
    debounceMs: debounceMs,

    register: function (matcher, handler, options) {
      handlers.push({
        matcher: matcher,
        handler: handler,
        options: options || {}
      });
    },

    findHandler: findHandler,

    cancelDebounce: function () {
      clearTimeout(debounceTimer);
    },

    applyPlaceholder: function (inputEl) {
      if (!inputEl) return;
      var handler = findHandler();
      if (handler && handler.options.placeholder) {
        inputEl.placeholder = handler.options.placeholder;
      }
    },

    handleInput: function (query, inputEl) {
      var handler = findHandler();
      if (!handler) return false;
      handler.handler(query, inputEl);
      return true;
    },

    handleInputDebounced: function (query, inputEl) {
      var self = this;
      clearTimeout(debounceTimer);
      debounceTimer = global.setTimeout(function () {
        self.handleInput(query, inputEl);
      }, debounceMs);
    },

    clear: function (inputEl) {
      var handler = findHandler();
      if (handler && typeof handler.options.onClear === 'function') {
        handler.options.onClear(inputEl);
      }
    },

    setQuery: function (query, inputEl) {
      if (inputEl) {
        inputEl.value = query || '';
      }
    }
  };
})(window);
