/* Slow flowing gradient wave background (blue / purple), rendered with WebGL.
   Falls back to the static CSS gradient on body if WebGL is unavailable, and
   draws a single still frame for visitors who prefer reduced motion. */
(function () {
  var canvas = document.getElementById('bg');
  if (!canvas) return;
  var gl = canvas.getContext('webgl', { antialias: false, premultipliedAlpha: false });
  if (!gl) { canvas.remove(); return; }

  var vert = 'attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}';
  var frag = [
    'precision mediump float;',
    'uniform vec2 r;uniform float t;',
    // palette
    'const vec3 INK=vec3(0.055,0.047,0.200);',   // deep indigo
    'const vec3 ROY=vec3(0.165,0.247,0.878);',   // royal blue
    'const vec3 SKY=vec3(0.137,0.600,0.910);',   // sky blue
    'const vec3 AQU=vec3(0.200,0.860,0.850);',   // aqua hint
    'const vec3 VIO=vec3(0.420,0.290,0.940);',   // violet
    'const vec3 LAV=vec3(0.860,0.840,0.985);',   // lavender light
    'void main(){',
    '  vec2 uv=gl_FragCoord.xy/r; vec2 p=uv*vec2(r.x/r.y,1.);',
    '  float s=t*0.06;',
    // soft domain warp so the waves drift and fold slowly
    '  vec2 q=vec2(sin(p.y*1.6+s*1.3)+sin(p.x*0.8-s*0.9), cos(p.x*1.2-s*0.7)+sin(p.y*1.3+s*0.5));',
    '  float w=uv.y+0.24*sin(p.x*1.8+s*1.6+q.x*0.9)+0.08*q.y;',
    '  float w2=uv.y+0.18*sin(p.x*1.3-s*1.1+q.y*1.1+1.7);',
    '  vec3 c=mix(INK,ROY,smoothstep(-0.20,0.42,w));',
    '  c=mix(c,SKY,smoothstep(0.22,0.52,w2)*smoothstep(0.80,0.40,w)*0.70);',
    '  c=mix(c,AQU,smoothstep(0.30,0.55,w2)*smoothstep(0.75,0.45,w2)*smoothstep(0.85,0.15,uv.x)*0.35);',
    '  c=mix(c,VIO,smoothstep(0.48,0.88,w+0.15*q.x));',
    '  c=mix(c,vec3(0.30,0.16,0.80),smoothstep(0.75,1.25,w+0.2*q.y)*0.75);',
    '  c=mix(c,INK,smoothstep(0.30,-0.25,w)*0.55);',
    // glowing lavender ribbon along the main wave, plus a fainter second one
    '  float rib=exp(-pow((w-0.50)*4.2,2.));',
    '  float rib2=exp(-pow((w2-0.80)*6.0,2.));',
    '  c=mix(c,LAV,rib*0.55+rib2*0.18);',
    '  gl_FragColor=vec4(c,1.);',
    '}'
  ].join('\n');

  function sh(type, src) {
    var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null;
  }
  var vs = sh(gl.VERTEX_SHADER, vert), fs = sh(gl.FRAGMENT_SHADER, frag);
  if (!vs || !fs) { canvas.remove(); return; }
  var prog = gl.createProgram();
  gl.attachShader(prog, vs); gl.attachShader(prog, fs); gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) { canvas.remove(); return; }
  gl.useProgram(prog);

  var buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  var loc = gl.getAttribLocation(prog, 'p');
  gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  var uR = gl.getUniformLocation(prog, 'r'), uT = gl.getUniformLocation(prog, 't');

  // Soft gradients look identical at half resolution and cost a quarter as much.
  var SCALE = 0.5;
  function resize() {
    canvas.width = Math.max(1, Math.round(window.innerWidth * SCALE));
    canvas.height = Math.max(1, Math.round(window.innerHeight * SCALE));
    gl.viewport(0, 0, canvas.width, canvas.height);
  }
  window.addEventListener('resize', resize); resize();

  var still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var start = performance.now() - 40000; // start mid-flow, not at a symmetric frame
  function frame(now) {
    gl.uniform2f(uR, canvas.width, canvas.height);
    gl.uniform1f(uT, (now - start) / 1000);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (!still) requestAnimationFrame(frame);
  }
  canvas.classList.add('on');
  requestAnimationFrame(frame);
})();
