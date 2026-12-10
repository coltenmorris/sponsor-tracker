/* Soft-focus bloom background (dark, lilac and blue), rendered with WebGL.
   Falls back to the static CSS gradient on body if WebGL is unavailable, and
   draws a single still frame for visitors who prefer reduced motion. */
(function () {
  var canvas = document.getElementById('bg');
  if (!canvas) return;
  var gl = canvas.getContext('webgl', { antialias: false, premultipliedAlpha: false });
  if (!gl) { canvas.remove(); return; }

  var vert = 'attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}';
  // Near-black with a soft, out-of-focus bloom that drifts slowly, streaked sideways
  // like motion blur (lilac and blue around a pale core).
  var frag = [
    'precision mediump float;',
    'uniform vec2 r;uniform float t;',
    'const vec3 BG=vec3(0.043,0.043,0.051);',
    'const vec3 LIL=vec3(0.62,0.58,0.95);',
    'const vec3 BLU=vec3(0.36,0.52,0.95);',
    'const vec3 PALE=vec3(0.93,0.92,0.98);',
    'float blob(vec2 p, vec2 c, vec2 s){ vec2 d=(p-c)/s; return exp(-dot(d,d)); }',
    'void main(){',
    '  vec2 uv=gl_FragCoord.xy/r; float a=r.x/r.y; vec2 p=vec2(uv.x*a,uv.y);',
    '  float s=t*0.05;',
    // the bloom drifts in a slow loop, centred right of middle
    '  vec2 c=vec2(a*0.62+0.10*sin(s*0.9),0.52+0.07*sin(s*1.3+1.0));',
    // motion-blur streaks: copies of the bloom smeared horizontally
    '  float m=0.0;',
    '  for(int i=-4;i<=4;i++){ float k=float(i)/4.0; m+=blob(p,c+vec2(k*0.16+0.02*sin(s*2.0+k*3.0),k*0.012),vec2(0.17,0.21))*(1.0-abs(k)*0.6); }',
    '  m/=5.2;',
    '  float core=blob(p,c+vec2(0.0,0.01*sin(s*3.0)),vec2(0.16,0.18));',
    '  float halo=blob(p,c+vec2(-0.05,-0.04),vec2(0.42,0.38));',
    '  float far=blob(p,vec2(a*0.12+0.05*sin(s*0.7),0.18+0.04*cos(s)),vec2(0.35,0.28));',
    '  vec3 col=BG;',
    '  col+=BLU*halo*0.12+BLU*far*0.06;',
    '  col+=mix(BLU,LIL,0.5+0.5*sin(s*0.6))*m*0.30;',
    '  col+=PALE*core*0.08+LIL*core*0.06;',
    // keep the left side (where the big title sits) quieter
    '  col*=mix(0.75,1.0,smoothstep(0.0,0.7,uv.x));',
    '  gl_FragColor=vec4(col,1.);',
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
