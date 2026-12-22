// Oficina de DPIA Agents. Muestra por qué salas pasó cada tarea según /api/agents/v1/office.
// Los muñecos solo se mueven cuando el motor registró ese paso: acá no se inventa actividad.
// El dibujo de salas, muñecos y pizarras viene de la oficina de DPIA B2B (oficina.js).
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const canvas = $('officeCanvas'), ctx = canvas.getContext('2d');
  const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');
  const TW = 64, TH = 32, ROOM = 6, GAP = 1, WALL = 46;
  let scene, walk, walking = false, walkChat = null, prefer3D = true, use3D = false, angle = Math.PI / 4, zoom = 1, lastStatic = -Infinity;
  const unit = 32 * Math.SQRT2;
  const iso = (gx, gy, z = 0) => use3D ? {
    x: unit * (gx * Math.cos(angle) - gy * Math.sin(angle)),
    y: unit / 2 * (gx * Math.sin(angle) + gy * Math.cos(angle)) - z
  } : ({ x: (gx - gy) * TW / 2, y: (gx + gy) * TH / 2 - z });
  // `role` solo elige la decoración que ya existe en la escena de B2B.
  // Los tres últimos datos: columna, fila y sector. El recorrido es el del motor, ver docs/oficina.md.
  const ROOMS = [
    ['recepcion', 'Recepción', 'recepcion', '#8b7bb8', 'Recibe los pedidos y las tareas programadas. Desde acá se inicia una tarea nueva.', 0, 0],
    ['dispatcher', 'Dispatcher', 'recepcion', '#5c3fb8', 'Recibe y valida cada pedido, guarda la tarea, la encola, registra el resultado final y, después de la revisión, autoriza la entrega o cierra la tarea.', 1, 0],
    ['manager', 'Manager', 'gerencia', '#4a3ea8', 'Prepara la ejecución y evalúa cada paso: sigue con el próximo, da por bueno el resultado o lo rechaza. A veces usa IA para decidir.', 2, 0],
    ['planner', 'Planner', 'auditoria', '#d99a1c', 'Arma los pasos cuando el pedido no los trae. Puede guiarse con una skill.', 3, 0],
    ['cola', 'Cola', 'soporte', '#6b7a90', 'Guarda los pasos listos hasta que un worker esté libre.', 0, 1],
    ['taskbox', 'TaskBox', 'soporte', '#3f7f6b', 'Puerta de los workers: comprueba permisos, asigna cada paso y recibe el resultado.', 1, 1],
    ['busca', 'Investigación', 'soporte', '#2f94b5', 'Un solo worker para buscar en la web, hacer scraping de productos, analizar con IA y usar conexiones MCP. Hace un paso por vez.', 0, 2, 'workers'],
    ['imagen', 'Imagen', 'diseno', '#d1406a', 'Worker que genera imágenes.', 1, 2, 'workers'],
    ['video', 'Video', 'diseno', '#c8562c', 'Worker que produce videos.', 2, 2, 'workers'],
    ['publica', 'Publicación', 'marketing', '#8a45c9', 'Worker que prepara y publica en B2B.', 3, 2, 'workers'],
    ['revision', 'Revisión', 'auditoria', '#1f8f8a', 'Controla el resultado antes de entregarlo. Si no necesita aprobación, el Dispatcher lo entrega directo. Lo que el Manager no da por bueno espera a una persona. Las partes de un negocio también las entrega el Dispatcher, a DPIA B2B.', 2, 1],
    ['entregas', 'Entregas', 'recepcion', '#239a63', 'Reúne los resultados listos.', 3, 1],
    ['incidencias', 'Incidencias', 'soporte', '#b3384f', 'Reúne las tareas fallidas, con su motivo.', 4, 1],
  ].map(([key, name, role, color, desc, c, r, zone]) => ({ key, name, role, color, label: name, desc, c, r, zone, skills: [] }));
  const byKey = Object.fromEntries(ROOMS.map(r => [r.key, r]));
  const state = { mode: 'agents', office: { rooms: ROOMS }, selected: null, focusIndex: 0, active: {}, layout: [], unread: {},
    view: { scale: 1, ox: 0, oy: 0 }, hoverChat: null, hoverBoard: null, keyNav: false };
  const roleOf = room => room;
  const pop = { key: null };
  const sales = { paint: () => false, show() {}, open() {}, boxes() {}, rename() {}, availability: () => null };
  const WALL_HEAD = ['#b9b2d6', '#40b7d8', '#e5527a', '#2fb67c'];
  const seeded = n => { const x = Math.sin(n * 12.9898) * 43758.5453; return x - Math.floor(x); };
  const chatPx = () => (canvas.width / Math.max(1, canvas.getBoundingClientRect().width)) * (canvas.getBoundingClientRect().width < 600 ? 2.1 : 2.5);
  const inside = (r, p) => r && p.sx >= r.x && p.sx <= r.x + r.w && p.sy >= r.y && p.sy <= r.y + r.h;

  // ---- Dibujo de la oficina de B2B ----
  function shade(hex, f) {
    const n = parseInt(hex.slice(1), 16);
    let r = n >> 16, g = (n >> 8) & 255, b = n & 255;
    if (f >= 0) { r += (255 - r) * f; g += (255 - g) * f; b += (255 - b) * f; }
    else { r *= 1 + f; g *= 1 + f; b *= 1 + f; }
    return `rgb(${r | 0},${g | 0},${b | 0})`;
  }
  function fit() {
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(rect.width * dpr));
    canvas.height = Math.max(1, Math.round(rect.height * dpr));
    if (!state.layout.length || chasing()) return;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const box of state.layout) {
      for (const [gx, gy, z] of [[box.x0, box.y0, use3D ? 116 : WALL + 30], [box.x1, box.y0, use3D ? 110 : WALL], [box.x0, box.y1, use3D ? 110 : WALL], [box.x1, box.y1, box.room.zone ? -58 : -34]]) {
        const p = iso(gx, gy, z);
        minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x); minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
      }
    }
    const pad = 24 * dpr;
    const inset = use3D ? 38 * dpr : 0;
    // Lugar para la barra de la tarea que se sigue, así no tapa salas.
    const foot = $('follow').offsetHeight * dpr;
    const scale = zoom * Math.min((canvas.width - pad * 2) / (maxX - minX), (canvas.height - pad * 2 - inset - foot) / (maxY - minY), 1.6 * dpr);
    state.view = { scale, ox: (canvas.width - (maxX - minX) * scale) / 2 - minX * scale, oy: (canvas.height + inset - foot - (maxY - minY) * scale) / 2 - minY * scale };
    const focus = state.layout.find(b => b.room.key === state.selected);
    if (zoom > 1 && focus) {
      const center = iso(focus.x0 + ROOM/2, focus.y0 + ROOM/2, 36);
      const weight = Math.min(1, (zoom - 1) * 2);
      state.view.ox += (canvas.width/2 - center.x*scale - state.view.ox)*weight;
      state.view.oy += (canvas.height/2 - center.y*scale - state.view.oy)*weight;
    }
  }
  function poly(points, fill, stroke) {
    ctx.beginPath();
    points.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
    ctx.closePath();
    ctx.fillStyle = fill; ctx.fill();
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 1; ctx.stroke(); }
  }
  function box(gx, gy, w, d, h, color, z = 0) {
    poly([iso(gx, gy, z + h), iso(gx + w, gy, z + h), iso(gx + w, gy + d, z + h), iso(gx, gy + d, z + h)], shade(color, 0.15));
    poly([iso(gx, gy + d, z), iso(gx + w, gy + d, z), iso(gx + w, gy + d, z + h), iso(gx, gy + d, z + h)], shade(color, -0.12));
    poly([iso(gx + w, gy, z), iso(gx + w, gy + d, z), iso(gx + w, gy + d, z + h), iso(gx + w, gy, z + h)], shade(color, -0.28));
  }
  function roundRect(x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
  }
  function bubble(x, y, text, color, signLeft) {
    ctx.font = '700 12px Inter, "Segoe UI", Arial, sans-serif';
    const w = ctx.measureText(text).width + 18, h = 24;
    const tip = x;
    x = Math.min(x, signLeft - w/2 - 5);
    const tail = Math.min(tip,x+w/2-10);
    roundRect(x - w / 2, y - h - 10, w, h, 10);
    ctx.fillStyle = '#ffffff'; ctx.fill();
    ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.stroke();
    ctx.beginPath(); ctx.moveTo(tail - 5, y - 10); ctx.lineTo(tip, y - 2); ctx.lineTo(tail + 5, y - 10); ctx.closePath();
    ctx.fillStyle = '#ffffff'; ctx.fill();
    ctx.fillStyle = '#17132e'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText(text, x, y - h / 2 - 10);
  }
  function person(gx, gy, color, t, busy) {
    const base = iso(gx, gy);
    const bob = reduceMotion.matches ? 0 : Math.sin(t / (busy ? 140 : 600) + gx) * (busy ? 2 : 1.2);
    ctx.fillStyle = 'rgba(0,0,0,.22)';
    ctx.beginPath(); ctx.ellipse(base.x, base.y, 11, 5, 0, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = color;
    roundRect(base.x - 9, base.y - 30 + bob, 18, 26, 8); ctx.fill();
    ctx.fillStyle = '#f1c7a6';
    ctx.beginPath(); ctx.arc(base.x, base.y - 38 + bob, 8, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = shade(color, -0.45);
    ctx.beginPath(); ctx.arc(base.x, base.y - 41 + bob, 8, Math.PI, Math.PI * 2); ctx.fill();
    return { x: base.x, y: base.y - 48 + bob };
  }
  function paintSign(name) {
    const board = document.createElement('canvas');
    board.width = 768;
    board.height = 192;
    const g = board.getContext('2d');
    const wood = g.createLinearGradient(0,0,0,192);
    wood.addColorStop(0,'#ffe0a6');
    wood.addColorStop(.55,'#eec18b');
    wood.addColorStop(1,'#ce9157');
    g.fillStyle = wood;
    g.fillRect(0,0,768,192);
    g.strokeStyle = '#78401d25';
    for (let i=0; i<42; i++) {
      const y = i*4.6;
      g.lineWidth = 1+i%3;
      g.beginPath();
      g.moveTo(0,y);
      g.bezierCurveTo(210,y+10*Math.sin(i),530,y-9,768,y+5*Math.cos(i));
      g.stroke();
    }
    g.strokeStyle = '#754723';
    g.lineWidth = 9;
    g.strokeRect(4,4,760,184);
    g.fillStyle = '#15100b';
    g.font = 'bold 112px Arial, sans-serif';
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    const text = name.trim() || 'Sala';
    const spaces = [...text.matchAll(/ /g)].map(match => match.index);
    const space = spaces.sort((a,b) => Math.abs(a-text.length/2)-Math.abs(b-text.length/2))[0];
    if (space && g.measureText(text).width > 940) {
      g.font = 'bold 78px Arial, sans-serif';
      g.fillText(text.slice(0,space),384,58,704);
      g.fillText(text.slice(space+1),384,138,704);
    } else g.fillText(text,384,100,704);
    return board;
  }
  function wallSign(b) {
    if (!b.sign) b.sign = paintSign(b.room.name);
    const anchor = iso(b.x0+.45,b.y0,WALL);
    ctx.save();
    ctx.translate(anchor.x,anchor.y);
    ctx.transform(1,.5,0,1,0,0);
    ctx.strokeStyle = '#45392f';
    ctx.lineWidth = 1.4;
    ctx.setLineDash([2,1]);
    for (const x of [9,67]) {
      ctx.beginPath(); ctx.moveTo(x,0); ctx.lineTo(x,8); ctx.stroke();
    }
    ctx.drawImage(b.sign,0,7,76,21);
    ctx.restore();
  }
  function drawRoom(b, t) {
    const color = roleOf(b.room).color;
    // Piso con baldosas
    for (let i = 0; i < ROOM; i++) for (let j = 0; j < ROOM; j++) {
      const tone = (i + j) % 2 ? 0.86 : 0.8;
      poly([iso(b.x0 + i, b.y0 + j), iso(b.x0 + i + 1, b.y0 + j), iso(b.x0 + i + 1, b.y0 + j + 1), iso(b.x0 + i, b.y0 + j + 1)], shade(color, tone));
    }
    // Paredes del fondo
    poly([iso(b.x0, b.y0), iso(b.x1, b.y0), iso(b.x1, b.y0, WALL), iso(b.x0, b.y0, WALL)], shade(color, 0.55));
    poly([iso(b.x0, b.y0), iso(b.x0, b.y1), iso(b.x0, b.y1, WALL), iso(b.x0, b.y0, WALL)], shade(color, 0.4));
    poly([iso(b.x0, b.y0, WALL), iso(b.x1, b.y0, WALL), iso(b.x1, b.y0, WALL + 4), iso(b.x0, b.y0, WALL + 4)], shade(color, -0.2));
    poly([iso(b.x0, b.y0, WALL), iso(b.x0, b.y1, WALL), iso(b.x0, b.y1, WALL + 4), iso(b.x0, b.y0, WALL + 4)], shade(color, -0.3));
    wallSign(b);
    // Ventana
    poly([iso(b.x0 + 3.6, b.y0, 16), iso(b.x0 + 5.2, b.y0, 16), iso(b.x0 + 5.2, b.y0, 36), iso(b.x0 + 3.6, b.y0, 36)], '#bfe6f5', '#ffffff');

    const active = state.active[b.room.key];
    const busy = active && active.until > t;
    wallBoard2D(b, t);
    // Planta
    box(b.x0 + 0.4, b.y1 - 1.1, 0.7, 0.7, 10, '#b5835a');
    ctx.fillStyle = '#2fb67c';
    const leaf = iso(b.x0 + 0.75, b.y1 - 0.75, 22);
    ctx.beginPath(); ctx.arc(leaf.x, leaf.y, 10, 0, Math.PI * 2); ctx.fill();
    // Escritorio, monitor y agente
    box(b.x0 + 2.2, b.y0 + 1.6, 2.4, 1.1, 16, '#8a6a4f');
    // El monitor titila siempre (suave en reposo, rápido cuando el agente trabaja).
    const idleBlink = !reduceMotion.matches && Math.floor(t / 1100 + b.x0 + b.y0) % 3 === 0;
    const screen = busy ? (Math.floor(t / 180) % 2 ? '#40b7d8' : '#2b2b3d') : (idleBlink ? '#3a3a6a' : '#2b2b3d');
    box(b.x0 + 3, b.y0 + 1.75, 0.9, 0.18, 14, screen, 16);
    b.chatAnchor = iso(b.x0 + 4.65, b.y0 + 1.45, 28);
    b.busy = busy;
    const head = person(b.x0 + 3.45, b.y0 + 3.6, color, t, busy);
    b.personBase = iso(b.x0 + 3.45, b.y0 + 3.6);
    b.personRect = { x: b.personBase.x - 13, y: head.y - 2, w: 26, h: b.personBase.y - head.y + 8 };
    b.bubble = busy ? { x: head.x, y: head.y, text: active.text, color: active.color || color } : null;
    if (state.mode === 'armado') buildDrawRoom(b, t);
  }
  function miniChat(b, color, t) {
    const W = 50, H = 36, a = b.chatAnchor;
    const x = a.x - W / 2 + 10, y = a.y - H - 12;
    const hover = state.hoverChat === b.room.key;
    const seed = [...b.room.key].reduce((n, ch) => n + ch.charCodeAt(0), 0);
    ctx.save();
    ctx.globalAlpha = hover ? 1 : 0.82;
    roundRect(x, y, W, H, 7);
    ctx.fillStyle = '#ffffff'; ctx.fill();
    ctx.strokeStyle = hover ? '#ffbb29' : color; ctx.lineWidth = hover ? 2.5 : 1.5; ctx.stroke();
    ctx.beginPath(); ctx.moveTo(a.x - 4, y + H); ctx.lineTo(a.x, a.y - 3); ctx.lineTo(a.x + 5, y + H); ctx.closePath();
    ctx.fillStyle = '#ffffff'; ctx.fill();
    // Barra de ventana con luz que titila
    ctx.fillStyle = shade(color, 0.75);
    roundRect(x + 1, y + 1, W - 2, 6, 5); ctx.fill();
    const pulse = reduceMotion.matches ? 1 : 0.35 + 0.65 * Math.abs(Math.sin(t / (b.busy ? 160 : 520) + seed));
    ctx.globalAlpha = (hover ? 1 : 0.82) * pulse;
    ctx.fillStyle = b.busy ? '#2fb67c' : '#ffbb29';
    ctx.beginPath(); ctx.arc(x + W - 6, y + 4, 2, 0, Math.PI * 2); ctx.fill();
    ctx.globalAlpha = hover ? 1 : 0.82;
    // Renglones del chat
    ctx.save();
    roundRect(x + 1, y + 7, W - 2, H - 8, 6); ctx.clip();
    const step = reduceMotion.matches ? 3 : t / (b.busy ? 650 : 1700) + seed;
    const n = Math.floor(step), frac = step - n, slide = reduceMotion.matches ? 0 : (1 - Math.min(1, frac * 4)) * 8.5;
    for (let k = -1; k < 3; k++) {
      const idx = n - 2 + k, rowY = y + 10 + k * 8.5 + slide, mine = idx % 2 === 0;
      const w = 12 + seeded(idx + seed) * 22;
      if (k === 2 && frac < 0.4 && !reduceMotion.matches) {
        ctx.fillStyle = '#b9b2d6';
        for (let d = 0; d < 3; d++) {
          ctx.globalAlpha = 0.4 + 0.6 * Math.abs(Math.sin(t / 180 + d));
          ctx.beginPath(); ctx.arc(x + 9 + d * 4.5, rowY + 2.75, 1.5, 0, Math.PI * 2); ctx.fill();
        }
        ctx.globalAlpha = hover ? 1 : 0.82;
        continue;
      }
      if (k === 2) ctx.globalAlpha = (hover ? 1 : 0.82) * Math.min(1, (frac - 0.4) * 4 + (reduceMotion.matches ? 1 : 0));
      roundRect(mine ? x + 5 : x + W - 5 - w, rowY, w, 5.5, 2.75);
      ctx.fillStyle = mine ? '#ddd8ee' : shade(color, 0.25); ctx.fill();
    }
    ctx.restore();
    // Novedades sin ver
    const unread = state.unread[b.room.key] || 0;
    if (unread) {
      ctx.globalAlpha = 1;
      ctx.fillStyle = '#e5527a';
      ctx.beginPath(); ctx.arc(x + W, y, 7, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = '#fff'; ctx.font = '800 9px Inter, "Segoe UI", Arial, sans-serif';
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.fillText(unread > 9 ? '9+' : String(unread), x + W, y + 0.5);
    }
    ctx.restore();
    b.chatRect = { x: x - 6, y: y - 8, w: W + 14, h: H + 18 };
  }
  function wallBoard2D(b, t) {
    const gx = b.x0, gy0 = b.y0 + 0.9, gy1 = b.y0 + 4.6, z0 = 9, z1 = WALL - 3;
    const hover = state.hoverBoard === b.room.key;
    poly([iso(gx, gy0, z0), iso(gx, gy1, z0), iso(gx, gy1, z1), iso(gx, gy0, z1)], '#ffffff', hover ? '#ffbb29' : shade(roleOf(b.room).color, -0.1));
    if (hover) { ctx.lineWidth = 2.5; ctx.strokeStyle = '#ffbb29'; ctx.stroke(); }
    const laneW = (gy1 - gy0 - 0.2) / 4;
    // Encabezados y separadores de columna.
    ['#b9b2d6', '#40b7d8', '#e5527a', '#2fb67c'].forEach((color, lane) => {
      // La pared corre de derecha a izquierda en pantalla: se invierte para leer como un tablero.
      const a = gy0 + 0.1 + (3 - lane) * laneW;
      poly([iso(gx, a + 0.05, z1 - 4.5), iso(gx, a + laneW - 0.05, z1 - 4.5), iso(gx, a + laneW - 0.05, z1 - 2.5), iso(gx, a + 0.05, z1 - 2.5)], color);
      if (lane < 3) poly([iso(gx, a - 0.01, z0 + 2), iso(gx, a + 0.01, z0 + 2), iso(gx, a + 0.01, z1 - 5.5), iso(gx, a - 0.01, z1 - 5.5)], '#ddd8ee');
    });
    for (const { op, id, color } of wallItems(b.room, t)) {
      const a = gy0 + 0.1 + (3 - op.wall.lane) * laneW + 0.07, w = laneW - 0.14;
      const top = z1 - 6.5 - op.wall.slot * 3.1, bottom = top - 2.4;
      if (bottom < z0 + 1) continue;
      poly([iso(gx, a, bottom), iso(gx, a + w, bottom), iso(gx, a + w, top), iso(gx, a, top)], color);
      // Garabato ilegible: el «texto» de la tarjeta.
      const scribble = 0.25 + seeded(id) * 0.55;
      poly([iso(gx, a + 0.06, top - 1.3), iso(gx, a + 0.06 + w * scribble, top - 1.3), iso(gx, a + 0.06 + w * scribble, top - 0.8), iso(gx, a + 0.06, top - 0.8)], 'rgba(23,19,46,.45)');
    }
    const corners = [iso(gx, gy0, z0), iso(gx, gy1, z0), iso(gx, gy1, z1), iso(gx, gy0, z1)];
    const xs = corners.map(p => p.x), ys = corners.map(p => p.y);
    b.wallBoard = { x: Math.min(...xs), y: Math.min(...ys), w: Math.max(...xs) - Math.min(...xs), h: Math.max(...ys) - Math.min(...ys) };
  }
  function wallItems(room, t) {
    const slots = [0, 0, 0, 0];
    const step = reduceMotion.matches ? 1 : 0.14;
    return boardEntries(room).map(({ obj, id, lane, hot }) => {
      const slot = slots[lane]++;
      obj.wall = obj.wall ? { lane: obj.wall.lane + (lane - obj.wall.lane) * step, slot: obj.wall.slot + (slot - obj.wall.slot) * step } : { lane, slot };
      let color = WALL_HEAD[lane];
      if (hot && !reduceMotion.matches && Math.floor(t / 380) % 2) color = shade(color, 0.35);
      return { op: obj, id, color };
    });
  }
  function paintWallBoard(room, c, w, h, t) {
    if (sales.paint(room,c,w,h)) return;
    const hover = state.hoverBoard === room.key;
    c.fillStyle = '#ffffff'; c.fillRect(0, 0, w, h);
    const pad = 14, laneW = (w - pad * 2) / 4;
    WALL_HEAD.forEach((color, lane) => {
      const x = pad + lane * laneW;
      c.fillStyle = color; c.fillRect(x + 4, pad, laneW - 8, 10);
      if (lane) { c.fillStyle = '#ddd8ee'; c.fillRect(x - 1, pad + 16, 2, h - pad * 2 - 16); }
    });
    for (const { op, id, color } of wallItems(room, t)) {
      const x = pad + op.wall.lane * laneW + 8, y = pad + 20 + op.wall.slot * 22, bw = laneW - 16;
      if (y + 17 > h - 6) continue;
      c.fillStyle = color; c.fillRect(x, y, bw, 17);
      c.fillStyle = 'rgba(23,19,46,.45)';
      c.fillRect(x + 5, y + 6, (bw - 10) * (0.3 + seeded(id) * 0.6), 3);
      c.fillRect(x + 5, y + 12, (bw - 10) * (0.2 + seeded(id + 7) * 0.4), 2);
    }
    c.lineWidth = hover ? 10 : 4; c.strokeStyle = hover ? '#ffbb29' : roleOf(room).color;
    c.strokeRect(0, 0, w, h);
  }
  function wallBoard3D(b) {
    const px = 0.866 * 32 * Math.SQRT2;
    const corners = [[0.845, 1.11], [3.155, 1.11], [3.155, 2.21], [0.845, 2.21]].map(([gy, y]) => iso(b.x0 + 0.255, b.y0 + gy, y * px));
    const xs = corners.map(p => p.x), ys = corners.map(p => p.y);
    b.wallBoard = { x: Math.min(...xs), y: Math.min(...ys), w: Math.max(...xs) - Math.min(...xs), h: Math.max(...ys) - Math.min(...ys) };
  }
  function along(path, p) {
    const lengths = path.slice(1).map((pt, i) => Math.hypot(pt[0] - path[i][0], pt[1] - path[i][1]));
    let rest = p * lengths.reduce((a, b) => a + b, 0);
    for (let i = 0; i < lengths.length; i++) {
      if (rest <= lengths[i] || i === lengths.length - 1) {
        const f = lengths[i] ? Math.min(1, rest / lengths[i]) : 1;
        return [path[i][0] + (path[i + 1][0] - path[i][0]) * f, path[i][1] + (path[i + 1][1] - path[i][1]) * f];
      }
      rest -= lengths[i];
    }
    return path[path.length - 1];
  }
  function insideChat(inside, t) {
    const world = scene.chatWorld;
    if (!world) { walkChat = null; return; }
    const p = world.clone().project(inside.camera);
    if (p.z > 1) { walkChat = null; return; }
    const k = chatPx();
    const room = inside.room, active = state.active[room.key];
    walkChat = walkChat && walkChat.room.key === room.key ? walkChat : { room };
    walkChat.busy = active?.until > t;
    walkChat.k = k;
    // Se mantiene dentro de la pantalla aunque el monitor quede en el borde.
    const x = Math.max(24, Math.min(canvas.width / k - 46, (p.x + 1) / 2 * canvas.width / k));
    const y = Math.max(70, (1 - p.y) / 2 * canvas.height / k);
    walkChat.chatAnchor = { x, y };
    ctx.setTransform(k, 0, 0, k, 0, 0);
    miniChat(walkChat, roleOf(room).color, t);
    if (walkChat.busy) bubble(x, y - 52, active.text, active.color || roleOf(room).color, Infinity);
  }
  function overWalkChat(e) {
    if (!walkChat || !walkChat.chatRect) return false;
    const rect = canvas.getBoundingClientRect(), dpr = canvas.width / rect.width;
    const sx = (e.clientX - rect.left) * dpr / walkChat.k, sy = (e.clientY - rect.top) * dpr / walkChat.k, r = walkChat.chatRect;
    return sx >= r.x && sx <= r.x + r.w && sy >= r.y && sy <= r.y + r.h;
  }
  function toWorld(clientX, clientY) {
    const rect = canvas.getBoundingClientRect(), dpr = canvas.width / rect.width;
    return { sx: ((clientX - rect.left) * dpr - state.view.ox) / state.view.scale, sy: ((clientY - rect.top) * dpr - state.view.oy) / state.view.scale };
  }
  function chatAt(clientX, clientY) {
    const { sx, sy } = toWorld(clientX, clientY);
    for (let i = state.layout.length - 1; i >= 0; i--) {
      const r = state.layout[i].chatRect;
      if (r && sx >= r.x && sx <= r.x + r.w && sy >= r.y && sy <= r.y + r.h) return state.layout[i];
    }
    return null;
  }
  function roomAt(clientX, clientY) {
    const { sx, sy } = toWorld(clientX, clientY);
    if (use3D) {
      const gx = (sx*Math.cos(angle)+2*sy*Math.sin(angle))/unit;
      const gy = (-sx*Math.sin(angle)+2*sy*Math.cos(angle))/unit;
      return state.layout.find(b => gx >= b.x0 && gx <= b.x1 && gy >= b.y0 && gy <= b.y1);
    }
    const gx = (sy / (TH / 2) + sx / (TW / 2)) / 2, gy = (sy / (TH / 2) - sx / (TW / 2)) / 2;
    return state.layout.find(b => gx >= b.x0 && gx <= b.x1 && gy >= b.y0 && gy <= b.y1);
  }
  function boardAt(clientX, clientY) {
    const p = toWorld(clientX, clientY);
    return state.layout.find(b => inside(b.wallBoard, p)) || null;
  }
  function adjustView(turn, factor) {
    angle = Math.max(.32, Math.min(1.25, angle + turn));
    zoom = Math.max(.72, Math.min(2.4, zoom * factor));
    fit();
    lastStatic = -Infinity;
    if (pop.key) requestAnimationFrame(placeAgentPop);
  }
  function toggleScene(enabled) {
    prefer3D = enabled;
    use3D = enabled;
    $('sceneTools').hidden = false;
    enabled = use3D;
    scene.layer.hidden = !enabled;
    $('sceneMode').textContent = enabled ? 'Ver 2D' : 'Ver 3D';
    $('turnLeft').hidden = $('turnRight').hidden = !enabled;
    angle = Math.PI/4;
    adjustView(0,1/zoom);
  }

  // ---- Recorrido real de las tareas ----
  const camera = window.createOfficeCamera({
    canvas, rooms: ROOMS, pitch: ROOM + GAP, boxOf: key => boxOf(key), iso, along, selectRoom: select,
    invalidate: () => { lastStatic = -Infinity; },
    resume() {
      autoFollow = true;
      if (!followed) refresh();
    },
    inspect(key) {
      if (followed) pause(true);
      const task = boards[key]?.tasks.find(x => x.id === followed) || boards[key]?.tasks.at(-1);
      if (task) pc.open.add(task.id);
      openPc(key);
    }
  });
  const mobile = () => camera.media.matches && !walking;
  // La cámara acompaña a la tarea que se sigue. Sin tarea, en escritorio se ve toda la oficina.
  // `closeUp` permite seguirla con la cámara quieta, viendo toda la oficina.
  let closeUp = true;
  const chasing = () => mobile() || (!walking && !!followed && closeUp);
  let autoFollow = true, autoId = null;
  let narrow = false;
  function computeLayout() {
    camera.show(mobile());
    narrow = !camera.media.matches && canvas.getBoundingClientRect().width < 600;
    state.layout = ROOMS.map((room, i) => {
      const c = narrow ? Math.ceil(i / 2) : room.c, r = narrow ? Math.floor(i / 2) : room.r, x0 = c * (ROOM + GAP), y0 = r * (ROOM + GAP);
      return { room, c, r, x0, y0, x1: x0 + ROOM, y1: y0 + ROOM };
    }).sort((a, b) => (a.c + a.r) - (b.c + b.r) || a.c - b.c);
    fit();
  }
  const boxOf = key => state.layout.find(b => b.room.key === key);
  const POLL = 5000, POLL_ERROR = 30000, REASONS = {
    JOB_DEADLINE_EXCEEDED: 'Superó su hora límite.', DISPATCH_DEADLINE_EXCEEDED: 'No pudo empezar antes de su hora límite.',
    PENDING_EXPIRED_48H: 'Estuvo 48 horas sin poder empezar.', TASK_ATTEMPT_BUDGET_EXCEEDED: 'Se agotaron los intentos permitidos.',
    TASK_ATTEMPTS_EXHAUSTED: 'Se agotaron los intentos permitidos.', HANDLER_FAILED: 'El paso falló sin una causa más específica.',
    LEASE_EXPIRED: 'El worker dejó de responder.', insufficient_quota: 'Se agotó el saldo o la cuota del proveedor.',
    RESULT_OBJECTIVE_NOT_SATISFIED: 'El resultado no cumple el objetivo.', MANAGER_SEMANTIC_REJECT: 'El Manager rechazó el resultado.',
    PROVIDER_CONFIRMATION_REQUIRED: 'El proveedor no confirmó si completó la acción.', no_sources_available: 'Ninguna fuente está disponible.',
    integration_disabled: 'La conexión está deshabilitada.',
  };
  const reasonText = code => !code ? '' : REASONS[code] || 'Código: ' + code;
  const LANE = { waiting: 0, active: 1, error: 2, done: 3 };
  const WORKERS = ['busca', 'imagen', 'video', 'publica'];
  const tasks = new Map(), marks = new Map(), flash = {};
  const launched = new Set();
  // Reloj de los movimientos: se detiene en la pausa. La pausa es solo del dibujo, Agents sigue trabajando.
  let paused = false, heldAt = 0, held = 0;
  const moment = () => (paused ? heldAt : performance.now()) - held;
  let followed = null; // Tarea que se sigue: se destaca y el resto se atenúa.
  let sending = false;
  let boards = {}, data = null, version = '', updatedAt = null, timer = null, loading = false, signedOut = false;
  // Con la demo abierta no se consulta a Agents. `run` descarta la respuesta que llegue de un modo anterior.
  let demo = null, run = 0;

  const clockTime = iso => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const short = id => '#' + id.slice(0, 4);
  const stopOf = task => task.stops[task.i];
  const settled = task => !task.courier && task.i === task.stops.length - 1;

  // El servidor manda el recorrido completo. Una tarea que se ve por primera vez aparece en su última sala
  // registrada y desde ahí se anima cada paso nuevo. Al empezar a seguirla se reproduce desde Recepción.
  // La que entra con la página abierta sale siempre de Recepción, aunque el motor ya vaya más adelante.
  // `newest` compara con horas del servidor: no depende del reloj de esta computadora.
  const ARRIVALS = 5; // Si entran más a la vez, las otras aparecen en su sala.
  let newest = null, speed = 1, arrival = null;
  // Cuánto se queda en una sala: según lo que tardó de verdad, entre 2 y 8 segundos a velocidad 1x.
  const took = task => task.i + 1 < task.stops.length ? Math.max(0, (Date.parse(task.stops[task.i + 1].at) - Date.parse(stopOf(task).at)) / 1000) : 0;
  const dwell = task => Math.min(8000, 2000 + 400 * took(task)) / speed;
  // Las respuestas son instantáneas completas y versionadas. Al reanudar,
  // aplicar cada versión en orden sin concatenar paradas que ya se recibieron.
  const pending = [];
  function apply(next, replay = false) {
    const now = moment(), seen = new Set();
    const born = job => job.stops[0].at, fresh = !data ? [] : next.jobs.filter(job => job.stops.length && !tasks.has(job.id) && (!newest || born(job) >= newest))
      .sort((a, b) => born(a) < born(b) ? -1 : 1).slice(-ARRIVALS).map(job => job.id);
    data = next;
    for (const job of next.jobs) {
      if (!job.stops.length) continue;
      seen.add(job.id);
      if (!newest || born(job) > newest) newest = born(job);
      const task = tasks.get(job.id);
      if (task) { Object.assign(task, { label: job.label, state: job.state, hold: job.hold, stops: job.stops, i: Math.min(task.i, job.stops.length - 1) }); continue; }
      const mine = launched.delete(job.id) || launched.delete(job.schedule_id);
      if (mine) { followed = job.id; autoId = null; camera.reset(); showScene(); }
      tasks.set(job.id, { id: job.id, agent: job.agent_id, label: job.label, state: job.state, hold: job.hold, stops: job.stops,
        schedule: job.schedule_id, skill: job.skill,
        // Las tareas nuevas recibidas en pausa también se muestran desde su primer registro.
        i: (mine || replay || fresh.includes(job.id)) && !reduceMotion.matches ? 0 : job.stops.length - 1,
        // Si entran varias juntas, salen de a una.
        since: now + Math.max(0, fresh.indexOf(job.id)) * 1500, courier: null });
      if (!mine && fresh.includes(job.id)) arrival = { id: job.id, until: now + 45000 };
    }
    for (const id of tasks.keys()) if (!seen.has(id) && id !== followed && settled(tasks.get(id))) tasks.delete(id); // Primero termina de recorrerse.
    refresh();
  }
  function route(a, b) {
    const path = [[a.x0 + 3.1, a.y0 + 4.4], [a.x0 + 3.1, a.y1 + .5]];
    if (narrow) {
      // Salas en diagonal: se avanza de esquina en esquina para no salir del edificio.
      const from = ROOMS.indexOf(a.room), to = ROOMS.indexOf(b.room), d = Math.sign(to - from);
      for (let k = from; ; k += d) { const c = boxOf(ROOMS[k].key); path.push([c.x1 + .5, c.y1 + .5]); if (k === to) break; }
    } else if (a.r !== b.r) path.push([b.x1 + .5, a.y1 + .5], [b.x1 + .5, b.y1 + .5]);
    path.push([b.x0 + 3.1, b.y1 + .5], [b.x0 + 3.1, b.y0 + 4.4]);
    return path;
  }
  function advance(now) {
    if (!paused && pending.length && [...tasks.values()].every(settled)) {
      apply(pending.shift(), true);
    }
    let changed = false;
    for (const task of paused ? [] : tasks.values()) {
      const left = task.stops.length - 1 - task.i;
      if (task.courier) {
        if (now - task.courier.start < task.courier.dur) continue;
        task.courier = null; task.since = now; changed = true;
        flash[stopOf(task).room] = { text: stopOf(task).text, until: now + 2600 };
      } else if (left > 0) {
        if (reduceMotion.matches && task.id !== followed) { task.i = task.stops.length - 1; changed = true; continue; }
        if (now - task.since < dwell(task)) continue;
        // Con movimiento reducido no camina: pasa de sala en sala, en el mismo orden.
        if (reduceMotion.matches) { task.i++; task.since = now; changed = true; continue; }
        const from = boxOf(stopOf(task).room); task.i++;
        const to = boxOf(stopOf(task).room);
        if (from === to) { task.since = now; changed = true; continue; }
        const path = route(from, to), length = path.slice(1).reduce((s, p, i) => s + Math.hypot(p[0] - path[i][0], p[1] - path[i][1]), 0);
        task.courier = { path, start: now, dur: Math.max(1400, length * 190) / speed, color: to.room.color };
        changed = true;
      }
    }
    if (autoNext(now)) changed = true;
    if (arrival && (now > arrival.until || followed || !tasks.has(arrival.id))) { arrival = null; changed = true; }
    if (changed) refresh();
    const active = {};
    for (const room of ROOMS) {
      const f = flash[room.key], working = boards[room.key]?.working;
      if (working) active[room.key] = { text: working, until: Infinity };
      else if (f && f.until > now) active[room.key] = { text: f.text, until: Infinity };
    }
    // El pedido está viajando: el Dispatcher, el Manager y el Planner lo preparan antes de guardarlo.
    if (sending) active.dispatcher = { text: 'Preparando el pedido', until: Infinity };
    state.active = active;
  }
  const BUBBLE = { recepcion: 'Recibiendo', dispatcher: 'Validando', planner: 'Planificando', manager: 'Evaluando', taskbox: 'Asignando' };
  function rebuild() {
    boards = Object.fromEntries(ROOMS.map(r => [r.key, { marks: [], here: [], tasks: [], working: '' }]));
    const used = new Set();
    for (const task of tasks.values()) {
      task.stops.slice(0, task.i + (task.courier ? 0 : 1)).forEach((stop, index) => {
        const board = boards[stop.room], key = task.id + ':' + index; if (!board) return;
        used.add(key);
        if (!marks.has(key)) marks.set(key, { seed: parseInt(task.id.slice(0, 6), 16) + index });
        const lane = settled(task) && index === task.i ? LANE[stop.result] : stop.result === 'error' ? 2 : 3;
        board.marks.push({ obj: marks.get(key), id: marks.get(key).seed, lane, hot: lane === 1, at: stop.at });
        if (!board.tasks.includes(task)) board.tasks.push(task);
      });
      if (!task.courier) {
        const stop = stopOf(task), board = boards[stop.room]; if (!board) continue;
        board.here.push(task);
        if (settled(task) && stop.result === 'active') board.working = BUBBLE[stop.room] || stop.text;
      }
    }
    for (const key of marks.keys()) if (!used.has(key)) marks.delete(key);
    for (const board of Object.values(boards)) { board.marks.sort((a, b) => a.at < b.at ? -1 : 1); board.marks = board.marks.slice(-9); }
  }
  const boardEntries = room => boards[room.key]?.marks || [];

  function drawCourier(task, t, now) {
    const c = task.courier, [gx, gy] = along(c.path, Math.min(1, (now - c.start) / c.dur)), base = iso(gx, gy), mine = task.id === followed;
    task.spot = base;
    ctx.save();
    if (mine) {
      // Camino que le falta, y el muñeco más grande que los demás.
      ctx.strokeStyle = '#ffbb29'; ctx.lineWidth = 4; ctx.lineCap = 'round'; ctx.setLineDash([1, 10]); ctx.beginPath();
      for (let k = 0; k <= 40; k++) { const p = (now - c.start) / c.dur; const [x, y] = along(c.path, Math.min(1, p + (1 - p) * k / 40)), q = iso(x, y); k ? ctx.lineTo(q.x, q.y) : ctx.moveTo(q.x, q.y); }
      ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = '#ffbb29aa'; ctx.beginPath(); ctx.ellipse(base.x, base.y, 27, 13, 0, 0, Math.PI * 2); ctx.fill();
      ctx.translate(base.x, base.y); ctx.scale(1.7, 1.7); ctx.translate(-base.x, -base.y);
    } else {
      if (followed) ctx.globalAlpha = .4;
      ctx.translate(base.x, base.y); ctx.scale(1.3, 1.3); ctx.translate(-base.x, -base.y);
    }
    const head = person(gx, gy, mine ? '#ffbb29' : c.color, paused ? 0 : t, true);
    roundRect(head.x - 16, head.y - 18, 32, 14, 3);
    ctx.fillStyle = mine ? '#17132e' : '#ffffff'; ctx.fill(); ctx.strokeStyle = mine ? '#ffbb29' : c.color; ctx.lineWidth = 2; ctx.stroke();
    ctx.fillStyle = mine ? '#ffffff' : '#17132e'; ctx.font = '800 9px Inter, "Segoe UI", Arial, sans-serif';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText(short(task.id), head.x, head.y - 10.5);
    ctx.restore();
  }
  // Primero los demás: la tarea que se sigue queda siempre por delante.
  function drawCouriers(t, mine) {
    const now = moment();
    for (const task of tasks.values()) if (task.courier && (task.id === followed) === mine) drawCourier(task, t, now);
  }
  // Dentro de una sala no hay muñeco: se marca la sala entera.
  function drawFollowedRoom(t) {
    const task = tasks.get(followed); if (!task || task.courier) return;
    const b = boxOf(stopOf(task).room), top = b.chatAnchor, lift = reduceMotion.matches ? 0 : Math.sin(t / 260) * 3;
    ctx.strokeStyle = '#ffbb29'; ctx.lineWidth = 5; ctx.beginPath();
    [iso(b.x0, b.y0), iso(b.x1, b.y0), iso(b.x1, b.y1), iso(b.x0, b.y1)].forEach((p, i) => i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y));
    ctx.closePath(); ctx.stroke();
    const text = short(task.id) + (!settled(task) ? ' está acá' : finished(task) ? ' terminó acá' : task.hold || stopOf(task).result === 'waiting' ? ' espera acá' : ' está acá'), x = top.x - 45, y = top.y + 24 + lift;
    ctx.font = '800 14px Inter, "Segoe UI", Arial, sans-serif';
    const width = ctx.measureText(text).width + 24;
    roundRect(x - width / 2, y, width, 28, 14); ctx.fillStyle = '#ffbb29'; ctx.fill();
    ctx.fillStyle = '#17132e'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText(text, x, y + 14.5);
  }
  function counter(key) {
    if (!data) return '';
    const here = boards[key]?.here || [];
    if (key === 'entregas') return data.totals.delivered + (data.totals.delivered === 1 ? ' entregada' : ' entregadas');
    if (key === 'incidencias') return data.totals.failed + ' con error';
    if (WORKERS.includes(key) && !data.workers[key]) return 'Sin conexión';
    if (key === 'cola') return here.length ? here.length + ' en cola' : '';
    if (key === 'revision') return here.length ? here.length + ' en revisión' : '';
    return here.length > 2 ? here.length + ' tareas' : here.map(x => short(x.id)).join(' ');
  }
  // Borde y cartel del sector de workers. Va por el frente, donde ninguna sala lo tapa.
  function drawZone() {
    if (narrow) return;
    const rooms = state.layout.filter(b => b.room.zone === 'workers'), x0 = Math.min(...rooms.map(b => b.x0)) - .3, x1 = Math.max(...rooms.map(b => b.x1)) + .3;
    const y0 = rooms[0].y0, y1 = rooms[0].y1 + .35, points = [iso(x0, y1), iso(x1, y1), iso(x1, y0)], middle = iso((x0 + x1) / 2, y1);
    ctx.save(); ctx.strokeStyle = '#ffbb29'; ctx.lineWidth = 3; ctx.setLineDash([10, 7]); ctx.beginPath();
    points.forEach((p, i) => i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)); ctx.stroke(); ctx.restore();
    ctx.font = '800 15px Inter, "Segoe UI", Arial, sans-serif';
    const width = ctx.measureText('Workers').width + 26;
    roundRect(middle.x - width / 2, middle.y + 8, width, 28, 14); ctx.fillStyle = '#ffbb29'; ctx.fill();
    ctx.fillStyle = '#17132e'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText('Workers', middle.x, middle.y + 22);
  }
  function drawLabel(b, t) {
    miniChat(b, b.room.color, t);
    if (b.bubble) bubble(b.bubble.x, b.bubble.y, b.bubble.text, b.bubble.color, (use3D ? iso(b.x0 + 1.37, b.y0 + .25) : iso(b.x0 + .45, b.y0)).x);
    const text = counter(b.room.key), front = { x: b.chatAnchor.x + 10, y: b.chatAnchor.y - 2 };
    if (text) {
      ctx.font = 'bold 13px Arial, sans-serif';
      const width = ctx.measureText(text).width + 16;
      roundRect(front.x - width / 2, front.y + 6, width, 22, 10); ctx.fillStyle = '#17132e'; ctx.fill();
      ctx.fillStyle = '#fff'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText(text, front.x, front.y + 17);
    }
    const focus = state.keyNav && state.layout[state.focusIndex] === b && document.activeElement === canvas;
    if (state.selected === b.room.key || focus) {
      ctx.strokeStyle = focus ? '#ffbb29' : b.room.color; ctx.lineWidth = 3; ctx.beginPath();
      [iso(b.x0, b.y0), iso(b.x1, b.y0), iso(b.x1, b.y1), iso(b.x0, b.y1)].forEach((p, i) => i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y));
      ctx.closePath(); ctx.stroke();
    }
  }
  function draw(t) {
    if (chasing()) camera.frame(state.view, tasks.get(followed), t, moment(), zoom, reduceMotion.matches, !mobile(),
      mobile() ? 0 : $('follow').offsetHeight * (window.devicePixelRatio || 1));
    ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.setTransform(state.view.scale, 0, 0, state.view.scale, state.view.ox, state.view.oy);
    if (walking) {
      walk.sync(ROOMS);
      const visit = walk.render(canvas, t);
      if (visit) { scene.render(state, canvas, angle, roleOf, t, reduceMotion.matches, paintWallBoard, visit); insideChat(visit, t); } else walkChat = null;
      return;
    }
    if (use3D) {
      scene.render(state, canvas, angle, roleOf, t, reduceMotion.matches, paintWallBoard);
      for (const b of state.layout) {
        const active = state.active[b.room.key];
        b.busy = !!active;
        b.chatAnchor = iso(b.x0 + 3, b.y0 + 2.35, 44); b.chatAnchor.x += 52;
        b.chatAnchor.y = Math.max(b.chatAnchor.y, iso(b.x0 + 3.53, b.y0 + .25, 64).y + 59);
        const p = iso(b.x0 + 3, b.y0 + 2.35);
        b.bubble = active ? { x: p.x, y: p.y - 100, text: active.text, color: b.room.color } : null;
        wallBoard3D(b);
      }
    } else for (const b of state.layout) drawRoom(b, t);
    drawZone();
    for (const b of state.layout) drawLabel(b, t);
    drawCouriers(t, false); // Por delante de los íconos de cada sala, así no quedan tapados.
    drawFollowedRoom(t);
    drawCouriers(t, true);
  }
  function loop(t) {
    // Con movimiento reducido alcanza con un cuadro por segundo.
    if (walking || !reduceMotion.matches || t - lastStatic > 1000) { advance(moment()); draw(t); lastStatic = t; }
    requestAnimationFrame(loop);
  }

  // ---- Panel y computadora ----
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const where = task => (task.courier ? 'Va a ' : '') + byKey[stopOf(task).room].name;
  const finished = task => ['DELIVERED', 'FAILED', 'CANCELLED'].includes(task.state) && settled(task);
  const resting = task => settled(task) && (finished(task) || !!task.hold);
  // En el celular la cámara sigue sola a la más nueva. Cuando esa termina o queda esperando, se detiene un
  // momento en su sala y pasa a otra que esté en marcha.
  function autoNext(now) {
    if (!mobile() || !autoFollow || paused || !tasks.size) return false;
    const current = tasks.get(followed);
    if (current && (autoId !== followed || !resting(current) || now - current.since < 3500)) return false;
    const list = [...tasks.values()].reverse(), next = list.find(x => !resting(x)) || (!current && list.find(x => !finished(x)));
    if (!next) return false;
    followed = autoId = next.id; restart(next);
    return true;
  }
  // En el celular la lista y los formularios están debajo de la escena: al seguir una tarea se vuelve a ella.
  function showScene() { if (mobile()) document.querySelector('.of-stage').scrollIntoView({ block: 'start' }); }
  // Vuelve a Recepción para recorrer, en orden, todo lo registrado.
  function restart(task) { task.courier = null; task.i = 0; task.since = moment(); }
  function refresh() {
    rebuild();
    if (!data) return;
    $('mRun').textContent = data.totals.active; $('mReview').textContent = data.totals.reviewing; $('mWait').textContent = data.totals.waiting;
    $('mDone').textContent = data.totals.delivered; $('mFail').textContent = data.totals.failed;
    if (followed && !tasks.has(followed)) { followed = null; if (paused) { held += performance.now() - heldAt; paused = false; } }
    renderFollow();
    const open = [...tasks.values()].filter(x => !finished(x)).reverse().sort((a, b) => (b.id === followed) - (a.id === followed)), list = $('tasks');
    if (!open.length) list.replaceChildren(el('li', 'empty', 'No hay tareas en curso. Cuando llegue una, vas a ver cómo recorre las salas.'));
    else {
      list.querySelector('.empty')?.remove();
      while (list.children.length > open.length) list.lastChild.remove();
      open.forEach((x, i) => {
        let li = list.children[i];
        if (!li) { li = el('li'); const b = el('button'); b.type = 'button'; b.append(el('b'), el('span'), el('em'), el('small')); li.append(b); list.append(li); }
        const b = li.firstChild; b.style.setProperty('--tone', byKey[stopOf(x).room].color);
        [short(x.id), x.label, where(x), x.hold && settled(x) ? x.hold.title : ''].forEach((text, k) => { if (b.children[k].textContent !== text) b.children[k].textContent = text; });
        b.setAttribute('aria-pressed', x.id === followed); b.title = x.id === followed ? 'Dejar de seguir' : 'Seguir esta tarea';
        b.onclick = () => follow(x.id === followed ? null : x.id);
      });
    }
    const feed = [...tasks.values()].flatMap(x => x.stops.slice(0, x.i + (x.courier ? 0 : 1)).map((stop, n) => ({ stop, n, task: x })))
      .sort((a, b) => a.stop.at < b.stop.at ? 1 : a.stop.at > b.stop.at ? -1 : b.n - a.n).slice(0, 12);
    $('feed').replaceChildren(...(feed.length ? feed.map(({ stop, task }) => {
      const li = el('li'), dot = el('i'), div = el('div'); dot.style.background = byKey[stop.room].color;
      div.append(el('b', null, byKey[stop.room].name), short(task.id) + ' · ' + stop.text);
      li.append(dot, div, el('time', null, clockTime(stop.at))); return li;
    }) : [el('li', 'empty', 'Todavía no hay actividad en las últimas 24 horas.')]));
    if ($('pcModal').open && !busyHere()) renderPc();
  }
  // `here`: seguirla desde donde está, sin volver a Recepción (al tocar un muñeco para examinarlo).
  function follow(id, here = false) {
    const task = id !== followed && tasks.get(id);
    autoId = null; camera.reset();
    if (mobile()) autoFollow = !!id;
    followed = id;
    if (id) select(null); else pause(false);
    if (task && !here) { restart(task); showScene(); }
    if (!id) fit();
    refresh();
  }
  function replay(id) {
    const task = tasks.get(id); if (!task) return;
    if (followed !== id) follow(id);
    restart(task); camera.reset(); pause(false); refresh();
  }
  function pause(on) {
    if (on === paused) return;
    if (on) { heldAt = performance.now(); paused = true; } else { held += performance.now() - heldAt; paused = false; }
    if (demo) { demo.pause(on); clearTimeout(timer); if (!on) demoTick(); }
    refresh();
  }
  // En pausa: muestra la tarea en el paso anterior o en el siguiente. Al continuar, sigue desde ahí.
  function step(by) {
    const task = tasks.get(followed); if (!task) return;
    pause(true);
    if (mobile()) camera.reset();
    if (task.courier && by > 0) task.courier = null; // Iba en camino: el siguiente paso es llegar.
    else { task.courier = null; task.i = Math.max(0, Math.min(task.stops.length - 1, task.i + by)); }
    task.since = moment(); refresh();
  }
  const duration = s => s < 60 ? Math.round(s) + ' s' : s < 3600 ? Math.round(s / 60) + ' min' : Math.round(s / 360) / 10 + ' h';
  function renderFollow() {
    const incoming = !followed && !walking && arrival && tasks.get(arrival.id);
    $('arrival').hidden = !incoming;
    if (incoming) $('arrivalText').textContent = 'Entró una tarea nueva: ' + incoming.label;
    const task = tasks.get(followed), bar = $('follow');
    const hidden = !task || walking;
    if (mobile()) lastStatic = -Infinity;
    if (bar.hidden !== hidden) { bar.hidden = hidden; requestAnimationFrame(fit); }
    $('officeHint').hidden = !!task || walking || !!incoming;
    if (!task) return;
    const stop = stopOf(task), done = finished(task);
    $('followName').textContent = short(task.id) + ' · ' + task.label;
    $('followPause').textContent = paused ? 'Continuar' : 'Pausar'; $('followPause').setAttribute('aria-pressed', paused);
    $('followPrev').hidden = $('followNext').hidden = $('followNote').hidden = !paused;
    $('followPrev').disabled = !task.courier && task.i === 0; $('followNext').disabled = settled(task);
    $('followNote').textContent = 'En pausa · paso ' + (task.i + 1) + ' de ' + task.stops.length + ' registrados · ' + new Date(stop.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) + (demo ? '' : ' · Agents sigue trabajando');
    const text = done ? { DELIVERED: 'Entregada', FAILED: 'Terminó con error', CANCELLED: 'Cancelada' }[task.state] + (stop.reason ? '. ' + reasonText(stop.reason) : '')
      : task.courier ? 'Va a ' + byKey[stop.room].name : 'En ' + byKey[stop.room].name + ': ' + stop.text;
    if ($('followText').textContent !== text) $('followText').textContent = text;
    // El muñeco va a velocidad humana: se dice cuánto le falta para alcanzar a la tarea real.
    const behind = task.stops.length - 1 - task.i + (task.courier ? 1 : 0), ended = ['DELIVERED', 'FAILED', 'CANCELLED'].includes(task.state), real = task.courier ? 0 : took(task);
    const steps = behind + (behind === 1 ? ' paso' : ' pasos');
    $('followLag').textContent = done || (!behind && (ended || task.hold)) ? '' : !behind ? (demo ? 'Al día con la demo' : 'Al día con Agents')
      : (ended || task.hold ? 'La tarea ya terminó su trabajo · quedan ' + steps + ' por ver' : 'La tarea real va ' + steps + ' adelante') + (real >= 15 ? ' · acá tardó ' + duration(real) : '');
    // Qué está esperando y cómo sigue: solo cuando ya llegó a su última sala.
    const hold = settled(task) ? task.hold : null;
    $('followHold').hidden = !hold;
    if (hold && $('followHoldText').textContent !== hold.text) $('followHoldText').textContent = hold.text;
    $('followReview').hidden = !hold || hold.who !== 'person' || task.state === 'CORRECTION_REQUIRED' || !!demo;
    $('followReview').href = '/executions?agent=' + encodeURIComponent(task.agent);
    // La barra cambia de alto al pausar: la oficina se acomoda.
    if (bar.offsetHeight !== renderFollow.height) { renderFollow.height = bar.offsetHeight; fit(); }
  }
  function select(key) {
    state.selected = key;
    const i = state.layout.findIndex(b => b.room.key === key); if (i >= 0) state.focusIndex = i;
    $('roomDetail').hidden = !key; if (!key) return;
    $('roomName').textContent = byKey[key].name; $('roomDot').style.background = byKey[key].color; $('roomRole').textContent = byKey[key].desc;
    $('roomNew').hidden = !['recepcion', 'dispatcher'].includes(key);
  }
  const pc = { key: null, view: 'board', open: new Set() };
  function openPc(key, view) {
    pc.key = key; pc.view = view === 'info' ? 'info' : 'board'; renderPc();
    if (!$('pcModal').open) $('pcModal').showModal();
  }
  // ---- Copiar ----
  // JSON con lo mismo que se ve, más los códigos e identificadores completos. No incluye resultados ni credenciales.
  function report(list, room) {
    return JSON.stringify({
      formato: 'dpia-oficina-v1', modo: demo ? 'demo' : 'en_vivo', copiado: new Date().toISOString(), datos_de: demo ? null : updatedAt,
      sala: room || null, workers_conectados: data?.workers || null, totales: data?.totals || null,
      tareas: list.map(x => ({ id: x.id, tarea: x.label, estado: x.state, espera: x.hold || null, agente: x.agent, programacion: x.schedule, skill: x.skill,
        // Todo lo registrado, aunque el muñeco todavía no haya terminado de recorrerlo.
        recorrido: x.stops.map(({ room: sala, at: hora, text: texto, result: resultado, reason: motivo, tool: herramienta }) => ({ sala, hora, texto, herramienta: herramienta || null, resultado, motivo })) })),
    }, null, 2);
  }
  const copied = { key: null, ok: true };
  async function copy(key, text) {
    try { await navigator.clipboard.writeText(text); copied.ok = true; }
    catch (_) {
      // Sin permiso para el portapapeles: se copia desde un campo de texto.
      const area = el('textarea'); area.value = text; area.className = 'copy-area';
      ($('pcModal').open ? $('pcModal') : document.body).append(area); area.select(); copied.ok = document.execCommand('copy'); area.remove();
    }
    copied.key = key; paintCopy();
    clearTimeout(copied.timer); copied.timer = setTimeout(() => { copied.key = null; paintCopy(); }, 2500);
  }
  function paintCopy() {
    document.querySelectorAll('[data-copy]').forEach(b => { b.textContent = copied.key !== b.dataset.copy ? b.dataset.label : copied.ok ? 'Copiado' : 'No se pudo copiar'; });
  }
  function copyButton(key, label, text) {
    const b = el('button', 'copy', label); b.type = 'button'; b.dataset.copy = key; b.dataset.label = label; b.onclick = () => copy(key, text()); return b;
  }
  function replayButton(task) {
    const b = el('button', 'copy', 'Ver desde Recepción'); b.type = 'button';
    b.onclick = () => { $('pcModal').close(); replay(task.id); }; return b;
  }
  // Redibujar borraría lo que se está seleccionando o el botón que se está tocando.
  let pressing = false;
  $('pcView').addEventListener('pointerdown', () => { pressing = true; });
  for (const name of ['pointerup', 'pointercancel']) addEventListener(name, () => setTimeout(() => { pressing = false; }));
  function busyHere() {
    const selection = getSelection();
    return pressing || (!selection.isCollapsed && $('pcView').contains(selection.anchorNode));
  }
  // Cambia solo lo que es distinto: lo demás queda en su lugar, así no se pierde un clic ni el foco.
  function patch(host, wanted) {
    const before = new Map([...host.children].map(n => [n.dataset.key, n]));
    wanted.forEach((node, i) => {
      node.dataset.key = node.dataset.id || node.dataset.copy || node.textContent;
      node.content = node.innerHTML;
      const old = before.get(node.dataset.key), use = old && old.content === node.content ? old : node;
      if (use === node && old && host.children[i] === old) old.replaceWith(node);
      else if (host.children[i] !== use) host.insertBefore(use, host.children[i] || null);
    });
    while (host.children.length > wanted.length) host.lastChild.remove();
  }
  // Todo lo que puede hacer una sala, qué se está usando ahora y cómo probarlo.
  function alternatives(key, offline) {
    const list = (demo ? demo.tools : tools)?.filter(x => x.room === key);
    const title = el('h3', null, 'Qué puede hacer esta sala');
    if (!list) return [title, el('p', null, 'No se pudieron leer las operaciones.')];
    return [title, ...(offline ? [el('p', null, 'El worker no dio señales en el último minuto: por ahora no puede tomar tareas.')] : []), ...list.map(item => {
      const used = [...tasks.values()].filter(x => x.stops.some(s => s.tool === item.id));
      // Lo que dice el motor, aunque se esté reproduciendo el recorrido de esa tarea.
      const now = used.filter(x => x.stops.at(-1).tool === item.id && x.stops.at(-1).result === 'active');
      const card = el('div', 'tool'); card.dataset.id = item.id;
      const text = el('div'), state = el('span', 'tool-state', now.length ? 'En uso por ' + now.map(x => short(x.id)).join(', ')
        : item.enabled === false ? 'Conexión desactivada' : item.enabled ? 'Disponible' : 'Sin comprobar');
      state.dataset.state = now.length ? 'busy' : item.enabled === false ? 'off' : item.enabled ? 'on' : 'unknown';
      text.append(el('b', null, item.name), el('small', null, item.text + (used.length ? ' Se usó en ' + (used.length === 1 ? '1 tarea.' : used.length + ' tareas.') : '')));
      card.append(text, state);
      if (item.operation) {
        const b = el('button', 'copy', demo ? 'Probar' : 'Iniciar'); b.type = 'button'; b.setAttribute('aria-label', (demo ? 'Probar ' : 'Iniciar ') + item.name);
        b.onclick = () => { $('pcModal').close(); newTask.open(item.operation); }; card.append(b);
      }
      return card;
    })];
  }
  function renderPc() {
    const room = byKey[pc.key], board = boards[pc.key] || { tasks: [], here: [] }, offline = data && WORKERS.includes(pc.key) && !data.workers[pc.key];
    $('pcModal').style.setProperty('--room', room.color);
    $('pcTitle').textContent = room.name; $('pcSub').textContent = room.desc;
    $('pcStatus').textContent = offline ? 'Sin conexión' : board.working ? 'Trabajando' : 'Sin tareas activas'; $('pcStatus').dataset.busy = !!board.working && !offline;
    $('pcUpdated').textContent = demo ? 'Datos de ejemplo' : mobile() && paused ? 'Vista en pausa · Agents sigue trabajando' : updatedAt ? 'Actualizado ' + clockTime(updatedAt) : '';
    document.querySelectorAll('.pc-apps button').forEach(b => b.setAttribute('aria-selected', b.dataset.view === pc.view));
    if (pc.view === 'info') {
      const nodes = [el('h3', null, 'Qué hace esta sala'), el('p', null, room.desc)];
      if (WORKERS.includes(pc.key)) nodes.push(el('p', null, offline ? 'El worker no dio señales en el último minuto. Las tareas de esta sala esperan en la cola.' : 'El worker está conectado.'));
      $('pcView').replaceChildren(...nodes); return;
    }
    const focused = document.activeElement?.closest?.('details')?.dataset.id, focusedCopy = document.activeElement?.dataset?.copy;
    const listed = board.tasks.slice().reverse().sort((a, b) => (b.id === followed) - (a.id === followed));
    const nodes = listed.map(x => {
      const d = el('details'); d.dataset.id = x.id; d.open = pc.open.has(x.id);
      d.ontoggle = () => d.open ? pc.open.add(x.id) : pc.open.delete(x.id);
      const ol = el('ol');
      // Todo lo registrado. Lo que el muñeco todavía no recorrió va atenuado.
      const reached = x.i + (x.courier ? 0 : 1);
      x.stops.forEach((s, n) => ol.append(el('li', n < reached ? null : 'ahead', clockTime(s.at) + ' · ' + byKey[s.room].name + ': ' + s.text + (s.reason ? '. ' + reasonText(s.reason) : ''))));
      if (mobile()) {
        const visit = x.stops.slice(0, x.i + (x.courier ? 0 : 1)).reverse().find(s => s.room === pc.key);
        const result = {done:'Completada', waiting:'En espera', active:'En curso', error:'Con error'};
        if (visit) d.append(el('p', null, [visit.text, result[visit.result] || visit.result,
          visit.reason && reasonText(visit.reason)].filter(Boolean).join(' · ')));
      }
      const a = el('a', null, x.state === 'DELIVERED' ? 'Ver el resultado en Ejecuciones' : 'Ver en Ejecuciones'); a.href = '/executions?agent=' + encodeURIComponent(x.agent);
      if (demo) a.hidden = true;
      d.append(el('summary', null, short(x.id) + ' · ' + x.label + ' · ' + (finished(x) ? { DELIVERED: 'Entregada', FAILED: 'Con error', CANCELLED: 'Cancelada' }[x.state] : where(x))), ol, copyButton(x.id, 'Copiar recorrido', () => report([x])), replayButton(x), a);
      if (x.hold && settled(x)) d.append(el('p', 'hold', x.hold.title + '. ' + x.hold.text));
      return d;
    });
    const extra = WORKERS.includes(pc.key) ? alternatives(pc.key, offline) : [];
    if (pc.key === 'recepcion' && data?.upcoming.length) extra.push(el('h3', null, 'Próximas programadas'),
      ...data.upcoming.map(u => el('p', null, new Date(u.at).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' }) + ' · ' + u.label)));
    if (pc.key === 'planner') {
      const list = demo ? DEMO_SKILLS : skills;
      extra.push(el('h3', null, 'Skills disponibles'), ...(list === null ? [el('p', null, 'No se pudieron leer las skills.')] : list.map(s => {
        const p = el('p', null, s.text ? ': ' + s.text : ''); p.prepend(el('b', null, s.name)); return p;
      })));
      if (!demo) { const a = el('a', null, 'Administrar mis skills'); a.href = '/skills'; extra.push(a); }
    }
    if (listed.length) extra.push(copyButton('sala', 'Copiar todas (' + listed.length + ')', () => report(listed, pc.key)));
    patch($('pcView'), [...extra, el('h3', null, 'Tareas que pasaron por acá'), ...(nodes.length ? nodes : [el('p', null, 'Ninguna tarea en curso ni de las últimas 24 horas pasó por esta sala.')])]);
    if (copied.key) paintCopy();
    if (focusedCopy) $('pcView').querySelector('[data-copy="' + focusedCopy + '"]')?.focus({ preventScroll: true });
    else if (focused) $('pcView').querySelector('[data-id="' + focused + '"] summary')?.focus({ preventScroll: true });
  }
  document.querySelectorAll('.pc-apps button').forEach(b => { b.onclick = () => { pc.view = b.dataset.view; renderPc(); }; });
  $('pcClose').onclick = () => $('pcModal').close();
  $('openPc').onclick = () => openPc(state.selected);
  $('closeRoom').onclick = () => select(null);
  $('followStop').onclick = () => follow(null);
  document.querySelectorAll('.of-speed select').forEach((select, i, all) => { select.onchange = () => { speed = Number(select.value); all.forEach(other => { other.value = select.value; }); }; });
  $('followZoom').onclick = () => { closeUp = !closeUp; $('followZoom').textContent = closeUp ? 'Ver toda la oficina' : 'Acercar'; camera.reset(); fit(); };
  $('arrivalFollow').onclick = () => { if (arrival) follow(arrival.id); };
  $('followReplay').onclick = () => replay(followed);
  $('followPause').onclick = () => pause(!paused);
  $('followPrev').onclick = () => step(-1); $('followNext').onclick = () => step(1);
  $('followRoute').onclick = () => { const task = tasks.get(followed); if (task) { pc.open.add(task.id); openPc(task.stops[0].room); $('pcView').scrollTop = 0; } };
  $('followCopy').onclick = () => { const task = tasks.get(followed); if (task) copy('seguida', report([task])); };

  // ---- Skills y tareas nuevas ----
  const BUILTIN = { 'commercial-search': 'compara ofertas de productos y proveedores, con precios y enlaces.', 'business-creation': 'arma un plan de negocio, con costos, permisos y lanzamiento.' };
  const DEMO_SKILLS = Object.entries(BUILTIN).map(([slug, text]) => ({ slug, name: slug, text }));
  const API = '/api/agents/v1';
  let skills = [], tools = null, askedSkills = false;
  async function call(path, options = {}) {
    const response = await fetch(API + path, { credentials: 'same-origin', cache: 'no-store', ...options,
      headers: { Accept: 'application/json', ...(options.body ? { 'Content-Type': 'application/json', 'X-DPIA-Action': 'manage-agents' } : {}), ...options.headers } });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw Object.assign(new Error(body.error || 'http_' + response.status), { status: response.status });
    return body;
  }
  async function loadSkills() {
    try {
      const found = await call('/skills');
      skills = [...found.builtin.map(s => ({ slug: s.slug, name: s.slug, text: BUILTIN[s.slug] || '' })),
        ...found.items.filter(s => s.enabled).map(s => ({ slug: s.slug, name: s.name, text: s.description || '' }))];
    } catch (_) { skills = null; }
  }
  const newTask = window.createNewTask({
    demo: () => demo, call,
    skills: async () => { if (demo) return DEMO_SKILLS; await loadSkills(); return skills || []; },
    launchDemo: choice => { pause(false); launched.add(demo.launch(choice)); clearTimeout(timer); demoTick(); },
    sending: on => { sending = on; },
    sent: id => { pause(false); if (id) launched.add(id); poll(); },
  });
  $('newTaskOpen').onclick = $('roomNew').onclick = () => newTask.open();

  // ---- Consulta ----
  function status(kind) {
    $('badge').className = 'of-badge' + ({ live: ' live', demo: '', wait: '' }[kind] ?? ' off');
    $('badge').textContent = kind === 'live' ? 'En vivo' : kind === 'demo' ? 'Demostración' : kind === 'wait' ? 'Conectando…' : kind === 'login' ? 'Sin sesión' : 'Sin conexión';
  }
  // Vacía la oficina: al cerrar la sesión o al cambiar entre demo y en vivo no queda nada del estado anterior.
  function clear() {
    pending.length = 0; newest = arrival = null; autoId = null; autoFollow = true; camera.reset();
    data = null; version = ''; followed = null; if (paused) { held += performance.now() - heldAt; paused = false; } tasks.clear(); marks.clear(); pc.open.clear();
    for (const key of Object.keys(flash)) delete flash[key];
    $('pcModal').close(); select(null); rebuild(); renderFollow();
    ['mRun', 'mWait', 'mReview', 'mDone', 'mFail'].forEach(id => { $(id).textContent = '–'; });
    $('tasks').replaceChildren(); $('feed').replaceChildren();
  }
  async function setDemo(on) {
    let recorded;
    if (on) {
      $('demoToggle').disabled = true;
      try { const response = await fetch($('demoToggle').dataset.source); if (!response.ok) throw new Error('demo'); recorded = await response.json(); }
      catch (_) { $('notice').textContent = 'No se pudo abrir la demo. Probá de nuevo.'; return; }
      finally { $('demoToggle').disabled = false; }
    }
    clearTimeout(timer); run++; loading = false;
    demo = on ? window.createOfficeDemo(recorded) : null;
    clear();
    document.body.classList.toggle('is-demo', on);
    $('demoBanner').hidden = !on; $('newTaskOpen').hidden = !on; $('loadError').hidden = true; $('notice').textContent = '';
    $('demoToggle').textContent = on ? 'Salir de la demo' : 'Ver demo'; $('demoToggle').setAttribute('aria-pressed', on);
    status(on ? 'demo' : 'wait'); launched.clear();
    if (on) demoTick(); else poll();
  }
  function demoTick() {
    if (!demo || paused) return;
    apply(demo.snapshot());
    timer = setTimeout(demoTick, 1000);
  }
  $('demoToggle').onclick = () => setDemo(!demo);
  function fail(login) {
    $('newTaskOpen').hidden = login;
    status(login ? 'login' : 'error');
    if (login) clear();
    // Un corte pasajero no borra lo último que se vio, pero se avisa que quedó viejo.
    $('notice').textContent = data ? 'No se pudo actualizar. Lo que ves es de las ' + clockTime(updatedAt) + '.' : '';
    $('loadError').hidden = !!data;
    $('loadTitle').textContent = login ? 'Iniciá sesión para ver tu oficina' : 'No pudimos cargar tu oficina';
    $('loadText').textContent = login ? 'Tus tareas solo se muestran con tu sesión de DPIA Agents.' : 'Hubo un problema al leer tus tareas. Se reintenta solo cada 30 segundos.';
    $('loadRetry').hidden = login; $('loadLogin').hidden = !login;
  }
  async function poll() {
    clearTimeout(timer);
    if (demo || loading || document.hidden) return;
    loading = true;
    const mine = ++run;
    let wait = POLL;
    try {
      const response = await fetch('/api/agents/v1/office' + (version ? '?version=' + version : ''), { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } });
      const next = response.ok ? await response.json() : null;
      if (mine !== run) return;
      signedOut = response.status === 401;
      if (!next) throw new Error('office');
      updatedAt = new Date().toISOString(); version = next.version;
      $('loadError').hidden = true; status('live'); $('newTaskOpen').hidden = false;
      if (!askedSkills) { askedSkills = true; loadSkills(); call('/office/operations').then(found => { tools = found.tools; }).catch(() => {}); }
      if (!next.unchanged) {
        if (pending.length || (camera.media.matches && paused)) pending.push(next);
        else apply(next);
      }
      $('notice').textContent = data.truncated ? 'Tenés muchas tareas abiertas: se dibujan las 40 más recientes. Los totales las cuentan todas.' : '';
    } catch (_) {
      if (mine !== run) return;
      fail(signedOut); wait = POLL_ERROR;
    }
    loading = false;
    if (!signedOut) timer = setTimeout(poll, wait);
  }
  $('loadRetry').onclick = poll;
  // Sin mirar la pestaña no se consulta. Al volver se pide enseguida.
  document.addEventListener('visibilitychange', () => { if (demo) return; if (document.hidden) clearTimeout(timer); else poll(); });

  canvas.addEventListener('pointerdown', () => { state.keyNav = false; });
  function courierAt(clientX, clientY) {
    const p = toWorld(clientX, clientY);
    return [...tasks.values()].find(x => x.courier && x.spot && Math.abs(p.sx - x.spot.x) < 20 && p.sy < x.spot.y + 10 && p.sy > x.spot.y - 70);
  }
  canvas.addEventListener('click', e => {
    const walker = courierAt(e.clientX, e.clientY);
    // Tocar un muñeco lo detiene para examinarlo; tocarlo otra vez lo deja seguir.
    if (walker) { const again = paused && walker.id === followed; follow(walker.id, true); pause(!again); return; }
    const b = boardAt(e.clientX, e.clientY) || chatAt(e.clientX, e.clientY);
    if (b) { select(b.room.key); openPc(b.room.key); return; }
    const room = roomAt(e.clientX, e.clientY); select(room ? room.room.key : null);
  });
  canvas.addEventListener('mousemove', e => {
    const chat = chatAt(e.clientX, e.clientY), board = chat ? null : boardAt(e.clientX, e.clientY);
    state.hoverChat = chat?.room.key || null; state.hoverBoard = board?.room.key || null;
    canvas.style.cursor = courierAt(e.clientX, e.clientY) || chat || board || roomAt(e.clientX, e.clientY) ? 'pointer' : 'default';
  });
  canvas.addEventListener('keydown', e => {
    const n = state.layout.length, d = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (d) state.focusIndex = (state.focusIndex + d + n) % n;
    else if (e.key === 'Enter' || e.key === ' ') { const k = state.layout[state.focusIndex].room.key; select(k); openPc(k); }
    else if (e.key === 'Escape') select(null); else return;
    state.keyNav = true; e.preventDefault();
  });
  function setWalk(on) {
    walking = on; camera.show(mobile()); camera.reset(); fit();
    if (on && !use3D) toggleScene(true);
    $('sceneTools').hidden = on; $('walkPanel').hidden = !on; $('officeHint').hidden = on; canvas.inert = on;
    walk.reset(); if (on) { select(null); walk.sync(ROOMS); $('walkPanel').focus({ preventScroll: true }); }
    renderFollow();
  }
  import('./escena.js').then(async ({ createOffice }) => {
    scene = createOffice(canvas, paintSign);
    $('turnLeft').onclick = () => adjustView(-.15, 1); $('turnRight').onclick = () => adjustView(.15, 1);
    $('zoomIn').onclick = () => adjustView(0, 1.2); $('zoomOut').onclick = () => adjustView(0, 1 / 1.2);
    $('fitOffice').onclick = () => toggleScene(use3D); $('sceneMode').onclick = () => toggleScene(!use3D);
    scene.layer.addEventListener('webglcontextlost', () => { if (walking) setWalk(false); toggleScene(false); $('sceneTools').hidden = true; });
    toggleScene(true);
    const { createWalk } = await import('./pasillo.js');
    walk = createWalk(scene.renderer, roleOf, select, openPc, reduceMotion, { hits: () => scene.hits, sales, salesEnabled: () => false, overChat: overWalkChat,
      onTap: (e, room) => { if (!overWalkChat(e)) return false; openPc(room.key); return true; }, onHit: (kind, room) => openPc(room.key) });
    $('walkStart').hidden = false; $('walkStart').onclick = () => setWalk(true); $('walkMap').onclick = () => setWalk(false);
  }).catch(error => console.warn('Se mantiene la vista 2D.', error));

  camera.media.addEventListener('change', () => {
    if (!mobile() && autoId && followed === autoId) follow(null);
    camera.reset(); autoFollow = true;
    computeLayout(); refresh();
  });
  new ResizeObserver(computeLayout).observe(canvas);
  computeLayout(); rebuild();
  requestAnimationFrame(loop);
  poll();
})();
