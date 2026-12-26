/* ===== 20-opening.js ===== */
(function () {
'use strict';
// TraceGuard opening reel. A tall spacer drives progress p (0..1); a fixed stage translates
// #filmStrip with translate3d only. On top: a Three.js glass slab (CSS fallback) and a 2D
// dandelion layer. The bottom transport bar plays the same progress as a 14-second reel.
var U = TG.util;
var root = document.getElementById('tgOpening');
if (!root) { return; }

function $(id) { return document.getElementById(id); }
function each(list, fn) { Array.prototype.forEach.call(list, fn); }

// ------------------------------------------------------------------ constants
var REEL_SECONDS = 14;
var DWELL_A = 0.47, DWELL_B = 0.805;            // Scene 03 pinned window
var DWELL_SEG = (DWELL_B - DWELL_A) / 4;         // one segment per box
var BOX_BLEND = 0.012;                           // half-width of a box hand-over
var CHAPTERS = ['00 Hero', '01 Domains', '02 Signals', '03 Box', '04 Start'];
var CHAPTER_COLORS = ['#C43D2B', '#2563EB', '#D97706', null, '#0D9488'];
var SPEEDS = [1, 1.5, 0.75];
var CAM_FOV = 30, CAM_Z = 6;
var INK = '#141413', IVORY = '#F6F4EE';
var reduced = U.reducedMotion();

// ------------------------------------------------------------------ elements
var film = $('filmStrip'), spacer = $('tgoSpacer'), header = $('tgoHeader');
var progressEl = $('tgoProgress'), seam = $('tgoSeam'), pillar = $('tgoPillar');
var scenes = [0, 1, 2, 3, 4].map(function (i) { return $('tgoScene0' + i); });
var timeEl = $('tgoTime'), timeline = $('tgoTimeline'), fillEl = $('tgoFill'), headWrap = $('tgoHeadWrap');
var chapterEl = $('tgoChapter'), chapterDot = $('tgoChapterDot'), speedBtn = $('tgoSpeed'), topBtn = $('tgoTop');
var playBtns = root.querySelectorAll('[data-tgo-play]'), playLabels = root.querySelectorAll('[data-tgo-playlabel]');
var glCanvas = $('tgoGL'), glassEl = $('tgoGlass'), seedCanvas = $('tgoSeeds');
var specBody = $('tgoSpecBody'), specBar = $('tgoSpecBar');

// ------------------------------------------------------------------ shared state
var S = {
  target: 0, smooth: 0, y: 0, lastP: -1, lastY: -1, force: true,
  vw: 1, vh: 1, max: 1, dpr: 1, mobile: false,
  tops: [0, 0, 0, 0, 0], seamH: 0, pillarW: 0, endY: 0,
  pan: 0, panCur: 0, anchors: [], table: new Float32Array(801),
  halfH: 1, halfW: 1, rf: 1, halfPx: 100,
  mx: 0, my: 0, px: 0, py: 0,
  introAt: performance.now() / 1000, introActive: !reduced,
  dark: null, topOn: null, tc: '', chapter: '', valNow: -1, completedJob: null
};

// ------------------------------------------------------------------ scroll timeline (p -> film y)
// Anchors: [p, y, eased]. Holds keep each scene still for a moment; Scene 03 pans only when it
// is taller than the viewport (the pan is added separately so it can ease in after Open All).
function yBase(p) {
  var a = S.anchors;
  if (!a.length || p <= a[0][0]) { return 0; }
  for (var i = 1; i < a.length; i++) {
    if (p <= a[i][0]) {
      var t = (p - a[i - 1][0]) / (a[i][0] - a[i - 1][0]);
      if (a[i][2]) { t = t * t * (3 - 2 * t); }
      return a[i - 1][1] + (a[i][1] - a[i - 1][1]) * t;
    }
  }
  return a[a.length - 1][1];
}
function panTerm(p, pan) {
  if (p <= DWELL_A) { return 0; }
  if (p <= DWELL_B) { return pan * (p - DWELL_A) / (DWELL_B - DWELL_A); }
  return pan * (1 - (p - DWELL_B) / (1 - DWELL_B));
}
function yAt(p) { return yBase(p) + panTerm(p, S.panCur); }

// Inverse lookup (y -> first p that reaches it), from a table rebuilt on measure.
function pAtY(y) {
  var t = S.table, lo = 0, hi = t.length - 1;
  while (lo < hi) { var mid = (lo + hi) >> 1; if (t[mid] < y - 0.5) { lo = mid + 1; } else { hi = mid; } }
  return lo / (t.length - 1);
}

// ------------------------------------------------------------------ reveals (translate3d + opacity only)
var reveals = [];
function collectReveals() {
  each(root.querySelectorAll('[data-rv-seq]'), function (group) {
    var spec = group.getAttribute('data-rv-seq');
    var intro = spec === 'intro';
    var parts = spec.split(',').map(Number);
    var items = group.querySelectorAll('[data-rv]');
    var n = items.length, win = intro ? 0 : (parts[2] || 0.04);
    each(items, function (el, k) {
      var a = intro ? 0 : (n > 1 ? parts[0] + (parts[1] - parts[0] - win) * k / (n - 1) : parts[0]);
      var out = (el.getAttribute('data-rv-out') || '').split(',').map(Number);
      reveals.push({ el: el, intro: intro, delay: k * 0.06, a: a, b: a + win,
        oa: out.length === 2 ? out[0] : null, ob: out[1], scale: el.getAttribute('data-rv') === 'x', last: -1 });
    });
  });
}
function introT(delay, now) {
  return reduced ? 1 : U.smoothstep(0, 0.9, now - S.introAt - 0.15 - delay);
}
function updateReveals(p, now) {
  var pending = false;
  for (var i = 0; i < reveals.length; i++) {
    var r = reveals[i];
    var t = r.intro ? introT(r.delay, now) : U.smoothstep(r.a, r.b, p);
    if (r.intro && t < 1) { pending = true; }
    if (r.oa !== null) { t *= 1 - U.smoothstep(r.oa, r.ob, p); }
    t = Math.round(t * 1000) / 1000;
    if (t === r.last) { continue; }
    r.last = t;
    r.el.style.opacity = t;
    if (r.scale) { r.el.style.transform = 'scaleX(' + (reduced ? 1 : t) + ')'; }
    else if (!reduced) { r.el.style.transform = t === 1 ? '' : 'translate3d(0,' + ((1 - t) * 0.5).toFixed(3) + 'em,0)'; }
  }
  S.introActive = pending;
}

// ------------------------------------------------------------------ Scene 03 accordion (absolute rows)
var B = {
  wrap: $('tgoBoxes'), end: root.querySelector('.tgo-bend'),
  heads: [], btns: [], drawers: [], plus: [], H: [0, 0, 0, 0], D: [0, 0, 0, 0],
  o: [1, 0, 0, 0], ly: [-1, -1, -1, -1], lo: [-1, -1, -1, -1], open: [null, null, null, null], lend: -1,
  active: -1, closed: -1, openAll: false,
  count: $('tgoBoxCount'), openAllBtn: $('tgoOpenAll')
};
each(B.wrap.querySelectorAll('.tgo-bhead'), function (h, i) {
  h.style.setProperty('--tgo-c', TG.domains[i].color);
  B.heads.push(h);
  B.btns.push(h.querySelector('button'));
  B.plus.push(h.querySelector('.tgo-bplus i'));
  B.drawers.push($('tgoDrawer' + i));
});

function bound(i) { return DWELL_A + i * DWELL_SEG; }
function activeBoxAt(p) { return p < bound(1) ? 0 : (p < bound(2) ? 1 : (p < bound(3) ? 2 : 3)); }
// Box i opens as box i-1 closes; the two blends sum to 1, so the reserved height always fits.
function boxTarget(i, p) {
  var open = i === 0 ? 1 : U.smoothstep(bound(i) - BOX_BLEND, bound(i) + BOX_BLEND, p);
  var close = i === 3 ? 0 : U.smoothstep(bound(i + 1) - BOX_BLEND, bound(i + 1) + BOX_BLEND, p);
  return open * (1 - close);
}

function measureBoxes() {
  var sumH = 0, sumD = 0, maxD = 0;
  for (var i = 0; i < 4; i++) {
    B.H[i] = B.heads[i].offsetHeight;
    B.D[i] = B.drawers[i].offsetHeight;
    sumH += B.H[i]; sumD += B.D[i]; maxD = Math.max(maxD, B.D[i]);
  }
  B.wrap.style.height = (sumH + (B.openAll ? sumD : maxD)) + 'px';
  B.ly = [-1, -1, -1, -1];
  B.lend = -1;
}

function updateAccordionBoxes(p, dt, instant) {
  var active = activeBoxAt(p);
  if (active !== B.active) { B.closed = -1; setActiveBox(active); }
  var y = 0;
  for (var i = 0; i < 4; i++) {
    var tgt = B.openAll ? 1 : (i === B.closed ? 0 : boxTarget(i, p));
    var o = (instant || reduced) ? tgt : U.damp(B.o[i], tgt, 14, dt);
    if (Math.abs(o - tgt) < 0.001) { o = tgt; }
    B.o[i] = o;
    var yr = Math.round(y * 10) / 10, orr = Math.round(o * 1000) / 1000;
    if (B.ly[i] !== yr || B.lo[i] !== orr) {
      B.heads[i].style.transform = 'translate3d(0,' + yr + 'px,0)';
      B.drawers[i].style.transform = 'translate3d(0,' + (yr + B.H[i]) + 'px,0)';
      B.drawers[i].style.clipPath = 'inset(0 0 ' + ((1 - orr) * 100).toFixed(1) + '% 0)';
      B.drawers[i].style.opacity = orr;
      B.plus[i].style.transform = 'rotate(' + (45 * orr).toFixed(1) + 'deg)';
      B.ly[i] = yr; B.lo[i] = orr;
    }
    var isOpen = o > 0.5;
    if (B.open[i] !== isOpen) { B.open[i] = isOpen; B.btns[i].setAttribute('aria-expanded', String(isOpen)); }
    y += B.H[i] + o * B.D[i];
  }
  var ye = Math.round(y * 10) / 10;
  if (ye !== B.lend) { B.end.style.transform = 'translate3d(0,' + ye + 'px,0)'; B.lend = ye; }
}

function pad2(n) { return (n < 10 ? '0' : '') + n; }
function updateBoxCount() {
  B.count.textContent = B.openAll ? 'Boxes 01–04' : 'Box ' + pad2(B.active + 1) + ' / 04';
}
function setActiveBox(i) {
  B.active = i;
  for (var k = 0; k < 4; k++) { B.heads[k].classList.toggle('is-active', k === i); }
  updateBoxCount();
  renderSpec(i, true);
}

// Spec card (Warm Sand), synced to the open box.
var specTimer = 0;
function fillSpec(i) {
  var d = TG.domains[i];
  $('tgoSpecDot').style.background = d.color;
  $('tgoSpecEyebrow').textContent = d.eyebrow;
  $('tgoSpecTitle').textContent = d.name;
  $('tgoSpecDesc').textContent = d.description;
  $('tgoSpecTags').innerHTML = d.stack.map(function (t) { return '<span class="tgo-tag">' + U.esc(t) + '</span>'; }).join('');
  $('tgoSpecCode').textContent = U.json(d.sampleTrace);
  $('tgoSpecOpen').setAttribute('data-domain', d.key);
}
function renderSpec(i, animate) {
  clearTimeout(specTimer);
  if (!animate || reduced) { specBody.classList.remove('is-swapping'); fillSpec(i); return; }
  specBody.classList.add('is-swapping');
  specTimer = setTimeout(function () { fillSpec(B.active); specBody.classList.remove('is-swapping'); }, 170);
}
// Reserve the tallest spec card so a domain switch never changes the scene height.
function measureSpec() {
  specBody.style.minHeight = '';
  var maxH = 0;
  for (var i = 0; i < 4; i++) { fillSpec(i); maxH = Math.max(maxH, specBody.offsetHeight); }
  fillSpec(Math.max(0, B.active));
  specBody.style.minHeight = maxH + 'px';
}

function setOpenAll(on) {
  if (B.openAll === on) { return; }
  B.openAll = on;
  B.closed = -1;
  B.openAllBtn.textContent = on ? 'Resume Scroll' : 'Open All';
  B.openAllBtn.setAttribute('aria-pressed', String(on));
  updateBoxCount();
  if (on) { pauseReel(); }
  measure();
}

function onBoxClick(i, el) {
  if (!B.wrap.contains(el)) { jumpToBox(i); return; }   // footer links
  if (B.openAll) { jumpToBox(i); return; }
  var inDwell = S.target >= DWELL_A - 0.02 && S.target <= DWELL_B;
  if (i === B.active && inDwell) { B.closed = B.closed === i ? -1 : i; return; }  // close / reopen in place
  jumpToBox(i);
}

// ------------------------------------------------------------------ glass slab pose (keyframes per scene)
// x/y in normalised device coords, s = scale, r* = radians, f = visibility.
var KF_DESK = [
  { p: 0.00, x: 0.43, y: 0.36, s: 1.00, rx: 0.16, ry: -0.52, rz: 0.10, f: 1 },
  { p: 0.05, x: 0.43, y: 0.32, s: 1.00, rx: 0.12, ry: -0.34, rz: 0.08, f: 1 },
  { p: 0.17, x: 0.68, y: 0.02, s: 0.84, rx: -0.12, ry: 0.52, rz: -0.08, f: 1 },
  { p: 0.33, x: -0.48, y: 0.02, s: 1.06, rx: 0.20, ry: -0.30, rz: 0.12, f: 1 },
  { p: 0.47, x: -0.64, y: -0.58, s: 0.46, rx: 0.14, ry: 0.62, rz: -0.06, f: 1 },
  { p: 0.805, x: -0.64, y: -0.58, s: 0.46, rx: 0.14, ry: 1.30, rz: -0.06, f: 1 }
];
var KF_MOB = [
  { p: 0.00, x: 0.42, y: 0.50, s: 0.95, rx: 0.16, ry: -0.50, rz: 0.10, f: 1 },
  { p: 0.05, x: 0.42, y: 0.46, s: 0.95, rx: 0.12, ry: -0.34, rz: 0.08, f: 1 },
  { p: 0.17, x: 0.55, y: -0.58, s: 0.78, rx: -0.12, ry: 0.50, rz: -0.08, f: 1 },
  { p: 0.33, x: -0.40, y: 0.50, s: 0.95, rx: 0.20, ry: -0.30, rz: 0.12, f: 1 },
  { p: 0.47, x: 0.72, y: 0.80, s: 0.40, rx: 0.10, ry: 0.62, rz: -0.04, f: 0 },
  { p: 0.805, x: 0.72, y: 0.80, s: 0.40, rx: 0.10, ry: 1.30, rz: -0.04, f: 0 }
];
var POSE_KEYS = ['x', 'y', 's', 'rx', 'ry', 'rz', 'f'];
var pose = { x: 0, y: 0, s: 1, rx: 0, ry: 0, rz: 0, f: 1 };
var seamPose = { x: 0, y: 0, s: 0.4, rx: -0.42, ry: -0.5, rz: 0.06, f: 1 };

function lerpPose(a, b, t) {
  for (var k = 0; k < POSE_KEYS.length; k++) { var key = POSE_KEYS[k]; pose[key] = a[key] + (b[key] - a[key]) * t; }
}
// Scene 04: the slab rests on the ivory/charcoal seam and rides with it.
function poseAt(p) {
  var K = S.mobile ? KF_MOB : KF_DESK, last = K[K.length - 1];
  if (p <= last.p) {
    for (var i = 1; i < K.length; i++) {
      if (p <= K[i].p) { lerpPose(K[i - 1], K[i], U.smoothstep(K[i - 1].p, K[i].p, p)); return pose; }
    }
  }
  seamPose.s = S.mobile ? 0.5 : 0.4;
  seamPose.x = S.mobile ? 0.56 : 0.74;
  var seamY = S.tops[4] + S.seamH - S.y;
  var cy = U.clamp(seamY - S.halfPx * seamPose.s * 0.3, -S.vh, S.vh * 2);
  seamPose.y = 1 - 2 * cy / S.vh;
  lerpPose(last, seamPose, U.smoothstep(DWELL_B, 0.87, p));
  return pose;
}

// ------------------------------------------------------------------ Three.js glass slab
var GL = null;
function webglAvailable() {
  try {
    var c = document.createElement('canvas');
    var ctx = c.getContext('webgl2') || c.getContext('webgl');
    if (!ctx) { return false; }
    var lose = ctx.getExtension('WEBGL_lose_context');
    if (lose) { lose.loseContext(); }
    return true;
  } catch (e) { return false; }
}

// Studio: a dark room lit by bright emissive softboxes, baked into a PMREM environment.
function buildStudio(T) {
  var s = new T.Scene();
  s.add(new T.Mesh(new T.BoxGeometry(24, 24, 24), new T.MeshBasicMaterial({ color: 0x0e0e0d, side: T.BackSide })));
  function panel(w, h, x, y, z, rx, ry, k) {
    var m = new T.Mesh(new T.PlaneGeometry(w, h), new T.MeshBasicMaterial({ side: T.DoubleSide }));
    m.material.color.setScalar(k);
    m.position.set(x, y, z);
    m.rotation.set(rx, ry, 0);
    s.add(m);
  }
  panel(10, 3, 0, 7, 2, Math.PI / 2, 0, 3.2);        // overhead softbox
  panel(1.6, 9, -8, 1, 3, 0, Math.PI / 2, 2.6);       // left strip
  panel(1.2, 9, 8, 0, 2, 0, -Math.PI / 2, 1.6);       // right strip
  panel(0.9, 7, 3.2, 1, 9, 0, Math.PI, 1.4);          // narrow streak behind the camera
  panel(24, 24, 0, -8, 0, -Math.PI / 2, 0, 0.16);     // soft floor bounce
  return s;
}
function disposeScene(s) {
  s.traverse(function (o) { if (o.geometry) { o.geometry.dispose(); } if (o.material) { o.material.dispose(); } });
}

function buildSlabGeometry(T) {
  var w = 0.9, h = 1.12, r = 0.2, x = -w / 2, y = -h / 2, PI = Math.PI;
  var shape = new T.Shape();
  shape.moveTo(x + r, y);
  shape.lineTo(x + w - r, y); shape.absarc(x + w - r, y + r, r, -PI / 2, 0, false);
  shape.lineTo(x + w, y + h - r); shape.absarc(x + w - r, y + h - r, r, 0, PI / 2, false);
  shape.lineTo(x + r, y + h); shape.absarc(x + r, y + h - r, r, PI / 2, PI, false);
  shape.lineTo(x, y + r); shape.absarc(x + r, y + r, r, PI, PI * 1.5, false);
  var geo = new T.ExtrudeGeometry(shape, { depth: 0.05, bevelEnabled: true, bevelThickness: 0.045, bevelSize: 0.05, bevelSegments: 10, curveSegments: 24 });
  geo.center();
  smoothNormals(T, geo);
  return geo;
}
// ExtrudeGeometry is non-indexed with faceted normals; average them by position so bevels shine smoothly.
function smoothNormals(T, geo) {
  var pos = geo.attributes.position, n = pos.count, keys = {}, sums = [], idx = new Int32Array(n);
  var a = new T.Vector3(), b = new T.Vector3(), c = new T.Vector3(), cb = new T.Vector3(), ab = new T.Vector3();
  for (var v = 0; v < n; v += 3) {
    a.fromBufferAttribute(pos, v); b.fromBufferAttribute(pos, v + 1); c.fromBufferAttribute(pos, v + 2);
    cb.subVectors(c, b); ab.subVectors(a, b); cb.cross(ab);
    for (var k = 0; k < 3; k++) {
      var i = v + k;
      var key = Math.round(pos.getX(i) * 1e4) + ',' + Math.round(pos.getY(i) * 1e4) + ',' + Math.round(pos.getZ(i) * 1e4);
      var slot = keys[key];
      if (slot === undefined) { slot = keys[key] = sums.length; sums.push(new T.Vector3()); }
      sums[slot].add(cb);
      idx[i] = slot;
    }
  }
  var normals = geo.attributes.normal;
  for (var j = 0; j < n; j++) {
    var s = sums[idx[j]], len = s.length() || 1;
    normals.setXYZ(j, s.x / len, s.y / len, s.z / len);
  }
  normals.needsUpdate = true;
}

// Fresnel rim: grazing angles pick up a sharp white gleam on the lit side and a thin dark contour
// on the shadow side, so the bevel reads on ivory and on charcoal alike. A soft diagonal sheen
// (two bands in slab space) sweeps across the face as the slab turns.
var RIM_GLSL = [
  'vec3 tgV = normalize( vViewPosition );',
  'float tgEdge = 1.0 - clamp( abs( dot( normal, tgV ) ), 0.0, 1.0 );',
  'float tgLit = smoothstep( -0.2, 0.75, dot( normal, normalize( vec3( -0.45, 0.8, 0.45 ) ) ) );',
  'float tgA = clamp( mix( pow( tgEdge, 6.0 ) * 0.85, pow( tgEdge, 3.2 ), tgLit ) * uRim, 0.0, 1.0 );',
  'vec3 tgRim = mix( vec3( 0.03, 0.03, 0.028 ), vec3( 1.3, 1.27, 1.2 ), tgLit );',
  'outgoingLight = mix( outgoingLight, tgRim, tgA );',
  'float tgD = vTgLocal.x * 0.75 + vTgLocal.y - uSheen;',
  'float tgS = ( smoothstep( 0.2, 0.0, abs( tgD ) ) * 0.22 + smoothstep( 0.045, 0.0, abs( tgD - 0.3 ) ) * 0.3 ) * ( 1.0 - tgEdge ) * uSheenAmt;',
  'outgoingLight += vec3( tgS * 1.4 );',
  'diffuseColor.a = clamp( max( diffuseColor.a, max( tgA, tgS ) ), 0.0, 1.0 );',
  'gl_FragColor = vec4( outgoingLight, diffuseColor.a );'
].join('\n');

function glassMaterial(T, back) {
  var m = new T.MeshPhysicalMaterial({
    color: back ? 0x1c1d1a : 0x111210, metalness: 0, roughness: back ? 0.14 : 0.05,
    clearcoat: back ? 0 : 1, clearcoatRoughness: 0.04, reflectivity: 0.5,
    transmission: back ? 0.93 : 0.86, transparent: true, depthWrite: false,
    side: back ? T.BackSide : T.FrontSide, envMapIntensity: back ? 0.9 : 1.4
  });
  m.userData.uniforms = { uRim: { value: back ? 0.3 : 0.8 }, uSheen: { value: 0 }, uSheenAmt: { value: back ? 0 : 1 } };
  m.onBeforeCompile = function (shader) {
    Object.assign(shader.uniforms, m.userData.uniforms);
    shader.vertexShader = shader.vertexShader
      .replace('void main() {', 'varying vec3 vTgLocal;\nvoid main() {')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvTgLocal = position;');
    shader.fragmentShader = shader.fragmentShader
      .replace('void main() {', 'uniform float uRim;\nuniform float uSheen;\nuniform float uSheenAmt;\nvarying vec3 vTgLocal;\nvoid main() {')
      .replace('gl_FragColor = vec4( outgoingLight, diffuseColor.a );', RIM_GLSL);
  };
  return m;
}

function glowTexture(T) {
  var c = document.createElement('canvas');
  c.width = c.height = 64;
  var g = c.getContext('2d'), grad = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  grad.addColorStop(0, 'rgba(255,250,240,1)');
  grad.addColorStop(0.22, 'rgba(255,246,228,.45)');
  grad.addColorStop(1, 'rgba(255,240,220,0)');
  g.fillStyle = grad;
  g.fillRect(0, 0, 64, 64);
  var tex = new T.CanvasTexture(c);
  tex.encoding = T.sRGBEncoding;
  return tex;
}

function initGL() {
  var T = window.THREE;
  if (!T || !webglAvailable()) { return null; }
  var renderer;
  try {
    renderer = new T.WebGLRenderer({ canvas: glCanvas, alpha: true, antialias: true, powerPreference: 'high-performance' });
  } catch (e) { return null; }
  renderer.setClearColor(0x000000, 0);
  renderer.outputEncoding = T.sRGBEncoding;
  renderer.toneMapping = T.ACESFilmicToneMapping;

  var scene = new T.Scene();
  var camera = new T.PerspectiveCamera(CAM_FOV, 1, 0.1, 40);
  camera.position.set(0, 0, CAM_Z);
  var pmrem = new T.PMREMGenerator(renderer);
  var studio = buildStudio(T);
  scene.environment = pmrem.fromScene(studio, 0.04).texture;
  pmrem.dispose();
  disposeScene(studio);
  var key = new T.DirectionalLight(0xffffff, 1.4);
  key.position.set(-3, 4, 5);
  scene.add(key);

  var group = new T.Group();
  var geo = buildSlabGeometry(T);
  var back = new T.Mesh(geo, glassMaterial(T, true));
  var front = new T.Mesh(geo, glassMaterial(T, false));
  back.renderOrder = 1;
  front.renderOrder = 3;
  // One luminous pearl near the lower centre, inside the glass.
  var pearl = new T.Mesh(new T.SphereGeometry(0.034, 24, 16), new T.MeshBasicMaterial({ color: 0xfffaf0, toneMapped: false }));
  pearl.position.set(0, -0.39, 0);
  var glow = new T.Sprite(new T.SpriteMaterial({ map: glowTexture(T), transparent: true, depthWrite: false, toneMapped: false, opacity: 0.85 }));
  glow.scale.set(0.24, 0.24, 1);
  glow.position.set(0, -0.39, 0.02);
  glow.renderOrder = 2;
  group.add(back, pearl, glow, front);
  scene.add(group);

  U.on(glCanvas, 'webglcontextlost', function (e) { e.preventDefault(); GL = null; useFallback(); });
  return { renderer: renderer, scene: scene, camera: camera, group: group, sheen: front.material.userData.uniforms.uSheen };
}

function useFallback() {
  glCanvas.style.display = 'none';
  glassEl.classList.add('is-on');
  sizeFallback();
}
function sizeFallback() {
  glassEl.style.width = (S.rf / (2 * S.halfW) * S.vw).toFixed(1) + 'px';
  glassEl.style.height = (1.22 * S.rf / (2 * S.halfH) * S.vh).toFixed(1) + 'px';
}

function resizeVisuals() {
  S.dpr = U.dpr();
  var aspect = S.vw / S.vh;
  S.halfH = Math.tan(CAM_FOV / 2 * Math.PI / 180) * CAM_Z;
  S.halfW = S.halfH * aspect;
  S.rf = U.clamp(aspect * 0.95, 0.62, 1);
  S.halfPx = 0.61 * S.rf / S.halfH * S.vh / 2;
  if (GL) {
    GL.renderer.setPixelRatio(S.dpr);
    GL.renderer.setSize(S.vw, S.vh, false);
    GL.camera.aspect = aspect;
    GL.camera.updateProjectionMatrix();
  } else {
    sizeFallback();
  }
  seedCanvas.width = Math.round(S.vw * S.dpr);
  seedCanvas.height = Math.round(S.vh * S.dpr);
}

var lastVis = -1;
function renderSlab(now) {
  var floatY = reduced ? 0 : Math.sin(now * 0.9) * 0.035;
  var wobX = reduced ? 0 : Math.cos(now * 0.7) * 0.03, wobY = reduced ? 0 : Math.sin(now * 0.55) * 0.06;
  var vis = Math.round(pose.f * 100) / 100;
  var el = GL ? glCanvas : glassEl;
  if (vis !== lastVis) { el.style.opacity = vis; lastVis = vis; }
  if (vis < 0.01) { return; }
  if (GL) {
    var g = GL.group;
    g.position.set(pose.x * S.halfW + S.px * 0.05, pose.y * S.halfH + floatY, 0);
    g.rotation.set(pose.rx + wobX - S.py * 0.12, pose.ry + wobY + S.px * 0.2, pose.rz);
    g.scale.setScalar(pose.s * S.rf);
    GL.sheen.value = Math.sin(g.rotation.y * 1.6 + g.rotation.x) * 0.75;
    GL.renderer.render(GL.scene, GL.camera);
  } else {
    var w = S.rf / (2 * S.halfW) * S.vw, h = 1.22 * S.rf / (2 * S.halfH) * S.vh;
    var cx = (pose.x + 1) / 2 * S.vw + S.px * 8, cy = (1 - pose.y) / 2 * S.vh - floatY * 60;
    glassEl.style.transform = 'translate3d(' + (cx - w / 2).toFixed(1) + 'px,' + (cy - h / 2).toFixed(1) + 'px,0) perspective(900px) rotateX(' +
      (pose.rx + wobX - S.py * 0.12).toFixed(3) + 'rad) rotateY(' + (pose.ry * 0.6 + wobY + S.px * 0.2).toFixed(3) + 'rad) rotateZ(' +
      pose.rz.toFixed(3) + 'rad) scale(' + pose.s.toFixed(3) + ')';
  }
}

// ------------------------------------------------------------------ dandelion seeds (2D canvas)
var sctx = seedCanvas.getContext('2d');
var SEEDS = [];
function buildSeeds() {
  var seed = 7;   // fixed PRNG so the composition is the same on every load
  function rnd(a, b) { seed = (seed * 16807) % 2147483647; return a + (seed / 2147483647) * (b - a); }
  var beaconSpots = [[0.12, 0.30], [0.36, 0.20], [0.46, 0.64], [0.20, 0.76]];
  var beaconMob = [[0.14, 0.18], [0.62, 0.12], [0.86, 0.34], [0.30, 0.42]];
  for (var i = 0; i < 56; i++) {
    var beacon = i < 4 ? i : -1;
    SEEDS.push({
      beacon: beacon, color: beacon >= 0 ? TG.domains[beacon].color : null,
      a0: beacon >= 0 ? beacon * Math.PI / 2 + 0.4 : (i / 56) * Math.PI * 2 + rnd(-0.08, 0.08),
      r: beacon >= 0 ? 1.55 : rnd(1.08, 1.9), spin: rnd(0.05, 0.1),
      len: beacon >= 0 ? 24 : rnd(11, 20), fil: beacon >= 0 ? 9 : 5 + (i % 4),
      sx: beacon >= 0 ? beaconSpots[beacon][0] : rnd(0.03, 0.6), sy: beacon >= 0 ? beaconSpots[beacon][1] : rnd(0.14, 0.88),
      mx: beacon >= 0 ? beaconMob[beacon][0] : rnd(0.04, 0.96), my: beacon >= 0 ? beaconMob[beacon][1] : rnd(0.1, 0.56),
      ex: i % 2 ? rnd(0.008, 0.07) : rnd(0.93, 0.992), ey: rnd(0.12, 0.96),
      d0: rnd(0.06, 0.2), ph: rnd(0, 6.283), f1: rnd(0.3, 0.7), f2: rnd(0.25, 0.6),
      x: 0, y: 0, hx: 0, hy: 0
    });
  }
}

function drawSeed(s, rot, k, alpha, col) {
  var d = S.dpr, c = Math.cos(rot) * d, sn = Math.sin(rot) * d;
  sctx.setTransform(c, sn, -sn, c, s.x * d, s.y * d);
  sctx.globalAlpha = alpha;
  sctx.strokeStyle = col;
  sctx.fillStyle = col;
  var L = s.len * k;
  if (k > 0.3) {
    var fl = L * 0.5, n = s.fil;
    sctx.beginPath();
    sctx.moveTo(0, 0);
    sctx.lineTo(0, -L);
    for (var f = 0; f < n; f++) {
      var a = -Math.PI / 2 + (f / (n - 1) - 0.5) * 2.5;
      sctx.moveTo(0, -L);
      sctx.lineTo(Math.cos(a) * fl, -L + Math.sin(a) * fl);
    }
    sctx.stroke();
  }
  sctx.beginPath();
  sctx.arc(0, 0, s.beacon >= 0 ? 2.2 : 1.25, 0, 6.2832);
  if (s.beacon >= 0 && k > 0.3) { sctx.moveTo(2.4, -L); sctx.arc(0, -L, 2.4, 0, 6.2832); }
  sctx.fill();
}

function drawSeeds(p, now) {
  var w = S.vw, h = S.vh, d = S.dpr, t = reduced ? 0 : now;
  sctx.setTransform(1, 0, 0, 1, 0, 0);
  sctx.clearRect(0, 0, seedCanvas.width, seedCanvas.height);
  var cx = (pose.x + 1) / 2 * w, cy = (1 - pose.y) / 2 * h, half = S.halfPx * Math.max(pose.s, 0.5);
  var settle = U.smoothstep(0.43, 0.52, p), fin = U.smoothstep(0.8, 0.9, p);
  var darkTop = S.tops[4] + S.seamH - S.y;
  var k = 1 - 0.85 * Math.max(fin, settle * 0.6), minD = 1;
  sctx.lineWidth = 0.9;
  for (var i = 0; i < SEEDS.length; i++) {
    var s = SEEDS[i], beacon = s.beacon >= 0;
    var dd = U.smoothstep(s.d0, s.d0 + 0.2, p);
    if (beacon) { minD = Math.min(minD, dd); }
    var ang = s.a0 + t * s.spin;
    var ox = cx + Math.cos(ang) * half * s.r * 0.9, oy = cy + Math.sin(ang) * half * s.r;
    var sx = (S.mobile ? s.mx : s.sx) * w + Math.sin(t * s.f1 + s.ph) * 14;
    var sy = (S.mobile ? s.my : s.sy) * h + Math.cos(t * s.f2 + s.ph) * 10;
    var ex = s.ex * w + Math.sin(t * s.f1 * 0.5 + s.ph) * 4, ey = s.ey * h + Math.cos(t * s.f2 * 0.5 + s.ph) * 6;
    var edge = Math.max(settle, fin);   // Scene 03 onwards: drift to the margins
    s.x = U.lerp(U.lerp(ox, sx, dd), ex, edge);
    s.y = U.lerp(U.lerp(oy, sy, dd), ey, edge);
    var rot = U.lerp(ang + Math.PI / 2, -0.25 + Math.sin(t * 0.4 + s.ph) * 0.35, dd);
    var alpha = U.lerp(beacon ? 0.95 : 0.5, beacon ? 0.6 : 0.3, settle);
    alpha = U.lerp(alpha, beacon ? 0.55 : 0.26, fin);
    var dark = s.y > darkTop && s.x > S.pillarW;
    drawSeed(s, rot, k, alpha, s.color || (dark ? IVORY : INK));
    var L = s.len * k;
    s.hx = s.x + Math.sin(rot) * L;
    s.hy = s.y - Math.cos(rot) * L;
  }
  // Dashed telemetry tethers between the four domain beacons while they disperse.
  var ta = minD * (1 - settle) * 0.6;
  if (ta > 0.01) {
    sctx.setTransform(d, 0, 0, d, 0, 0);
    sctx.setLineDash([3, 5]);
    sctx.lineDashOffset = -t * 12;
    sctx.lineWidth = 1;
    for (var j = 0; j < 4; j++) {
      var a = SEEDS[j], b = SEEDS[(j + 1) % 4];
      var grad = sctx.createLinearGradient(a.hx, a.hy, b.hx, b.hy);
      grad.addColorStop(0, a.color);
      grad.addColorStop(1, b.color);
      sctx.globalAlpha = ta;
      sctx.strokeStyle = grad;
      sctx.beginPath();
      sctx.moveTo(a.hx, a.hy);
      sctx.lineTo(b.hx, b.hy);
      sctx.stroke();
      var q = (t * 0.22 + j * 0.25) % 1;
      sctx.globalAlpha = Math.min(1, ta * 1.5);
      sctx.fillStyle = a.color;
      sctx.beginPath();
      sctx.arc(U.lerp(a.hx, b.hx, q), U.lerp(a.hy, b.hy, q), 1.8, 0, 6.2832);
      sctx.fill();
    }
    sctx.setLineDash([]);
  }
  sctx.globalAlpha = 1;
}

// ------------------------------------------------------------------ measurement (load, fonts, resize)
function measure() {
  var keepP = S.target;
  S.vw = document.documentElement.clientWidth || window.innerWidth;
  S.vh = window.innerHeight;
  S.mobile = S.vw < 768;
  root.style.setProperty('--tgo-vh', S.vh + 'px');
  measureSpec();
  measureBoxes();
  for (var i = 0; i < 5; i++) { S.tops[i] = scenes[i].offsetTop; }
  S.seamH = seam.offsetHeight;
  S.pillarW = pillar.getBoundingClientRect().right;
  S.pan = Math.max(0, scenes[3].offsetHeight - S.vh);
  S.endY = Math.max(S.tops[4], film.offsetHeight - S.vh);
  S.anchors = [
    [0, 0, false], [0.05, 0, false], [0.16, S.tops[1], true], [0.22, S.tops[1], false],
    [0.33, S.tops[2], true], [0.37, S.tops[2], false], [DWELL_A, S.tops[3], true],
    [DWELL_B, S.tops[3], false], [1, S.endY, false]
  ];
  // Scroll length: at least 6 viewports, and no segment moves the film more than ~1.6x faster than the wheel.
  var dist = 6 * S.vh, a = S.anchors;
  for (var k = 1; k < a.length; k++) {
    var dy = a[k][1] - a[k - 1][1] + (k === a.length - 1 ? S.pan : 0);
    dist = Math.max(dist, Math.abs(dy) * (a[k][2] ? 1.5 : 1) / (a[k][0] - a[k - 1][0]) / 1.6);
  }
  spacer.style.height = Math.round(S.vh + dist) + 'px';
  S.max = Math.max(1, document.documentElement.scrollHeight - S.vh);
  for (var j = 0; j < S.table.length; j++) {
    var pj = j / (S.table.length - 1);
    S.table[j] = yBase(pj) + panTerm(pj, S.pan);
  }
  resizeVisuals();
  var want = Math.round(keepP * S.max);
  if (Math.abs(window.scrollY - want) > 1) { window.scrollTo(0, want); }
  S.target = keepP;
  S.force = true;
}
var measureTimer = 0;
function scheduleMeasure() { clearTimeout(measureTimer); measureTimer = setTimeout(measure, 60); }

// ------------------------------------------------------------------ per-frame timeline update
function chapterAt(p) { return p < 0.18 ? 0 : (p < 0.35 ? 1 : (p < 0.48 ? 2 : (p < 0.8 ? 3 : 4))); }

function updateTimeline(p, now) {
  var y = yAt(p);
  var changed = S.force || p !== S.lastP || Math.abs(y - S.lastY) > 0.01;
  if (changed) {
    S.force = false;
    S.lastP = p;
    S.lastY = y;
    S.y = y;
    film.style.transform = 'translate3d(0,' + (-y).toFixed(2) + 'px,0)';
    var sx = 'scaleX(' + p.toFixed(4) + ')';
    progressEl.style.transform = sx;
    fillEl.style.transform = sx;
    headWrap.style.transform = 'translate3d(' + (p * 100).toFixed(3) + '%,0,0)';
    specBar.style.transform = 'scaleX(' + Math.max(0.02, U.clamp((p - DWELL_A) / (DWELL_B - DWELL_A), 0, 1)).toFixed(4) + ')';

    var dark = y >= S.tops[4] - 1;
    if (dark !== S.dark) { S.dark = dark; header.classList.toggle('is-dark', dark); }
    var topOn = p > 0.04;
    if (topOn !== S.topOn) { S.topOn = topOn; topBtn.classList.toggle('is-on', topOn); topBtn.tabIndex = topOn ? 0 : -1; }

    var tc = U.fmtTime(p * REEL_SECONDS);
    if (tc !== S.tc) { S.tc = tc; timeEl.textContent = tc; }
    var ch = chapterAt(p), box = activeBoxAt(p);
    var label = ch === 3 ? '03 Box ' + (box + 1) + '/4' : CHAPTERS[ch];
    if (label !== S.chapter) {
      S.chapter = label;
      chapterEl.textContent = label;
      chapterDot.style.background = CHAPTER_COLORS[ch] || TG.domains[box].color;
    }
    var vn = Math.round(S.target * 100);   // the slider reports where the reel is heading
    if (vn !== S.valNow) {
      S.valNow = vn;
      timeline.setAttribute('aria-valuenow', String(vn));
      timeline.setAttribute('aria-valuetext', tc + ', ' + label);
    }
  }
  if (changed || S.introActive) { updateReveals(p, now); }
}

// ------------------------------------------------------------------ reel playback
var reel = { playing: false, speedIdx: 0, p: 0, lastScroll: 0 };
function setPlaying(on) {
  reel.playing = on;
  root.classList.toggle('is-playing', on);
  each(playBtns, function (b) { b.setAttribute('aria-pressed', String(on)); });
  each(playLabels, function (l) { l.textContent = on ? 'Pause Reel' : 'Play Reel'; });
  root.querySelector('.tgo-tplay').setAttribute('aria-label', on ? 'Pause reel' : 'Play reel');
}
function scrollToP(p) {
  reel.lastScroll = Math.round(U.clamp(p, 0, 1) * S.max);
  window.scrollTo(0, reel.lastScroll);
  S.target = U.clamp(p, 0, 1);
}
// The reel advances on wall-clock time (not the clamped dt) so 14 s stays 14 s on slow frames.
function stepReel(elapsed) {
  reel.p = Math.min(1, reel.p + elapsed * SPEEDS[reel.speedIdx] / REEL_SECONDS);
  scrollToP(reel.p);
  if (reel.p >= 1) { setPlaying(false); }
}
function playReel() {
  if (!TG.loop.active()) { return; }
  if (B.openAll) { setOpenAll(false); }
  if (S.target >= 0.999) { cutTo(0); }
  reel.p = S.target;
  reel.lastScroll = Math.round(reel.p * S.max);
  setPlaying(true);
  start();
}
function pauseReel() { if (reel.playing) { setPlaying(false); } }
// Hard cut (no easing through the scenes), used by replay.
function cutTo(p) {
  scrollToP(p);
  S.smooth = S.target;
  S.force = true;
}
function jumpToProgress(p) {
  pauseReel();
  scrollToP(+p || 0);
}
function jumpToBox(i) {
  i = U.clamp(Math.round(+i || 0), 0, 3);
  if (B.openAll) { setOpenAll(false); }
  B.closed = -1;
  jumpToProgress(DWELL_A + (i + 0.5) * DWELL_SEG);
}
function replay() {
  pauseReel();
  if (B.openAll) { setOpenAll(false); }
  cutTo(0);
  S.introAt = performance.now() / 1000;
  S.introActive = !reduced;
  each(reveals, function (r) { r.last = -1; });
  playReel();
}

// ------------------------------------------------------------------ backend bar (Start the Work)
var HEALTH = {
  unknown: { pill: 'Not checked', color: '#9A968C', label: 'Backend not checked yet · ping it or start the work', foot: 'Status not checked' },
  up: { pill: 'Online', color: '#0D9488', label: 'Backend online · ready to start the work', foot: 'All Systems Operational' },
  down: { pill: 'Unreachable', color: '#C43D2B', label: 'Backend unreachable · a simulated dry run is available', foot: 'Backend unreachable' },
  simulated: { pill: 'Simulated', color: '#D97706', label: 'Simulated backend · dry-run mode', foot: 'Simulated backend' },
  none: { pill: 'No backend', color: '#9A968C', label: 'No backend configured for this deployment · simulated dry runs only', foot: 'No backend configured' }
};
function renderStatus() {
  var h = HEALTH[TG.state.health] || HEALTH.unknown;
  var pill = $('tgoHealthPill');
  pill.innerHTML = '<i class="tgo-dot" style="background:' + h.color + '"></i>' + U.esc(h.pill);
  $('tgoStatusPill').innerHTML = '<i class="tgo-dot" style="background:' + h.color + '"></i><span>' + U.esc(h.foot) + '</span>';
  var label = $('workStatusLabel'), dot = $('tgoWorkDot');
  if (S.completedJob) {
    label.textContent = 'Work Completed • ' + S.completedJob;
    dot.style.background = '#0D9488';
  } else {
    label.textContent = h.label;
    dot.style.background = h.color;
  }
}
function renderCurl() { $('workCurlPreview').textContent = TG.api.curl(); }

// ------------------------------------------------------------------ render loop
var rafId = 0, lastNow = 0;
function start() {
  if (rafId || !TG.loop.active()) { return; }
  lastNow = performance.now();
  rafId = requestAnimationFrame(animate);
}
function animate(nowMs) {
  rafId = 0;
  if (!TG.loop.active()) { return; }   // console / export / hidden tab: stop until 'loop:resume'
  var elapsed = Math.min(0.25, Math.max(0, (nowMs - lastNow) / 1000));
  var dt = Math.min(0.05, elapsed);
  var now = nowMs / 1000;
  lastNow = nowMs;
  if (reel.playing) { stepReel(elapsed); }
  S.smooth = reduced ? S.target : U.damp(S.smooth, S.target, 7.5, dt);
  if (Math.abs(S.smooth - S.target) < 0.00002) { S.smooth = S.target; }
  S.panCur = reduced ? S.pan : U.damp(S.panCur, S.pan, 8, dt);
  if (Math.abs(S.panCur - S.pan) < 0.05) { S.panCur = S.pan; }
  if (!reduced) {
    S.px = U.damp(S.px, S.mx, 3.5, dt);
    S.py = U.damp(S.py, S.my, 3.5, dt);
  }
  updateTimeline(S.smooth, now);
  updateAccordionBoxes(S.smooth, dt, false);
  poseAt(S.smooth);
  renderSlab(now);
  drawSeeds(S.smooth, now);
  rafId = requestAnimationFrame(animate);
}

// ------------------------------------------------------------------ events (bound once)
function onScroll() {
  var y = window.scrollY;
  if (reel.playing && Math.abs(y - reel.lastScroll) > 4) { pauseReel(); }   // scrollbar drag etc.
  if (!reel.playing) { S.target = U.clamp(y / S.max, 0, 1); }
}
U.on(window, 'scroll', onScroll);
U.on(window, 'wheel', pauseReel);
U.on(window, 'touchstart', pauseReel);
U.on(document, 'keydown', function (e) {
  var keys = { ArrowUp: 1, ArrowDown: 1, PageUp: 1, PageDown: 1, Home: 1, End: 1, ' ': 1 };
  var tag = (e.target && e.target.tagName) || '';
  if (keys[e.key] && !/INPUT|TEXTAREA|SELECT/.test(tag)) { pauseReel(); }
});
U.on(window, 'pointermove', function (e) {
  if (e.pointerType !== 'mouse') { return; }
  S.mx = (e.clientX / S.vw) * 2 - 1;
  S.my = (e.clientY / S.vh) * 2 - 1;
});
U.on(window, 'resize', scheduleMeasure);
U.on(window, 'load', measure);
if (document.fonts && document.fonts.ready) { document.fonts.ready.then(measure); }
if (window.ResizeObserver) { new ResizeObserver(scheduleMeasure).observe(film); }

U.on(root, 'click', function (e) {
  var t = e.target;
  if (!t || !t.closest) { return; }
  var el = t.closest('[data-tgo-jump]');
  if (el) {
    var j = el.getAttribute('data-tgo-jump');
    jumpToProgress(j === 'flow' ? 0.19 : (j === 'start' ? pAtY(S.tops[4]) : 0));
    return;
  }
  el = t.closest('[data-tgo-box]');
  if (el) { onBoxClick(+el.getAttribute('data-tgo-box'), el); return; }
  if (t.closest('[data-tgo-play]')) { if (reel.playing) { pauseReel(); } else { playReel(); } return; }
  if (t.closest('[data-tgo-replay]')) { replay(); }
});

U.on(B.openAllBtn, 'click', function () { setOpenAll(!B.openAll); });
U.on(speedBtn, 'click', function () {
  reel.speedIdx = (reel.speedIdx + 1) % SPEEDS.length;
  var label = SPEEDS[reel.speedIdx] + 'x';
  speedBtn.textContent = label;
  speedBtn.setAttribute('aria-label', 'Playback speed ' + label);
});
U.on($('tgoCopyCurl'), 'click', function () {
  var ok = U.copy($('workCurlPreview').textContent);
  TG.toast(ok ? 'cURL request copied' : 'Copy failed: select the text manually', ok ? 'ok' : 'err');
});
U.on($('tgoPing'), 'click', function () {
  var btn = $('tgoPing');
  btn.disabled = true;
  btn.textContent = 'Pinging…';
  TG.api.ping().then(function (r) {
    btn.disabled = false;
    btn.textContent = 'Ping health';
    TG.toast(r.ok ? 'Backend healthy · ' + r.ms + ' ms' : 'Health check failed: ' + r.error, r.ok ? 'ok' : 'warn');
  });
});

// Timeline scrubbing: pointer drag and keyboard.
var scrub = { on: false, left: 0, width: 1 };
function seekFromX(x) { jumpToProgress(U.clamp((x - scrub.left) / scrub.width, 0, 1)); }
U.on(timeline, 'pointerdown', function (e) {
  var r = timeline.getBoundingClientRect();
  scrub.on = true;
  scrub.left = r.left;
  scrub.width = r.width || 1;
  try { timeline.setPointerCapture(e.pointerId); } catch (err) { /* capture is optional */ }
  seekFromX(e.clientX);
});
U.on(timeline, 'pointermove', function (e) { if (scrub.on) { seekFromX(e.clientX); } });
function endScrub() { scrub.on = false; }
U.on(timeline, 'pointerup', endScrub);
U.on(timeline, 'pointercancel', endScrub);
U.on(timeline, 'keydown', function (e) {
  var step = e.shiftKey ? 0.05 : 0.01, p = S.target, next = null;
  if (e.key === 'ArrowRight' || e.key === 'ArrowUp') { next = p + step; }
  else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') { next = p - step; }
  else if (e.key === 'PageUp') { next = p + 0.1; }
  else if (e.key === 'PageDown') { next = p - 0.1; }
  else if (e.key === 'Home') { next = 0; }
  else if (e.key === 'End') { next = 1; }
  if (next === null) { return; }
  e.preventDefault();
  e.stopPropagation();
  jumpToProgress(U.clamp(next, 0, 1));
});

// Keyboard focus inside the film strip brings the focused control into view.
U.on(film, 'focusin', function (e) {
  var el = e.target;
  var top = el.getBoundingClientRect().top - film.getBoundingClientRect().top;
  if (top >= S.y + 72 && top <= S.y + S.vh - 96) { return; }
  if (B.wrap.contains(el) && el.hasAttribute('data-tgo-box')) { jumpToBox(+el.getAttribute('data-tgo-box')); return; }
  jumpToProgress(pAtY(top - S.vh * 0.3));
});

TG.bus.on('loop:suspend', pauseReel);
TG.bus.on('loop:resume', function () { scheduleMeasure(); S.force = true; start(); });
TG.bus.on('modal:open', pauseReel);
TG.bus.on('state:changed', function () { renderCurl(); renderStatus(); });
TG.bus.on('health:changed', renderStatus);
TG.bus.on('work:completed', function (job) {
  S.completedJob = (job && (job.id || job.job_id)) || 'job';
  renderStatus();
});

// ------------------------------------------------------------------ public API + boot
TG.opening = {
  jumpToProgress: function (p) { jumpToProgress(U.clamp(+p || 0, 0, 1)); },
  jumpToBox: jumpToBox,
  replay: replay,
  playReel: playReel,
  pauseReel: pauseReel
};

if ('scrollRestoration' in history) { history.scrollRestoration = 'manual'; }
collectReveals();
buildSeeds();
GL = initGL();
if (!GL) { useFallback(); }
renderCurl();
renderStatus();
measure();
window.scrollTo(0, 0);
S.target = S.smooth = 0;
updateTimeline(0, performance.now() / 1000);
updateAccordionBoxes(0, 0, true);
start();
})();
