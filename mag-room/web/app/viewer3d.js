// A small WebGL2 viewer for the 3D results in the chat: an orbit camera with
// inertia, pinch or wheel zoom and two-finger pan in fullscreen, double tap
// to reset. No library. It shows the model of photo-to-3D (one mesh, one
// base-colour texture) or any other GLB, standing still.
'use strict';
(function () {
  const { MAG } = window;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  async function load(url, signal) {
    const res = await fetch(url, { credentials: 'same-origin', signal });
    if (!res.ok) throw new Error('Modell nicht ladbar (' + res.status + ')');
    const buffer = await res.arrayBuffer(), view = new DataView(buffer);
    if (view.getUint32(0, true) !== 0x46546c67) throw new Error('Keine GLB-Datei');
    let offset = 12, json, bin;
    while (offset + 8 <= buffer.byteLength) {
      const size = view.getUint32(offset, true), type = view.getUint32(offset + 4, true);
      offset += 8;
      if (type === 0x4e4f534a) json = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, offset, size)));
      if (type === 0x004e4942) bin = new Uint8Array(buffer, offset, size);
      offset += size;
    }
    if (!json || !bin) throw new Error('Geometrie fehlt');
    const types = { 5120: [Int8Array, 'getInt8'], 5121: [Uint8Array, 'getUint8'], 5122: [Int16Array, 'getInt16'], 5123: [Uint16Array, 'getUint16'], 5125: [Uint32Array, 'getUint32'], 5126: [Float32Array, 'getFloat32'] };
    const accessor = (id) => {
      const a = json.accessors[id], b = json.bufferViews[a.bufferView];
      const width = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4, MAT4: 16 }[a.type];
      const [Type, read] = types[a.componentType];
      const start = (b.byteOffset || 0) + (a.byteOffset || 0), stride = b.byteStride || width * Type.BYTES_PER_ELEMENT;
      const out = new Type(a.count * width), dv = new DataView(bin.buffer, bin.byteOffset, bin.byteLength);
      for (let i = 0; i < a.count; i++)
        for (let j = 0; j < width; j++) out[i * width + j] = dv[read](start + i * stride + j * Type.BYTES_PER_ELEMENT, true);
      return { data: out, width, type: a.componentType };
    };
    const pictures = new Map(); // image index -> bitmap, decoded once
    const picture = (index) => {
      const def = json.images?.[index];
      if (!def || def.bufferView === undefined) return null;
      if (!pictures.has(index)) {
        const bv = json.bufferViews[def.bufferView], start = bv.byteOffset || 0;
        pictures.set(index, createImageBitmap(new Blob([bin.slice(start, start + bv.byteLength)], { type: def.mimeType || 'image/png' })));
      }
      return pictures.get(index);
    };

    // If the canvas disappears during asynchronous bitmap decoding, close
    // every bitmap that this load produced, including ones still in flight.
    const closePictures = () => { for (const bitmap of pictures.values()) bitmap.then(b => b?.close(), () => {}); };
    try {
    // The nodes of the scene, parents before their children.
    const nodes = (json.nodes || []).map((n) => ({ t: n.translation || [0, 0, 0], r: n.rotation || [0, 0, 0, 1], s: n.scale || [1, 1, 1],
      fixed: n.matrix ? new Float32Array(n.matrix) : null, parent: -1, kids: n.children || [], mesh: n.mesh, skin: n.skin }));
    nodes.forEach((n, i) => n.kids.forEach((k) => { if (nodes[k]) nodes[k].parent = i; }));
    const order = [];
    const visit = (i) => { if (nodes[i] && !order.includes(i)) { order.push(i); nodes[i].kids.forEach(visit); } };
    (json.scenes?.[json.scene ?? 0]?.nodes ?? nodes.map((n, i) => i).filter((i) => nodes[i].parent < 0)).forEach(visit);

    for (const index of order) {
      const node = nodes[index], local = node.fixed || place(node.t, node.r, node.s);
      node.world = node.parent >= 0 ? mul(nodes[node.parent].world, local) : local;
    }
    const draws = [];
    for (const index of order)
      for (const prim of json.meshes?.[nodes[index].mesh]?.primitives || []) {
        if ((prim.mode !== undefined && prim.mode !== 4) || prim.attributes?.POSITION === undefined) continue;
        const pos = accessor(prim.attributes.POSITION).data;
        const col = prim.attributes.COLOR_0 !== undefined ? accessor(prim.attributes.COLOR_0) : null;
        const colors = new Float32Array(pos.length).fill(1);
        if (col) {
          const full = col.type === 5121 ? 255 : col.type === 5123 ? 65535 : 1;
          for (let i = 0; i < pos.length / 3; i++)
            for (let j = 0; j < 3; j++) colors[i * 3 + j] = col.data[i * col.width + j] / full;
        }
        const uv = prim.attributes.TEXCOORD_0 !== undefined ? accessor(prim.attributes.TEXCOORD_0).data : null;
        let indices = prim.indices !== undefined ? accessor(prim.indices).data : null;
        if (indices instanceof Uint8Array) indices = new Uint16Array(indices);
        const pbr = json.materials?.[prim.material ?? 0]?.pbrMetallicRoughness || {};
        const tex = pbr.baseColorTexture?.index;
        const image = uv && tex !== undefined ? await picture(json.textures?.[tex]?.source) : null;
        // A plain colour of the material; bare geometry is grey.
        const tint = pbr.baseColorFactor ? pbr.baseColorFactor.slice(0, 3).map((v) => Math.pow(clamp(v, 0, 1), 1 / 2.2)) : image || col ? [1, 1, 1] : [0.76, 0.76, 0.76];
        const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
        for (let i = 0; i < pos.length; i += 3)
          for (let k = 0; k < 3; k++) { min[k] = Math.min(min[k], pos[i + k]); max[k] = Math.max(max[k], pos[i + k]); }
        // A mesh on a skeleton stands as it was modelled; its node does not move it.
        draws.push({ world: nodes[index].skin === undefined ? nodes[index].world : identity, pos, colors, uv, indices, image, tint, min, max });
      }
    if (!draws.length) throw new Error('Geometrie fehlt');

    if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
    return { draws, closePictures };
    } catch (err) { closePictures(); throw err; }
  }

  // 4x4 matrices, column-major like WebGL.
  const mul = (a, b) => {
    const o = new Float32Array(16);
    for (let c = 0; c < 4; c++)
      for (let r = 0; r < 4; r++) o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    return o;
  };
  const place = (t, q, s) => {
    const [x, y, z, w] = q, xx = x * x, yy = y * y, zz = z * z, xy = x * y, xz = x * z, yz = y * z, wx = w * x, wy = w * y, wz = w * z;
    return new Float32Array([
      (1 - 2 * (yy + zz)) * s[0], 2 * (xy + wz) * s[0], 2 * (xz - wy) * s[0], 0,
      2 * (xy - wz) * s[1], (1 - 2 * (xx + zz)) * s[1], 2 * (yz + wx) * s[1], 0,
      2 * (xz + wy) * s[2], 2 * (yz - wx) * s[2], (1 - 2 * (xx + yy)) * s[2], 0,
      t[0], t[1], t[2], 1]);
  };
  const identity = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);

  // Orbit camera around the model: a real perspective, turning with inertia.
  // It turns slowly until the first touch. In the timeline a finger turns
  // sideways and the page still scrolls; fullscreen gives every axis, pinch
  // zoom and two-finger pan.
  function start(canvas, scene, record) {
    const gl = canvas.getContext('webgl2', { antialias: true, alpha: true });
    if (!gl) throw new Error('WebGL2 fehlt auf diesem Gerät');
    // Own every GPU resource from its creation, including partial shader/
    // upload failures. On ordinary disposal explicitly lose the context.
    const shaders = [], buffers = [], vaos = [], textures = new Map(), cleanup = [];
    let disposed = false, program = null;
    const dispose = (force = true) => {
      if (disposed) return;
      disposed = true;
      for (const fn of cleanup.splice(0).reverse()) fn();
      delete canvas._viewer;
      for (const vao of vaos) gl.deleteVertexArray(vao);
      for (const buffer of buffers) gl.deleteBuffer(buffer);
      for (const tex of textures.values()) gl.deleteTexture(tex);
      if (program) gl.deleteProgram(program);
      for (const shader of shaders) gl.deleteShader(shader);
      textures.clear();
      if (force) gl.getExtension('WEBGL_lose_context')?.loseContext();
    };
    record.release = dispose;
    const compile = (type, code) => {
      const shader = gl.createShader(type); shaders.push(shader);
      gl.shaderSource(shader, code); gl.compileShader(shader); return shader;
    };
    const buffer = () => { const made = gl.createBuffer(); buffers.push(made); return made; };
    program = gl.createProgram();
    gl.attachShader(program, compile(gl.VERTEX_SHADER,
      '#version 300 es\nin vec3 p;in vec3 c;in vec2 t;out vec3 vc;out vec2 vt;out vec3 vp;uniform mat4 wm;uniform mat4 vm;uniform mat4 pr;' +
      'void main(){vc=c;vt=t;vec4 e=vm*wm*vec4(p,1.);vp=e.xyz;gl_Position=pr*e;}'));
    // Unlit (the texture is baked colour); a little facing-ratio shade gives the shape depth.
    gl.attachShader(program, compile(gl.FRAGMENT_SHADER,
      '#version 300 es\nprecision highp float;in vec3 vc;in vec2 vt;in vec3 vp;uniform bool useTex;uniform sampler2D base;uniform vec3 tint;out vec4 o;' +
      'void main(){vec3 n=normalize(cross(dFdx(vp),dFdy(vp)));vec3 col=(useTex?texture(base,vt).rgb:vc)*tint;' +
      'o=vec4(col*(0.84+0.16*abs(n.z)),1.);}'));
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error('Shader');
    gl.useProgram(program);
    const uniform = (name) => gl.getUniformLocation(program, name);
    const uWm = uniform('wm'), uVm = uniform('vm'), uPr = uniform('pr'), uTex = uniform('useTex'), uTint = uniform('tint');
    gl.uniform1i(uniform('base'), 0);
    const texture = (image) => {
      if (textures.has(image)) return textures.get(image);
      const made = gl.createTexture();
      textures.set(image, made);
      gl.bindTexture(gl.TEXTURE_2D, made);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.generateMipmap(gl.TEXTURE_2D);
      return made;
    };
    const items = scene.draws.map((mesh) => {
      const vao = gl.createVertexArray();
      vaos.push(vao);
      gl.bindVertexArray(vao);
      const attribute = (name, values, size) => {
        const loc = gl.getAttribLocation(program, name);
        if (loc < 0) return;
        gl.bindBuffer(gl.ARRAY_BUFFER, buffer());
        gl.bufferData(gl.ARRAY_BUFFER, values, gl.STATIC_DRAW);
        gl.enableVertexAttribArray(loc);
        gl.vertexAttribPointer(loc, size, gl.FLOAT, false, 0, 0);
      };
      attribute('p', mesh.pos, 3);
      attribute('c', mesh.colors, 3);
      attribute('t', mesh.uv || new Float32Array((mesh.pos.length / 3) * 2), 2);
      let count = mesh.pos.length / 3;
      if (mesh.indices) {
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, buffer());
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, mesh.indices, gl.STATIC_DRAW);
        count = mesh.indices.length;
      }
      return { vao, count, mesh, texture: mesh.uv && mesh.image ? texture(mesh.image) : null };
    });
    gl.bindVertexArray(null);

    // The box around everything; the camera looks at its middle.
    const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    for (const { mesh: { min, max, world: m } } of items)
      for (let corner = 0; corner < 8; corner++) {
        const x = corner & 1 ? max[0] : min[0], y = corner & 2 ? max[1] : min[1], z = corner & 4 ? max[2] : min[2];
        for (let k = 0; k < 3; k++) {
          const v = m[k] * x + m[4 + k] * y + m[8 + k] * z + m[12 + k];
          lo[k] = Math.min(lo[k], v);
          hi[k] = Math.max(hi[k], v);
        }
      }
    const size = hi.map((v, i) => v - lo[i]), center = lo.map((v, i) => (v + hi[i]) / 2);
    const unit = 2 / Math.max(...size, 1e-5), radius = Math.max(0.5, (Math.hypot(...size) / 2) * unit);
    const home = { yaw: 0.6, pitch: 0.22, zoom: 1, panX: 0, panY: 0 };
    const cam = { ...home };
    const turn = 0.35; // rad/s until the first touch
    let spin = turn;
    let velYaw = 0, velPitch = 0, visible = true, frame = 0, last = 0, lost = false;
    const stage = () => canvas.closest('.stage');
    const free = () => !!stage()?.classList.contains('fs');

    function draw() {
      if (disposed || lost || !canvas.isConnected) return;
      const rect = canvas.getBoundingClientRect(), dpr = Math.min(2, window.devicePixelRatio || 1);
      const w = clamp(Math.round((rect.width || 600) * dpr), 1, 2600), h = clamp(Math.round((rect.height || 400) * dpr), 1, 2600);
      if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
      gl.viewport(0, 0, w, h);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      const aspect = w / h, f = 1 / Math.tan((34 * Math.PI) / 360);
      const cy = Math.cos(cam.yaw), sy = Math.sin(cam.yaw), cx = Math.cos(cam.pitch), sx = Math.sin(cam.pitch);
      // Far enough to hold it at any angle, also in a narrow portrait frame.
      const fit = (1.06 * radius) / Math.sin(Math.atan(Math.min(1, aspect) / f));
      const dist = cam.zoom * fit, near = Math.max(0.03, dist - 2.5 * radius), far = dist + 2.5 * radius;
      const model = new Float32Array([unit, 0, 0, 0, 0, unit, 0, 0, 0, 0, unit, 0, -center[0] * unit, -center[1] * unit, -center[2] * unit, 1]);
      const ry = new Float32Array([cy, 0, -sy, 0, 0, 1, 0, 0, sy, 0, cy, 0, 0, 0, 0, 1]);
      const rx = new Float32Array([1, 0, 0, 0, 0, cx, sx, 0, 0, -sx, cx, 0, 0, 0, 0, 1]);
      const move = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, cam.panX, cam.panY, -dist, 1]);
      gl.uniformMatrix4fv(uVm, false, mul(move, mul(rx, mul(ry, model))));
      gl.uniformMatrix4fv(uPr, false, new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, (2 * far * near) / (near - far), 0]));
      for (const item of items) {
        gl.uniformMatrix4fv(uWm, false, item.mesh.world);
        gl.uniform1i(uTex, item.texture ? 1 : 0);
        gl.uniform3fv(uTint, item.mesh.tint);
        if (item.texture) { gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, item.texture); }
        gl.bindVertexArray(item.vao);
        if (item.mesh.indices) gl.drawElements(gl.TRIANGLES, item.count, item.mesh.indices instanceof Uint32Array ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT, 0);
        else gl.drawArrays(gl.TRIANGLES, 0, item.count);
      }
    }
    // Draws while something moves; otherwise the viewer is idle.
    function tick(now) {
      frame = 0;
      if (disposed || lost || !canvas.isConnected) return;
      const dt = Math.min(0.05, last ? (now - last) / 1000 : 0.016);
      last = now;
      const held = pointers.size > 0;
      if (!held) {
        cam.yaw += (spin + velYaw) * dt;
        cam.pitch = clamp(cam.pitch + velPitch * dt, -1.45, 1.45);
        const drag = Math.pow(0.04, dt); // inertia fades within about a second
        velYaw *= drag;
        velPitch *= drag;
        if (Math.abs(velYaw) < 0.01) velYaw = 0;
        if (Math.abs(velPitch) < 0.01) velPitch = 0;
      }
      draw();
      if (visible && (held || spin || velYaw || velPitch)) wake();
      else last = 0;
    }
    function wake() { if (!disposed && !frame && !lost && canvas.isConnected) frame = requestAnimationFrame(tick); }
    const reset = () => { Object.assign(cam, home); velYaw = velPitch = 0; spin = turn; wake(); };

    const pointers = new Map();
    let previous = null, lastTap = 0, lastPos = null, moved = 0, scrollGesture = false;
    const gesture = () => {
      const v = [...pointers.values()];
      if (v.length === 1) return { n: 1, x: v[0].x, y: v[0].y, t: performance.now() };
      if (v.length >= 2) return { n: 2, x: (v[0].x + v[1].x) / 2, y: (v[0].y + v[1].y) / 2, d: Math.max(1, Math.hypot(v[0].x - v[1].x, v[0].y - v[1].y)), t: performance.now() };
      return null;
    };
    canvas.onpointerdown = (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      try { canvas.setPointerCapture(e.pointerId); } catch {}
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      previous = gesture();
      spin = velYaw = velPitch = 0;
      moved = 0;
      if (pointers.size === 1) scrollGesture = false;
      stage()?.classList.add('touched');
      wake();
    };
    canvas.onpointermove = (e) => {
      if (!pointers.has(e.pointerId)) return;
      const before = previous;
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      const now = gesture();
      if (before?.n === 1 && now?.n === 1) {
        const dt = Math.max(0.004, (now.t - before.t) / 1000), dx = (now.x - before.x) * 0.0085, dy = (now.y - before.y) * 0.0085;
        // touch-action:none is scoped only to this canvas. A vertical
        // single-finger gesture scrolls the containing chat/file sheet; a
        // horizontal gesture or mouse drag orbits, two fingers pinch/zoom.
        const deltaX = now.x - before.x, deltaY = now.y - before.y;
        if (e.pointerType === 'touch' && !free() &&
            (scrollGesture || Math.abs(deltaY) > Math.abs(deltaX) * 1.3)) {
          scrollGesture = true;
          const scrolling = canvas.closest('.sheet .content') ||
            canvas.closest('#scroll') || document.scrollingElement;
          if (scrolling) scrolling.scrollTop -= deltaY;
          velYaw = velPitch = 0;
        } else {
          cam.yaw += dx;
          velYaw = dx / dt;
          const tilt = free() || e.pointerType === 'mouse';
          if (tilt) { cam.pitch = clamp(cam.pitch + dy, -1.45, 1.45); velPitch = dy / dt; }
        }
        moved += Math.abs(now.x - before.x) + Math.abs(now.y - before.y);
      } else if (before?.n === 2 && now?.n === 2) {
        cam.zoom = clamp((cam.zoom * before.d) / now.d, 0.25, 4);
        const rect = canvas.getBoundingClientRect();
        cam.panX = clamp(cam.panX + (3 * cam.zoom * (now.x - before.x)) / Math.max(1, rect.height), -3, 3);
        cam.panY = clamp(cam.panY - (3 * cam.zoom * (now.y - before.y)) / Math.max(1, rect.height), -3, 3);
        velYaw = velPitch = 0;
      }
      previous = now;
      wake();
    };
    const end = (e) => {
      if (!pointers.has(e.pointerId)) return;
      const single = pointers.size === 1;
      pointers.delete(e.pointerId);
      previous = gesture();
      if (!pointers.size) scrollGesture = false;
      if (single && e.type === 'pointerup' && moved < 8) {
        velYaw = velPitch = 0;
        const now = Date.now();
        if (now - lastTap < 320 && lastPos && Math.hypot(e.clientX - lastPos[0], e.clientY - lastPos[1]) < 26) { reset(); lastTap = 0; }
        else { lastTap = now; lastPos = [e.clientX, e.clientY]; }
      }
      wake();
    };
    canvas.onpointerup = canvas.onpointercancel = canvas.onlostpointercapture = end;
    // The wheel zooms in fullscreen; in the timeline it scrolls the chat.
    const wheel = (e) => {
      if (!free()) return;
      e.preventDefault();
      cam.zoom = clamp(cam.zoom * Math.exp(e.deltaY * 0.0012), 0.25, 4);
      wake();
    };
    canvas.addEventListener('wheel', wheel, { passive: false });
    const resize = new ResizeObserver(draw);
    resize.observe(canvas);
    const intersection = new IntersectionObserver((entries) => {
      if (disposed) return;
      visible = entries[entries.length - 1].isIntersecting;
      if (visible) wake();
    });
    intersection.observe(canvas);
    const onLost = (e) => {
      e.preventDefault(); lost = true;
      if (frame) cancelAnimationFrame(frame);
      frame = 0; last = 0;
    };
    const onRestored = () => {
      if (disposed || !canvas.isConnected || records.get(canvas) !== record) return;
      // A browser-driven restoration rebuilds exactly one renderer. The
      // old listeners/objects are removed before new ones are installed.
      dispose(false);
      try { start(canvas, scene, record); }
      catch (err) { fail(canvas, record, err); }
    };
    canvas.addEventListener('webglcontextlost', onLost);
    canvas.addEventListener('webglcontextrestored', onRestored);
    cleanup.push(() => {
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      resize.disconnect();
      intersection.disconnect();
      canvas.removeEventListener('wheel', wheel);
      canvas.removeEventListener('webglcontextlost', onLost);
      canvas.removeEventListener('webglcontextrestored', onRestored);
      for (const id of pointers.keys()) {
        try { canvas.releasePointerCapture(id); } catch {}
      }
      pointers.clear();
      canvas.onpointerdown = canvas.onpointermove = canvas.onpointerup =
        canvas.onpointercancel = canvas.onlostpointercapture = null;
    });
    canvas._viewer = { reset, dispose: () => drop(canvas) };
    stage()?.classList.add('ready');
    wake();
  }

  // Every attached canvas owns exactly one pending load or live renderer.
  // DOM removal also catches sheet close, chat reset, filter rerenders and
  // replacements outside this module. A synchronous DOM move is not removal.
  const records = new Map();
  const watcher = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      watcher.unobserve(entry.target);
      const record = records.get(entry.target);
      if (record) boot(entry.target, record);
    }
  }, { rootMargin: '300px' });
  function drop(canvas) {
    watcher.unobserve(canvas);
    const record = records.get(canvas);
    if (!record) return;
    records.delete(canvas);
    record.controller.abort();
    record.stage?._viewerFullscreenLeave?.();
    record.release?.();
    record.scene?.closePictures();
  }
  function fail(canvas, record, err) {
    if (records.get(canvas) !== record) return;
    const stage = canvas.closest('.stage');
    drop(canvas);
    if (!canvas.isConnected) return;
    stage?.classList.add('ready');
    canvas.replaceWith(MAG.el('div', { class: 'note err', text: '3D-Vorschau: ' + err.message }));
  }
  async function boot(canvas, record) {
    if (records.get(canvas) !== record || record.loading || record.release) return;
    if (!canvas.isConnected) return drop(canvas);
    record.loading = true;
    try {
      const scene = await load(record.url, record.controller.signal);
      if (records.get(canvas) !== record || !canvas.isConnected) {
        scene.closePictures();
        if (records.get(canvas) === record) drop(canvas);
        return;
      }
      record.scene = scene;
      start(canvas, scene, record);
    } catch (err) {
      if (!record.controller.signal.aborted) fail(canvas, record, err);
    } finally { record.loading = false; }
  }
  const sweep = () => {
    for (const canvas of records.keys()) if (!canvas.isConnected) drop(canvas);
  };
  new MutationObserver(sweep).observe(document.documentElement, { childList: true, subtree: true });

  MAG.viewer3d = {
    reset(canvas) { canvas._viewer?.reset(); },
    attach(canvas, url, now) {
      const prior = records.get(canvas);
      if (prior?.url === url) return;
      if (prior) drop(canvas);
      canvas.dataset.url = url;
      const record = { url, controller: new AbortController(), stage: canvas.closest('.stage'), loading: false };
      records.set(canvas, record);
      // Chat cards call attach while assembling their DOM subtree. Let the
      // caller insert it before observing or opening a WebGL context.
      queueMicrotask(() => {
        if (records.get(canvas) !== record) return;
        if (!canvas.isConnected) return drop(canvas);
        record.stage = canvas.closest('.stage');
        if (now) boot(canvas, record);
        else watcher.observe(canvas);
      });
    },
    drop,
    // Fullscreen: the native API where it exists, a fixed overlay elsewhere
    // (iOS Safari). The back gesture closes it.
    fullscreen(stage) {
      if (stage._viewerFullscreenLeave) {
        stage._viewerFullscreenLeave();
        return;
      }
      // Every exit source shares one latch. Escape can also trigger native
      // fullscreenchange before the asynchronous history traversal finishes.
      let closing = false;
      const leave = () => {
        if (stage._viewerFullscreenLeave !== close) return;
        delete stage._viewerFullscreenLeave;
        stage.classList.remove('fs');
        document.body.style.overflow = '';
        window.removeEventListener('popstate', leave);
        document.removeEventListener('keydown', key);
        stage.removeEventListener('fullscreenchange', changed);
        if (document.fullscreenElement === stage) document.exitFullscreen?.().catch(() => {});
      };
      const close = () => {
        if (closing || stage._viewerFullscreenLeave !== close) return;
        closing = true;
        if (history.state?.mag3d) {
          // Keep the latch until popstate; further exit events are no-ops.
          // A detached stage must release its UI/listeners immediately.
          if (!stage.isConnected) leave();
          history.back();
        } else leave();
      };
      const key = (e) => {
        if (e.key === 'Escape') { e.preventDefault(); close(); }
      };
      const changed = () => {
        if (!document.fullscreenElement && stage.classList.contains('fs')) close();
      };
      stage._viewerFullscreenLeave = close;
      stage.classList.add('fs');
      document.body.style.overflow = 'hidden';
      history.pushState({ ...history.state, mag3d: true }, '');
      window.addEventListener('popstate', leave);
      document.addEventListener('keydown', key);
      stage.addEventListener('fullscreenchange', changed);
      stage.requestFullscreen?.({ navigationUI: 'hide' }).catch(() => {});
    },
  };
})();
