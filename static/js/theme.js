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
        if (btn.hasAttribute('aria-pressed')) {
          btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
        }
        if (btn.hasAttribute('aria-checked')) {
          btn.setAttribute('aria-checked', isActive ? 'true' : 'false');
        }
      });
    }

    updateThemeSwitcherDisplay(theme);
  }

  function updateThemeSwitcherDisplay(theme) {
    var trigger = document.getElementById('themeSwitcherButton');
    var label = document.getElementById('themeSwitcherLabel');
    var icon = document.getElementById('themeSwitcherIcon');
    var activeButton = document.querySelector('.theme-switcher-option[data-theme="' + theme + '"]');

    if (!trigger || !label || !icon || !activeButton) {
      return;
    }

    var optionLabel = activeButton.querySelector('.theme-option-label');
    var optionIcon = activeButton.querySelector('.theme-icon');
    var labelText = optionLabel ? optionLabel.textContent.trim() : theme;

    label.textContent = labelText;
    trigger.setAttribute('data-theme', theme);
    trigger.setAttribute('aria-label', 'Theme: ' + labelText);

    if (optionIcon) {
      icon.innerHTML = optionIcon.innerHTML;
    }
  }

  function setThemeMenuOpen(isOpen) {
    var trigger = document.getElementById('themeSwitcherButton');
    var menu = document.getElementById('themeSwitcherMenu');

    if (!trigger || !menu) {
      return;
    }

    trigger.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    menu.hidden = !isOpen;
    menu.classList.toggle('open', isOpen);
  }

  function closeThemeMenu(focusTrigger) {
    var trigger = document.getElementById('themeSwitcherButton');
    setThemeMenuOpen(false);

    if (focusTrigger && trigger) {
      trigger.focus();
    }
  }

  function focusThemeOption(delta) {
    var menu = document.getElementById('themeSwitcherMenu');
    if (!menu || menu.hidden) {
      return;
    }

    var options = Array.prototype.slice.call(menu.querySelectorAll('.theme-switcher-option'));
    if (!options.length) {
      return;
    }

    var currentIndex = options.indexOf(document.activeElement);
    var nextIndex = currentIndex + delta;

    if (currentIndex === -1) {
      nextIndex = delta > 0 ? 0 : options.length - 1;
    }

    if (nextIndex < 0) {
      nextIndex = options.length - 1;
    } else if (nextIndex >= options.length) {
      nextIndex = 0;
    }

    options[nextIndex].focus();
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
          closeThemeMenu(true);
        });
      });
    }

    var switcher = document.querySelector('.theme-switcher');
    var trigger = document.getElementById('themeSwitcherButton');
    var menu = document.getElementById('themeSwitcherMenu');

    if (switcher && trigger && menu) {
      trigger.addEventListener('click', function () {
        var isOpen = trigger.getAttribute('aria-expanded') === 'true';
        setThemeMenuOpen(!isOpen);

        if (!isOpen) {
          var activeButton = menu.querySelector('.theme-switcher-option.active') || menu.querySelector('.theme-switcher-option');
          if (activeButton) {
            activeButton.focus();
          }
        }
      });

      menu.addEventListener('keydown', function (event) {
        if (event.key === 'ArrowDown') {
          event.preventDefault();
          focusThemeOption(1);
        } else if (event.key === 'ArrowUp') {
          event.preventDefault();
          focusThemeOption(-1);
        } else if (event.key === 'Escape') {
          event.preventDefault();
          closeThemeMenu(true);
        }
      });

      document.addEventListener('click', function (event) {
        if (!switcher.contains(event.target)) {
          setThemeMenuOpen(false);
        }
      });

      document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && trigger.getAttribute('aria-expanded') === 'true') {
          event.preventDefault();
          closeThemeMenu(true);
        }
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
