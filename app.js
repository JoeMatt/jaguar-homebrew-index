/* Search, filters and sorting for the entry lists (home page and /games/). The lists are server-rendered,
   so the pages work without this file; it only shows, hides and reorders existing rows using their
   data- attributes and never writes HTML from data. */
(function () {
  'use strict';
  document.documentElement.classList.add('js');
  var list = document.getElementById('entries');
  var q = document.getElementById('q');
  if (!list || !q) return;

  var kind = document.getElementById('kind');
  var media = document.getElementById('media');
  var publisher = document.getElementById('publisher');
  var sort = document.getElementById('sort');
  var count = document.getElementById('count');
  var empty = document.getElementById('empty');
  var cards = Array.prototype.slice.call(list.querySelectorAll('[data-id]'));
  var index = {};

  cards.forEach(function (card) {
    index[card.getAttribute('data-id')] = (card.textContent || '').toLowerCase();
  });

  function apply() {
    var words = q.value.toLowerCase().split(/\s+/).filter(Boolean);
    var shown = 0;
    cards.forEach(function (card) {
      var text = index[card.getAttribute('data-id')] || '';
      var ok = (!kind.value || card.getAttribute('data-kind') === kind.value) &&
        (!publisher.value || card.getAttribute('data-publisher') === publisher.value) &&
        (!media.value || (card.getAttribute('data-media') || '').split(' ').indexOf(media.value) !== -1) &&
        words.every(function (word) { return text.indexOf(word) !== -1; });
      card.hidden = !ok;
      if (ok) shown += 1;
    });
    count.textContent = shown + (shown === 1 ? ' entry' : ' entries') +
      (shown === cards.length ? '' : ' of ' + cards.length);
    empty.hidden = shown !== 0;
  }

  function attr(card, name) { return card.getAttribute('data-' + name) || ''; }

  function newest(a, b) {
    var x = attr(a, 'date') + ' ' + attr(a, 'updated');
    var y = attr(b, 'date') + ' ' + attr(b, 'updated');
    return x < y ? 1 : x > y ? -1 : 0;
  }

  var orders = {
    newest: newest,
    votes: function (a, b) { return (Number(attr(b, 'votes')) || 0) - (Number(attr(a, 'votes')) || 0) || newest(a, b); },
    title: function (a, b) { return attr(a, 'title').localeCompare(attr(b, 'title')); }
  };

  function order() {
    if (!sort) return;
    var compare = orders[sort.value] || newest;
    // `cards` stays in server order, which breaks ties, so the result does not depend on the last sort.
    cards.map(function (card, i) { return { card: card, i: i }; })
      .sort(function (a, b) { return compare(a.card, b.card) || a.i - b.i; })
      .forEach(function (item) { list.appendChild(item.card); });
  }

  function fromQuery() {
    var params = new URLSearchParams(window.location.search);
    q.value = params.get('q') || '';
    [kind, media, publisher].forEach(function (select) {
      var want = params.get(select.name) || '';
      var known = Array.prototype.some.call(select.options, function (o) { return o.value === want; });
      select.value = known ? want : '';
    });
    if (sort) sort.value = orders.hasOwnProperty(params.get('sort')) ? params.get('sort') : 'newest';
  }

  function toQuery() {
    var params = new URLSearchParams();
    [q, kind, media, publisher].forEach(function (field) {
      if (field.value) params.set(field.name, field.value);
    });
    if (sort && sort.value !== 'newest') params.set('sort', sort.value);
    var query = params.toString();
    window.history.replaceState(null, '', window.location.pathname + (query ? '?' + query : ''));
  }

  function changed() { apply(); toQuery(); }

  q.addEventListener('input', changed);
  [kind, media, publisher].forEach(function (select) { select.addEventListener('change', changed); });
  if (sort) sort.addEventListener('change', function () { order(); toQuery(); });
  q.form.addEventListener('submit', function (event) { event.preventDefault(); });

  fromQuery();
  order();
  apply();

  // Richer search text (tags, authors, formats, variants) from the catalog the apps use too.
  fetch('/catalog.min.json', { credentials: 'omit' })
    .then(function (response) { return response.ok ? response.json() : null; })
    .then(function (catalog) {
      if (!catalog || !Array.isArray(catalog.entries)) return;
      catalog.entries.forEach(function (entry) {
        if (!entry || typeof entry.id !== 'string' || !(entry.id in index)) return;
        var parts = [entry.title, entry.summary, entry.publisherName, entry.kind, entry.status, entry.license]
          .concat(entry.tags || []);
        var assets = (entry.latestRelease && entry.latestRelease.assets) || [];
        assets.forEach(function (asset) { parts.push(asset.variant, asset.format, asset.label); });
        index[entry.id] = parts.filter(function (p) { return typeof p === 'string'; }).join(' ').toLowerCase();
      });
      apply();
    })
    .catch(function () { /* the server-rendered list keeps working */ });
})();
