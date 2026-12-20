const root = document.documentElement;

function restoreTheme() {
  try {
    root.dataset.theme = localStorage.getItem('theme') === 'dark' ? 'dark' : 'light';
  } catch {
    // Browsers that block storage can still switch themes on this page.
  }
}

restoreTheme();

document.addEventListener('DOMContentLoaded', () => {
  const toggle = document.querySelector('.theme-toggle');
  function updateButton() {
    toggle.setAttribute('aria-pressed', root.dataset.theme === 'dark');
  }

  updateButton();
  toggle.addEventListener('click', () => {
    root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
    updateButton();
    try {
      localStorage.setItem('theme', root.dataset.theme);
    } catch {
      // The theme is already applied for this visit.
    }
  });

  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      restoreTheme();
      updateButton();
    }
  });
});
