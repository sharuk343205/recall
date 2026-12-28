import { callApi, getSettings } from './api.js';

const apiUrlInput = document.getElementById('api-url');
const authTokenInput = document.getElementById('auth-token');
const status = document.getElementById('status');

const saved = await getSettings();
apiUrlInput.value = saved.apiUrl;
authTokenInput.value = saved.authToken;

document.getElementById('settings-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  let origin;
  try {
    origin = new URL(apiUrlInput.value.trim()).origin;
  } catch {
    showStatus('Enter a full address, such as http://localhost:8000', 'error');
    return;
  }
  // Chrome asks once for any server other than this computer. Must come first:
  // it is only allowed straight after a click.
  const allowed = await chrome.permissions.request({ origins: [`${origin}/*`] });
  if (!allowed) {
    showStatus('Chrome needs your permission to reach that server.', 'error');
    return;
  }

  const settings = { apiUrl: origin, authToken: authTokenInput.value.trim() };
  await chrome.storage.local.set(settings);
  try {
    await callApi('/api/stats/dashboard', {}, settings);
    showStatus('Saved and connected.', 'success');
  } catch (error) {
    showStatus(`Saved, but: ${error.message}`, 'error');
  }
});

function showStatus(message, type) {
  status.textContent = message;
  status.className = type;
  status.style.display = 'block';
}
