(function () {
  var STORAGE_KEY = 'ui-theme';
  var SYSTEM_THEME = 'system';
  var DARK_THEME = 'dark';
  var LIGHT_THEME = 'light';
  var MEDIA_QUERY = '(prefers-color-scheme: dark)';

  function isValidTheme(theme) {
    return theme === LIGHT_THEME || theme === DARK_THEME || theme === SYSTEM_THEME;
  }

  function getThemeStatusMessage(theme, effective) {
    if (theme === SYSTEM_THEME) {
      return 'Theme set to System. Currently using ' + (effective === DARK_THEME ? 'Dark' : 'Light') + '.';
    }
    return 'Theme set to ' + (effective === DARK_THEME ? 'Dark' : 'Light') + '.';
  }

  function updateThemeStatus(theme, effective) {
    var status = document.getElementById('themeStatus');
    if (!status) {
      return;
    }

    var message = getThemeStatusMessage(theme, effective);
    if (status.textContent !== message) {
      status.textContent = message;
    }
  }

  function updateThemeControls(theme) {
    var select = document.getElementById('themeSelect');
    if (select) {
      select.value = theme;
    }

    var buttons = document.querySelectorAll('.theme-switcher-option');
    if (buttons && buttons.length) {
      buttons.forEach(function (btn) {
        var value = btn.getAttribute('data-theme');
        var isActive = value === theme;
        btn.classList.toggle('active', isActive);
        btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
      });
    }
  }

  function getInitialTheme() {
    try {
      var stored = localStorage.getItem(STORAGE_KEY);
      if (isValidTheme(stored)) {
        return stored;
      }
      return SYSTEM_THEME;
    } catch (e) {
      return SYSTEM_THEME;
    }
  }

  function getEffectiveTheme(theme) {
    if (theme === LIGHT_THEME || theme === DARK_THEME) {
      return theme;
    }
    if (window.matchMedia && window.matchMedia(MEDIA_QUERY).matches) {
      return DARK_THEME;
    }
    return LIGHT_THEME;
  }

  function applyTheme(theme) {
    if (!isValidTheme(theme)) {
      theme = SYSTEM_THEME;
    }

    var effective = getEffectiveTheme(theme);
    if (document.documentElement.dataset.theme !== effective) {
      document.documentElement.dataset.theme = effective;
    }

    updateThemeControls(theme);
    updateThemeStatus(theme, effective);
  }

  function setThemePreference(theme) {
    if (!isValidTheme(theme)) {
      theme = SYSTEM_THEME;
    }
    try {
      localStorage.setItem(STORAGE_KEY, theme);
    } catch (err) {
      // ignore
    }
    applyTheme(theme);
  }

  function handleSystemThemeChange() {
    if (getInitialTheme() === SYSTEM_THEME) {
      applyTheme(SYSTEM_THEME);
    }
  }

  function initSystemThemeListener() {
    if (!window.matchMedia) {
      return;
    }

    var media = window.matchMedia(MEDIA_QUERY);
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', handleSystemThemeChange);
    } else if (typeof media.addListener === 'function') {
      // Legacy Safari uses addListener on MediaQueryList.
      media.addListener(handleSystemThemeChange);
    }
  }

  function initStorageSync() {
    window.addEventListener('storage', function (event) {
      if (event.key === STORAGE_KEY) {
        applyTheme(getInitialTheme());
      }
    });
  }

  function initThemeControls() {
    var initial = getInitialTheme();
    applyTheme(initial);

    var select = document.getElementById('themeSelect');
    if (select) {
      select.addEventListener('change', function (e) {
        setThemePreference(e.target.value);
      });
    }

    var buttons = document.querySelectorAll('.theme-switcher-option');
    if (buttons && buttons.length) {
      buttons.forEach(function (btn) {
        btn.addEventListener('click', function () {
          var value = btn.getAttribute('data-theme');
          setThemePreference(value);
        });
      });
    }

    initSystemThemeListener();
    initStorageSync();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initThemeControls);
  } else {
    initThemeControls();
  }
})();
