const $ = (id) => document.getElementById(id);
const lineInput = $('line');
const stopInput = $('stop');
const FAVORITES_KEY = 'iett-favorites-v1';
const REFRESH_MS = 20000;
const NOTIFY_MINUTES = 5;
const NEARBY_RADIUS_M = 1000;

let activeQuery = null; // { line, stop, stopName }
let searchId = 0;
let refreshTimer = null;
let suggestionTimer = null;
let lastFetchedAt = null;
let notifyEnabled = false;
const notified = new Set();
const routeCache = new Map();

let map = null;
let mapLine = null;
let vehicleLayer = null;

const say = (text) => { $('message').textContent = text; };
const upper = (text) => String(text ?? '').toLocaleUpperCase('tr-TR');
const lineCode = () => lineInput.value.trim().toUpperCase();
const stopLabel = (stop) => (stop.name ? `${stop.name} (${stop.stop_id})` : stop.stop_id);

// Kaynaktan gelen metinler HTML olarak yorumlanmaz; her şey textContent ile yazılır.
function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children.filter((child) => child !== null && child !== undefined).map((child) => (child instanceof Node ? child : String(child))));
  return node;
}

function option(value, label) {
  const node = document.createElement('option');
  node.value = value;
  node.label = label;
  return node;
}

async function getJson(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

async function getRoute(line) {
  if (routeCache.has(line)) return routeCache.get(line);
  const data = await getJson(`/api/routes/${encodeURIComponent(line)}`);
  if (data.available) routeCache.set(line, data);
  return data;
}

const routeStops = (route) => {
  const stops = (route.directions || []).flatMap((direction) => direction.stops || []);
  return [...new Map(stops.map((stop) => [stop.stop_id, stop])).values()];
};

async function refreshConnectionStatus() {
  try {
    const data = await getJson('/api/live/status');
    $('connection-text').textContent = data.available ? `${data.fresh_vehicle_count.toLocaleString('tr-TR')} araç canlı` : 'Canlı kaynak bekleniyor';
  } catch (_) {
    $('connection-text').textContent = 'Kaynak bağlantısı yok';
  }
}

async function updateSuggestions() {
  const line = lineCode();
  if (line.length < 2) return;
  try {
    const data = await getJson(`/api/route-search?q=${encodeURIComponent(line)}`);
    if (lineCode() !== line) return;
    $('line-options').replaceChildren(...data.items.map((item) => option(item.code, item.name || '')));
    // Durakları yalnızca hat kodu tamamlandığında yükle.
    if (!data.items.some((item) => item.code.toUpperCase() === line)) return;
    const stops = routeStops(await getRoute(line));
    if (lineCode() === line) $('stop-options').replaceChildren(...stops.map((stop) => option(stopLabel(stop), `Kod: ${stop.stop_id}`)));
  } catch (_) { /* Öneri servisi kapalıysa manuel giriş devam eder. */ }
}

// Girilen metni tek bir durağa çözer. Aynı ad iki yönde de varsa seçim kullanıcıya bırakılır.
function resolveStop(text, stops) {
  const code = text.match(/\((\w+)\)$/)?.[1] ?? text;
  const byCode = stops.find((stop) => stop.stop_id === code);
  if (byCode) return { stop: byCode };
  if (/^\d+$/.test(code)) return { stop: { stop_id: code, name: null } };
  const byName = stops.filter((stop) => upper(stop.name) === upper(text));
  if (byName.length === 1) return { stop: byName[0] };
  return { matches: byName };
}

function showStopChoices(title, stops) {
  $('choices').classList.toggle('hidden', !stops.length);
  $('choices').replaceChildren(el('span', 'muted', title), ...stops.map((stop) => {
    const button = el('button', 'favorite', el('strong', '', stop.name || stop.stop_id), el('small', '', stop.note || stop.stop_id));
    button.type = 'button';
    button.addEventListener('click', () => {
      stopInput.value = stopLabel(stop);
      $('choices').classList.add('hidden');
      if (lineCode()) search(); else say('Durak seçildi. Şimdi hat numarasını gir.');
    });
    return button;
  }));
}

function showRoute(data, stopId) {
  const head = el('div', 'route-head', el('strong', '', data.line), el('span', 'muted', data.count ? `${data.count} yön bulundu` : 'Güzergâh verisi yok'));
  const directions = (data.directions || []).map((direction) => el(
    'div', 'direction',
    el('div', 'muted', `Yön ${direction.direction}`),
    el('div', 'stop-list', ...direction.stops.map((stop) => el('span', stop.stop_id === stopId ? 'stop selected' : 'stop', stop.name || stop.stop_id))),
  ));
  $('route').classList.remove('hidden');
  $('route').replaceChildren(head, ...directions);
}

function vehiclePopup(vehicle, line) {
  return el('div', '',
    el('b', '', vehicle.line || line),
    el('div', '', `Plaka: ${vehicle.plate || 'Plaka yok'}`),
    el('div', '', `Kapı: ${vehicle.door_number || '-'}`),
    el('div', '', `Yön: ${vehicle.direction || '-'}`),
    el('div', '', `Hız: ${vehicle.speed_kmh ?? '-'} km/sa`));
}

// Harita hat başına bir kez kurulur; yenilemelerde yalnızca araçlar değişir.
async function drawRoute(line, isCurrent) {
  if (mapLine === line) return;
  const data = await getJson(`/api/routes/${encodeURIComponent(line)}/map`);
  if (!isCurrent()) return;
  if (map) map.remove();
  map = null;
  mapLine = null;
  const places = (data.routes || []).flatMap((route) => route.stationPlaces || []);
  if (!places.length) {
    $('map').replaceChildren(el('div', 'map-empty', 'Bu hat için harita verisi bulunamadı.'));
    return;
  }
  $('map').replaceChildren();
  const points = places.map((place) => [place.lat, place.lng]);
  map = L.map('map');
  map.fitBounds(points, { padding: [20, 20] });
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { attribution: '&copy; OpenStreetMap contributors' }).addTo(map);
  data.routes.forEach((route) => L.polyline(route.path, { color: route.direction === 'D' ? '#1f6feb' : '#238636', weight: 4 }).addTo(map));
  places.forEach((place) => L.circleMarker([place.lat, place.lng], { radius: 4, color: '#58a6ff' }).bindTooltip(el('span', '', place.stationName || '')).addTo(map));
  vehicleLayer = L.layerGroup().addTo(map);
  mapLine = line;
}

async function showMap(line, isCurrent) {
  if (!window.L) return;
  try {
    await drawRoute(line, isCurrent);
    if (!isCurrent() || !map) return;
    const live = await getJson(`/api/live/vehicles/near-route?line_code=${encodeURIComponent(line)}`);
    if (!isCurrent()) return;
    if (live.line_verified) $('live-status').textContent = `${live.vehicles.length} araç · hat doğrulandı`;
    else $('live-status').textContent = live.source_available ? 'Güzergâha yakın araçlar · hat doğrulanmadı' : 'Canlı araç kaynağı yanıt vermiyor';
    vehicleLayer.clearLayers();
    for (const vehicle of live.vehicles) {
      L.circleMarker([vehicle.latitude, vehicle.longitude], { radius: 8, color: '#071412', weight: 2, fillColor: '#55d6be', fillOpacity: 1 }).bindPopup(vehiclePopup(vehicle, line)).addTo(vehicleLayer);
    }
  } catch (error) {
    // Harita kaynağı kapalıyken varışlar yine de gösterilir.
    if (isCurrent()) $('live-status').textContent = 'Harita verisi alınamadı';
    console.error(error);
  }
}

function updateSourceAge() {
  if (!lastFetchedAt) return;
  const seconds = Math.max(0, Math.round((Date.now() - lastFetchedAt) / 1000));
  $('source-age').textContent = seconds < 60 ? `${seconds} sn` : `${Math.floor(seconds / 60)} dk`;
}

function vehicleCard(arrival) {
  const meta = [`Saat: ${arrival.departure_time || '-'}`];
  if (arrival.door_number) meta.push(`Kapı: ${arrival.door_number}`);
  if (arrival.match_confidence === 'exact-stop') meta.push('Araç eşleşti');
  return el('article', 'vehicle',
    el('div', '',
      el('div', 'line', arrival.line),
      el('div', 'plate', arrival.plate || arrival.origin || 'Sefer'),
      el('div', 'meta', meta.join(' · '))),
    el('div', 'eta', arrival.eta_minutes ?? '—', el('small', '', 'dakika')));
}

function showArrivals(data) {
  const arrivals = data.arrivals || [];
  const etas = arrivals.map((arrival) => arrival.eta_minutes).filter(Number.isFinite);
  lastFetchedAt = data.fetched_at ? new Date(data.fetched_at) : null;
  $('updated').textContent = lastFetchedAt ? `${data.stale ? 'Eski veri' : 'Güncelleme'}: ${lastFetchedAt.toLocaleTimeString('tr-TR')}` : '';
  $('stats').classList.toggle('hidden', !arrivals.length);
  $('arrival-count').textContent = arrivals.length;
  $('nearest-eta').textContent = etas.length ? Math.min(...etas) : '—';
  updateSourceAge();
  const target = $('vehicles');
  target.className = arrivals.length ? '' : 'empty';
  if (arrivals.length) target.replaceChildren(...arrivals.map(vehicleCard));
  else target.textContent = data.available ? 'Bu durağa yaklaşan araç görünmüyor.' : 'İETT varış kaynağına şu anda ulaşılamıyor.';
}

function notifyArrivals(arrivals) {
  if (!notifyEnabled) return;
  for (const arrival of arrivals) {
    if (!Number.isFinite(arrival.eta_minutes) || arrival.eta_minutes > NOTIFY_MINUTES) continue;
    const key = [activeQuery.line, activeQuery.stop, arrival.departure_time || arrival.origin].join('|');
    if (notified.has(key)) continue;
    notified.add(key);
    try {
      new Notification(`${activeQuery.line} · ${arrival.eta_minutes} dk`, { body: `${activeQuery.stopName} durağına yaklaşıyor.`, tag: key });
    } catch (_) {
      notifyEnabled = false;
      $('notify').textContent = 'Bildirim desteklenmiyor';
    }
  }
}

async function loadLive(isCurrent) {
  const { line, stop } = activeQuery;
  const data = await getJson(`/api/live/arrivals?stop_code=${encodeURIComponent(stop)}&line_code=${encodeURIComponent(line)}`);
  if (!isCurrent()) return;
  showArrivals(data);
  notifyArrivals(data.arrivals);
  showMap(line, isCurrent); // Beklenmez: yavaş araç kaynağı varışları geciktirmesin.
}

async function search() {
  const line = lineCode();
  const text = stopInput.value.trim();
  if (!line) { say('Önce bir hat numarası gir.'); return; }
  if (!text) { say('Canlı varış için durak kodu veya adı da girmen gerekiyor.'); return; }

  const id = ++searchId;
  const isCurrent = () => id === searchId;
  clearTimeout(refreshTimer);
  activeQuery = null;
  $('choices').classList.add('hidden');
  $('search').disabled = true;
  $('search').querySelector('span').textContent = 'Yükleniyor';
  say(`${line} aranıyor...`);
  try {
    const route = await getRoute(line);
    if (!isCurrent()) return;
    const { stop, matches } = resolveStop(text, routeStops(route));
    if (!stop) {
      showStopChoices('Hangi durak?', matches.map((match) => {
        const direction = route.directions.find((item) => item.stops.some((candidate) => candidate.stop_id === match.stop_id));
        return { ...match, note: `Yön ${direction.direction} · ${match.stop_id}` };
      }));
      say(matches.length ? 'Bu adda birden fazla durak var; yönünü seç.' : `${line} hattında "${text}" adlı durak bulunamadı. Listeden seç veya durak kodunu gir.`);
      return;
    }
    activeQuery = { line, stop: stop.stop_id, stopName: stop.name || stop.stop_id };
    stopInput.value = stopLabel(stop);
    showRoute(route, stop.stop_id);
    await loadLive(isCurrent);
    if (isCurrent()) say(`${line} / ${activeQuery.stopName} takip ediliyor.`);
  } catch (error) {
    if (isCurrent()) say('Veri alınamadı; tekrar denenecek.');
    console.error(error);
  } finally {
    if (isCurrent()) {
      $('search').disabled = false;
      $('search').querySelector('span').textContent = 'Takibi başlat';
      if (activeQuery) scheduleRefresh(isCurrent);
    }
  }
}

function scheduleRefresh(isCurrent) {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(async () => {
    // Arka plandaki sekme, bildirim beklemiyorsa kaynağı yormaz.
    if (!document.hidden || notifyEnabled) {
      try {
        await loadLive(isCurrent);
        if (isCurrent()) say(`${activeQuery.line} / ${activeQuery.stopName} takip ediliyor.`);
      } catch (_) {
        if (isCurrent()) say('Canlı yenileme başarısız; tekrar denenecek.');
      }
    }
    if (isCurrent()) scheduleRefresh(isCurrent);
  }, REFRESH_MS);
}

function favorites() {
  try {
    const items = JSON.parse(localStorage.getItem(FAVORITES_KEY) || '[]');
    return Array.isArray(items) ? items : [];
  } catch (_) { return []; }
}

function saveFavorites(items) {
  localStorage.setItem(FAVORITES_KEY, JSON.stringify(items.slice(0, 12)));
  renderFavorites();
}

const sameFavorite = (a, b) => a.line === b.line && a.stop === b.stop;

function renderFavorites() {
  const items = favorites();
  $('favorites').classList.toggle('hidden', !items.length);
  $('favorite-list').replaceChildren(...items.map((item) => {
    const open = el('button', 'favorite', el('strong', '', item.line), el('small', '', item.stopName || item.stop));
    const remove = el('button', 'favorite-remove', '×');
    open.type = remove.type = 'button';
    remove.setAttribute('aria-label', `${item.line} ${item.stopName || item.stop} favorisini sil`);
    open.addEventListener('click', () => { lineInput.value = item.line; stopInput.value = item.stop; search(); });
    remove.addEventListener('click', () => saveFavorites(favorites().filter((other) => !sameFavorite(other, item))));
    return el('div', 'favorite-item', open, remove);
  }));
}

function distanceMeters(lat1, lng1, lat2, lng2) {
  const rad = Math.PI / 180;
  const a = Math.sin((lat2 - lat1) * rad / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin((lng2 - lng1) * rad / 2) ** 2;
  return Math.round(2 * 6371008.8 * Math.asin(Math.sqrt(a)));
}

// Hat durakları kod, harita durakları konum taşır; ikisi aynı sıradadır ve ad ile doğrulanır.
async function nearbyLineStops(line, coords) {
  const [route, data] = await Promise.all([getRoute(line), getJson(`/api/routes/${encodeURIComponent(line)}/map`)]);
  const shortName = (name) => upper(name).split('-')[0].trim();
  const located = (route.directions || []).flatMap((direction, way) => direction.stops.flatMap((stop, index) => {
    const place = data.routes.find((item) => item.direction === 'GD'[way])?.stationPlaces?.[index];
    if (!place || shortName(place.stationName) !== shortName(stop.name)) return [];
    return [{ id: stop.stop_id, name: stop.name, distance_m: distanceMeters(coords.latitude, coords.longitude, Number(place.lat), Number(place.lng)) }];
  }));
  if (!located.length) return null;
  const nearest = located.filter((stop) => stop.distance_m <= NEARBY_RADIUS_M).sort((a, b) => a.distance_m - b.distance_m);
  return nearest.filter((stop, index) => nearest.findIndex((other) => other.id === stop.id) === index);
}

async function nearbyCatalogStops(coords) {
  const data = await getJson(`/api/v1/stops/nearby?latitude=${coords.latitude}&longitude=${coords.longitude}&radius_m=${NEARBY_RADIUS_M}&limit=100`);
  return data.data;
}

function locate() {
  if (!navigator.geolocation) { say('Bu tarayıcı konum paylaşımını desteklemiyor.'); return; }
  say('Konum alınıyor...');
  navigator.geolocation.getCurrentPosition(async ({ coords }) => {
    const line = lineCode();
    say('Yakındaki duraklar aranıyor...');
    try {
      // Hat girildiyse şehir geneli katalog gerekmez; katalog kapalıyken de çalışır.
      const lineStops = line ? await nearbyLineStops(line, coords).catch(() => null) : null;
      const stops = (lineStops || await nearbyCatalogStops(coords)).slice(0, 6)
        .map((stop) => ({ stop_id: stop.id, name: stop.name, note: `${stop.distance_m} m · ${stop.id}` }));
      showStopChoices('Yakındaki duraklar', stops);
      const scope = lineStops ? `${line} hattının ` : '';
      say(stops.length ? `Sana en yakın ${scope}durağını seç.` : `1 km içinde ${scope}durağı bulunamadı.`);
    } catch (_) {
      say(line ? 'Yakındaki duraklar alınamadı; biraz sonra tekrar dene.' : 'Durak kataloğu yanıt vermiyor. Hat numarasını girip tekrar dene; o hattın durakları gösterilir.');
    }
  }, () => say('Konum alınamadı; tarayıcı iznini kontrol et.'), { timeout: 10000 });
}

async function toggleNotifications() {
  if (!('Notification' in window)) { say('Bu tarayıcı bildirimleri desteklemiyor.'); return; }
  if (!notifyEnabled && await Notification.requestPermission() !== 'granted') {
    say('Bildirim izni verilmedi; tarayıcı ayarlarından açabilirsin.');
    return;
  }
  notifyEnabled = !notifyEnabled;
  $('notify').textContent = notifyEnabled ? '✓ Bildirimler açık' : '🔔 Bildirimleri aç';
  say(notifyEnabled ? `Araç ${NOTIFY_MINUTES} dakika veya daha yakına gelince haber verilecek. Bu sekme açık kalmalı.` : 'Bildirimler kapatıldı.');
}

$('search').addEventListener('click', search);
for (const input of [lineInput, stopInput]) input.addEventListener('keydown', (event) => { if (event.key === 'Enter') search(); });
lineInput.addEventListener('input', () => {
  $('stop-options').replaceChildren();
  clearTimeout(suggestionTimer);
  suggestionTimer = setTimeout(updateSuggestions, 250);
});
$('favorite').addEventListener('click', () => {
  if (!activeQuery) { say('Önce bir hat ve durak aratmalısın.'); return; }
  saveFavorites([activeQuery, ...favorites().filter((item) => !sameFavorite(item, activeQuery))]);
  say('Takip favorilere eklendi.');
});
$('locate').addEventListener('click', locate);
$('notify').addEventListener('click', toggleNotifications);
document.addEventListener('visibilitychange', () => {
  if (document.hidden || !activeQuery) return;
  const id = searchId;
  loadLive(() => id === searchId).catch(() => say('Canlı yenileme başarısız; tekrar denenecek.'));
});
setInterval(updateSourceAge, 1000);
setInterval(() => { if (!document.hidden) refreshConnectionStatus(); }, 60000);
refreshConnectionStatus();
renderFavorites();
