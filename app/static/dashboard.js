/* Поведение страницы app/templates/dashboard.html и связь с REST API.
   Загружает состояние источника, интервалы, уведомления и правила; отправляет
   запросы на сбор и изменение данных. Оформление находится в dashboard.css.
   Текст SQL и другие данные API вставляются через textContent, а не как HTML. */
'use strict';

const $ = (id) => document.getElementById(id);
const pageSize = 20;
const state = { intervalPage: 0, alertPage: 0, rules: [] };
const metricNames = { total_exec_ms: 'Суммарное время, мс', mean_exec_ms: 'Среднее время, мс', calls_per_minute: 'Вызовов в минуту', shared_blks_read: 'Прочитано блоков', temp_blks_written: 'Временных блоков' };
const statuses = { new: 'Новое', acknowledged: 'Просмотрено', resolved: 'Закрыто' };
const severities = { info: 'Информация', warning: 'Предупреждение', critical: 'Критический' };

async function request(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { 'Content-Type': 'application/json', ...options.headers } });
  if (response.status === 401) location.assign('/login');
  if (!response.ok) {
    let message = `Ошибка сервера (${response.status})`;
    try { const body = await response.json(); if (typeof body.detail === 'string') message = body.detail; } catch (_) { /* Ответ может быть не JSON. */ }
    throw new Error(message);
  }
  return response.json();
}
function showNotice(message, error = false) { const box = $('notice'); box.textContent = message; box.classList.toggle('error', error); box.hidden = false; }
function node(tag, value, className = '') { const el = document.createElement(tag); if (value !== undefined && value !== null) el.textContent = String(value); if (className) el.className = className; return el; }
function cell(row, value, className = '') { const el = node('td', value, className); row.append(el); return el; }
function formatNumber(value) { const number = Number(value); return Number.isFinite(number) ? new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 }).format(number) : '—'; }
function formatDate(value) { if (!value) return '—'; const date = new Date(value); return Number.isNaN(date.valueOf()) ? '—' : new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short' }).format(date); }
function isoDate(id) { const value = $(id).value; if (!value) return null; const date = new Date(value); if (Number.isNaN(date.valueOf())) throw new Error('Проверьте выбранную дату'); return date.toISOString(); }
function rangeParams(startId, endId) { const start = isoDate(startId), end = isoDate(endId); if (start && end && start > end) throw new Error('Начало периода не может быть позже окончания'); const result = {}; if (start) result.start = start; if (end) result.end = end; return result; }
function setEmpty(id, empty, text) { const el = $(id); el.hidden = !empty; el.textContent = text; }
function setPage(prefix, page, count) { $(`${prefix}-page`).textContent = `Страница ${page + 1}`; $(`${prefix}-prev`).disabled = page === 0; $(`${prefix}-next`).disabled = count < pageSize; }
function badge(value, label) { return node('span', label, `badge-soft ${value === 'critical' ? 'critical' : value === 'warning' ? 'warning' : value === 'resolved' || value === 'off' ? 'off' : ''}`); }

// Получение состояния не прячет ошибку подключения за устаревшими цифрами.
async function loadStatus() {
  try {
    const data = await request('/api/status');
    $('database-name').textContent = data.database_name;
    $('last-collection').textContent = formatDate(data.last_collection_at);
    const ready = data.extension_installed && data.shared_preload_libraries.split(',').some((item) => item.trim() === 'pg_stat_statements');
    $('database-status').textContent = ready ? 'Подключено' : 'Расширение не настроено';
    $('side-status').textContent = ready ? 'Источник подключён' : 'Проверьте источник';
    for (const id of ['db-dot', 'side-dot']) { $(id).classList.toggle('good', ready); $(id).classList.toggle('bad', !ready); }
  } catch (error) {
    $('database-name').textContent = 'Недоступна'; $('last-collection').textContent = '—'; $('database-status').textContent = 'Нет соединения'; $('side-status').textContent = 'Источник недоступен';
    for (const id of ['db-dot', 'side-dot']) { $(id).classList.remove('good'); $(id).classList.add('bad'); }
    showNotice(error.message, true);
  }
}
async function loadNewCount() {
  try { const rows = await request('/api/alerts?status=new&limit=200'); const value = rows.length === 200 ? '200+' : String(rows.length); $('new-alert-count').textContent = value; $('nav-alert-count').textContent = value; }
  catch (_) { $('new-alert-count').textContent = '—'; $('nav-alert-count').textContent = '—'; }
}

// Рейтинг использует серверную сортировку, временные фильтры и постраничный вывод.
async function loadIntervals() {
  const params = new URLSearchParams({ metric: $('interval-metric').value, minimum: $('interval-minimum').value || '0', limit: pageSize, offset: state.intervalPage * pageSize, ...rangeParams('interval-start', 'interval-end') });
  const rows = await request(`/api/intervals?${params}`);
  const body = $('interval-body'); body.replaceChildren();
  for (const item of rows) {
    const row = node('tr'); const query = cell(row, null, 'query-cell'); query.append(node('span', item.query_text, 'query-text'), node('span', `ID ${item.query_id}`, 'query-sub'));
    cell(row, formatNumber(item.calls), 'metric-main'); cell(row, formatNumber(item.total_exec_ms)); cell(row, formatNumber(item.mean_exec_ms)); cell(row, formatNumber(item.shared_blks_read)); cell(row, formatDate(item.interval_end));
    const details = node('button', 'Подробнее ↗', 'row-link'); details.type = 'button'; details.addEventListener('click', () => showSnapshot(item.snapshot_id).catch(handleError)); cell(row).append(details); body.append(row);
  }
  $('interval-count').textContent = rows.length; setEmpty('interval-empty', !rows.length, 'Нет данных за выбранный период. Выполните запросы и соберите два снимка.'); setPage('interval', state.intervalPage, rows.length);
}
async function showSnapshot(id) {
  const item = await request(`/api/snapshots/${encodeURIComponent(id)}`); const container = $('snapshot-content'); container.replaceChildren();
  container.append(node('pre', item.query_text, 'snapshot-query')); const grid = node('div', null, 'snapshot-grid');
  for (const [label, value] of [['Время снимка', formatDate(item.captured_at)], ['ID запроса', item.query_id], ['Всего вызовов', formatNumber(item.calls)], ['Суммарное время, мс', formatNumber(item.total_exec_ms)], ['Среднее время, мс', formatNumber(item.mean_exec_ms)], ['Прочитано блоков', formatNumber(item.shared_blks_read)], ['Записано временных блоков', formatNumber(item.temp_blks_written)]]) {
    const box = node('div', null, 'snapshot-entry'); box.append(node('small', label), node('strong', value)); grid.append(box);
  }
  container.append(grid); $('snapshot-dialog').showModal();
}

// Уведомления можно перевести в любой поддерживаемый сервером статус.
async function loadAlerts() {
  const params = new URLSearchParams({ limit: pageSize, offset: state.alertPage * pageSize, ...rangeParams('alert-start', 'alert-end') });
  if ($('alert-status-filter').value) params.set('status', $('alert-status-filter').value);
  const rows = await request(`/api/alerts?${params}`); const body = $('alert-body'); body.replaceChildren();
  for (const item of rows) {
    const row = node('tr'); const description = cell(row, null, 'query-cell'); description.append(node('strong', item.rule_name), node('span', item.query_text, 'query-text'));
    cell(row, `${formatNumber(item.observed_value)} · ${metricNames[item.metric_code] || item.metric_code}`); cell(row).append(badge(item.severity, severities[item.severity] || item.severity)); cell(row, formatDate(item.detected_at));
    const select = node('select', null, 'inline-select'); select.disabled = document.body.dataset.admin !== '1'; select.setAttribute('aria-label', 'Статус уведомления');
    for (const [value, label] of Object.entries(statuses)) { const option = node('option', label); option.value = value; option.selected = value === item.status; select.append(option); }
    select.addEventListener('change', async () => { select.disabled = true; try { await request(`/api/alerts/${item.id}`, { method: 'PATCH', body: JSON.stringify({ status: select.value }) }); await Promise.all([loadAlerts(), loadNewCount()]); showNotice('Статус уведомления обновлён.'); } catch (error) { select.value = item.status; handleError(error); } finally { select.disabled = false; } });
    cell(row).append(select); body.append(row);
  }
  setEmpty('alert-empty', !rows.length, 'Уведомлений за выбранный период нет.'); setPage('alert', state.alertPage, rows.length);
}

// Правила редактируются целиком, поскольку API принимает полную замену записи.
async function loadRules() {
  state.rules = await request('/api/rules'); const body = $('rule-body'); body.replaceChildren();
  for (const item of state.rules) {
    const row = node('tr'); cell(row, item.name, 'metric-main'); cell(row, metricNames[item.metric_code] || item.metric_code); cell(row, `${item.operator} ${formatNumber(item.threshold)}`); cell(row).append(badge(item.severity, severities[item.severity] || item.severity)); cell(row).append(badge(item.enabled ? 'on' : 'off', item.enabled ? 'Включено' : 'Выключено'));
    const edit = node('button', 'Изменить ↗', 'row-link'); edit.hidden = document.body.dataset.admin !== '1'; edit.type = 'button'; edit.addEventListener('click', () => openRule(item)); cell(row).append(edit); body.append(row);
  }
  setEmpty('rule-empty', !state.rules.length, 'Правил пока нет. Создайте первое правило для контроля нагрузки.');
}
function openRule(item = null) {
  $('rule-form').reset(); $('rule-error').hidden = true; $('rule-id').value = item ? item.id : ''; $('rule-dialog-title').textContent = item ? 'Изменить правило' : 'Новое правило';
  if (item) { $('rule-name').value = item.name; $('rule-metric').value = item.metric_code; $('rule-operator').value = item.operator; $('rule-threshold').value = item.threshold; $('rule-severity').value = item.severity; $('rule-enabled').checked = item.enabled; }
  $('rule-dialog').showModal();
}
function handleError(error) { showNotice(error.message || 'Не удалось выполнить запрос', true); }
function showView() {
  const view = ['overview', 'alerts', 'rules'].includes(location.hash.slice(1)) ? location.hash.slice(1) : 'overview';
  for (const id of ['overview', 'alerts', 'rules']) $(id).hidden = id !== view;
  document.querySelectorAll('[data-view]').forEach((link) => { const active = link.dataset.view === view; link.classList.toggle('active', active); if (active) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current'); });
  $('breadcrumb').textContent = { overview: 'Обзор', alerts: 'Уведомления', rules: 'Правила' }[view];
  if (view === 'alerts') loadAlerts().catch(handleError); if (view === 'rules') loadRules().catch(handleError);
}

// Обработчики обновляют разделы только после завершения серверной операции.
window.addEventListener('hashchange', showView);
$('interval-filter').addEventListener('submit', (event) => { event.preventDefault(); state.intervalPage = 0; loadIntervals().catch(handleError); });
$('alert-filter').addEventListener('submit', (event) => { event.preventDefault(); state.alertPage = 0; loadAlerts().catch(handleError); });
$('interval-prev').addEventListener('click', () => { if (state.intervalPage > 0) { state.intervalPage--; loadIntervals().catch(handleError); } });
$('interval-next').addEventListener('click', () => { state.intervalPage++; loadIntervals().catch(handleError); });
$('alert-prev').addEventListener('click', () => { if (state.alertPage > 0) { state.alertPage--; loadAlerts().catch(handleError); } });
$('alert-next').addEventListener('click', () => { state.alertPage++; loadAlerts().catch(handleError); });
$('refresh-overview').addEventListener('click', () => { loadStatus(); loadNewCount(); loadIntervals().catch(handleError); });
$('refresh-alerts').addEventListener('click', () => loadAlerts().catch(handleError));
$('refresh-rules').addEventListener('click', () => loadRules().catch(handleError));
$('new-rule').addEventListener('click', () => openRule());
$('collect-button').addEventListener('click', async () => { const button = $('collect-button'); button.disabled = true; try { const result = await request('/api/collections', { method: 'POST' }); showNotice(`Сбор завершён: снимков — ${result.snapshots}, уведомлений — ${result.alerts}.`); await Promise.all([loadStatus(), loadNewCount(), loadIntervals()]); } catch (error) { handleError(error); } finally { button.disabled = false; } });
$('rule-form').addEventListener('submit', async (event) => { event.preventDefault(); const id = $('rule-id').value; const payload = { name: $('rule-name').value.trim(), metric_code: $('rule-metric').value, operator: $('rule-operator').value, threshold: Number($('rule-threshold').value), severity: $('rule-severity').value, enabled: $('rule-enabled').checked }; if (!payload.name) { $('rule-error').textContent = 'Укажите название правила'; $('rule-error').hidden = false; return; } try { await request(id ? `/api/rules/${id}` : '/api/rules', { method: id ? 'PUT' : 'POST', body: JSON.stringify(payload) }); $('rule-dialog').close(); await loadRules(); showNotice('Правило сохранено.'); } catch (error) { $('rule-error').textContent = error.message; $('rule-error').hidden = false; } });
document.querySelectorAll('[data-close]').forEach((button) => button.addEventListener('click', () => $(button.dataset.close).close()));
showView(); loadStatus(); loadNewCount(); loadIntervals().catch(handleError);
