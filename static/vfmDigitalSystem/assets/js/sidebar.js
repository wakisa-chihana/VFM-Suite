const sidebar = document.getElementById('sidebar');
    const content = document.getElementById('content');
    const topbar = document.getElementById('topbar');
    const toggleBtn = document.getElementById('toggleBtn');
    const mobileBtn = document.getElementById('mobileBtn');
    const overlay = document.getElementById('overlay');

    // Desktop collapse
    if (toggleBtn) {
      toggleBtn.addEventListener('click', () => {
        if (sidebar) sidebar.classList.toggle('collapsed');
        if (content) content.classList.toggle('full');
        if (topbar) topbar.classList.toggle('full');
      });
    }

    // Mobile sidebar open
    if (mobileBtn) {
      mobileBtn.addEventListener('click', () => {
        if (sidebar) sidebar.classList.add('mobile-show');
        if (overlay) overlay.classList.add('show');
      });
    }

    // 🔥 Click outside to close
    if (overlay) {
      overlay.addEventListener('click', () => {
        if (sidebar) sidebar.classList.remove('mobile-show');
        if (overlay) overlay.classList.remove('show');
      });
    }

    const normalizePath = (value) => {
      if (!value) return '/';
      let path = value;
      if (!path.startsWith('/')) path = '/' + path;
      path = path.replace(/\/+/g, '/');
      if (path.length > 1 && path.endsWith('/')) {
        path = path.slice(0, -1);
      }
      return path;
    };

    const currentPath = normalizePath(window.location.pathname);
    const currentPage = window.location.pathname.split('/').pop() || '';
    const navLinks = document.querySelectorAll('.sidebar .nav-link');

    if (navLinks.length > 0) {
      navLinks.forEach(link => {
        link.classList.remove('active');

        const rawHref = link.getAttribute('href') || '';
        if (!rawHref || rawHref.startsWith('#')) return;

        let linkPath = '';
        try {
          linkPath = normalizePath(new URL(rawHref, window.location.origin).pathname);
        } catch (e) {
          linkPath = normalizePath(rawHref);
        }

        const isPathMatch = linkPath === currentPath;
        const isLegacyFileMatch = !!currentPage && rawHref.toLowerCase().endsWith(currentPage.toLowerCase());

        if (isPathMatch || isLegacyFileMatch) {
          link.classList.add('active');
        }
      });
    }