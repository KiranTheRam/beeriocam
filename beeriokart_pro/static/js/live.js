// Instant refresh: the app pushes a version number down /events
// whenever anything changes. Pages register the refresh they already
// run on a timer; it now also runs the moment a change lands. If the
// stream cannot connect (an old proxy, an old app) the pages' own
// polling carries on exactly as before.
(function () {
  const handlers = [];
  let source = null;
  let last = null;
  let timer = null;

  function fire() {
    clearTimeout(timer);
    // A burst of writes (confirm + renumber + standings) settles first.
    timer = setTimeout(() => handlers.forEach(fn => {
      try { fn(); } catch (err) { console.error(err); }
    }), 150);
  }

  function connect() {
    if (source || !window.EventSource) return;
    source = new EventSource('/events');
    source.onmessage = e => {
      if (last !== null && e.data !== last) fire();
      last = e.data;
    };
  }

  window.onLiveChange = function (fn) {
    handlers.push(fn);
    connect();
  };

  // A tab coming back to the front catches up at once.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && handlers.length) fire();
  });
})();
