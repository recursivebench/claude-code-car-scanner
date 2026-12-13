/* Car scanner app: draws the scan's state, which the server sends already made safe to show
   (VIN masked to its last four characters, no device path, no home folder). The page can only
   start the run and answer the guided step; it never sends anything that reaches the car.
   Plain ES2017, no libraries. */
(function () {
  'use strict';

  var RAIL = ['connect', 'listen', 'rev', 'computers', 'selftests', 'live', 'scorecard'];
  var PHASE_SCREEN = { connect: 'connect', rev: 'rev', codes: 'selftests', computers: 'computers', live: 'live', clear: 'scorecard' };
  var NEEDS = 'needs a car profile';
  var S = null;           /* the last state from the server */
  var screen = 'connect';
  var pinned = null;      /* a screen the person picked; kept until the run moves on */
  var lastAuto = null;
  var tileEls = {};
  var dials = {};

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function cap(s) { s = String(s || ''); return s.charAt(0).toUpperCase() + s.slice(1); }
  function el(tag, cls, html) { var e = document.createElement(tag); if (cls) e.className = cls; if (html) e.innerHTML = html; return e; }
  function num(v) {
    var a = Math.abs(v);
    return a >= 1000 ? v.toFixed(0) : (a >= 100 ? v.toFixed(1) : (a >= 1 ? v.toFixed(2).replace(/\.?0+$/, '') : v.toFixed(3).replace(/\.?0+$/, '')));
  }
  function post(path, body) {
    return fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) })
      .then(function (r) { return r.json(); }).catch(function () { return {}; });
  }

  /* ------------------------------------------------------------------ screens */

  function show(name) {
    screen = name;
    var secs = document.querySelectorAll('.screen');
    for (var i = 0; i < secs.length; i++) secs[i].classList.toggle('active', secs[i].getAttribute('data-screen') === name);
    var btns = $('rail').querySelectorAll('button');
    for (var j = 0; j < btns.length; j++) btns[j].classList.toggle('active', btns[j].getAttribute('data-go') === name);
  }

  /* Which screen the run is on: the listen while it listens, the step while it waits, the
     scorecard at the end (or the connect screen, when the plug is the story). */
  function autoScreen() {
    if (!S || !S.started) return 'connect';
    if (S.done) return S.connect.plug && S.connect.plug.plug && !S.phases.codes ? 'connect' : 'scorecard';
    if (S.phase === 'connect') return S.listen.state === 'on' ? 'listen' : 'connect';
    return PHASE_SCREEN[S.phase] || screen;
  }

  function follow() {
    var want = autoScreen();
    if (want !== lastAuto) { lastAuto = want; pinned = null; }
    show(pinned || want);
  }

  function markRail() {
    var done = {
      connect: !!S.phases.connect && S.phases.connect !== 'running',
      listen: S.listen.state === 'end',
      rev: !!S.phases.rev && S.phases.rev !== 'running',
      computers: !!S.phases.computers && S.phases.computers !== 'running',
      selftests: !!S.phases.codes && S.phases.codes !== 'running',
      live: !!S.phases.live && S.phases.live !== 'running',
      scorecard: S.done
    };
    var btns = $('rail').querySelectorAll('button');
    for (var i = 0; i < btns.length; i++) btns[i].classList.toggle('done', !!done[btns[i].getAttribute('data-go')]);
  }

  /* ------------------------------------------------------------------ the rpm dial */

  function arcPt(a, r) { var rad = a * Math.PI / 180; return (100 + r * Math.sin(rad)).toFixed(1) + ' ' + (110 - r * Math.cos(rad)).toFixed(1); }

  function buildDial(host) {
    var ticks = '';
    for (var i = 0; i <= 8; i++) {
      var a = -120 + i * 30;
      var p = arcPt(a, 57).split(' ');
      ticks += '<path class="sv-dim" stroke-width="2" d="M' + arcPt(a, 70) + ' L' + arcPt(a, 80) + '"/>' +
        '<text class="sv-text" font-size="11" text-anchor="middle" dominant-baseline="middle" x="' + p[0] + '" y="' + p[1] + '">' + i + '</text>';
    }
    host.innerHTML = '<div class="inst-title"><span>Engine speed</span><span class="muted">PID 0C</span></div>' +
      '<svg viewBox="0 0 200 150">' +
      '<path class="sv-dim" stroke-width="4" d="M' + arcPt(-120, 80) + ' A80 80 0 1 1 ' + arcPt(120, 80) + '"/>' +
      '<path class="sv-dim" stroke="var(--bad)" stroke-width="4" d="M' + arcPt(75, 80) + ' A80 80 0 0 1 ' + arcPt(120, 80) + '"/>' +
      ticks +
      '<g class="needle"><line x1="100" y1="110" x2="100" y2="38" stroke="var(--accent)" stroke-width="3.5" stroke-linecap="round"/></g>' +
      '<circle cx="100" cy="110" r="7" fill="var(--panel2)" stroke="var(--accent)" stroke-width="2"/>' +
      '<text class="sv-text" x="100" y="146" font-size="10" text-anchor="middle">x1000 rpm</text></svg>' +
      '<div class="inst-read num">--</div>';
    return { needle: host.querySelector('.needle'), read: host.querySelector('.inst-read') };
  }

  function setDial(d, rpm) {
    var v = rpm == null ? 0 : Math.max(0, Math.min(8000, rpm));
    d.needle.style.transform = 'rotate(' + (-120 + v / 1000 * 30).toFixed(1) + 'deg)';
    d.read.textContent = rpm == null ? '--' : Math.round(rpm) + ' rpm';
  }

  function spark(svg, values) {
    if (!values.length) { svg.innerHTML = ''; return; }
    var hi = Math.max(3000, Math.max.apply(null, values) * 1.1);
    var n = Math.max(values.length - 1, 1);
    var pts = values.map(function (v, i) { return (i / n * 300).toFixed(1) + ',' + (58 - v / hi * 54).toFixed(1); }).join(' ');
    svg.innerHTML = '<polyline fill="none" stroke="var(--accent)" stroke-width="2" vector-effect="non-scaling-stroke" points="' + pts + '"/>';
  }

  /* ------------------------------------------------------------------ 1. connect */

  function stat(id, value, note, cls) {
    var box = $(id);
    box.querySelector('[data-v]').textContent = value;
    box.querySelector('[data-n]').textContent = note || ' ';
    box.className = 'stat' + (cls ? ' ' + cls : '');
  }

  function renderConnect() {
    var c = S.connect;
    var plugBox = $('plug-box');
    var p = c.plug || {};
    plugBox.hidden = !p.headline;
    if (p.headline) {
      plugBox.className = 'plug-box' + (p.plug ? ' bad' : ' warn');
      $('plug-head').textContent = (p.plug ? '' : 'No answer: ') + (p.plug ? cap(p.headline) : p.headline) + '.';
      $('plug-detail').textContent = [].concat(p.detail || []).join(' ');
    }
    $('hero').hidden = !!p.headline;
    var started = S.started;
    stat('c-adapter', started ? c.adapter : 'Waiting', started && c.adapter !== 'not connected yet' ? 'named by what it reports' : 'press Start', started && c.adapter !== 'not connected yet' ? 'ok' : '');
    var volts = parseFloat(c.battery);
    stat('c-battery', c.battery || '--', isNaN(volts) ? '' : (volts < 6 ? 'no power at the plug' : (volts < 11.8 ? 'low' : 'good')), isNaN(volts) ? '' : (volts < 11.8 ? 'warn' : 'ok'));
    $('c-battery').querySelector('[data-m]').style.width = isNaN(volts) ? '0' : Math.max(0, Math.min(100, (volts - 10) / 4.5 * 100)).toFixed(0) + '%';
    var bits = /29-bit/.test(c.protocol) ? '29-bit CAN' : '11-bit CAN';
    stat('c-protocol', c.protocol ? bits : '--', c.protocol ? 'asks ' + c.protocol.replace(/ \(.*$/, '') + '; learned from the car' : '', c.protocol ? 'ok' : '');
    stat('c-computers', c.responders ? String(c.responders) : '--', c.engine_reply ? 'engine computer replies from ' + c.engine_reply : '', c.responders ? 'ok' : '');
    var btn = $('start-btn');
    btn.disabled = started;
    btn.textContent = !started ? 'Start the scan' : (S.done ? 'Scan finished' : 'Scanning…');
    $('profile-line').textContent = 'Car profile: ' + (S.profile || 'none (the generic scan: every CAN car)') +
      (S.simulated ? '  ·  simulated car: ' + S.simulated : '');
  }

  /* ------------------------------------------------------------------ 2. listen */

  function renderListen() {
    var b = S.bus || { tiles: [] };
    var L = S.listen;
    $('fps').textContent = Math.round(b.fps || 0);
    $('ids-count').textContent = b.ids || 0;
    $('frames-count').textContent = L.frames != null ? L.frames : (b.total || 0);
    $('known-count').textContent = S.profile ? (L.known != null ? L.known + ' of ' + b.ids : '--') : NEEDS;
    $('listen-bar').style.width = L.state === 'end' ? '100%' : (L.state === 'on' ? '50%' : '0');
    var grid = $('tiles');
    grid.classList.toggle('roomy', (b.tiles || []).length <= 24);
    (b.tiles || []).forEach(function (t) {
      var node = tileEls[t.id];
      if (!node) {
        node = el('div', 'tile', '<div class="tile-top"><span class="tile-id"></span><span class="tile-hz"></span></div><div class="tile-name"></div><div class="bytes"></div>');
        node.querySelector('.tile-id').textContent = t.id;
        var bytes = node.querySelector('.bytes');
        for (var i = 0; i < 8; i++) bytes.appendChild(el('div', 'byte', '<span></span>'));
        tileEls[t.id] = node;
        insertSorted(grid, node, t.id);
      }
      node.querySelector('.tile-hz').textContent = (t.hz >= 10 ? t.hz.toFixed(0) : t.hz.toFixed(1)) + ' /s';
      var nm = node.querySelector('.tile-name');
      nm.textContent = t.name || (S.profile ? 'not in the profile' : 'no profile: unnamed');
      nm.className = 'tile-name' + (t.name ? '' : ' unknown');
      var cells = node.querySelectorAll('.byte');
      for (var k = 0; k < 8; k++) {
        var h = k < t.bytes ? t.heat[k] : undefined;
        cells[k].className = 'byte' + (h === undefined ? ' none' : '');
        cells[k].firstChild.style.opacity = h === undefined ? 0 : (h > 0.002 ? Math.min(1, 0.12 + h * 1.6) : 0).toFixed(2);
      }
      node.classList.toggle('live', L.state === 'on');
    });
    var nothing = !(b.total > 0);
    var empty = $('listen-empty');
    var showEmpty = nothing && L.state !== 'idle';
    empty.hidden = !showEmpty;
    grid.hidden = showEmpty;
    if (showEmpty) {
      var final = L.state === 'end';
      empty.className = 'empty' + (final ? ' final' : '');
      $('empty-title').textContent = final ? 'Nothing heard on this port: the car keeps its own traffic behind a gateway.' : 'Listening for the car’s own messages…';
      $('empty-sub').textContent = final
        ? 'That is normal on many cars. The standard questions still work, so the codes, self-tests and live data do.'
        : 'Silent monitoring: the adapter only listens and never answers the car.';
    }
    var box = $('verdict-box');
    box.hidden = L.state !== 'end';
    if (L.state === 'end') {
      box.className = 'verdict-box ' + (b.total ? 'ok' : '');
      box.textContent = b.total
        ? 'The car’s own traffic reaches this port: ' + b.ids + ' sources.'
        : 'No traffic of its own on this port.';
    }
  }

  function insertSorted(grid, node, id) {
    var kids = grid.children;
    for (var i = 0; i < kids.length; i++) {
      var other = kids[i].querySelector('.tile-id').textContent;
      if (other.length > id.length || (other.length === id.length && other > id)) { grid.insertBefore(node, kids[i]); return; }
    }
    grid.appendChild(node);
  }

  /* ------------------------------------------------------------------ 3. rev */

  function renderRev() {
    var st = S.step || {};
    var rev = S.rev || {};
    var waiting = st.name === 'rev' && st.stage === 'prompt';
    $('g-buttons').hidden = !waiting;
    $('g-hint').hidden = !waiting;
    var text;
    if (waiting) text = st.text;
    else if (st.stage === 'running') text = 'Press the gas pedal briefly, two or three times. Watch the dial.';
    else if (rev.ran || st.stage === 'done') text = 'Done. The car stays parked the whole time.';
    else if (st.stage === 'skipped' || /skipped/.test(rev.note || '')) text = 'Skipped.';
    else if (rev.note) text = cap(rev.note) + '.';
    else text = S.started ? 'Waiting for the connect step to finish.' : 'Press Start on the Connect screen first.';
    $('g-instr').textContent = text;
    var res = $('g-result');
    res.hidden = !rev.ran;
    if (rev.ran) {
      res.className = 'g-result ' + (rev.rose ? 'ok' : '');
      res.innerHTML = rev.peak != null
        ? '<div class="g-result-title"><b class="num">' + esc(rev.peak) + '</b> rpm peak, idle about <b class="num">' + esc(rev.idle) + '</b></div><div class="muted">' + esc(cap(rev.note)) + '.</div>'
        : '<div class="muted">' + esc(cap(rev.note)) + '.</div>';
    }
    setDial(dials.rev, S.rpm.value);
    spark($('rev-spark'), S.rpm.history || []);
  }

  /* ------------------------------------------------------------------ 4. computers */

  function renderComputers() {
    var list = S.computers || [];
    var answered = list.filter(function (c) { return c.present; }).length;
    $('mod-count').textContent = list.length ? answered + ' answered of ' + list.length + ' asked' : 'Not asked yet.';
    var vin = S.selftests.vin_last4;
    $('vin-chip').hidden = !vin;
    $('vin-text').textContent = vin ? 'ends …' + vin : '';
    var needs = $('computers-needs');
    needs.hidden = !!S.profile || !S.phases.computers;
    needs.innerHTML = '<b>Brakes, airbags, steering, body: ' + NEEDS + '.</b> Without one, the scanner asks only the computers that answer the standard OBD broadcast. profiles/README.md says how to add one.';
    $('cards').innerHTML = list.map(function (c) {
      var rows = Object.keys(c.ident || {}).slice(0, 4).map(function (k) {
        return '<dt>' + esc(k) + '</dt><dd>' + esc(c.ident[k]) + '</dd>';
      }).join('');
      var codes = c.codes || [];
      var refused = Object.keys(c.refused || {}).reduce(function (n, k) { return n + c.refused[k]; }, 0);
      return '<div class="card ' + (c.present ? 'answered' : 'silent') + '"><div class="card-top"><div class="card-name">' + esc(cap(c.name)) + '</div>' +
        '<span class="pill ' + (c.present ? 'answered' : '') + '">' + (c.present ? 'answered' : 'no answer') + '</span></div>' +
        '<div class="card-addr">' + esc(c.address) + ' · ' + (c.source === 'profile' ? 'from the car profile' : 'standard OBD') + '</div>' +
        (rows ? '<dl class="kv">' + rows + '</dl>' : '') +
        (c.present ? (codes.length ? '<div class="codes some">Stored codes: ' + esc(codes.map(function (x) { return x[0]; }).join(', ')) + '</div>' : '<div class="codes clean">No stored codes</div>') : '') +
        (refused ? '<div class="card-note">Said no to ' + refused + ' question' + (refused > 1 ? 's' : '') + ' it does not have.</div>' : '') +
        '</div>';
    }).join('');
  }

  /* ------------------------------------------------------------------ 5. self-tests */

  var MID = {};
  (function () {
    var i;
    for (i = 1; i <= 16; i++) MID[i] = 'Oxygen sensor ' + ['B1 S1', 'B1 S2', 'B1 S3', 'B1 S4', 'B2 S1', 'B2 S2', 'B2 S3', 'B2 S4', 'B3 S1', 'B3 S2', 'B3 S3', 'B3 S4', 'B4 S1', 'B4 S2', 'B4 S3', 'B4 S4'][i - 1];
    for (i = 0; i < 4; i++) { MID[0x21 + i] = 'Catalyst bank ' + (i + 1); MID[0x31 + i] = 'EGR bank ' + (i + 1); MID[0x61 + i] = 'Heated catalyst bank ' + (i + 1); MID[0x71 + i] = 'Secondary air ' + (i + 1); MID[0x81 + i] = 'Fuel system bank ' + (i + 1); }
    MID[0x39] = 'Evap leak (cap off)'; MID[0x3A] = 'Evap leak 0.090 in'; MID[0x3B] = 'Evap leak 0.040 in'; MID[0x3C] = 'Evap leak 0.020 in'; MID[0x3D] = 'Purge flow';
    for (i = 1; i <= 16; i++) MID[0x40 + i] = 'O2 sensor heater ' + MID[i].replace('Oxygen sensor ', '');
    MID[0xA1] = 'Misfire, all cylinders';
    for (i = 1; i <= 12; i++) MID[0xA1 + i] = 'Misfire cylinder ' + i;
  })();
  function hex2(n) { return ('0' + Number(n).toString(16).toUpperCase()).slice(-2); }
  function shortUnit(u) {
    return String(u || '').replace('millivolt', 'mV').replace('degree_Celsius', '°C').replace('count', '').replace('percent', '%')
      .replace('kilopascal', 'kPa').replace('volt', 'V').replace('second', 's').replace('milliampere', 'mA').replace('ratio', '').replace('_', ' ');
  }
  function limitBar(t) {
    var lo = t.minimum, hi = t.maximum, v = t.value;
    var open = hi >= 65535 || hi > Math.max(Math.abs(v), Math.abs(lo), 1) * 40;
    var shownHi = open ? Math.max(v * 1.6, lo + Math.max(Math.abs(v), 1), 1) : hi;
    var d0 = Math.min(lo, v), d1 = Math.max(shownHi, v);
    var pad = (d1 - d0) * 0.08 || 1;
    d0 -= pad; d1 += pad;
    var X = function (x) { return (x - d0) / (d1 - d0) * 300; };
    var zoneEnd = open ? 300 : X(hi);
    return '<svg viewBox="0 0 300 22" preserveAspectRatio="none">' +
      '<rect class="lim-track" x="0" y="9" width="300" height="4" rx="2"/>' +
      '<rect class="lim-zone' + (t.passed ? '' : ' bad') + '" x="' + X(lo).toFixed(1) + '" y="5" width="' + Math.max(2, zoneEnd - X(lo)).toFixed(1) + '" height="12" rx="3"/>' +
      '<rect class="lim-mark' + (t.passed ? '' : ' bad') + '" x="' + (X(v) - 1.5).toFixed(1) + '" y="1" width="3" height="20" rx="1.5"/></svg>';
  }

  function renderSelftests() {
    var g = S.selftests;
    var ready = g.readiness || [];
    var milRow = ready.filter(function (r) { return /check-engine/.test(r[0]); })[0];
    var mil = milRow ? milRow[1] : '';
    $('mil').className = 'mil ' + (/on/i.test(mil) && !/off/i.test(mil) ? 'on' : (/off/i.test(mil) ? 'off' : ''));
    $('mil-text').textContent = 'Check-engine light: ' + (mil || (g.ran ? 'not reported' : '--'));
    $('codes-row').innerHTML = ['stored', 'pending', 'permanent'].map(function (k) {
      var list = g[k];
      if (list == null) return '<div class="codebox"><span class="num">' + (g.ran ? '?' : '--') + '</span><small>' + k + ' codes' + (g.ran ? ': not answered' : '') + '</small></div>';
      return '<div class="codebox' + (list.length ? ' bad' : '') + '"><span class="num">' + list.length + '</span><small>' + k + ' codes' + (list.length ? ': ' + esc(list.join(', ')) : '') + '</small></div>';
    }).join('');
    $('readiness').innerHTML = ready.filter(function (r) { return !/check-engine/.test(r[0]); }).map(function (r) {
      var ok = r[1] === 'complete';
      return '<div class="row"><span>' + esc(cap(r[0])) + '</span><span class="tag ' + (ok ? 'pass' : 'wait') + '">' + (ok ? 'complete' : esc(r[1] || 'not yet')) + '</span></div>';
    }).join('') || '<div class="row"><span class="muted">' + (g.ran ? 'Not reported' : 'Not read yet') + '</span></div>';
    var tests = g.tests || [];
    var passed = tests.filter(function (t) { return t.passed; }).length;
    $('tests-count').textContent = tests.length ? '· ' + passed + ' of ' + tests.length + ' passed' : '';
    $('tests').innerHTML = tests.length ? tests.map(function (t) {
      var name = MID[t.mid] || ('Monitor ' + hex2(t.mid));
      return '<div class="test"><div class="test-name">' + esc(name) + '<small>' + hex2(t.mid) + '/' + hex2(t.tid) + '</small></div>' +
        '<div class="lim">' + limitBar(t) + '</div><div class="test-val">' + num(t.value) + ' <small>' + esc(shortUnit(t.unit)) + '</small></div>' +
        '<span class="tag ' + (t.passed ? 'pass' : 'fail') + '">' + (t.passed ? 'pass' : 'fail') + '</span></div>';
    }).join('') : '<div class="row"><span class="muted">' + (g.ran ? 'The engine computer reported no self-test results.' : 'Not read yet.') + '</span></div>';
  }

  /* ------------------------------------------------------------------ 6. live data */

  function renderLive() {
    var L = S.live;
    var rows = L.rows || [];
    $('live-sub').textContent = L.ran ? rows.length + ' standard values the engine computer supports, read once.' : (S.phase === 'live' ? 'Reading…' : 'Not read yet.');
    $('live-std-count').textContent = rows.length ? '· ' + rows.length : '';
    $('live-std').innerHTML = rows.filter(function (r) { return r.value != null; }).slice(0, 12).map(function (r) {
      return '<div class="std"><b>' + esc(num(r.value)) + '<small>' + esc(r.unit) + '</small></b><span>' + esc(cap(r.name)) + '</span></div>';
    }).join('');
    var rpmRow = rows.filter(function (r) { return r.pid === '0C'; })[0];
    setDial(dials.live, rpmRow ? rpmRow.value : S.rpm.value);
    var sw = L.sweep || {};
    var needs = $('live-needs');
    needs.hidden = sw.profile || !L.ran;
    needs.innerHTML = '<b>Manufacturer identifiers: ' + NEEDS + '.</b> The standard values on the left work on every car; the maker’s own identifiers are asked only where a profile names the computers and ranges.';
    var mods = sw.modules || [];
    $('live-budget').textContent = mods.length ? '· read-only, one request at a time' : '';
    $('live-sweep').innerHTML = mods.map(function (m) {
      var frac = m.asked ? Math.min(1, m.answered / Math.max(m.asked, 1) * 20) : 0;
      return '<div class="sw-row"><div class="sw-name">' + esc(cap(m.name)) + '<small>' + esc(m.stopped || '') + '</small></div>' +
        '<div class="sw-bar"><span style="width:' + (frac * 100).toFixed(0) + '%"></span></div>' +
        '<div class="sw-num"><b>' + m.answered + '</b> of ' + m.asked + ' answered</div></div>';
    }).join('');
    var t = sw.tally || {};
    var skipped = (sw.skipped || []).filter(function (s) { return !/no car profile/.test(s); });
    $('live-found').innerHTML = (mods.length ? '<div class="fd-more">Answered: ' + (t.ident || 0) + ' identification blocks, ' + (t.standard || 0) +
      ' standard values under a second address, ' + (t.unknown || 0) + ' of unknown meaning.</div>' : '') +
      skipped.map(function (s) { return '<div class="fd-more">' + esc(cap(s)) + '.</div>'; }).join('');
  }

  /* ------------------------------------------------------------------ 7. scorecard */

  function renderScore() {
    $('score-q').textContent = S.question;
    if (!S.card.length) { $('score-line').textContent = 'Nothing tested yet.'; $('score-rows').innerHTML = ''; return; }
    $('score-line').textContent = (S.done ? 'Result: ' : 'So far: ') + S.headline + ' (of 7)' + (S.simulated ? '  ·  simulated car: every value is invented' : '');
    $('score-rows').innerHTML = S.card.map(function (r) {
      var cls = r.verdict === 'not tested' ? 'untested' : (r.verdict === NEEDS ? 'needs' : r.verdict);
      var word = r.verdict === 'not tested' && !S.done ? 'not yet' : r.verdict;
      return '<div class="sc-row ' + cls + '"><span class="sc-n">' + r.n + '</span><div><div class="sc-title">' + esc(r.title) + '</div>' +
        '<div class="sc-ev">' + esc(r.verdict === 'not tested' && !S.done ? 'Coming up.' : r.evidence) + '</div></div><span class="sc-v">' + esc(word) + '</span></div>';
    }).join('');
  }

  /* ------------------------------------------------------------------ chrome */

  function renderChrome() {
    $('sim-badge').hidden = !S.simulated;
    var b = S.connect.battery;
    $('volt-chip').hidden = !b;
    $('volt-text').textContent = b || '--';
    var last = S.error ? 'Error: ' + S.error : (S.log.length ? S.log[S.log.length - 1] : (S.started ? 'Starting.' : 'Ready. Press Start (or Space).'));
    $('status').textContent = last;
    $('busy-dot').classList.toggle('on', S.started && !S.done);
  }

  function render() {
    if (!S) return;
    renderChrome();
    renderConnect();
    renderListen();
    renderRev();
    renderComputers();
    renderSelftests();
    renderLive();
    renderScore();
    markRail();
    follow();
  }

  /* ------------------------------------------------------------------ input */

  function stepWaiting() { return S && S.step && S.step.name === 'rev' && S.step.stage === 'prompt'; }

  document.addEventListener('keydown', function (e) {
    if (e.key === ' ' || e.key === 'Enter' || e.key === 'Spacebar') {
      e.preventDefault();
      if (stepWaiting()) post('/api/advance', { skip: false });
      else if (S && !S.started) post('/api/start');
    } else if ((e.key === 's' || e.key === 'S') && stepWaiting()) {
      post('/api/advance', { skip: true });
    } else if (/^[1-7]$/.test(e.key)) {
      pinned = RAIL[Number(e.key) - 1]; show(pinned);
    }
  });
  $('rail').addEventListener('click', function (e) {
    var b = e.target.closest ? e.target.closest('button') : null;
    if (b) { pinned = b.getAttribute('data-go'); show(pinned); }
  });
  $('start-btn').addEventListener('click', function () { post('/api/start'); });
  $('g-go').addEventListener('click', function () { post('/api/advance', { skip: false }); });
  $('g-skip').addEventListener('click', function () { post('/api/advance', { skip: true }); });

  /* ?screen=NAME shows one screen, stays there and skips the animations (for screenshots). */
  var params = {};
  location.search.replace(/[?&]([^=&]+)=([^&]*)/g, function (_, k, v) { params[k] = decodeURIComponent(v); });
  if (params.screen && RAIL.indexOf(params.screen) >= 0) {
    var fixed = params.screen;
    document.body.classList.add('still');
    follow = function () { show(fixed); };  // eslint-disable-line no-func-assign
  }

  /* ------------------------------------------------------------------ the state */

  function poll(since) {
    fetch('/api/state?since=' + since, { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (state) {
        $('conn').textContent = '';
        var changed = !S || state.seq !== S.seq;
        S = state;
        if (changed) render();
        poll(S.seq);
      })
      .catch(function () {
        $('conn').textContent = 'reconnecting…';
        setTimeout(function () { poll(S ? S.seq : -1); }, 1000);
      });
  }

  dials.rev = buildDial($('rev-dial'));
  dials.live = buildDial($('live-dial'));
  show('connect');
  poll(-1);
})();
