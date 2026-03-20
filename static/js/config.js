/**
 * Configuration reader for data passed from server.
 * Reads JSON from data-config attribute on #app-config element.
 */
const AppConfig = {
  data: null,

  /**
   * Initialize config by reading from data attribute.
   * @returns {Object|null} Parsed config data
   */
  init() {
    const el = document.getElementById('app-config');
    if (el && el.dataset.config) {
      try {
        this.data = JSON.parse(el.dataset.config);
      } catch (e) {
        console.error('Failed to parse app config:', e);
        this.data = null;
      }
    }
    return this.data;
  },

  /**
   * Get a config value by key.
   * @param {string} key - The config key
   * @param {*} defaultValue - Default value if key not found
   * @returns {*} The config value or default
   */
  get(key, defaultValue = null) {
    if (!this.data) {
      this.init();
    }
    return this.data && key in this.data ? this.data[key] : defaultValue;
  }
};
