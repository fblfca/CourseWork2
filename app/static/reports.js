/* Поведение форм reports.html. Команды отправляются в app.portal через JSON.
   Права проверяет сервер. Ответы выводятся как текст, без интерпретации HTML.
   Сортировка и поиск не требуют повторного чтения снимков PostgreSQL. */
const message = document.querySelector('#message');
async function send(url, method, data) {
  try {
    const response = await fetch(url, { method, headers: {'Content-Type':'application/json'}, body:JSON.stringify(data) });
    const result = await response.json();
    if (response.status === 401 && url !== '/api/login') return location.assign('/login');
    if (!response.ok) throw Error(typeof result.detail === 'string' ? result.detail : 'Проверьте значения полей и диапазоны.');
    if (url === '/api/login') return location.assign('/');
    if (url === '/api/register') { message.textContent = result.detail; return; }
    if (url.includes('/verify')) { message.textContent = 'SHA-256 совпадает. Отчётов в копии · ' + result.count; return; }
    location.reload();
  } catch (error) { message.textContent = error.message; }
}
for (const form of document.querySelectorAll('form[data-method]')) {
  form.addEventListener('submit', event => {
    event.preventDefault();
    const url = event.submitter?.getAttribute('formaction') || form.getAttribute('action');
    send(url, form.dataset.method, Object.fromEntries(new FormData(form)));
  });
}
// Удаление и восстановление требуют отдельного подтверждения.
for (const button of document.querySelectorAll('[data-url]')) {
  button.onclick = () => {
    if (!button.dataset.confirm || confirm(button.dataset.confirm)) send(button.dataset.url, button.dataset.method || 'POST');
  };
}
const records = document.querySelector('#records');
if (records) {
  const search = document.querySelector('#search'), order = document.querySelector('#order');
  const candidates = document.querySelector('#candidates');
  function filter() {
    const key = order.value;
    const rows = [...records.rows].sort((a,b) => key === 'series'
      ? a.dataset.series.localeCompare(b.dataset.series,'ru') : b.dataset[key] - a.dataset[key]);
    for (const row of rows) {
      row.hidden = !row.textContent.toLowerCase().includes(search.value.trim().toLowerCase())
        || (candidates.checked && row.dataset.candidate !== '1');
      records.append(row);
    }
    document.querySelector('#empty').hidden = rows.some(row => !row.hidden);
  }
  // Нулевой результат фильтра показываем прямо под заголовками таблицы.
  for (const control of [search, order, candidates]) control.addEventListener('input', filter);
}
