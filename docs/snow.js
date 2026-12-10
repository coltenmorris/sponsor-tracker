/* Subtle pink "snow": soft flakes and a few tiny cherry petals drifting down the page.
   Drawn on one fixed canvas behind the content. Fewer flakes on small screens, and
   nothing moves for visitors who prefer reduced motion. */
(function () {
  var canvas = document.getElementById('snow');
  if (!canvas || !canvas.getContext) return;
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) { canvas.remove(); return; }
  var ctx = canvas.getContext('2d');
  var dpr = Math.min(window.devicePixelRatio || 1, 2);
  var W = 0, H = 0, flakes = [];
  var COLORS = ['255,214,226', '255,190,208', '255,232,239', '248,170,196'];

  function count() { return Math.round(Math.min(90, Math.max(28, (W * H) / 26000))); }
  function make(anywhere) {
    var petal = Math.random() < 0.22;
    return {
      x: Math.random() * W,
      y: anywhere ? Math.random() * H : -20 - Math.random() * 60,
      r: petal ? 3.2 + Math.random() * 2.6 : 1.1 + Math.random() * 2.4,   // size
      vy: 0.22 + Math.random() * 0.45,                                       // fall speed (px per frame)
      sway: 0.4 + Math.random() * 0.9, phase: Math.random() * Math.PI * 2,
      spin: (Math.random() - 0.5) * 0.02, rot: Math.random() * Math.PI,
      a: 0.28 + Math.random() * 0.38, c: COLORS[(Math.random() * COLORS.length) | 0], petal: petal
    };
  }
  function resize() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    canvas.style.width = W + 'px'; canvas.style.height = H + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    var n = count();
    while (flakes.length < n) flakes.push(make(true));
    flakes.length = n;
  }
  function drawPetal(f) {
    ctx.save(); ctx.translate(f.x, f.y); ctx.rotate(f.rot);
    ctx.beginPath();
    ctx.moveTo(0, f.r);
    ctx.bezierCurveTo(-f.r * 1.1, f.r * 0.2, -f.r * 0.8, -f.r * 1.1, -f.r * 0.15, -f.r * 1.05);
    ctx.lineTo(0, -f.r * 0.8); ctx.lineTo(f.r * 0.15, -f.r * 1.05);
    ctx.bezierCurveTo(f.r * 0.8, -f.r * 1.1, f.r * 1.1, f.r * 0.2, 0, f.r);
    ctx.fillStyle = 'rgba(' + f.c + ',' + f.a + ')';
    ctx.fill(); ctx.restore();
  }
  function drawFlake(f) {
    var g = ctx.createRadialGradient(f.x, f.y, 0, f.x, f.y, f.r * 2.2);
    g.addColorStop(0, 'rgba(' + f.c + ',' + f.a + ')');
    g.addColorStop(1, 'rgba(' + f.c + ',0)');
    ctx.fillStyle = g;
    ctx.beginPath(); ctx.arc(f.x, f.y, f.r * 2.2, 0, Math.PI * 2); ctx.fill();
  }
  var last = 0;
  function frame(t) {
    var dt = last ? Math.min(3, (t - last) / 16.7) : 1; last = t;
    ctx.clearRect(0, 0, W, H);
    for (var i = 0; i < flakes.length; i++) {
      var f = flakes[i];
      f.phase += 0.012 * dt;
      f.y += f.vy * dt;
      f.x += Math.sin(f.phase) * f.sway * 0.35 * dt;
      f.rot += f.spin * dt;
      if (f.y > H + 20 || f.x < -30 || f.x > W + 30) { flakes[i] = make(false); continue; }
      if (f.petal) drawPetal(f); else drawFlake(f);
    }
    requestAnimationFrame(frame);
  }
  window.addEventListener('resize', resize);
  resize();
  requestAnimationFrame(frame);
})();
