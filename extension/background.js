import { callApi } from './api.js';

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: 'capture-to-recall',
    title: 'Capture to ReCall',
    contexts: ['selection'],
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== 'capture-to-recall' || !info.selectionText) return;

  setBadge('…', '#4f46e5');
  try {
    const result = await callApi('/api/captures/', {
      method: 'POST',
      body: JSON.stringify({
        raw_text: tab?.title ? `${tab.title}\n\n${info.selectionText}` : info.selectionText,
        source_type: 'extension',
        source_url: info.pageUrl,
      }),
    });
    setBadge('✓', '#10b981');
    notify('Saved to ReCall', describe(result));
  } catch (error) {
    setBadge('!', '#ef4444');
    notify('Not captured', error.message);
  }
  setTimeout(() => chrome.action.setBadgeText({ text: '' }), 4000);
});

function describe(result) {
  if (result.status === 'complete') {
    if (result.facts_count === 0) return 'You already knew all of this.';
    const facts = `${result.facts_count} new ${result.facts_count === 1 ? 'fact' : 'facts'}`;
    return result.duplicates_count ? `${facts}, ${result.duplicates_count} you already had.` : `${facts}.`;
  }
  return result.message || 'Your text is saved.';
}

function setBadge(text, color) {
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
}

function notify(title, message) {
  chrome.notifications.create({ type: 'basic', iconUrl: 'icons/icon48.png', title, message });
}
