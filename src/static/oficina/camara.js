// Adaptador de la vista compartida. No consulta el motor ni genera paradas.
window.createOfficeCamera = function ({ canvas, rooms, pitch, iso, along, selectRoom, inspect, resume, invalidate }) {
  const panel = document.getElementById('mobileOffice');
  const media = matchMedia('(max-width: 600px), (max-width: 980px) and (max-height: 540px) and (pointer: coarse)');
  const map = panel.querySelector('.of-map');
  const marker = map.querySelector('i');
  const trail = map.querySelector('polyline');
  const title = panel.querySelector('strong');
  const back = panel.querySelector('.of-auto');
  const cols = Math.max(...rooms.map(r => r.c)) + 1;
  const rows = Math.max(...rooms.map(r => r.r)) + 1;
  const ordered = [...rooms].sort((a,b) => a.r - b.r || a.c - b.c);
  const buttons = new Map();
  let active = ordered[0], manual = null, center, last, signature, start;
  map.style.setProperty('--cols', cols);
  map.style.setProperty('--rows', rows);
  map.querySelector('svg').setAttribute('viewBox', '0 0 ' + cols * 32 + ' ' + rows * 32);
  for (const room of ordered) {
    const button = document.createElement('button');
    button.type = 'button';
    button.title = room.name;
    button.textContent = room.name.slice(0, 3);
    button.setAttribute('aria-label', room.name);
    button.style.gridArea = (room.r + 1) + ' / ' + (room.c + 1);
    button.onclick = () => visit(room);
    map.append(button);
    buttons.set(room.key, button);
  }
  function visit(room) {
    manual = room;
    selectRoom(room.key);
    invalidate();
  }
  function reset() {
    manual = center = signature = start = null;
    active = ordered[0];
    invalidate();
  }
  back.onclick = () => { manual = null; selectRoom(null); resume(); invalidate(); };
  panel.querySelector('.of-inspect').onclick = () => inspect(active.key);
  canvas.addEventListener('pointerdown', e => {
    start = !panel.hidden && e.isPrimary && e.pointerType === 'touch' ? e : null;
  });
  canvas.addEventListener('pointercancel', () => { start = null; });
  canvas.addEventListener('pointerup', e => {
    if (!start || e.pointerId !== start.pointerId) return;
    const dx = e.clientX - start.clientX, dy = e.clientY - start.clientY;
    start = null;
    if (Math.abs(dx) < Math.max(35, Math.abs(dy) * 1.4)) return;
    visit(ordered[(ordered.indexOf(active) - Math.sign(dx) + rooms.length) % rooms.length]);
    // El click sintético del mismo gesto no debe abrir una computadora.
    const cancel = event => event.stopImmediatePropagation();
    canvas.addEventListener('click', cancel, {capture:true, once:true});
    setTimeout(() => canvas.removeEventListener('click', cancel, true), 300);
  });
  function frame(view, task, time, now, zoom, reduced) {
    const stop = task?.stops[task.i], courier = task?.courier;
    const here = stop && rooms.find(r => r.key === stop.room);
    active = manual || here || active;
    const point = courier && along(courier.path, Math.min(1, (now - courier.start) / courier.dur));
    const target = point && !manual ? iso(...point, 44) : iso(active.c * pitch + 3, active.r * pitch + 3, 32);
    const blend = !center || reduced ? 1 : 1 - Math.exp(-(time - last) / 135);
    last = time;
    if (!center) center = target;
    center.x += (target.x - center.x) * blend;
    center.y += (target.y - center.y) * blend;
    const scale = zoom * Math.min(canvas.width / 410, canvas.height / 310);
    Object.assign(view, {scale, ox:canvas.width / 2 - center.x * scale, oy:canvas.height / 2 - center.y * scale});
    const key = [active.key, manual?.key, task?.id, task?.i, !!courier].join(':');
    if (signature !== key) {
      signature = key;
      title.textContent = active.name;
      back.textContent = manual ? 'Volver a seguir' : task ? 'En seguimiento' : 'Seguir tarea';
      back.disabled = !manual && !!task;
      const visited = task ? task.stops.slice(0, task.i + (courier ? 0 : 1)) : [];
      const keys = new Set(visited.map(s => s.room));
      for (const [id, button] of buttons) {
        button.setAttribute('aria-current', id === active.key);
        button.classList.toggle('visited', keys.has(id));
      }
      trail.setAttribute('points', visited.map(s => {
        const r = rooms.find(room => room.key === s.room);
        return (r.c * 32 + 16) + ',' + (r.r * 32 + 21);
      }).join(' '));
      marker.hidden = !here;
    }
    if (here) {
      marker.style.left = 100 * (point ? (point[0] + .5) / pitch : here.c + .5) / cols + '%';
      marker.style.top = 100 * (point ? (point[1] + .5) / pitch : here.r + 21/32) / rows + '%';
    }
  }
  return { media, frame, reset, visit, show(on) {
    panel.hidden = !on;
    canvas.parentElement.classList.toggle('of-mobile', on);
  }};
};
