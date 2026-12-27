const state = { view: 'sources', page: 1, sourceTotal: 0, sources: [], selected: new Set(), publication: null, overview: null, importConfig: null, loadId: 0, legacyBootstrap: false };
let importRevision = 0;
let importItems = [];
let importSelected = new Set();
let importLiveSelected = new Set();
let liveSources = [];
let linkLoadId = 0;
let renderedLinkRows = '';
let importLinkLoadId = 0;
let importLinkId = null;
let importToken = null;
let syncState = null;
const syncPageSize = 24;
const element = (id) => document.getElementById(id);
const mobileNavigation = matchMedia('(max-width: 760px)');

function setSidebarOpen(open, restoreFocus = false) {
  const expanded = mobileNavigation.matches && open;
  const toggle = element('sidebar-toggle');
  element('workspace').classList.toggle('sidebar-open', expanded);
  toggle.setAttribute('aria-expanded', String(expanded));
  toggle.setAttribute('aria-label', expanded ? '关闭导航' : '打开导航');
  element('sidebar-backdrop').hidden = !expanded;
  element('admin-sidebar').inert = mobileNavigation.matches && !expanded;
  element('admin-page').inert = expanded;
  if (restoreFocus && mobileNavigation.matches) toggle.focus();
}

setSidebarOpen(false);
mobileNavigation.addEventListener('change', () => setSidebarOpen(false));
element('sidebar-toggle').addEventListener('click', () => {
  const open = element('sidebar-toggle').getAttribute('aria-expanded') === 'false';
  setSidebarOpen(open);
  if (open) element('admin-sidebar').querySelector('.nav-item.active')?.focus();
});
element('sidebar-backdrop').addEventListener('click', () => setSidebarOpen(false, true));
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && element('workspace').classList.contains('sidebar-open')) {
    event.preventDefault();
    setSidebarOpen(false, true);
  }
});
const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
const labels = { sources: ['影视源库', 'SOURCE LIBRARY', '你的影视源，一处管理。', '整理、检测、发布。让电视端只需要一个配置地址。'], publication: ['配置发布', 'CONFIGURATION RELEASES', '让配置更新，有迹可循。', '草稿与发布分离。维护源库时，不打扰正在看电视的人。'], events: ['操作记录', 'ACTIVITY LOG', '每一次维护，都有记录。', '查看源变更和发布记录。'] };
labels.live = ['直播源库', 'IPTV LIBRARY', '管理 IPTV 直播源', '添加 M3U、M3U8、TXT 频道清单，或从 TVBox 订阅勾选直播源。'];
labels.links = ['接口源库', 'SUBSCRIPTION LIBRARY', '收藏和检查订阅地址', '通过检测的地址会出现在导入选项中，失败的地址留在这里。'];
labels.account = ['账号设置', 'ADMIN ACCESS', '管理后台登录', '维护管理员用户名和密码。'];
labels.software = ['软件源库', 'TV SOFTWARE', '管理电视软件下载', '上传 APK 或添加下载链接，访客可以在订阅展示页下载。'];
let toastTimer;
const sourceTypeSelect = element('source-form').elements.type;

function updateSourceType() {
  const plugin = sourceTypeSelect.value === '3';
  const api = element('source-form').elements.api;
  api.type = plugin ? 'text' : 'url';
  element('source-api-label').textContent = plugin ? '插件入口' : '采集接口地址';
  api.placeholder = plugin ? '例如：csp_Example' : 'https://example.com/api.php/provide/vod/';
  element('source-plugin-help').hidden = !plugin;
}
sourceTypeSelect.addEventListener('change', updateSourceType);

function notify(message, failure = false) {
  const toast = element('toast');
  toast.textContent = message;
  toast.classList.toggle('failure', failure);
  toast.hidden = false;
  const openDialog = document.querySelector('dialog[open]');
  (openDialog || document.body).append(toast);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 5500);
}

function showAuth(setupRequired) {
  setSidebarOpen(false);
  document.querySelectorAll('dialog[open]').forEach((dialog) => dialog.close());
  element('workspace').hidden = true;
  element('login-screen').hidden = false;
  element('login-form').hidden = setupRequired;
  element('setup-form').hidden = !setupRequired;
  element('login-hint').textContent = state.legacyBootstrap
    ? '这是升级前的部署：请使用数据目录中的 bootstrap-password 登录，登录后在「账号设置」保存新凭据。'
    : '登录后可在「账号设置」中修改管理员用户名和密码。';
  (setupRequired ? element('setup-form') : element('login-form')).querySelector('input[name="password"]')?.focus();
}

function showLogin() {
  showAuth(false);
}

async function api(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { 'Content-Type': 'application/json', 'X-BoxAPI': '1', ...options.headers } });
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && !['/auth/login', '/auth/setup', '/auth/status'].includes(path)) showLogin();
    const fields = payload?.fields?.map((entry) => `${entry.field}: ${entry.message}`).join('；');
    const error = new Error(fields || (typeof payload?.detail === 'string' ? payload.detail : `请求失败（HTTP ${response.status}），请重试`));
    error.status = response.status;
    throw error;
  }
  if (payload === null) throw new Error('服务器未返回有效数据，请重试');
  return payload;
}

const post = (path, body) => api(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) });
const localTime = (value) => new Date(value.replace(' ', 'T') + 'Z').toLocaleString('zh-CN', { hour12: false });

function safeHost(url) {
  try { const parsed = new URL(url); return parsed.host + parsed.pathname; } catch { return '地址无效'; }
}

function httpUrl(path) {
  const url = new URL(path, location.origin);
  url.protocol = 'http:';
  if (state.publication.public_port) url.port = state.publication.public_port;
  return url.href;
}

async function refreshMeta() {
  const [overview, publication] = await Promise.all([api('/api/overview'), api('/api/publication')]);
  state.overview = overview;
  state.publication = publication;
  element('nav-count').textContent = overview.total;
  element('nav-live-count').textContent = overview.live_total;
  element('nav-link-count').textContent = overview.link_total ?? '—';
  element('nav-software-count').textContent = overview.software_total ?? '—';
  element('source-total').textContent = overview.total;
  element('enabled-total').textContent = overview.enabled;
  element('draft-label').textContent = `${overview.enabled} 个影视源 · ${overview.live_enabled} 组直播`;
  element('active-label').textContent = publication.active ? `已发布 · v${publication.active}` : '尚未发布';
  const previousGroup = element('group-filter').value;
  element('group-filter').innerHTML = '<option value="">全部分组</option>' + overview.groups.map((group) => `<option value="${escapeHtml(group)}">${escapeHtml(group)}</option>`).join('');
  element('group-filter').value = overview.groups.includes(previousGroup) ? previousGroup : '';
  element('known-groups').innerHTML = overview.groups.map((group) => `<option value="${escapeHtml(group)}"></option>`).join('');
  element('feed-url').value = httpUrl(publication.path);
  element('short-feed-url').value = httpUrl('/');
  element('public-port-number').textContent = `:${publication.available_public_port}`;
  const portToggle = element('toggle-public-port');
  portToggle.setAttribute('aria-checked', String(Boolean(publication.public_port)));
  portToggle.textContent = publication.public_port ? '已开启' : '已关闭';
  element('show-subscription').hidden = !publication.active;
  element('show-subscription').href = `${publication.short_enabled ? '/' : publication.path}?format=html`;
  element('short-url-label').hidden = !publication.short_enabled;
  element('copy-short-feed').hidden = !publication.short_enabled;
  element('toggle-short-feed').textContent = publication.short_enabled ? '关闭短地址' : '启用短地址';
  renderPublications();
  renderEvents();
}

function renderSelection() {
  element('batch-toolbar').hidden = state.selected.size === 0;
  element('selection-count').textContent = `已选择 ${state.selected.size} 个源`;
  element('select-all').checked = state.sources.length > 0 && state.sources.every((source) => state.selected.has(source.id));
  element('select-all').indeterminate = state.selected.size > 0 && !element('select-all').checked;
}

async function loadSources() {
  const loadId = ++state.loadId;
  const query = new URLSearchParams({ q: element('source-search').value, group: element('group-filter').value, page: state.page, size: 25 });
  const result = await api(`/api/sources?${query}`);
  if (loadId !== state.loadId) return;
  if (state.page > 1 && !result.items.length) { state.page -= 1; return loadSources(); }
  state.sources = result.items;
  state.sourceTotal = result.total;
  state.selected.clear();
  renderSelection();
  element('source-rows').innerHTML = result.items.map((source) => `<tr><td class="check-cell"><input type="checkbox" data-select="${source.id}" aria-label="选择 ${escapeHtml(source.name)}"></td><td><div class="source-name"><span class="source-icon">JSON</span><div><strong title="${escapeHtml(source.name)}">${escapeHtml(source.name)}</strong><small title="${escapeHtml(safeHost(source.api))}">${escapeHtml(safeHost(source.api))}</small></div></div></td><td><span class="group-tag">${escapeHtml(source.group)}</span></td><td><span class="badge ${source.enabled ? '' : 'off'}">${source.enabled ? '● 已启用' : '○ 已停用'}</span><small class="health-text" title="${escapeHtml(source.health)}">${escapeHtml(source.health)}</small></td><td><div class="row-actions"><button data-action="edit-source" data-id="${source.id}">编辑</button><button data-action="check-source" data-id="${source.id}">检测</button><button data-action="delete-source" data-id="${source.id}" class="danger">删除</button></div></td></tr>`).join('');
  element('source-empty').hidden = result.total > 0;
  element('source-rows').querySelectorAll('.source-icon').forEach((icon, index) => {
    const source = result.items[index];
    icon.textContent = ({ 0: 'XML', 1: 'JSON', 3: '插件' })[source.type];
    const check = icon.closest('tr').querySelector('[data-action="check-source"]');
    if (source.type === 3) {
      check.disabled = true;
      check.title = '请在 TVBox 客户端验证插件源';
    }
  });
  element('source-empty').querySelector('h3').textContent = state.overview?.total ? '没有匹配的影视源' : '从第一个影视源开始';
  element('source-empty').querySelector('p').textContent = state.overview?.total ? '换一个关键词或分组再试试，也可以添加新的影视源。' : '添加 JSON 采集接口，或导入已有的 TVBox 配置。这里不会预置来源不明的影视源。';
  element('page-info').textContent = `共 ${result.total} 个源 · 第 ${state.page} / ${Math.max(1, Math.ceil(result.total / 25))} 页`;
  element('previous-page').disabled = state.page <= 1;
  element('next-page').disabled = state.page * 25 >= result.total;
}

function renderPublications() {
  const publication = state.publication;
  element('versions-empty').hidden = publication.versions.length > 0;
  element('version-rows').innerHTML = publication.versions.map((version) => `<tr><td><strong>v${version.id}</strong></td><td>${escapeHtml(localTime(version.created_at))}</td><td>${version.count} 个影视源 · ${version.live_count} 组直播</td><td><span class="badge ${version.id === publication.active ? '' : 'off'}">${version.id === publication.active ? '当前版本' : '历史版本'}</span></td><td>${version.id === publication.active ? '—' : `<button class="text-button" data-action="restore" data-id="${version.id}">恢复此版本</button>`}</td></tr>`).join('');
}

function renderEvents() {
  element('event-list').innerHTML = state.overview.events.length ? state.overview.events.map((event) => `<article class="event-item"><strong>${escapeHtml(event.action)}</strong><p>${escapeHtml(event.detail)}</p><time>${escapeHtml(localTime(event.created_at))}</time></article>`).join('') : '<div class="empty"><h3>暂时还没有操作记录</h3><p>新增源或发布配置后，会在这里留下记录。</p></div>';
}

async function switchView(view) {
  if (element('workspace').classList.contains('sidebar-open')) setSidebarOpen(false, true);
  state.view = view;
  document.querySelectorAll('.view').forEach((section) => { section.hidden = section.id !== `${view}-view`; });
  document.querySelectorAll('.nav-item').forEach((button) => button.classList.toggle('active', button.dataset.view === view));
  const [name, eyebrow, title, subtitle] = labels[view];
  element('breadcrumb').textContent = name;
  element('page-eyebrow').textContent = eyebrow;
  element('page-title').textContent = title;
  element('page-subtitle').textContent = subtitle;
  const action = element('heading-action');
  action.hidden = view === 'events';
  action.dataset.action = view === 'publication' ? 'publish' : 'add-source';
  action.textContent = view === 'publication' ? '↗ 发布当前配置' : '＋ 添加影视源';
  if (view === 'live') {
    action.dataset.action = 'add-live';
    action.textContent = '＋ 添加直播源';
  }
  if (view === 'links') {
    action.dataset.action = 'add-link';
    action.textContent = '＋ 添加接口地址';
  }
  if (view === 'software') {
    action.dataset.action = 'add-software';
    action.textContent = '＋ 添加软件';
  }
  if (view === 'account') {
    action.dataset.action = 'edit-account';
    action.textContent = '修改登录凭据';
  }
  await refreshMeta();
  if (view === 'sources') await loadSources();
  if (view === 'live') await loadLiveSources();
  if (view === 'links') await loadSubscriptionLinks();
  if (view === 'software') await Promise.all([loadSoftware(), loadLanzouSettings()]);
}

async function loadSubscriptionLinks() {
  const loadId = ++linkLoadId;
  const links = await api('/api/subscription-links');
  if (loadId !== linkLoadId || state.view !== 'links') return;
  element('nav-link-count').textContent = links.length;
  const count = (status) => links.filter((link) => link.status === status).length;
  element('link-summary').textContent = `可导入 ${count('ready')} · 待检测 ${count('pending')} · 未通过 ${count('failed')}`;
  element('link-table').hidden = !links.length;
  element('link-empty').hidden = Boolean(links.length);
  const rows = links.map(({ id, name, url, status, detail, checked_at: checkedAt, tracked_count: trackedCount }) => {
    const label = { ready: '可导入', pending: '等待检测', failed: '未通过' }[status];
    return `<tr><td><strong>${escapeHtml(name || safeHost(url))}</strong><span class="live-url muted" title="${escapeHtml(url)}">${escapeHtml(url)}</span>${trackedCount ? `<small class="muted link-detail">跟踪 ${trackedCount} 项</small>` : ''}</td><td><span class="badge ${status === 'ready' ? '' : 'off'}">${label}</span>${detail && status === 'failed' ? `<small class="muted link-detail">${escapeHtml(detail)}</small>` : ''}</td><td>${checkedAt ? escapeHtml(localTime(checkedAt)) : '—'}</td><td><button class="text-button" data-action="sync-link" data-id="${id}">检查更新</button> <button class="text-button" data-action="import-link" data-id="${id}" data-url="${escapeHtml(url)}">导入</button> <button class="text-button" data-action="check-link" data-id="${id}" ${status === 'pending' ? 'disabled' : ''}>重新检测</button> <button class="text-button danger" data-action="delete-link" data-id="${id}">删除</button></td></tr>`;
  }).join('');
  if (renderedLinkRows === rows) return;
  renderedLinkRows = rows;
  const tableBody = element('link-rows');
  const focused = tableBody.contains(document.activeElement) ? document.activeElement.dataset : null;
  tableBody.innerHTML = rows;
  if (focused) {
    Array.from(tableBody.querySelectorAll('button')).find((button) => button.dataset.action === focused.action && button.dataset.id === focused.id)?.focus();
  }
}

function closeImportLinks() {
  importLinkLoadId += 1;
  element('import-link-options').hidden = true;
  element('import-link-toggle').setAttribute('aria-expanded', 'false');
}

async function toggleImportLinks() {
  const panel = element('import-link-options');
  if (!panel.hidden) { closeImportLinks(); return; }
  const loadId = ++importLinkLoadId;
  panel.hidden = false;
  element('import-link-toggle').setAttribute('aria-expanded', 'true');
  panel.innerHTML = '<p class="muted" role="status">正在读取可用地址…</p>';
  try {
    const links = await api('/api/subscription-links?ready=true');
    if (loadId !== importLinkLoadId || !element('import-dialog').open) return;
    panel.innerHTML = links.map(({ name, url }, index) => `<button type="button" data-link-index="${index}"><strong>${escapeHtml(name || safeHost(url))}</strong><small>${escapeHtml(url)}</small></button>`).join('') || '<p class="muted">暂无可用地址，仍可手动输入。</p>';
    panel.querySelectorAll('button').forEach((button) => {
      button.addEventListener('click', () => {
        const link = links[Number(button.dataset.linkIndex)];
        element('import-url').value = link.url;
        element('import-json').value = '';
        element('import-file').value = '';
        setImportOrigin(link.id);
        resetImportPreview(); closeImportLinks(); element('import-url').focus();
      });
    });
  } catch (error) {
    if (loadId !== importLinkLoadId) return;
    panel.innerHTML = `<p class="danger" role="status">${escapeHtml(error.message)}</p>`;
  }
}

function setImportOrigin(id) {
  importLinkId = id;
  element('import-tracking-note').hidden = id === null;
}

function openImport(linkId = null, url = '') {
  element('import-form').reset();
  element('import-url').value = url;
  setImportOrigin(linkId);
  resetImportPreview();
  closeImportLinks();
  element('import-dialog').showModal();
}

function syncValue(field, key) {
  if (!Object.hasOwn(field, key)) return '（无此字段）';
  return typeof field[key] === 'string' ? field[key] : JSON.stringify(field[key], null, 2);
}

function renderSyncPage() {
  if (!syncState) return;
  const { changes, selected, page } = syncState;
  const pages = Math.ceil(changes.length / syncPageSize);
  element('sync-pages').hidden = pages < 2;
  element('sync-prev').disabled = page === 0;
  element('sync-next').disabled = page + 1 >= pages;
  element('sync-page-number').textContent = `${page + 1} / ${pages}`;
  element('sync-changes').innerHTML = changes.slice(page * syncPageSize, (page + 1) * syncPageSize).map((change) => {
    const label = change.conflict ? '有冲突' : { new: '新增', modified: '修改', removed: '上游移除' }[change.status];
    const control = change.blocked ? '' : `<input type="checkbox" data-sync-id="${change.id}" aria-label="${escapeHtml(change.conflict ? `采用上游版本：${change.name}` : `选择 ${change.name}`)}" ${selected.has(change.id) ? 'checked' : ''}>`;
    const key = change.kind === 'vod' ? ` · ${escapeHtml(change.key)}` : '';
    const hint = change.blocked ? `<p class="muted">${escapeHtml(change.blocked_reason)}</p>` : '';
    const fields = change.fields.length ? `<details data-sync-fields="${change.id}"><summary>${change.conflict ? '查看冲突；勾选即采用变更字段的上游值' : `查看 ${change.fields.length} 个字段`}</summary><div></div></details>` : '';
    return `<article class="sync-item"><header>${control}<div><strong>${escapeHtml(change.name)}</strong><small>${change.kind === 'vod' ? '影视' : '直播'}${key}</small></div><span class="sync-status" data-status="${change.conflict ? 'conflict' : change.status}">${label}</span></header>${hint}${fields}</article>`;
  }).join('');
  updateSyncSelection();
}

function updateSyncSelection() {
  const total = syncState?.selected.size ?? 0;
  element('sync-apply').disabled = !total;
  element('sync-apply').textContent = total ? `应用 ${total} 项到草稿` : '应用到草稿';
}

async function openSync(id) {
  const dialog = element('sync-dialog');
  const request = { id, selected: new Set(), changes: [], page: 0 };
  syncState = request;
  renderSyncPage();
  element('sync-status').textContent = '正在读取最新上游配置…';
  dialog.showModal();
  try {
    const result = await post(`/api/subscription-links/${id}/sync-preview`);
    if (!dialog.open || syncState !== request) return;
    Object.assign(request, result);
    const warning = result.ignored ? `；另有 ${result.ignored} 项无效或标识不唯一，已跳过` : '';
    element('sync-status').textContent = (result.tracking
      ? (result.changes.length ? `发现 ${result.changes.length} 项变更` : '没有待应用的上游变更')
      : '尚未跟踪此订阅。请从接口源库点击「导入」并选择要跟踪的条目') + warning + '。';
    renderSyncPage();
  } catch (error) {
    if (dialog.open && syncState === request) element('sync-status').textContent = error.message;
  }
}

element('sync-changes').addEventListener('change', (event) => {
  const id = Number(event.target.dataset.syncId);
  if (!id || !syncState) return;
  if (event.target.checked) syncState.selected.add(id); else syncState.selected.delete(id);
  updateSyncSelection();
});
element('sync-changes').addEventListener('toggle', (event) => {
  const details = event.target;
  const change = syncState?.changes[Number(details.dataset.syncFields) - 1];
  if (!details.open || !change || details.lastElementChild.hasChildNodes()) return;
  details.lastElementChild.innerHTML = change.fields.map((field) => `<section class="sync-field"><h3>${escapeHtml(field.field)}${field.conflict ? ' · 冲突' : ''}</h3><dl>${[['before', '上次同步'], ['local', '当前草稿'], ['upstream', '最新上游']].map(([key, label]) => `<div><dt>${label}</dt><dd>${escapeHtml(syncValue(field, key))}</dd></div>`).join('')}</dl></section>`).join('');
}, true);
element('sync-prev').addEventListener('click', () => { syncState.page -= 1; renderSyncPage(); });
element('sync-next').addEventListener('click', () => { syncState.page += 1; renderSyncPage(); });
element('sync-dialog').addEventListener('close', () => { if (!element('sync-dialog').open) syncState = null; });
element('sync-apply').addEventListener('click', async () => {
  const request = syncState;
  const selected = [...request.selected];
  if (request.changes.some((change) => change.conflict && request.selected.has(change.id)) &&
      !confirm('所选变更有冲突。确定用最新上游值替换这些冲突字段吗？')) return;
  const panel = element('sync-dialog');
  const button = element('sync-apply');
  button.disabled = true;
  element('sync-changes').inert = true;
  try {
    const result = await post(`/api/subscription-links/${request.id}/sync-apply`, { revision: request.revision, selected });
    if (syncState === request) panel.close();
    await refreshMeta();
    await loadSubscriptionLinks();
    notify(`已应用 ${result.applied} 项到草稿；尚未发布`);
  } catch (error) { notify(error.message, true); }
  finally { element('sync-changes').inert = false; updateSyncSelection(); }
});

const liveText = (value) => typeof value === 'string' ? value : '';

async function loadLiveSources() {
  liveSources = await api('/api/live-sources');
  element('live-summary').textContent = `${liveSources.length} 组直播 · ${liveSources.filter((source) => source.enabled).length} 组启用`;
  element('live-table').hidden = !liveSources.length;
  element('live-empty').hidden = Boolean(liveSources.length);
  element('live-rows').innerHTML = liveSources.map(({ id, entry, enabled }) => {
    const url = escapeHtml(liveText(entry.url));
    return `<tr><td><strong>${escapeHtml(liveText(entry.name) || `直播组 #${id}`)}</strong></td><td><span class="live-url" title="${url}">${url || '—'}</span></td><td><span class="badge ${enabled ? '' : 'off'}">${enabled ? '已启用' : '已停用'}</span></td><td><button class="text-button" data-action="edit-live" data-id="${id}">编辑</button> <button class="text-button" data-action="toggle-live" data-id="${id}">${enabled ? '停用' : '启用'}</button> <button class="text-button danger" data-action="delete-live" data-id="${id}">删除</button></td></tr>`;
  }).join('');
}

function liveDialog(source = null) {
  const form = element('live-form');
  form.reset();
  form.dataset.id = source?.id ?? '';
  ['name', 'url'].forEach((field) => {
    form.elements[field].value = liveText(source?.entry[field]);
    form.elements[field].required = !source || Boolean(form.elements[field].value);
  });
  form.elements.enabled.checked = source?.enabled ?? true;
  element('live-dialog-title').textContent = source ? '编辑直播源' : '添加直播源';
  element('live-dialog-help').textContent = source ? '只修改页面上的字段，原有直播配置的其他参数会保留。' : '填写 M3U、M3U8 或 TXT 频道清单的 HTTP(S) 地址。';
  element('live-dialog').showModal();
}

function sourceDialog(source = null) {
  const form = element('source-form');
  form.reset();
  form.elements.id.value = source?.id || '';
  if (source) {
    ['name', 'key', 'api', 'group', 'order', 'notes', 'type'].forEach((field) => { form.elements[field].value = source[field]; });
    ['enabled', 'searchable'].forEach((field) => { form.elements[field].checked = source[field]; });
  } else {
    const randomBytes = crypto.getRandomValues(new Uint8Array(16));
    form.elements.key.value = `source_${Array.from(randomBytes, (value) => value.toString(16).padStart(2, '0')).join('')}`;
  }
  element('source-dialog-title').textContent = source ? '编辑影视源' : '添加影视源';
  updateSourceType();
  element('source-dialog').showModal();
}

async function action(name, id, button) {
  if (name === 'add-software') {
    softwareForm.reset();
    element('software-dialog-title').textContent = '添加软件源';
    softwareForm.querySelector('[type="submit"]').textContent = '添加软件';
    updateSoftwareForm();
    element('software-dialog').showModal();
  }
  if (name === 'edit-account') {
    const { username } = await api('/api/account');
    if (state.view !== 'account') return;
    const form = element('account-form');
    form.reset();
    form.elements.username.value = username;
    element('account-dialog').showModal();
  }
  if (name === 'add-link') {
    element('link-form').reset(); element('link-dialog').showModal();
  }
  if (name === 'check-link') {
    await post(`/api/subscription-links/${id}/check`);
    await loadSubscriptionLinks(); notify('已安排重新检测');
  }
  if (name === 'sync-link') await openSync(id);
  if (name === 'import-link') openImport(id, button.dataset.url);
  if (name === 'delete-link' && confirm('删除这个收藏地址？已导入的源和已发布订阅不受影响。')) {
    await api(`/api/subscription-links/${id}`, { method: 'DELETE' });
    await loadSubscriptionLinks(); notify('地址已删除');
  }
  const source = state.sources.find((item) => item.id === id);
  const live = liveSources.find((item) => item.id === id);
  if (name === 'add-live') liveDialog();
  if (name === 'edit-live' && live) liveDialog(live);
  if (name === 'toggle-live' && live) {
    await api(`/api/live-sources/${id}`, { method: 'PATCH', body: JSON.stringify({ enabled: !live.enabled }) });
    await refreshMeta(); await loadLiveSources(); notify('直播源状态已保存，重新发布后生效');
  }
  if (name === 'delete-live' && live && confirm('删除这组直播源？重新发布后电视端才会更新。')) {
    await api(`/api/live-sources/${id}`, { method: 'DELETE' });
    await refreshMeta(); await loadLiveSources(); notify('直播源已删除，重新发布后生效');
  }
  if (name === 'add-source') sourceDialog();
  if (name === 'edit-source') sourceDialog(source);
  if (name === 'logout') { await post('/api/logout'); showLogin(); }
  if (name === 'delete-source' && confirm(`删除“${source.name}”？已发布快照不受影响，需重新发布。`)) {
    await api(`/api/sources/${id}`, { method: 'DELETE' });
    await refreshMeta(); await loadSources(); notify('影视源已删除；发布配置后电视端才会更新');
  }
  if (name === 'check-source') {
    const result = await post(`/api/sources/${id}/check`);
    const note = source.type === 3 ? '片单和播放仍需在 TVBox 验证。' : '实际播放仍需客户端验证。';
    notify(`${source.name}：${result.health}。${note}`);
    await loadSources();
  }
  if (name === 'previous-page' || name === 'next-page') { state.page += name === 'next-page' ? 1 : -1; await loadSources(); }
  if (name === 'clear-selection') { state.selected.clear(); document.querySelectorAll('[data-select]').forEach((input) => { input.checked = false; }); renderSelection(); }
  if (name === 'batch-enable' || name === 'batch-disable') {
    await post('/api/sources/batch', { ids: [...state.selected], enabled: name === 'batch-enable' });
    await refreshMeta(); await loadSources(); notify('批量更新已保存，重新发布后生效');
  }
  if (name === 'batch-delete') {
    const ids = [...state.selected];
    if (!ids.length || !confirm(`删除所选的 ${ids.length} 个影视源？已发布订阅不受影响，需重新发布。`)) return;
    const result = await post('/api/sources/batch-delete', { ids });
    await refreshMeta(); await loadSources(); notify(`已删除 ${result.deleted} 个影视源；重新发布后电视端才会更新`);
  }
  if (name === 'publish') {
    const { enabled, live_enabled: liveEnabled } = state.overview;
    const warning = enabled || liveEnabled ? '' : '当前没有启用的影视源或直播源。';
    if (!confirm(`将 ${enabled} 个影视源和 ${liveEnabled} 组直播发布为新版本？${warning}`)) return;
    const result = await post('/api/publication');
    await refreshMeta(); notify(`已发布 v${result.version}：${result.count} 个影视源，${result.live_count} 组直播`);
  }
  if (name === 'copy-feed') {
    if (!state.publication.active) { notify('请先发布一次配置，再复制订阅地址'); return; }
    const url = httpUrl(state.publication.path);
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(url); notify('订阅地址已复制，请勿公开分享'); }
    else { await switchView('publication'); element('feed-url').type = 'text'; element('feed-url').select(); notify('当前浏览器不允许直接复制，请复制已选中的地址'); }
  }
  if (name === 'toggle-short-feed') {
    const enabled = !state.publication.short_enabled;
    if (enabled && !confirm('开启后，任何能访问服务器的人都能读取订阅。后台改用 /admin 打开。确定开启？')) return;
    await post('/api/publication/short-address', { enabled });
    if (enabled && location.pathname === '/') history.replaceState(null, '', '/admin');
    await refreshMeta(); notify(enabled ? '短地址已开启，私密地址仍可使用' : '短地址已关闭');
  }
  if (name === 'toggle-public-port') {
    const enabled = !state.publication.public_port;
    await post('/api/publication/public-port', { enabled });
    await refreshMeta();
    notify(enabled ? '复制订阅地址时会加上指定端口' : '复制订阅地址时沿用浏览器端口');
  }
  if (name === 'copy-short-feed') {
    if (!state.publication.active) { notify('请先发布一次配置，再复制短地址'); return; }
    const input = element('short-feed-url');
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(input.value); notify('短地址已复制'); }
    else { input.focus(); input.select(); notify('请复制已选中的短地址'); }
  }
  if (name === 'rotate' && confirm('重置后旧私密订阅地址立即失效，公开短地址不受影响。确定继续？')) {
    await post('/api/publication/rotate'); await refreshMeta(); notify('地址已重置，请更新电视端配置');
  }
  if (name === 'restore' && confirm(`将订阅内容恢复为 v${id}？源库草稿不会改变。`)) {
    await post(`/api/publication/${id}/restore`); await refreshMeta(); notify(`已恢复发布版本 v${id}`);
  }
  if (name === 'import') {
    openImport();
  }
  if (name === 'apply-import' && (state.importConfig || importToken)) {
    const result = await post('/api/import', {
      config: state.importConfig ?? {}, import_token: importToken, apply: true, selected_indices: [...importSelected],
      selected_live_indices: [...importLiveSelected],
      include_globals: element('import-globals')?.checked ?? false,
    });
    element('import-dialog').close(); resetImportPreview(); state.page = 1;
    await refreshMeta();
    if (state.view === 'live') await loadLiveSources(); else if (state.view === 'links') await loadSubscriptionLinks(); else await loadSources();
    notify(`已导入 ${result.created + result.updated} 个影视源、${result.live_count} 组直播；尚未发布`);
  }
}

document.addEventListener('click', async (event) => {
  const close = event.target.closest('[data-close]');
  if (close) { close.closest('dialog').close(); return; }
  const view = event.target.closest('[data-view]');
  const button = event.target.closest('[data-action]');
  if (!view && !button) return;
  const target = view || button;
  if (target.disabled) return;
  target.disabled = true;
  try { if (view) await switchView(view.dataset.view); else await action(button.dataset.action, Number(button.dataset.id), button); }
  catch (error) { notify(error.message || '网络连接失败，请重试', true); }
  finally {
    if (target.id === 'previous-page') target.disabled = state.page <= 1;
    else if (target.id === 'next-page') target.disabled = state.page * 25 >= state.sourceTotal;
    else if (target.id === 'apply-import') updateImportSelection();
    else target.disabled = false;
  }
});

function onSubmit(id, handler) {
  element(id).addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = event.target.querySelector('[type="submit"]');
    if (button.disabled) return;
    button.disabled = true;
    try { await handler(event.target); }
    catch (error) {
      if (id === 'login-form') element('login-error').textContent = error.message;
      else if (id === 'setup-form') {
        if (error.status === 409 && error.message.includes('已初始化')) { showLogin(); element('login-error').textContent = error.message; }
        else element('setup-error').textContent = error.message;
      }
      else notify(error.message || '操作失败，请重试', true);
    }
    finally { button.disabled = false; }
  });
}

onSubmit('login-form', async (form) => {
  element('login-error').textContent = '';
  await post('/auth/login', { username: form.elements.username.value, password: form.elements.password.value });
  form.elements.password.value = ''; element('login-screen').hidden = true; element('workspace').hidden = false;
  await switchView('sources');
});

onSubmit('setup-form', async (form) => {
  element('setup-error').textContent = '';
  const username = form.elements.username.value.trim();
  const password = form.elements.password.value;
  const confirmPassword = form.elements.confirm_password.value;
  if (password.length < 12) throw new Error('管理员密码至少需要 12 个字符');
  if (password !== confirmPassword) throw new Error('两次输入的密码不一致');
  await post('/auth/setup', { username, password, confirm_password: confirmPassword });
  form.elements.password.value = form.elements.confirm_password.value = '';
  state.legacyBootstrap = false;
  element('login-screen').hidden = true; element('workspace').hidden = false;
  await switchView('sources');
});

element('account-dialog').addEventListener('close', () => element('account-form').reset());
onSubmit('account-form', async (form) => {
  const { username, current_password, password, confirm_password } = form.elements;
  if (password.value !== confirm_password.value) throw new Error('两次输入的新密码不一致');
  const result = await api('/api/account', { method: 'PUT', body: JSON.stringify({ username: username.value, current_password: current_password.value, password: password.value || null }) });
  element('login-form').elements.username.value = username.value.trim();
  current_password.value = password.value = confirm_password.value = '';
  if (!result.changed) { element('account-dialog').close(); notify('账号设置未变更'); return; }
  state.legacyBootstrap = false;
  showLogin();
  notify('账号设置已保存，请重新登录');
  element('login-form').elements.password.focus();
});

onSubmit('source-form', async (form) => {
  const values = Object.fromEntries(new FormData(form));
  const id = values.id; delete values.id;
  values.order = Number(values.order); values.enabled = form.elements.enabled.checked; values.searchable = form.elements.searchable.checked; values.type = Number(values.type);
  await api(id ? `/api/sources/${id}` : '/api/sources', { method: id ? 'PUT' : 'POST', body: JSON.stringify(values) });
  element('source-dialog').close(); await refreshMeta(); await loadSources(); notify('影视源已保存，发布后同步到电视端配置');
});

onSubmit('link-form', async (form) => {
  await post('/api/subscription-links', Object.fromEntries(new FormData(form)));
  element('link-dialog').close(); await loadSubscriptionLinks(); notify('地址已保存，后台会自动检测');
});

onSubmit('live-form', async (form) => {
  const id = form.dataset.id;
  const original = liveSources.find((source) => source.id === Number(id));
  const values = { enabled: form.elements.enabled.checked };
  for (const field of ['name', 'url']) {
    const value = form.elements[field].value;
    if (!original || value !== liveText(original.entry[field])) values[field] = value;
  }
  await api(id ? `/api/live-sources/${id}` : '/api/live-sources', { method: id ? 'PATCH' : 'POST', body: JSON.stringify(values) });
  element('live-dialog').close(); await refreshMeta(); await loadLiveSources(); notify('直播源已保存，重新发布后生效');
});

function resetImportPreview() {
  importRevision += 1;
  state.importConfig = null;
  importToken = null;
  importItems = [];
  importSelected = new Set();
  importLiveSelected = new Set();
  element('import-result').hidden = true;
  element('import-result').replaceChildren();
  updateImportSelection();
}

function visibleImportItems() {
  const query = element('import-search').value.trim().toLowerCase();
  return importItems.filter(({ key, name }) => `${name} ${key}`.toLowerCase().includes(query));
}

function updateImportSelection() {
  const button = element('apply-import');
  const includeGlobals = element('import-globals')?.checked ?? false;
  const total = importSelected.size + importLiveSelected.size;
  button.disabled = (!state.importConfig && !importToken) || (!total && !includeGlobals);
  button.textContent = total ? `导入所选 ${total} 项` : includeGlobals ? '导入全局配置' : '导入所选';
  const count = element('import-count');
  if (count) count.textContent = `已选 ${importSelected.size} / ${importItems.length}`;
  const liveCount = element('import-live-count');
  if (liveCount) liveCount.textContent = `已选 ${importLiveSelected.size} / ${element('import-live-items').children.length}`;
  const globals = element('import-global-details');
  if (globals) globals.hidden = !includeGlobals;
}

function renderImportItems() {
  const items = visibleImportItems();
  const types = { 0: 'XML', 1: 'JSON', 3: '插件' };
  element('import-items').innerHTML = items.map((item) => `<label class="import-item"><input type="checkbox" data-import-index="${item.index}" ${importSelected.has(item.index) ? 'checked' : ''}><span><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(item.key)} · ${types[item.type]}</small></span><span class="${item.overwrite ? 'import-overwrite' : 'muted'}">${item.overwrite ? '覆盖' : '新增'}</span></label>`).join('') || '<p class="muted">没有匹配的影视源</p>';
  element('import-select-visible').disabled = !items.length;
  updateImportSelection();
}

onSubmit('import-form', async () => {
  resetImportPreview();
  const revision = importRevision;
  const url = element('import-url').value.trim();
  const text = element('import-json').value.trim();
  if (url && text) throw new Error('请只填写订阅地址或配置 JSON 其中一项');
  if (!url && !text) throw new Error('请填写订阅地址或导入配置 JSON');
  let config, result, token;
  if (url && importLinkId !== null) {
    const response = await post(`/api/subscription-links/${importLinkId}/import-preview`);
    token = response.import_token;
    result = response.preview;
  } else if (url) {
    const response = await post('/api/import/subscription', { url });
    config = response.config;
    result = response.preview;
  } else {
    try { config = JSON.parse(text); } catch { throw new Error('JSON 格式有误，请检查引号、逗号和括号'); }
    result = await post('/api/import', { config });
  }
  if (revision !== importRevision || !element('import-dialog').open) return;
  state.importConfig = config;
  importToken = token ?? null;
  importItems = result.items;
  importSelected = new Set();
  importLiveSelected = new Set();
  const fields = (names) => names.length ? names.map((name) => `<code>${escapeHtml(name)}</code>`).join(' ') : '无';
  const globals = result.global_fields === null
    ? ''
    : `<label class="import-global"><input id="import-globals" type="checkbox"> 同时替换全局配置</label><div id="import-global-details" hidden><p>替换为：${fields(result.global_fields)}</p>${result.removed_global_fields.length ? `<p class="danger">将移除：${fields(result.removed_global_fields)}</p>` : ''}</div>`;
  const livePicker = result.live_items.length ? `<div class="import-picker"><strong>直播源 · ${result.live_created} 组新增 · ${result.live_updated} 组覆盖</strong><div class="import-picker-actions"><span id="import-live-count" aria-live="polite"></span><button type="button" class="text-button" id="import-live-existing">勾选已加入</button><button type="button" class="text-button" id="import-live-new">勾选未加入</button><button type="button" class="text-button" id="import-live-all">全选直播</button><button type="button" class="text-button" id="import-live-clear">取消全选</button></div><div id="import-live-items" class="import-items">${result.live_items.map((item) => `<label class="import-item"><input type="checkbox" data-live-index="${item.index}"><span><strong>${escapeHtml(liveText(item.name) || `直播组 ${item.index}`)}</strong><small>${escapeHtml(liveText(item.url) || '无独立清单地址')}${item.enabled ? '' : ' · 已停用'}</small></span><span class="${item.overwrite ? 'import-overwrite' : 'muted'}">${item.overwrite ? '覆盖' : '新增'}</span></label>`).join('')}</div></div>` : '';
  const vodPicker = importItems.length ? '<div class="import-picker"><strong>影视源</strong><input id="import-search" type="search" placeholder="搜索源名称或标识" aria-label="搜索待导入的影视源"><div class="import-picker-actions"><span id="import-count" aria-live="polite"></span><button type="button" class="text-button" id="import-select-existing">勾选已加入</button><button type="button" class="text-button" id="import-select-new">勾选未加入</button><button type="button" class="text-button" id="import-select-visible">全选当前结果</button><button type="button" class="text-button" id="import-clear">取消全选</button></div><div id="import-items" class="import-items"></div></div>' : '';
  const errors = [
    ...result.errors.map((error) => ({ ...error, label: '影视源' })),
    ...result.live_errors.map((error) => ({ ...error, label: '直播源' })),
  ];
  const pluginNote = [
    result.bound_plugins ? `<p class="muted">${result.bound_plugins} 个插件源会保留自己的插件包，不必勾选「同时替换全局配置」。</p>` : '',
    result.unbound_csp_plugins ? `<p class="danger">${result.unbound_csp_plugins} 个插件源没有独立插件包，仍依赖发布配置的全局插件包。</p>` : '',
  ].join('');
  element('import-result').hidden = false;
  element('import-result').innerHTML = `<strong>${result.format === 'tvbox' ? 'TVBox 单仓' : 'iBoxAPI 备份'} · 影视源 ${result.created} 个新增、${result.updated} 个覆盖</strong>${state.view === 'live' ? livePicker + vodPicker : vodPicker + livePicker}${!result.live_items.length && state.view === 'live' ? '<p class="muted">未找到可导入的直播源。</p>' : ''}${globals}${pluginNote}${result.relative_paths ? '<p class="danger">检测到相对路径。迁移到新地址前，请确认插件或资源路径仍可访问。</p>' : ''}<p class="muted">${escapeHtml(result.note)}</p>${errors.length ? `<details><summary>${errors.length} 个无效条目，不会导入</summary>${errors.slice(0, 30).map((error) => `<p class="danger">${error.label}第 ${error.index} 项：${escapeHtml(error.message)}</p>`).join('')}${errors.length > 30 ? '<p>仅显示前 30 项。</p>' : ''}</details>` : ''}`;
  element('import-globals')?.addEventListener('change', updateImportSelection);
  function setAllLive(checked, match = () => true) {
    importLiveSelected = new Set(checked ? result.live_items.filter(match).map((item) => item.index) : []);
    element('import-live-items').querySelectorAll('input').forEach((input) => {
      input.checked = importLiveSelected.has(Number(input.dataset.liveIndex));
    });
    updateImportSelection();
  }
  element('import-live-existing')?.addEventListener('click', () => setAllLive(true, (item) => item.overwrite));
  element('import-live-new')?.addEventListener('click', () => setAllLive(true, (item) => !item.overwrite));
  element('import-live-all')?.addEventListener('click', () => setAllLive(true));
  element('import-live-clear')?.addEventListener('click', () => setAllLive(false));
  element('import-live-items')?.addEventListener('change', (event) => {
    const index = Number(event.target.dataset.liveIndex);
    if (event.target.checked) importLiveSelected.add(index); else importLiveSelected.delete(index);
    updateImportSelection();
  });
  if (!importItems.length) { updateImportSelection(); return; }
  function setVodPreset(match) {
    importSelected = new Set(importItems.filter(match).map((item) => item.index));
    renderImportItems();
  }
  element('import-search').addEventListener('input', renderImportItems);
  element('import-select-existing').addEventListener('click', () => setVodPreset((item) => item.overwrite));
  element('import-select-new').addEventListener('click', () => setVodPreset((item) => !item.overwrite));
  element('import-select-visible').addEventListener('click', () => {
    visibleImportItems().forEach((item) => importSelected.add(item.index)); renderImportItems();
  });
  element('import-clear').addEventListener('click', () => { importSelected.clear(); renderImportItems(); });
  element('import-items').addEventListener('change', (event) => {
    const index = Number(event.target.dataset.importIndex);
    if (event.target.checked) importSelected.add(index); else importSelected.delete(index);
    updateImportSelection();
  });
  renderImportItems();
});

element('select-all').addEventListener('change', (event) => {
  state.selected = new Set(event.target.checked ? state.sources.map((source) => source.id) : []);
  document.querySelectorAll('[data-select]').forEach((input) => { input.checked = event.target.checked; }); renderSelection();
});
element('source-rows').addEventListener('change', (event) => {
  if (!event.target.matches('[data-select]')) return;
  const id = Number(event.target.dataset.select);
  if (event.target.checked) state.selected.add(id); else state.selected.delete(id);
  renderSelection();
});
let searchTimer;
element('source-search').addEventListener('input', () => {
  clearTimeout(searchTimer); state.page = 1; state.loadId += 1;
  searchTimer = setTimeout(() => loadSources().catch((error) => notify(error.message, true)), 250);
});
element('group-filter').addEventListener('change', () => { state.page = 1; loadSources().catch((error) => notify(error.message, true)); });
element('import-json').addEventListener('input', resetImportPreview);
element('import-url').addEventListener('input', () => { setImportOrigin(null); resetImportPreview(); closeImportLinks(); });
element('import-link-toggle').addEventListener('click', toggleImportLinks);
element('import-dialog').addEventListener('close', closeImportLinks);
element('import-dialog').addEventListener('cancel', (event) => {
  if (element('import-link-options').hidden) return;
  event.preventDefault(); closeImportLinks(); element('import-link-toggle').focus();
});
element('import-dialog').addEventListener('click', (event) => {
  if (!event.target.closest('.subscription-picker')) closeImportLinks();
});
setInterval(() => {
  if (state.view === 'links' && !element('workspace').hidden && !document.hidden) loadSubscriptionLinks().catch(() => {});
}, 5000);
element('import-file').addEventListener('change', async (event) => {
  const file = event.target.files[0]; if (!file) return;
  resetImportPreview();
  const revision = importRevision;
  if (file.size > 2_000_000) { notify('文件超过 2 MB，请拆分后导入', true); return; }
  try {
    const text = await file.text();
    if (revision !== importRevision || !element('import-dialog').open) return;
    element('import-url').value = '';
    setImportOrigin(null);
    element('import-json').value = text;
  } catch { notify('读取文件失败，请重新选择', true); }
});
const softwareForm = element('software-form');
const softwareEditDialog = element('software-edit-dialog');
const softwareEditForm = element('software-edit-form');
let softwareItems = [];
const softwarePresets = {
  vlc: ['VLC for Android', '支持 Android TV 的通用播放器。', 'https://www.videolan.org/vlc/download-android.html'],
  just: ['Just (Video) Player', '支持 Android TV 的视频播放器。', 'https://github.com/moneytoo/Player/releases'],
};
function updateSoftwareForm() {
  const upload = softwareForm.elements.kind.value === 'package';
  element('software-url-label').hidden = upload;
  element('software-platform-label').hidden = upload;
  element('software-package-label').hidden = !upload;
  softwareForm.elements.url.required = !upload;
  softwareForm.elements.package_file.required = upload;
}
const softwarePlatforms = { android: 'Android', ios: 'iOS', macos: 'macOS', windows: 'Windows', linux: 'Linux' };
const lanzouSettings = element('lanzou-settings');
const lanzouSave = lanzouSettings.querySelector('button');

async function loadLanzouSettings() {
  const settings = await api('/api/software/settings/lanzou');
  lanzouSettings.elements.endpoint.value = settings.endpoint;
  lanzouSave.disabled = false;
}

lanzouSettings.addEventListener('submit', async (event) => {
  event.preventDefault();
  await softwareAction(lanzouSave, async () => {
    const result = await api('/api/software/settings/lanzou', {
      method: 'PUT', body: JSON.stringify({ endpoint: lanzouSettings.elements.endpoint.value }),
    });
    lanzouSettings.elements.endpoint.value = result.endpoint;
    notify(result.endpoint ? '蓝奏云解析接口已保存' : '蓝奏云解析已关闭');
  });
});

async function loadSoftware() {
  const result = await api('/api/software');
  softwareItems = result.items;
  element('nav-software-count').textContent = new Set(softwareItems.map((item) => `${item.name}\u001f${item.platform}`)).size;
  element('software-empty').hidden = softwareItems.length > 0;
  const rows = element('software-rows');
  rows.innerHTML = softwareItems.map((item) => {
    const initial = Array.from(item.name).find((character) => /[\p{L}\p{N}]/u.test(character))?.toUpperCase() ?? '↓';
    const platform = softwarePlatforms[item.platform];
    const method = item.size ? `${platform || '安装包'} · ${(item.size / 1048576).toFixed(1)} MiB` : platform ? `${platform} · 下载链接` : '下载链接';
    const variant = item.variant ? `<small class="software-admin-variant">${escapeHtml(item.variant)}</small>` : '';
    return `<tr><td><div class="admin-software-entry"><span class="admin-software-icon" aria-hidden="true">${escapeHtml(initial)}</span><div><strong>${escapeHtml(item.name)}</strong>${variant}<p>${escapeHtml(item.description)}</p></div></div></td><td>${escapeHtml(method)}</td><td><div class="row-actions"><button class="text-button" data-software-add-variant="${item.id}">添加版本</button><button class="text-button" data-software-edit="${item.id}">编辑版本</button><button class="text-button danger" data-software-delete="${item.id}" data-name="${escapeHtml(item.name)}" data-variant="${escapeHtml(item.variant)}">删除版本</button></div></td></tr>`;
  }).join('');
  rows.querySelectorAll('.admin-software-icon').forEach((tile, index) => {
    const url = softwareItems[index].icon_url;
    if (!url) return;
    const icon = document.createElement('img');
    icon.alt = '';
    icon.loading = 'lazy';
    icon.addEventListener('error', () => icon.remove(), { once: true });
    tile.append(icon);
    icon.src = url;
  });
}
async function softwareAction(button, operation) {
  button.disabled = true;
  try { await operation(); }
  catch (error) { notify(error.message, true); }
  finally { button.disabled = false; }
}
function selectedSoftwareIcon(input) {
  const file = input.files[0];
  if (file && file.size > 2 * 1048576) throw new Error('图标最大支持 2 MiB');
  return file;
}
function uploadSoftwareIcon(id, file) {
  return api(`/api/software/${id}/icon`, { method: 'PUT', body: file, headers: { 'Content-Type': 'application/octet-stream' } });
}
softwareEditForm.elements.icon_file.addEventListener('change', () => {
  if (softwareEditForm.elements.icon_file.files.length) softwareEditForm.elements.remove_icon.checked = false;
});
softwareEditForm.elements.remove_icon.addEventListener('change', () => {
  if (softwareEditForm.elements.remove_icon.checked) softwareEditForm.elements.icon_file.value = '';
});
softwareForm.elements.kind.addEventListener('change', updateSoftwareForm);
element('software-presets').addEventListener('change', (event) => {
  const preset = softwarePresets[event.target.value];
  if (!preset) return;
  [softwareForm.elements.name.value, softwareForm.elements.description.value, softwareForm.elements.url.value] = preset;
  softwareForm.elements.kind.value = 'link';
  softwareForm.elements.platform.value = 'android';
  updateSoftwareForm();
});
softwareForm.addEventListener('submit', (event) => {
  event.preventDefault();
  return softwareAction(event.submitter, async () => {
      const { name, description, variant, url, kind, platform, package_file, icon_file } = softwareForm.elements;
    const icon = selectedSoftwareIcon(icon_file);
    let created;
    if (kind.value === 'package') {
      const file = package_file.files[0];
      if (!file || file.size > 128 * 1048576) throw new Error('请选择不超过 128 MiB 的安装包');
      const query = new URLSearchParams({ name: name.value, description: description.value, variant: variant.value, filename: file.name });
      created = await api(`/api/software/package?${query}`, { method: 'POST', body: file, headers: { 'Content-Type': 'application/octet-stream' } });
    } else created = await post('/api/software', { name: name.value, description: description.value, variant: variant.value, url: url.value, platform: platform.value });
    let iconError;
    if (icon) {
      try { await uploadSoftwareIcon(created.id, icon); }
      catch (error) { iconError = error; }
    }
    const addedName = name.value;
    const addedVariant = variant.value;
    softwareForm.reset();
    element('software-dialog-title').textContent = '添加软件源';
    softwareForm.querySelector('[type="submit"]').textContent = '添加软件';
    updateSoftwareForm();
    await loadSoftware();
    element('software-dialog').close();
    if (iconError) notify(`软件已添加，图标未保存：${iconError.message}。可在「编辑」中重试`, true);
    else notify(`已添加「${addedName}」${addedVariant ? `· ${addedVariant}` : ''}`);
  });
});
softwareEditForm.addEventListener('submit', (event) => {
  event.preventDefault();
  return softwareAction(event.submitter, async () => {
    const { app_id, name, description, variant, url, platform, icon_file, remove_icon } = softwareEditForm.elements;
    const icon = selectedSoftwareIcon(icon_file);
    const body = { name: name.value, description: description.value, variant: variant.value };
    if (!url.disabled) Object.assign(body, { url: url.value, platform: platform.value });
    await api(`/api/software/${app_id.value}`, { method: 'PUT', body: JSON.stringify(body) });
    try {
      if (icon) await uploadSoftwareIcon(app_id.value, icon);
      else if (remove_icon.checked) await api(`/api/software/${app_id.value}/icon`, { method: 'DELETE' });
    } catch (error) {
      await loadSoftware();
      throw new Error(`软件资料已保存，图标未更改：${error.message}`);
    }
    softwareEditDialog.close();
    await loadSoftware();
    notify('软件资料已更新');
  });
});
element('software-rows').addEventListener('click', (event) => {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.softwareAddVariant) {
    const item = softwareItems.find((entry) => entry.id === Number(button.dataset.softwareAddVariant));
    if (!item) return;
    softwareForm.reset();
    softwareForm.elements.name.value = item.name;
    softwareForm.elements.description.value = item.description;
    element('software-dialog-title').textContent = '为软件添加版本';
    softwareForm.querySelector('[type="submit"]').textContent = '添加版本';
    updateSoftwareForm();
    element('software-dialog').showModal();
    return;
  }
  if (button.dataset.softwareEdit) {
    const item = softwareItems.find((entry) => entry.id === Number(button.dataset.softwareEdit));
    if (!item) return;
    softwareEditForm.reset();
    const { app_id, name, description, variant, url, platform } = softwareEditForm.elements;
    element('software-remove-icon').hidden = !item.has_custom_icon;
    app_id.value = item.id;
    name.value = item.name;
    variant.value = item.variant || '';
    description.value = item.description;
    url.value = item.url;
    url.disabled = Boolean(item.size);
    url.required = !item.size;
    element('software-edit-url').hidden = Boolean(item.size);
    platform.value = item.platform || '';
    element('software-edit-platform').hidden = Boolean(item.size);
    element('software-edit-apk').hidden = !item.size;
    softwareEditDialog.showModal();
    return;
  }
  if (button.dataset.softwareDelete && confirm(`删除「${button.dataset.name}」${button.dataset.variant ? `· ${button.dataset.variant}」` : '」的这个版本'}？不会卸载电视上的应用。`)) {
    return softwareAction(button, async () => {
      await api(`/api/software/${button.dataset.softwareDelete}`, { method: 'DELETE' });
      await loadSoftware();
      notify('软件已从库中移除');
    });
  }
});

element('feed-url').addEventListener('click', (event) => { event.target.type = 'text'; event.target.select(); });
element('feed-url').addEventListener('blur', (event) => { event.target.type = 'password'; });
document.querySelectorAll('dialog').forEach((dialog) => dialog.addEventListener('close', () => { if (dialog.contains(element('toast'))) document.body.append(element('toast')); }));

(async () => {
  try {
    const status = await api('/auth/status');
    state.legacyBootstrap = Boolean(status.legacy_bootstrap);
    if (status.setup_required) { showAuth(true); return; }
    await api('/api/session');
    element('login-screen').hidden = true; element('workspace').hidden = false; await switchView('sources');
  }
  catch (error) {
    showLogin();
    if (error.status !== 401) element('login-error').textContent = error.message;
  }
})();
