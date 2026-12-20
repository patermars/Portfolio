// Use the saved results for the map, closure log and searchable place list.
const $ = selector => document.querySelector(selector);
const list = $('#poi-modal');
const log = $('#closed-log');
const sidebar = $('#sidebar');
const places = [];
const layers = {};
let map;

const confidence = place => Math.round(place.prediction.confidence * 100) + '%';
const coords = place => [place.coordinates[1], place.coordinates[0]];
const isNew = place => place.prediction.status === 'New Place';

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function setLogOpen(open) {
  log.classList.toggle('collapsed', !open);
  $('.log-header').setAttribute('aria-expanded', open);
  $('#log-table').hidden = !open;
}

function showLayer(type, visible) {
  const button = $('#toggle-' + type);
  button.setAttribute('aria-pressed', visible);
  button.classList.toggle('active-' + type, visible);
  if (visible) layers[type].addTo(map);
  else map.removeLayer(layers[type]);
}

function fitPlaces() {
  if (!map || !places.length) return;
  map.fitBounds(places.map(coords), {
    paddingTopLeft: [28, 78],
    paddingBottomRight: [28, log.offsetHeight + 44],
    maxZoom: 15,
  });
}

// Several businesses can share the same point. Keep the exact coordinates and
// make each record accessible from the marker, even when names also repeat.
function addLayer(type, records) {
  const groups = new Map();
  for (const place of records) {
    const key = place.coordinates.join(',');
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(place);
  }

  const layer = L.layerGroup();
  layers[type] = layer;
  for (const group of groups.values()) {
    const first = group[0];
    const count = group.length;
    const size = count === 1 ? 15 : count > 99 ? 33 : 26;
    const reviews = group.filter(p => p.prediction.recommendation === 'Review').length;
    const title = count === 1 ? first.name + ' · ' + first.prediction.recommendation :
      count + ' places at this location · ' + reviews + ' for review';
    const color = type === 'closed' ? 'closed' : reviews ? 'review' : 'accept';
    const icon = L.divIcon({
      className: 'place-marker ' + color,
      html: '<span class="pulse-dot">' + (count > 1 ? count : '') + '</span>',
      iconSize: [size, size],
    });
    const marker = L.marker(coords(first), {
      icon, title, riseOnHover: true, zIndexOffset: count > 1 ? count + 50 : 0,
    });
    marker.on('click', () => openSidebar(first, group));
    layer.addLayer(marker);
  }

  showLayer(type, type === 'new');
  $('#toggle-' + type).onclick = () => showLayer(type, !map.hasLayer(layer));
}

function initMap(data) {
  map = L.map('leaflet-map', {zoomSnap: 0.25});
  fitPlaces();
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
    maxZoom: 19,
  }).addTo(map);
  map.on('click', closeSidebar);
  addLayer('new', data.new_places);
  addLayer('closed', data.closed_places);
}

function renderDetails(place) {
  const prediction = place.prediction;
  const [lat, lon] = coords(place);
  const badge = $('#sidebar-badge');
  badge.textContent = isNew(place) ? 'New place · Demo' : 'Closure example';
  badge.className = 'hero-badge ' + (isNew(place) ? 'badge-new' : 'badge-closed');
  $('#sidebar-title').textContent = place.name;
  const fields = [
    ['Address', place.address],
    ['Category', place.category],
    ['Coordinates', lat + ', ' + lon],
    ['Match in database', place.match_in_database],
    ['Predicted status', prediction.status],
    ['Confidence', confidence(place)],
    ['Sources', place.confirmed_from.join(', ').replaceAll('_', ' ')],
    ['Recommendation', prediction.recommendation],
    ['Explanation', place.explanation.replaceAll('**', '')],
  ];
  for (const [key, value] of Object.entries(place.closure_signals || {})) {
    fields.push([key.replaceAll('_', ' '), value]);
  }
  $('#sb-report').replaceChildren(...fields.flatMap(([label, value]) => [
    element('dt', label), element('dd', value),
  ]));
  $('#sb-osm-btn').href = 'https://www.openstreetmap.org/?mlat=' + lat + '&mlon=' + lon + '#map=18/' + lat + '/' + lon;
  $('#sb-google-btn').href = 'https://www.google.com/search?q=' + encodeURIComponent(place.name + ' ' + place.address);
  $('#sidebar-body').scrollTop = 0;
}

function openSidebar(place, group = [place]) {
  const picker = $('#location-places');
  $('#place-picker').hidden = group.length < 2;
  $('#picker-label').textContent = group.length + ' places at these coordinates';
  picker.replaceChildren(...group.map((p, i) => new Option((i + 1) + '. ' + p.name + ' · ' + p.address)));
  picker.onchange = () => renderDetails(group[picker.selectedIndex]);
  renderDetails(place);
  sidebar.classList.remove('hidden');
  $('.sidebar-close').focus({preventScroll: true});
}

function closeSidebar() {
  sidebar.classList.add('hidden');
}

function locate(place) {
  list.close();
  setLogOpen(false);
  openSidebar(place);
  if (!map) return;
  showLayer(isNew(place) ? 'new' : 'closed', true);
  map.setView(coords(place), 16);
}

function renderRows(body, records, closureLog = false) {
  body.replaceChildren();
  for (const place of records) {
    const row = body.insertRow();
    row.insertCell().append(element('span', place.name, 'entity-name'));
    row.insertCell().append(element('span', place.address, 'entity-loc'));
    if (closureLog) {
      const signals = place.closure_signals;
      row.insertCell().append(element('span', signals.acra_status, 'reason-tag tag-stale'),
        ' ', element('span', signals.digital_silence_days + ' days inactive', 'reason-tag tag-stale'));
    } else {
      row.insertCell().textContent = place.prediction.status;
    }
    row.insertCell().textContent = confidence(place);
    if (!closureLog) row.insertCell().textContent = place.prediction.recommendation;
    const locateButton = element('button', window.L ? 'Locate' : 'Details', 'locate-btn');
    locateButton.setAttribute('aria-label', locateButton.textContent + ' · ' + place.name);
    locateButton.onclick = () => locate(place);
    row.insertCell().append(locateButton);
  }
  if (!records.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = closureLog ? 5 : 6;
    cell.textContent = 'No matching places.';
  }
}

function filterPlaces() {
  const query = $('#poi-search').value.trim().toLowerCase();
  const filtered = places.filter(p => [p.name, p.address, p.category, p.prediction.status,
    p.prediction.recommendation, confidence(p)].join(' ').toLowerCase().includes(query));
  $('#poi-count').textContent = filtered.length + ' of ' + places.length;
  renderRows($('#poi-tbody'), filtered);
}

$('.log-header').onclick = () => setLogOpen(log.classList.contains('collapsed'));
$('.sidebar-close').onclick = closeSidebar;
sidebar.ontransitionend = event => {
  if (event.propertyName === 'width') map?.invalidateSize();
};
$('#open-places').onclick = () => {
  filterPlaces();
  list.showModal();
};
$('#poi-search').oninput = filterPlaces;
$('#poi-modal .icon-btn').onclick = () => list.close();
$('#map-view').onclick = () => {
  closeSidebar();
  if (map && !map.hasLayer(layers.new) && !map.hasLayer(layers.closed)) showLayer('new', true);
  fitPlaces();
};
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !list.open) closeSidebar();
});

async function loadResults() {
  const message = $('#map-empty-state');
  try {
    const response = await fetch('results.json');
    if (!response.ok) throw new Error('Results unavailable');
    const data = await response.json();
    places.push(...data.new_places, ...data.closed_places);
    $('#stat-new').textContent = data.new_places.length + ' NEW';
    $('#stat-closed').textContent = data.closed_places.length + ' FLAGGED';
    $('#log-updated').textContent = data.closed_places.length + ' records';
    $('#open-places').disabled = false;
    log.hidden = !data.closed_places.length;
    setLogOpen(window.innerWidth > 700 && window.innerHeight > 600);
    renderRows($('#closed-table-body'), data.closed_places, true);
    if (!places.length) {
      message.textContent = 'No detections in this snapshot.';
    } else if (!window.L) {
      message.textContent = 'Map unavailable. Open the place list to browse the results.';
    } else {
      initMap(data);
      $('.map-toggle').hidden = false;
      message.hidden = true;
    }
  } catch (error) {
    console.error(error);
    message.textContent = 'Could not load the saved results. Refresh the page to try again.';
    log.hidden = true;
    $('.map-toggle').hidden = true;
  }
}

loadResults();
