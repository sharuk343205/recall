import { callApi, getSettings } from './api.js';

const status = document.getElementById('connection-status');

document.getElementById('open-dashboard').addEventListener('click', async () => {
  // The web app runs next to the API, on port 3000 unless it is served elsewhere.
  const { apiUrl } = await getSettings();
  chrome.tabs.create({ url: apiUrl.replace(/:800\d$/, ':3000') });
});
document.getElementById('settings-btn').addEventListener('click', () => chrome.runtime.openOptionsPage());

try {
  const [stats, captures] = await Promise.all([
    callApi('/api/stats/dashboard'),
    callApi('/api/captures/?limit=100'),
  ]);
  const today = new Date().toDateString();
  document.getElementById('items-due').textContent = stats.due_today;
  document.getElementById('captures-today').textContent =
    captures.filter((c) => new Date(c.created_at).toDateString() === today).length;
  status.textContent = 'Connected';
  status.className = 'status-value success';
} catch (error) {
  status.textContent = error.message;
  status.className = 'status-value error';
}
