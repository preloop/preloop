// Temporary probe: tags each ResizeObserver by creator and counts callbacks per frame.
(() => {
  const Native = window.ResizeObserver;
  window.__ro = [];
  window.ResizeObserver = class extends Native {
    constructor(cb) {
      const who = (new Error().stack || '').split('\n').slice(2, 4).join(' | ');
      super((entries, obs) => {
        window.__ro.push(who + ' :: ' + entries.map((e) => (e.target.localName || '') + '.' + (e.target.className || '')).join(','));
        return cb(entries, obs);
      });
    }
  };
})();
