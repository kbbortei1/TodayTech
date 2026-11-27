/**
 * TodayTech Dashboard Logic
 * Clean Vanilla JS with SVG icons, interactive filtering, TechHot Digest, and modal controls.
 */

// SVG Icon Helpers
const ICONS = {
  award: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="7"></circle><polyline points="8.21 13.89 7 23 12 20 17 23 15.79 13.88"></polyline></svg>`,
  mapPin: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"></path><circle cx="12" cy="10" r="3"></circle></svg>`,
  calendar: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect><line x1="16" y1="2" x2="16" y2="6"></line><line x1="8" y1="2" x2="8" y2="6"></line><line x1="3" y1="10" x2="21" y2="10"></line></svg>`,
  bookmarkOutline: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"></path></svg>`,
  bookmarkFilled: `<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"></path></svg>`,
  check: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>`,
  alert: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>`,
  externalLink: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="7" y1="17" x2="17" y2="7"></line><polyline points="7 7 17 7 17 17"></polyline></svg>`,
  copy: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>`,
  cross: `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>`
};

let currentFilter = 'all';
let currentStatus = 'radar';
let currentClosingOnly = false;
let currentTimeframe = 'all';
let currentSearch = '';
let searchDebounceTimer = null;
let opportunitiesRequestId = 0;
let activeOpportunity = null;

let currentDigestTimeframe = 'day';
let latestDigestData = null;

let lastStats = null;
let scanPollTimer = null;

document.addEventListener('DOMContentLoaded', () => {
  loadStats();
  loadOpportunities();
  loadPipeline();
  setupEventListeners();
});

function setupEventListeners() {
  // Search input
  const searchInput = document.getElementById('searchInput');
  if (searchInput) {
    searchInput.addEventListener('input', (e) => {
      currentSearch = e.target.value.trim();
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = setTimeout(loadOpportunities, 250);
    });
  }

  // Type Filter pills
  document.querySelectorAll('.pill-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.pill-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      currentFilter = btn.dataset.type || 'all';
      loadOpportunities();
    });
  });

  // Timeframe Horizon Filter pills
  document.querySelectorAll('.time-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.time-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      currentTimeframe = btn.dataset.timeframe || 'all';
      loadOpportunities();
    });
  });

  // Interactive Stats Chips
  document.querySelectorAll('.stat-chip').forEach((chip) => {
    chip.addEventListener('click', () => {
      document.querySelectorAll('.stat-chip').forEach((c) => c.classList.remove('active'));
      chip.classList.add('active');
      
      currentStatus = chip.dataset.status || 'radar';
      currentClosingOnly = chip.dataset.closing === 'true';
      loadOpportunities();
    });
  });

  // Drawer close events
  const drawerClose = document.getElementById('drawerClose');
  const drawerBackdrop = document.getElementById('drawerBackdrop');
  if (drawerClose) drawerClose.addEventListener('click', closeDrawer);
  if (drawerBackdrop) drawerBackdrop.addEventListener('click', closeDrawer);

  // Scan button
  const scanBtn = document.getElementById('scanBtn');
  if (scanBtn) {
    scanBtn.addEventListener('click', triggerScan);
  }

  // Settings Modal events
  const settingsBtn = document.getElementById('settingsBtn');
  const settingsModalClose = document.getElementById('settingsModalClose');
  const settingsCancelBtn = document.getElementById('settingsCancelBtn');
  const settingsSaveBtn = document.getElementById('settingsSaveBtn');
  const settingsModalBackdrop = document.getElementById('settingsModalBackdrop');

  if (settingsBtn) settingsBtn.addEventListener('click', openSettingsModal);
  if (settingsModalClose) settingsModalClose.addEventListener('click', closeSettingsModal);
  if (settingsCancelBtn) settingsCancelBtn.addEventListener('click', closeSettingsModal);
  if (settingsSaveBtn) settingsSaveBtn.addEventListener('click', saveSettings);
  if (settingsModalBackdrop) {
    settingsModalBackdrop.addEventListener('click', (e) => {
      if (e.target === settingsModalBackdrop) closeSettingsModal();
    });
  }

  // TechHot Digest Modal events
  const digestBtn = document.getElementById('digestBtn');
  const digestModalClose = document.getElementById('digestModalClose');
  const digestCloseBtn = document.getElementById('digestCloseBtn');
  const digestModalBackdrop = document.getElementById('digestModalBackdrop');
  const copyDigestBtn = document.getElementById('copyDigestBtn');
  const telegramDigestBtn = document.getElementById('telegramDigestBtn');

  if (digestBtn) digestBtn.addEventListener('click', openDigestModal);
  if (digestModalClose) digestModalClose.addEventListener('click', closeDigestModal);
  if (digestCloseBtn) digestCloseBtn.addEventListener('click', closeDigestModal);
  if (copyDigestBtn) copyDigestBtn.addEventListener('click', copyDigestMarkdown);
  if (telegramDigestBtn) telegramDigestBtn.addEventListener('click', sendDigestToTelegram);
  if (digestModalBackdrop) {
    digestModalBackdrop.addEventListener('click', (e) => {
      if (e.target === digestModalBackdrop) closeDigestModal();
    });
  }

  // Digest Modal timeframe tabs
  document.querySelectorAll('.digest-time-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.digest-time-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      currentDigestTimeframe = btn.dataset.timeframe || 'day';
      loadDigest(currentDigestTimeframe);
    });
  });
}

async function loadStats() {
  try {
    const res = await fetch('/api/stats');
    if (!res.ok) return;
    const data = await res.json();
    lastStats = data;

    document.getElementById('statTotal').textContent = data.total_opportunities || '0';
    document.getElementById('statClosing').textContent = data.closing_soon_count || '0';
    document.getElementById('statSaved').textContent = data.saved_count || '0';
    document.getElementById('statDrafting').textContent = data.drafting_count || '0';
    renderFreshness(data);
    if (data.scan_running && !scanPollTimer) pollScanStatus();
  } catch (err) {
    console.error('Failed to load stats', err);
  }
}

// ──────────────────────────────────────────────────────────────────────────
// Freshness: when was the data last collected, and can it be trusted?
// ──────────────────────────────────────────────────────────────────────────

function timeAgo(iso) {
  if (!iso) return '';
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 90) return 'just now';
  const minutes = seconds / 60;
  if (minutes < 60) return `${Math.round(minutes)} min ago`;
  const hours = minutes / 60;
  if (hours < 36) return `${Math.round(hours)}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

function renderFreshness(stats) {
  const el = document.getElementById('freshnessLine');
  if (!el) return;
  if (stats.scan_running) {
    el.className = 'freshness-line';
    el.textContent = 'Scanning sources…';
    return;
  }
  if (!stats.last_scan) {
    el.className = 'freshness-line freshness-warn';
    el.textContent = 'No scan yet — results appear after your first scan.';
    return;
  }
  const age = (Date.now() - new Date(stats.last_scan).getTime()) / 3600000;
  if (stats.last_scan_degraded) {
    el.className = 'freshness-line freshness-warn';
    el.textContent = `Last scan ${timeAgo(stats.last_scan)} was degraded: ${stats.last_scan_degraded}`;
  } else {
    el.className = age > 48 ? 'freshness-line freshness-warn' : 'freshness-line';
    el.textContent = `Last scan ${timeAgo(stats.last_scan)}${age > 48 ? ' — consider rescanning' : ''}`;
  }
}

function renderProvenance(opp) {
  const parts = [];
  if (opp.source_name) parts.push(`via ${escapeHtml(opp.source_name)}`);
  if (opp.last_seen) parts.push(`seen ${timeAgo(opp.last_seen)}`);
  const unverified = opp.details_extracted === false
    ? '<span class="tag-unverified" title="Details could not be read automatically — check the listing">details unverified</span>'
    : '';
  if (!parts.length && !unverified) return '';
  return `<p class="card-provenance">${parts.join(' · ')} ${unverified}</p>`;
}

function safeUrl(url) {
  // Scraped links are untrusted: only allow http(s) targets.
  try {
    const parsed = new URL(url, window.location.origin);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : '#';
  } catch (err) {
    return '#';
  }
}

async function loadOpportunities() {
  const container = document.getElementById('cardsGrid');
  if (!container) return;

  // Ignore responses from requests superseded by a newer filter/search change
  const requestId = ++opportunitiesRequestId;

  try {
    let url = `/api/opportunities?status=${currentStatus}`;
    if (currentClosingOnly) {
      url += `&closing_soon=true`;
    }
    if (currentFilter !== 'all') {
      url += `&type=${encodeURIComponent(currentFilter)}`;
    }
    if (currentTimeframe !== 'all') {
      url += `&timeframe=${encodeURIComponent(currentTimeframe)}`;
    }
    if (currentSearch) {
      url += `&query=${encodeURIComponent(currentSearch)}`;
    }

    const res = await fetch(url);
    if (!res.ok) throw new Error('API error');
    const items = await res.json();
    if (requestId !== opportunitiesRequestId) return;

    if (items.length === 0) {
      // Distinguish "nothing scanned yet" from "filters too tight".
      const filtered =
        currentFilter !== 'all' || currentTimeframe !== 'all' || currentSearch || currentClosingOnly;
      const [heading, hint] = filtered
        ? ['No opportunities match', 'Try loosening your filters or horizon timeframe.']
        : lastStats && !lastStats.last_scan
          ? ['No listings yet', 'Click “Scan Sources” to collect current opportunities.']
          : ['Nothing current on file', 'Listings on file have closed or gone stale. Run a scan to refresh.'];
      container.innerHTML = `
        <div class="empty-state">
          <h3>${heading}</h3>
          <p>${hint}</p>
        </div>
      `;
      return;
    }

    container.innerHTML = items.map((opp) => renderCard(opp)).join('');
  } catch (err) {
    if (requestId !== opportunitiesRequestId) return;
    console.error('Failed to load opportunities', err);
    container.innerHTML = `<p style="color: var(--text-muted); padding: 24px;">Failed to load opportunities.</p>`;
  }
}

async function loadPipeline() {
  try {
    const res = await fetch('/api/opportunities?status=pipeline');
    if (!res.ok) return;
    const items = await res.json();
    updatePipeline(items);
  } catch (err) {
    console.error('Failed to load pipeline', err);
  }
}

function renderCard(opp) {
  const typeClass = `type-${opp.type.toLowerCase()}`;
  
  // No deadline means "we don't know", not "open enrollment".
  let deadlineBadge = `<span class="tag-comfortable">${ICONS.calendar} Deadline not stated</span>`;
  if (opp.days_left !== null && opp.days_left !== undefined) {
    if (opp.days_left < 0 || opp.listing_status === 'expired') {
      deadlineBadge = `<span class="tag-closed">${ICONS.calendar} Closed ${escapeHtml(opp.deadline)}</span>`;
    } else if (opp.days_left === 0) {
      deadlineBadge = `<span class="tag-urgent">${ICONS.calendar} Closes today</span>`;
    } else if (opp.days_left <= 3) {
      deadlineBadge = `<span class="tag-urgent">${ICONS.calendar} ${opp.days_left}d left (${opp.deadline})</span>`;
    } else if (opp.days_left <= 7) {
      deadlineBadge = `<span class="tag-urgent" style="background:#FDF7ED; color:#C88A32; border-color:#F7E8CE;">${ICONS.calendar} ${opp.days_left}d left</span>`;
    } else {
      deadlineBadge = `<span class="tag-comfortable">${ICONS.calendar} ${opp.days_left}d left</span>`;
    }
  }

  const isSaved = opp.status === 'saved' || opp.status === 'in_progress' || opp.status === 'applied';
  const saveIcon = isSaved ? ICONS.bookmarkFilled : ICONS.bookmarkOutline;
  const saveLabel = isSaved ? 'Saved' : 'Save';
  const saveClass = isSaved ? 'btn-link btn-saved' : 'btn-link';
  const saveTitle = isSaved ? 'Click to unsave (remove from pipeline)' : 'Save to pipeline';

  return `
    <article class="card">
      <div class="card-top" onclick="openAssistant('${opp.id}')" style="cursor: pointer;">
        <span class="type-tag ${typeClass}">${opp.type}</span>
        <span class="badge-score">
          ${ICONS.check}
          ${opp.fit_score}% Match
        </span>
      </div>

      <h2 class="card-title" onclick="openAssistant('${opp.id}')" title="Click to view requirements and prepare drafts">
        ${escapeHtml(opp.title)}
      </h2>
      <p class="card-org">${escapeHtml(opp.organizer)}</p>

      <div class="card-metadata" onclick="openAssistant('${opp.id}')" style="cursor: pointer;">
        <div class="meta-row">
          <span class="meta-icon">${ICONS.award}</span>
          <span class="meta-highlight">${escapeHtml(opp.reward || 'Recognition & Experience')}</span>
        </div>
        <div class="meta-row">
          <span class="meta-icon">${ICONS.mapPin}</span>
          <span>${escapeHtml(opp.mode)} • ${escapeHtml(opp.location)}</span>
        </div>
        <div class="meta-row">
          <span class="meta-icon" style="color: inherit;"></span>
          ${deadlineBadge}
        </div>
      </div>

      <p class="card-reason">${escapeHtml(opp.fit_reason || 'Strong match for your profile')}</p>
      ${renderProvenance(opp)}

      <div class="card-actions">
        <button class="btn btn-primary btn-sm" onclick="openAssistant('${opp.id}')">
          Prepare Application
        </button>
        <button class="${saveClass}" onclick="toggleSave('${opp.id}', '${opp.status}')" title="${saveTitle}" style="display: inline-flex; align-items: center; gap: 5px;">
          ${saveIcon}
          <span>${saveLabel}</span>
        </button>
      </div>
    </article>
  `;
}

function updatePipeline(items) {
  const pipelineContainer = document.getElementById('pipelineList');
  if (!pipelineContainer) return;

  const activeItems = items.filter(i => i.status === 'saved' || i.status === 'in_progress' || i.status === 'applied');
  
  if (activeItems.length === 0) {
    pipelineContainer.innerHTML = `
      <p style="color: var(--text-muted); font-size: 13px; font-style: italic;">
        No targets saved yet. Click "Save" on any opportunity card to track it here.
      </p>
    `;
    return;
  }

  pipelineContainer.innerHTML = activeItems.map(item => `
    <div class="pipeline-item" onclick="openAssistant('${item.id}')" title="Click to open application studio">
      <div class="pipeline-item-top">
        <span class="pipeline-item-title" title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</span>
        <div class="pipeline-item-actions">
          <span class="status-badge status-${item.status}">${item.status.replace('_', ' ')}</span>
          <button class="pipeline-remove-btn" onclick="event.stopPropagation(); unsaveOpportunity('${item.id}')" title="Unsave / Remove from pipeline" aria-label="Unsave opportunity">
            ${ICONS.cross}
          </button>
        </div>
      </div>
      <div style="font-size: 12px; color: var(--text-muted); display: flex; align-items: center; gap: 5px; margin-top: 4px;">
        ${ICONS.calendar} ${item.deadline ? 'Due: ' + item.deadline : 'Open enrollment'}
      </div>
    </div>
  `).join('');
}

async function unsaveOpportunity(id) {
  try {
    await fetch(`/api/opportunity/${id}/state`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: 'radar' })
    });
    showToast('Removed from active pipeline');
    loadStats();
    loadOpportunities();
    loadPipeline();
    if (activeOpportunity && activeOpportunity.id === id) {
      openAssistant(id);
    }
  } catch (err) {
    console.error('Failed to unsave opportunity', err);
    showToast('Failed to update pipeline');
  }
}

async function toggleSave(id, currentStatus) {
  const isCurrentlySaved = currentStatus === 'saved' || currentStatus === 'in_progress' || currentStatus === 'applied';
  const nextStatus = isCurrentlySaved ? 'radar' : 'saved';
  try {
    await fetch(`/api/opportunity/${id}/state`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: nextStatus })
    });
    showToast(nextStatus === 'saved' ? 'Saved to your active pipeline' : 'Removed from active pipeline');
    loadStats();
    loadOpportunities();
    loadPipeline();
    if (activeOpportunity && activeOpportunity.id === id) {
      openAssistant(id);
    }
  } catch (err) {
    console.error('Failed to toggle save state', err);
    showToast('Failed to update opportunity state');
  }
}

async function toggleSaveFromDrawer(id, currentStatus) {
  await toggleSave(id, currentStatus);
}

async function openAssistant(id) {
  const drawer = document.getElementById('drawer');
  const backdrop = document.getElementById('drawerBackdrop');
  const content = document.getElementById('drawerContent');

  drawer.classList.add('active');
  backdrop.classList.add('active');
  content.innerHTML = `<div style="padding: 40px; text-align: center; color: var(--text-muted);">Loading opportunity details...</div>`;

  try {
    const res = await fetch(`/api/opportunity/${id}`);
    const data = await res.json();
    activeOpportunity = data;

    document.getElementById('drawerTitle').textContent = data.title;

    const isSaved = (data.status === 'saved' || data.status === 'in_progress' || data.status === 'applied');
    const statusText = data.status === 'in_progress' ? 'Application in Progress' : (data.status === 'applied' ? 'Applied' : (data.status === 'saved' ? 'Saved in Pipeline' : 'On Radar'));
    const toggleBtnText = isSaved ? `${ICONS.cross} Remove from Pipeline (Unsave)` : `${ICONS.bookmarkOutline} Save to Pipeline`;

    content.innerHTML = `
      <!-- Drawer Status Action Bar -->
      <div class="drawer-status-bar">
        <div class="drawer-status-info">
          <span style="font-weight: 500; color: var(--text-muted);">Status:</span>
          <span class="status-badge status-${data.status}">${statusText}</span>
        </div>
        <button class="btn btn-secondary btn-sm" onclick="toggleSaveFromDrawer('${data.id}', '${data.status}')">
          ${toggleBtnText}
        </button>
      </div>

      <div class="studio-section">
        <div style="display: flex; gap: 8px; margin-bottom: 16px; flex-wrap: wrap;">
          <span class="type-tag type-${data.type.toLowerCase()}">${data.type}</span>
          <span class="badge-score">${ICONS.check} ${data.fit_score}% Match</span>
          <span class="tag-comfortable">Organized by ${escapeHtml(data.organizer)}</span>
        </div>
        <p style="font-size: 14px; color: var(--text-muted); margin-bottom: 16px;">
          ${escapeHtml(data.fit_reason)}
        </p>
      </div>

      <div class="studio-section">
        <h3 class="studio-section-title">Eligibility Criteria Breakdown</h3>
        <div class="checklist-box">
          <div class="checklist-item">
            <span style="color: var(--accent-sage-text);">${ICONS.check}</span>
            <span><strong>Verdict:</strong> ${data.eligibility_verdict} — ${escapeHtml(data.eligibility_reason)}</span>
          </div>
          <div class="checklist-item">
            <span style="color: var(--text-muted);">${ICONS.mapPin}</span>
            <span><strong>Mode & Location:</strong> ${escapeHtml(data.mode)} (${escapeHtml(data.location)})</span>
          </div>
          <div class="checklist-item">
            <span style="color: var(--text-muted);">${ICONS.award}</span>
            <span><strong>Fee:</strong> ${data.cost > 0 ? '$' + data.cost : 'No application fee'}</span>
          </div>
          <div class="checklist-item">
            <span style="color: var(--text-muted);">${ICONS.calendar}</span>
            <span><strong>Deadline:</strong> ${data.deadline ? data.deadline + ' (' + (data.days_left !== null ? data.days_left + 'd left' : '') + ')' : 'Open enrollment'}</span>
          </div>
        </div>
      </div>

      <div class="studio-section">
        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px;">
          <h3 class="studio-section-title" style="margin: 0;">Tailored Application Studio</h3>
          <button class="btn btn-primary btn-sm" id="generateDraftBtn" onclick="generateDrafts('${data.id}')">
            Generate Tailored Draft
          </button>
        </div>
        <div id="draftContainer">
          <p style="font-size: 13.5px; color: var(--text-muted); line-height: 1.6;">
            Click <strong>Generate Tailored Draft</strong> to run TodayTech's application assistant. It analyzes the opportunity requirements and synthesizes your profile into a focused personal statement or project pitch.
          </p>
        </div>
      </div>
    `;

    document.getElementById('applyExternalLink').href = safeUrl(data.application_url || '#');
  } catch (err) {
    console.error('Failed to open assistant', err);
    content.innerHTML = `<p style="color: var(--accent-terracotta-text); padding: 24px;">Failed to load opportunity details.</p>`;
  }
}

async function generateDrafts(id) {
  const draftContainer = document.getElementById('draftContainer');
  const generateBtn = document.getElementById('generateDraftBtn');
  
  generateBtn.disabled = true;
  generateBtn.textContent = 'Generating draft...';
  draftContainer.innerHTML = `
    <div style="padding: 24px; text-align: center; color: var(--text-muted); background: var(--bg-surface-subtle); border-radius: 8px;">
      <p style="font-weight: 500; margin-bottom: 6px;">Synthesizing requirements and profile experience...</p>
      <p style="font-size: 12.5px;">This drafts materials into data/drafts/ as Markdown and Word DOCX.</p>
    </div>
  `;

  try {
    const res = await fetch(`/api/opportunity/${id}/apply`, { method: 'POST' });
    const result = await res.json();

    draftContainer.innerHTML = `
      <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px;">
        <span style="font-size: 12.5px; font-weight: 600; color: var(--accent-sage-text);">Materials Drafted Successfully</span>
        <button class="btn-link" onclick="copyDraftText()" style="display: inline-flex; align-items: center; gap: 5px;">
          ${ICONS.copy}
          <span>Copy Text</span>
        </button>
      </div>
      <div class="draft-box" id="draftTextBox">${escapeHtml(result.summary)}</div>
    `;
    showToast('Application drafts created in data/drafts/');
    loadStats();
    loadOpportunities();
    loadPipeline();
  } catch (err) {
    draftContainer.innerHTML = `<p style="color: var(--accent-terracotta-text);">Draft generation failed. Make sure your LLM provider key is set in .env.</p>`;
  } finally {
    generateBtn.disabled = false;
    generateBtn.textContent = 'Regenerate Draft';
  }
}

function copyDraftText() {
  const box = document.getElementById('draftTextBox');
  if (!box) return;
  navigator.clipboard.writeText(box.textContent).then(() => {
    showToast('Copied draft materials to clipboard!');
  });
}

function closeDrawer() {
  document.getElementById('drawer').classList.remove('active');
  document.getElementById('drawerBackdrop').classList.remove('active');
}

// ──────────────────────────────────────────────────────────────────────────
// TechHot Daily Digest Modal
// ──────────────────────────────────────────────────────────────────────────

function openDigestModal() {
  const modalBackdrop = document.getElementById('digestModalBackdrop');
  if (!modalBackdrop) return;
  modalBackdrop.classList.add('active');
  loadDigest(currentDigestTimeframe);
}

function closeDigestModal() {
  const modalBackdrop = document.getElementById('digestModalBackdrop');
  if (modalBackdrop) modalBackdrop.classList.remove('active');
}

async function loadDigest(timeframe = 'day') {
  const closingList = document.getElementById('digestClosingList');
  const hotList = document.getElementById('digestHotList');
  const closingCount = document.getElementById('digestClosingCount');
  const hotCount = document.getElementById('digestHotCount');
  const dateLabel = document.getElementById('digestDateLabel');

  if (closingList) closingList.innerHTML = `<div style="padding: 24px; text-align: center; color: var(--text-muted); font-size: 13px;">Loading closing targets...</div>`;
  if (hotList) hotList.innerHTML = `<div style="padding: 24px; text-align: center; color: var(--text-muted); font-size: 13px;">Loading top recommendations...</div>`;

  try {
    const res = await fetch(`/api/digest?timeframe=${encodeURIComponent(timeframe)}`);
    if (!res.ok) throw new Error('Failed to load digest');
    const data = await res.json();
    latestDigestData = data;

    if (dateLabel && data.date) {
      dateLabel.textContent = `Curated briefing for ${data.date} • ${timeframe === 'day' ? 'Today' : (timeframe === 'week' ? 'This Week' : 'This Month')}`;
    }

    // Populate Closing Soon
    const closingItems = data.closing_soon || [];
    if (closingCount) closingCount.textContent = closingItems.length;
    if (closingList) {
      if (closingItems.length === 0) {
        closingList.innerHTML = `
          <div style="padding: 24px; text-align: center; background: var(--bg-surface-subtle); border-radius: 8px; color: var(--text-muted); font-size: 13px;">
            No applications closing within this horizon.
          </div>
        `;
      } else {
        closingList.innerHTML = closingItems.map(item => renderDigestCard(item, true)).join('');
      }
    }

    // Populate Hot Picks
    const hotItems = data.hot_picks || [];
    if (hotCount) hotCount.textContent = hotItems.length;
    if (hotList) {
      if (hotItems.length === 0) {
        hotList.innerHTML = `
          <div style="padding: 24px; text-align: center; background: var(--bg-surface-subtle); border-radius: 8px; color: var(--text-muted); font-size: 13px;">
            No opportunities found for this horizon.
          </div>
        `;
      } else {
        hotList.innerHTML = hotItems.map(item => renderDigestCard(item, false)).join('');
      }
    }
  } catch (err) {
    console.error('Failed to load digest', err);
    if (closingList) closingList.innerHTML = `<p style="color: var(--accent-terracotta-text); padding: 16px;">Failed to load digest.</p>`;
    if (hotList) hotList.innerHTML = `<p style="color: var(--accent-terracotta-text); padding: 16px;">Failed to load digest.</p>`;
  }
}

function renderDigestCard(item, isUrgent = false) {
  const typeClass = `type-${(item.type || '').toLowerCase()}`;
  let deadlineTag = `<span class="tag-comfortable">${ICONS.calendar} ${item.deadline || 'Open'}</span>`;
  if (item.days_left !== null && item.days_left !== undefined) {
    deadlineTag = `<span class="tag-urgent">${ICONS.calendar} ${item.days_left}d left</span>`;
  }

  return `
    <div class="digest-item-card" onclick="openOpportunityFromDigest('${item.id}')" title="Click to view full details and application materials">
      <div class="digest-item-header">
        <div style="display: flex; align-items: center; gap: 8px;">
          <span class="type-tag ${typeClass}" style="font-size: 10px; padding: 2px 8px;">${item.type}</span>
          <span class="badge-score" style="font-size: 10.5px; padding: 2px 7px;">${item.fit_score}% Match</span>
        </div>
        ${deadlineTag}
      </div>
      <div class="digest-item-title">${escapeHtml(item.title)}</div>
      <div class="digest-item-org">${escapeHtml(item.organizer)} • ${escapeHtml(item.mode)}</div>
      <div class="digest-item-meta">
        <span style="color: var(--text-main); font-weight: 500;">${escapeHtml(item.reward)}</span>
        <span style="color: var(--accent-sage-text); font-weight: 500;">View in Studio &rarr;</span>
      </div>
    </div>
  `;
}

function openOpportunityFromDigest(id) {
  closeDigestModal();
  openAssistant(id);
}

function copyDigestMarkdown() {
  if (!latestDigestData || !latestDigestData.digest_markdown) {
    showToast('No digest content available to copy.');
    return;
  }
  navigator.clipboard.writeText(latestDigestData.digest_markdown).then(() => {
    showToast('Copied TechHot digest markdown to clipboard!');
  });
}

async function sendDigestToTelegram() {
  const btn = document.getElementById('telegramDigestBtn');
  const btnText = document.getElementById('telegramBtnText');
  if (btn) btn.disabled = true;
  if (btnText) btnText.textContent = 'Sending...';

  try {
    const res = await fetch('/api/digest/send-telegram', { method: 'POST' });
    const result = await res.json();
    if (res.ok) {
      showToast('Daily digest dispatched to your Telegram chat!');
    } else {
      showToast(result.detail || 'Failed to dispatch Telegram message. Check .env');
    }
  } catch (err) {
    showToast('Network error while dispatching to Telegram.');
  } finally {
    if (btn) btn.disabled = false;
    if (btnText) btnText.textContent = 'Send to Telegram';
  }
}

// ──────────────────────────────────────────────────────────────────────────
// Settings / Profile Modal
// ──────────────────────────────────────────────────────────────────────────

async function openSettingsModal() {
  const modalBackdrop = document.getElementById('settingsModalBackdrop');
  modalBackdrop.classList.add('active');

  try {
    const res = await fetch('/api/profile');
    if (!res.ok) return;
    const profile = await res.json();

    document.getElementById('profName').value = profile.name || '';
    document.getElementById('profCountry').value = profile.country || '';
    document.getElementById('profUniversity').value = profile.university || '';
    document.getElementById('profLevel').value = profile.level || 'undergraduate';
    document.getElementById('profField').value = profile.field_of_study || '';
    document.getElementById('profSkills').value = (profile.skills || []).join(', ');
    document.getElementById('profInterests').value = (profile.interests || []).join(', ');
  } catch (err) {
    console.error('Failed to load profile', err);
  }
}

function closeSettingsModal() {
  document.getElementById('settingsModalBackdrop').classList.remove('active');
}

async function saveSettings() {
  const saveBtn = document.getElementById('settingsSaveBtn');
  saveBtn.disabled = true;
  saveBtn.textContent = 'Saving...';

  const payload = {
    name: document.getElementById('profName').value.trim(),
    country: document.getElementById('profCountry').value.trim(),
    university: document.getElementById('profUniversity').value.trim(),
    level: document.getElementById('profLevel').value,
    field_of_study: document.getElementById('profField').value.trim(),
    skills: document.getElementById('profSkills').value.split(',').map(s => s.trim()).filter(Boolean),
    interests: document.getElementById('profInterests').value.split(',').map(i => i.trim()).filter(Boolean),
  };

  try {
    const res = await fetch('/api/profile', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });

    if (res.ok) {
      closeSettingsModal();
      showToast('Profile and preferences updated successfully');
      loadOpportunities();
    } else {
      showToast('Failed to save profile preferences');
    }
  } catch (err) {
    showToast('Failed to save profile preferences');
  } finally {
    saveBtn.disabled = false;
    saveBtn.textContent = 'Save Preferences';
  }
}

async function triggerScan() {
  const scanBtn = document.getElementById('scanBtn');
  const scanText = document.getElementById('scanBtnText');
  scanBtn.disabled = true;
  scanText.textContent = 'Starting…';

  try {
    const res = await fetch('/api/scan', { method: 'POST' });
    if (res.status === 409) {
      showToast('A scan is already running — showing its progress.');
    } else if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    } else {
      showToast('Scan started. This can take a few minutes.');
    }
    pollScanStatus();
  } catch (err) {
    showToast('Failed to start scan.');
    scanBtn.disabled = false;
    scanText.textContent = 'Scan Sources';
  }
}

const SCAN_PHASES = {
  starting: 'Starting…',
  collecting: 'Collecting',
  evaluating: 'Reading listings',
  saving: 'Saving',
};

function pollScanStatus() {
  const scanBtn = document.getElementById('scanBtn');
  const scanText = document.getElementById('scanBtnText');
  clearTimeout(scanPollTimer);

  const tick = async () => {
    let status;
    try {
      const res = await fetch('/api/scan/status');
      status = await res.json();
    } catch (err) {
      scanPollTimer = setTimeout(tick, 4000); // server busy or restarting; keep trying
      return;
    }

    if (status.running) {
      scanBtn.disabled = true;
      const label = SCAN_PHASES[status.phase] || 'Scanning';
      scanText.textContent = status.total ? `${label} ${status.done}/${status.total}` : label;
      scanPollTimer = setTimeout(tick, 2000);
      return;
    }

    scanPollTimer = null;
    scanBtn.disabled = false;
    scanText.textContent = 'Scan Sources';
    const result = status.result || {};
    if (result.error) {
      showToast(`Scan failed: ${result.error}`);
    } else if (result.degraded) {
      showToast(`Scan finished with problems: ${result.degraded_reason}`);
    } else if (status.phase === 'done') {
      showToast(`Scan complete: ${result.items_new ?? 0} new of ${result.items_found ?? 0} listings.`);
    }
    loadStats();
    loadOpportunities();
    loadPipeline();
  };

  tick();
}

// ──────────────────────────────────────────────────────────────────────────
// Toast Notifications
// ──────────────────────────────────────────────────────────────────────────

function showToast(message) {
  const container = document.getElementById('toastContainer');
  if (!container) return;

  const toast = document.createElement('div');
  toast.className = 'toast';
  toast.innerHTML = `
    <span style="color: var(--accent-sage-text); display: flex; align-items: center;">${ICONS.check}</span>
    <span>${escapeHtml(message)}</span>
  `;

  container.appendChild(toast);
  setTimeout(() => toast.classList.add('visible'), 10);

  setTimeout(() => {
    toast.classList.remove('visible');
    setTimeout(() => toast.remove(), 250);
  }, 3500);
}

function escapeHtml(text) {
  if (!text) return '';
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}
