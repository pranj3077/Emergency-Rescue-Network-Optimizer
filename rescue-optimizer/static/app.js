const $ = s => document.querySelector(s);
const api = (u, b) => fetch(u, b && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b) })
  .then(async r => { const j = await r.json().catch(() => ({})); if (r.status === 401 && u !== '/api/me') showAuth(); if (!r.ok) throw new Error(j.error || 'Request failed (' + r.status + ')'); return j; });
const NAMES = { dijkstra: "Dijkstra's", astar: 'A* Search', bidir: 'Bidirectional Dijkstra' };
const COL = { hospital: '#2563eb', fire: '#ea580c', ambulance: '#16a34a' };
const ICON = { hospital: '🏥', fire: '🚒', ambulance: '🚑' };
const LAND = { 'Shivajinagar': [18.5308, 73.8475], 'Pune Railway Station': [18.5285, 73.8743], 'Swargate': [18.5018, 73.8636], 'Deccan Gymkhana': [18.5167, 73.8409],
  'Kothrud': [18.5074, 73.8077], 'Hadapsar': [18.5089, 73.9259], 'Viman Nagar': [18.5679, 73.9143], 'Kharadi': [18.5513, 73.94], 'Katraj': [18.4575, 73.8677],
  'Koregaon Park': [18.5362, 73.893], 'Camp (MG Road)': [18.516, 73.878], 'Aundh': [18.558, 73.8075], 'Baner': [18.559, 73.7868], 'Wakad': [18.599, 73.76],
  'Hinjewadi': [18.591, 73.7389], 'Pimpri': [18.6279, 73.8009], 'Magarpatta City': [18.5144, 73.93] };

let vehicle = 'ambulance', acc = null, accMarker, last = false;
const map = L.map('map', { zoomControl: true }).setView([18.5204, 73.8567], 12);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' }).addTo(map);
const facL = { hospital: L.layerGroup().addTo(map), fire: L.layerGroup().addTo(map), ambulance: L.layerGroup().addTo(map) };
const modL = L.layerGroup().addTo(map), mstL = L.layerGroup().addTo(map), routeL = L.layerGroup().addTo(map);
const legend = L.control({ position: 'bottomright' });
legend.onAdd = () => { const d = L.DomUtil.create('div', 'legend');
  d.innerHTML = '<b style="border-color:#dc2626"></b>Fastest route<br><b style="border-color:#2563eb;border-top-style:dashed"></b>Alternative<br><b style="border-color:#16a34a;border-top-style:dashed"></b>To hospital<br><b style="border-color:#7c3aed;border-top-style:dotted"></b>MST<br>🏥 🚒 🚑 💥 accident'; return d; };
legend.addTo(map);

// ---------- boot / data loading
async function boot() {
  $('#retry').hidden = true;
  for (;;) {
    const s = await api('/api/status').catch(() => ({ state: 'importing', msg: 'Waiting for server…' }));
    if (s.state === 'ready') { $('#boot').hidden = true; $('#netinfo').textContent = `${s.edges.toLocaleString()} road segments · OSM data`; break; }
    if (s.state === 'error') { $('#bootmsg').textContent = s.error; $('#retry').hidden = false; document.querySelector('.spin').hidden = true; return; }
    $('#bootmsg').textContent = s.msg || 'Starting…'; await new Promise(r => setTimeout(r, 1500));
  }
  const fac = await api('/api/facilities');
  fac.forEach(f => {
    const m = L.circleMarker([f.lat, f.lng], { radius: 7, color: '#fff', weight: 2, fillColor: COL[f.type], fillOpacity: .95 }).addTo(facL[f.type]);
    m.bindPopup(`<b>${ICON[f.type]} ${f.name}</b><br><button onclick="setAcc(${f.lat},${f.lng},'${f.name.replace(/'/g, '’').replace(/"/g, '')}')">Report accident here</button>`);
  });
  loadMods(); refresh();
}
$('#retry').onclick = async () => { document.querySelector('.spin').hidden = false; await api('/api/import', { force: true }); boot(); };

// ---------- location
function setAcc(lat, lng, label) {
  map.closePopup(); acc = { lat, lng, label: label || `Point ${lat.toFixed(4)}, ${lng.toFixed(4)}` };
  if (accMarker) map.removeLayer(accMarker);
  accMarker = L.marker([lat, lng], { icon: L.divIcon({ className: 'pin', html: '💥', iconSize: [28, 28] }) }).addTo(map);
  $('#chosen').textContent = '📍 ' + acc.label; routeL.clearLayers();
}
$('#land').innerHTML = '<option value="">Quick pick: popular areas…</option>' + Object.keys(LAND).map(k => `<option>${k}</option>`).join('');
$('#land').onchange = e => { const p = LAND[e.target.value]; if (p) { setAcc(p[0], p[1], e.target.value); map.setView(p, 14); } };
async function search() {
  const q = $('#q').value.trim(); if (!q) return;
  const u = 'https://nominatim.openstreetmap.org/search?format=json&limit=5&bounded=1&viewbox=73.72,18.65,73.98,18.43&q=' + encodeURIComponent(q + ', Pune');
  try {
    const r = await (await fetch(u)).json();
    $('#sugg').innerHTML = r.length ? r.map((x, i) => `<button data-i="${i}">${x.display_name.split(',').slice(0, 3).join(',')}</button>`).join('') : '<div class="muted">No match in Pune.</div>';
    $('#sugg').querySelectorAll('button').forEach(b => b.onclick = () => { const x = r[b.dataset.i]; setAcc(+x.lat, +x.lon, x.display_name.split(',').slice(0, 2).join(',')); map.setView([+x.lat, +x.lon], 15); $('#sugg').innerHTML = ''; });
  } catch (e) { $('#sugg').innerHTML = '<div class="muted">Search unavailable — click the map instead.</div>'; }
}
$('#qgo').onclick = search; $('#q').onkeydown = e => { if (e.key === 'Enter') search(); };
document.querySelectorAll('.seg button').forEach(b => b.onclick = () => { vehicle = b.dataset.v; document.querySelectorAll('.seg button').forEach(x => x.classList.toggle('on', x === b)); });

map.on('click', async e => {
  if (!$('#blockmode').checked) return setAcc(e.latlng.lat, e.latlng.lng);
  try {
    const r = await api(`/api/nearest-edge?lat=${e.latlng.lat}&lng=${e.latlng.lng}`);
    L.popup().setLatLng(e.latlng).setContent(`<b>${r.name}</b> (${r.hw})<br>${r.km} km · ${r.minutes} min` + (r.blocked ? ' · BLOCKED' : r.traffic > 1 ? ` · traffic ×${r.traffic}` : '') +
      `<br><button onclick="setEdge(${r.id},1,1)">Block</button> <button onclick="setEdge(${r.id},2.5,0)">Heavy traffic ×2.5</button> <button onclick="setEdge(${r.id},1,0)">Clear</button>`).openOn(map);
  } catch (err) { L.popup().setLatLng(e.latlng).setContent(err.message).openOn(map); }
});
async function setEdge(id, traffic, blocked) { map.closePopup(); await api('/api/edge', { id, traffic, blocked }); await loadMods(); if (last) find(); }
async function loadMods() {
  modL.clearLayers();
  (await api('/api/edges/modified')).forEach(e => L.polyline(e.geom, e.blocked ? { color: '#111', weight: 7, dashArray: '2 8' } : { color: '#f59e0b', weight: 7, opacity: .8 })
    .bindTooltip(`${e.name || 'Road'}: ${e.blocked ? 'BLOCKED' : 'traffic ×' + e.traffic}`).addTo(modL));
}
$('#reset').onclick = async () => { await api('/api/reset', {}); await loadMods(); if (last) find(); };
['hospital', 'fire', 'ambulance'].forEach(t => $('#l-' + t).onchange = e => e.target.checked ? facL[t].addTo(map) : map.removeLayer(facL[t]));

// ---------- routing
async function find() {
  $('#err').textContent = '';
  if (!acc) { $('#err').textContent = 'Choose an accident location first (click the map or search).'; return; }
  const go = $('#go'); go.disabled = true; go.textContent = 'Calculating…';
  try {
    const algo = $('#algo').value, r = await api('/api/route', { lat: acc.lat, lng: acc.lng, vehicle, algo, label: acc.label });
    last = true; routeL.clearLayers(); const m = r.main, all = [m.path];
    if (r.alt) { L.polyline(r.alt.path, { color: '#2563eb', weight: 5, dashArray: '10 8', opacity: .85 }).addTo(routeL); all.push(r.alt.path); }
    if (r.hospital) { L.polyline(r.hospital.path, { color: '#16a34a', weight: 5, dashArray: '10 8' }).addTo(routeL); all.push(r.hospital.path); }
    L.polyline(m.path, { color: '#fff', weight: 10 }).addTo(routeL); L.polyline(m.path, { color: '#dc2626', weight: 6 }).addTo(routeL);
    L.polyline([[r.station.lat, r.station.lng], m.path[0]], { color: '#6b7280', weight: 2, dashArray: '3 5' }).addTo(routeL);
    L.polyline([m.path[m.path.length - 1], r.accident], { color: '#6b7280', weight: 2, dashArray: '3 5' }).addTo(routeL);
    L.marker([r.station.lat, r.station.lng], { icon: L.icon({ iconUrl: r.vehicle === 'fire' ? 'fire.svg' : 'ambulance.svg', iconSize: [40, 40], iconAnchor: [20, 20] }) })
      .bindTooltip('Dispatch: ' + r.station.name, { permanent: true, direction: 'top', offset: [0, -14] }).addTo(routeL);
    map.fitBounds(L.latLngBounds(all.flat()).pad(.2));
    $('#results').hidden = false;
    $('#best').innerHTML = `<div class="best"><div class="eta">${m.minutes}<small>min · ${m.km} km</small></div>
      <b>${NAMES[algo]}</b><span class="badge">Recommended</span><br>From <b>${r.station.name}</b><br>to <b>${acc.label}</b>
      ${r.alt ? `<br><span class="alt">Alternative: ${r.alt.minutes} min · ${r.alt.km} km (blue dashed)</span>` : ''}
      ${r.hospital ? `<br><span class="hosp">Then to ${r.hospital.name}: ${r.hospital.minutes} min · ${r.hospital.km} km (green dashed)</span>` : ''}
      ${r.snap_m > 150 ? `<br><small class="muted">Location snapped to the nearest mapped road (${r.snap_m} m away).</small>` : ''}</div>`;
    const fast = Math.min(...Object.values(r.table).map(v => v.micros));
    $('#cmp').innerHTML = '<tr><th>Algorithm</th><th>Time</th><th>Km</th><th>Nodes explored</th><th>µs</th></tr>' +
      Object.entries(r.table).map(([k, v]) => `<tr class="${k === algo ? 'sel' : ''}"><td>${NAMES[k]}</td><td>${v.minutes} min</td><td>${v.km}</td><td>${v.explored.toLocaleString()}</td><td>${v.micros.toLocaleString()}${v.micros === fast ? ' ⚡' : ''}</td></tr>`).join('');
    $('#steps').innerHTML = m.steps.map(s => `<li>${s.name} — ${s.km} km</li>`).join('') || '<li>Station is at the accident location.</li>';
    refresh();
  } catch (e) { $('#err').textContent = e.message; }
  go.disabled = false; go.textContent = '🔍 Find fastest route';
}
$('#go').onclick = find;

// ---------- MST
async function drawMst() {
  mstL.clearLayers(); $('#mstinfo').textContent = '';
  if (!$('#mst').checked) return;
  $('#mstinfo').textContent = 'Computing…';
  try {
    const m = await api('/api/mst?kind=' + $('#mstkind').value);
    m.links.forEach(l => L.polyline(l.path, { color: '#7c3aed', weight: 4, dashArray: '2 8' }).bindTooltip(`${l.a} → ${l.b}: ${l.minutes} min`).addTo(mstL));
    $('#mstinfo').textContent = `MST links ${m.nodes} facilities with ${m.links.length} roads, total ${m.total} min (purple dotted).`;
  } catch (e) { $('#mstinfo').textContent = e.message; }
}
$('#mst').onchange = drawMst; $('#mstkind').onchange = drawMst;

// ---------- stats / analytics
async function refresh() {
  const s = await api('/api/stats');
  $('#s-a').textContent = s.ambulance; $('#s-f').textContent = s.fire; $('#s-h').textContent = s.hospitals; $('#s-avg').textContent = s.avg ? s.avg + ' min' : '–';
  const mx = Math.max(1, ...s.by_vehicle.map(v => v.n));
  $('#byv').innerHTML = s.by_vehicle.map(v => `<div><span style="width:80px">${v.vehicle}</span><i style="width:${v.n / mx * 220}px"></i>${v.n} requests · avg ${v.avg} min</div>`).join('') || '<p class="muted">No dispatches yet — run a route from the dashboard.</p>';
  $('#hist').innerHTML = '<tr><th>Time (UTC)</th><th>User</th><th>Vehicle</th><th>Location</th><th>Dispatched from</th><th>Algorithm</th><th>Min</th><th>Km</th></tr>' +
    s.history.map(h => `<tr><td>${h.ts}</td><td>${h.username || '-'}</td><td>${h.vehicle}</td><td>${h.location}</td><td>${h.station}</td><td>${NAMES[h.algo]}</td><td>${h.minutes}</td><td>${h.km}</td></tr>`).join('');
}
$('#clear').onclick = async () => { await api('/api/clear-history', {}); refresh(); };
document.querySelectorAll('nav button').forEach(b => b.onclick = () => {
  document.querySelectorAll('nav button').forEach(x => x.classList.toggle('active', x === b));
  document.querySelectorAll('.view').forEach(v => v.hidden = v.id !== b.dataset.view);
  if (b.dataset.view === 'home') setTimeout(() => map.invalidateSize(), 50); else refresh();
});

// ---------- authentication (login first, then the app)
let mode = 'login', booted = false;
function showAuth() { $('#auth').hidden = false; $('#boot').hidden = true; }
function enter(name) {
  $('#auth').hidden = true; $('#who').textContent = name;
  if (!booted) { booted = true; $('#boot').hidden = false; boot(); } else { $('#boot').hidden = true; refresh(); }
}
document.querySelectorAll('.tab').forEach(b => b.onclick = () => {
  mode = b.dataset.mode; document.querySelectorAll('.tab').forEach(x => x.classList.toggle('on', x === b));
  $('#authgo').textContent = mode === 'login' ? 'Login' : 'Create account'; $('#autherr').textContent = '';
  $('#ap').autocomplete = mode === 'login' ? 'current-password' : 'new-password';
});
$('#authform').onsubmit = async e => {
  e.preventDefault(); $('#autherr').textContent = '';
  try { const r = await api('/api/' + mode, { username: $('#au').value, password: $('#ap').value }); $('#ap').value = ''; enter(r.username); }
  catch (err) { $('#autherr').textContent = err.message; }
};
$('#logout').onclick = async () => { await api('/api/logout', {}).catch(() => {}); location.reload(); };
api('/api/me').then(r => enter(r.username)).catch(showAuth);
