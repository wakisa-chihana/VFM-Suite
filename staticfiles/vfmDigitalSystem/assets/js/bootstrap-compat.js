/* Lightweight Bootstrap compatibility shim for the Tailwind-based VFM Digital System.
   Supports the subset used by legacy templates: Modal, Toast, dropdown toggle, and data-bs-dismiss. */
(function () {
  function showElement(el) {
    if (!el) return;
    el.classList.add('show');
    el.style.display = 'block';
    el.removeAttribute('aria-hidden');
    el.setAttribute('aria-modal', 'true');
    document.body.classList.add('modal-open');
  }

  function hideElement(el) {
    if (!el) return;
    el.classList.remove('show');
    el.style.display = 'none';
    el.setAttribute('aria-hidden', 'true');
    el.removeAttribute('aria-modal');
    if (!document.querySelector('.modal.show')) document.body.classList.remove('modal-open');
  }

  class Modal {
    constructor(el) { this.el = typeof el === 'string' ? document.querySelector(el) : el; }
    show() { showElement(this.el); }
    hide() { hideElement(this.el); }
    toggle() { this.el?.classList.contains('show') ? this.hide() : this.show(); }
    static getOrCreateInstance(el) { return new Modal(el); }
    static getInstance(el) { return new Modal(el); }
  }

  class Toast {
    constructor(el, options) { this.el = typeof el === 'string' ? document.querySelector(el) : el; this.options = options || {}; }
    show() {
      if (!this.el) return;
      this.el.classList.add('show');
      this.el.style.display = 'block';
      const delay = Number(this.options.delay || this.el.dataset.bsDelay || 0);
      if (delay > 0) setTimeout(() => this.hide(), delay);
    }
    hide() { if (this.el) { this.el.classList.remove('show'); this.el.style.display = 'none'; } }
    static getOrCreateInstance(el, options) { return new Toast(el, options); }
    static getInstance(el) { return new Toast(el); }
  }

  class Dropdown {
    constructor(el) { this.el = typeof el === 'string' ? document.querySelector(el) : el; }
    toggle() {
      const menu = this.el?.nextElementSibling;
      if (!menu) return;
      menu.classList.toggle('show');
    }
    static getOrCreateInstance(el) { return new Dropdown(el); }
  }

  document.addEventListener('click', function (event) {
    const dismiss = event.target.closest('[data-bs-dismiss]');
    if (dismiss) {
      const type = dismiss.getAttribute('data-bs-dismiss');
      const root = dismiss.closest('.' + type);
      if (root) hideElement(root);
    }

    const dropdownToggle = event.target.closest('[data-bs-toggle="dropdown"]');
    if (dropdownToggle) {
      event.preventDefault();
      new Dropdown(dropdownToggle).toggle();
    } else {
      document.querySelectorAll('.dropdown-menu.show').forEach(menu => menu.classList.remove('show'));
    }
  });

  window.bootstrap = window.bootstrap || { Modal, Toast, Dropdown };
})();
