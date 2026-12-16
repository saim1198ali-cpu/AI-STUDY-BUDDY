/* Loads the parts of each section one after another so results appear in real time. */
(function () {
  var cfg = JSON.parse(document.getElementById('cfg').textContent);
  var queue = [], busy = false;

  function esc(t) { var d = document.createElement('div'); d.textContent = t; return d.innerHTML; }

  function fetchPart(id, i, fresh, tries, cb) {
    var url = cfg.url + '?sec=' + encodeURIComponent(id) + '&i=' + i + (fresh ? '&new=1' : '');
    fetch(url, {credentials: 'same-origin'}).then(function (r) { return r.json(); }).then(function (d) {
      if (d.error && tries < 1 && /busy|limit/i.test(d.error)) { setTimeout(function () { fetchPart(id, i, fresh, tries + 1, cb); }, 8000); return; }
      cb(d);
    }).catch(function () { cb({error: 'Connection lost. Check that the server is still running, then press Try again.'}); });
  }

  function run(card, fresh, done) {
    var body = card.querySelector('.sec-body'), n = +card.dataset.n, id = card.dataset.id;
    var go = card.querySelector('.go'), redo = card.querySelector('.redo');
    body.innerHTML = ''; if (go) { go.disabled = true; go.textContent = 'Working…'; } if (redo) redo.hidden = true;
    (function next(i) {
      if (i >= n) { if (go) { go.textContent = 'Done'; } if (redo) redo.hidden = false; card.dataset.done = '1'; document.dispatchEvent(new CustomEvent('sec-done', {detail: card})); done && done(); return; }
      var box = document.createElement('div'); box.className = 'part';
      box.innerHTML = '<div class="loading"><span class="sp-s"></span>' + (n > 1 ? (card.dataset.verb || 'Reading') + ' part ' + (i + 1) + ' of ' + n : (card.dataset.verb || 'Reading')) + '… about 10 to 30 seconds</div>';
      body.appendChild(box);
      (function attempt(f) {
        fetchPart(id, i, f, 0, function (d) {
          if (d.html !== undefined) { box.innerHTML = d.html; if (card.dataset.reload === '1' && d.html.indexOf('<!--reload-->') > -1) { setTimeout(function () { location.reload(); }, 1200); return; } next(i + 1); return; }
          box.innerHTML = '<div class="err" role="alert"><span>' + esc(d.error || 'Failed') + '</span></div><button class="btn" type="button">Try again</button>';
          box.querySelector('button').onclick = function () {
            box.innerHTML = '<div class="loading"><span class="sp-s"></span>Trying again…</div>'; attempt(f);
          };
          if (go) { go.disabled = false; go.textContent = 'Retry'; go.onclick = function () { run(card, false, done); }; }
        });
      })(fresh);
    })(0);
  }

  function pump() {
    if (busy || !queue.length) return;
    busy = true;
    var job = queue.shift();
    run(job.card, job.fresh, function () { busy = false; pump(); });
  }
  function enqueue(card, fresh) { if (card.dataset.done === '1' && !fresh) return; queue.push({card: card, fresh: fresh}); var g = card.querySelector('.go'); if (g) { g.disabled = true; g.textContent = 'Waiting…'; } pump(); }

  function wire(card) {
    var go = card.querySelector('.go'), redo = card.querySelector('.redo');
    if (go) go.onclick = function () { enqueue(card, false); };
    if (redo) redo.onclick = function () { enqueue(card, true); };
  }

  var cards = [].slice.call(document.querySelectorAll('.sec'));
  cards.forEach(wire);
  cards.forEach(function (c) { if (c.dataset.auto === '1') enqueue(c, false); });
  cards.forEach(function (c) { if (c.dataset.open === '1') enqueue(c, false); });
  var all = document.getElementById('all');
  if (all) all.onclick = function () { cards.forEach(function (c) { enqueue(c, false); }); all.disabled = true; };

  var f = document.getElementById('pgform');
  if (f) f.onsubmit = function (e) {
    e.preventDefault();
    var a = +document.getElementById('pa').value, b = +document.getElementById('pb').value;
    if (b < a) { var t = a; a = b; b = t; }
    var pages = Math.min(b - a + 1, 8);
    var c = document.createElement('section'); c.className = 'card sec'; c.dataset.id = 'pg:' + a + '-' + b; c.dataset.n = Math.ceil(pages / 2);
    c.innerHTML = '<header class="sec-head"><div><h2>Pages ' + a + '–' + b + '</h2></div><div class="bar noprint"><button class="btn ghost go" type="button">Working…</button><button class="btn ghost redo" type="button" hidden>↻</button></div></header><article class="md study sec-body"></article>';
    document.getElementById('extra').appendChild(c); wire(c); enqueue(c, false);
  };
})();
