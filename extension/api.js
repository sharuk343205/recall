// Shared by the background worker, the popup and the settings page.

export const DEFAULT_API_URL = 'http://localhost:8000';

export async function getSettings() {
  // Kept on this computer only: the key should not sync to a browser account.
  const { apiUrl, authToken } = await chrome.storage.local.get(['apiUrl', 'authToken']);
  return { apiUrl: apiUrl || DEFAULT_API_URL, authToken: authToken || '' };
}

export async function callApi(path, options = {}, settings) {
  const { apiUrl, authToken } = settings || (await getSettings());
  const headers = { ...options.headers };
  if (authToken) headers.Authorization = `Bearer ${authToken}`;
  if (options.body) headers['Content-Type'] = 'application/json';

  let response;
  try {
    response = await fetch(`${apiUrl}${path}`, { ...options, headers });
  } catch {
    throw new Error(`Can't reach ReCall at ${apiUrl}. Is the backend running?`);
  }
  if (response.status === 401) throw new Error('ReCall needs an API key. Add it in the extension settings.');
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === 'string' ? body.detail : `Server error (${response.status})`);
  }
  return response.json();
}
