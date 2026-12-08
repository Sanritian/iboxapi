const state = { view: 'sources', page: 1, sourceTotal: 0, sources: [], selected: new Set(), rules: [], publication: null, overview: null, importConfig: null, preview: null, loadId: 0 };
let importRevision = 0;
const element = (id) => document.getElementById(id);
const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
const labels = { sources: ['影视源库', 'SOURCE LIBRARY', '你的影视源，一处管理。', '整理、检测、发布。让电视端只需要一个配置地址。'], rules: ['广告规则', 'AD RULE WORKSPACE', '先看清命中，再决定过滤。', '每条规则绑定一个源，保留可解释、可回退的处理边界。'], publication: ['配置发布', 'CONFIGURATION RELEASES', '让配置更新，有迹可循。', '草稿与发布分离。维护源库时，不打扰正在看电视的人。'], events: ['操作记录', 'ACTIVITY LOG', '每一次维护，都有记录。', '查看源变更、发布版本和广告规则预览记录。'] };
let toastTimer;
let scanDialogId = 0;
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

function showLogin() {
  document.querySelectorAll('dialog[open]').forEach((dialog) => dialog.close());
  element('workspace').hidden = true;
  element('login-screen').hidden = false;
}

async function api(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { 'Content-Type': 'application/json', 'X-BoxAPI': '1', ...options.headers } });
  const payload = await response.json();
  if (!response.ok) {
    if (response.status === 401 && path !== '/auth/login') showLogin();
    const fields = payload.fields?.map((entry) => `${entry.field}: ${entry.message}`).join('；');
    throw new Error(fields || (typeof payload.detail === 'string' ? payload.detail : '请求失败，请重试'));
  }
  return payload;
}

const post = (path, body) => api(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) });
const localTime = (value) => new Date(value.replace(' ', 'T') + 'Z').toLocaleString('zh-CN', { hour12: false });

function safeHost(url) {
  try { const parsed = new URL(url); return parsed.host + parsed.pathname; } catch { return '地址无效'; }
}

function download(content, name, type = 'text/plain') {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function refreshMeta() {
  const [overview, publication] = await Promise.all([api('/api/overview'), api('/api/publication')]);
  state.overview = overview;
  state.publication = publication;
  element('nav-count').textContent = overview.total;
  element('source-total').textContent = overview.total;
  element('enabled-total').textContent = overview.enabled;
  element('draft-label').textContent = `${overview.enabled} 个启用源`;
  element('active-label').textContent = publication.active ? `已发布 · v${publication.active}` : '尚未发布';
  const previousGroup = element('group-filter').value;
  element('group-filter').innerHTML = '<option value="">全部分组</option>' + overview.groups.map((group) => `<option value="${escapeHtml(group)}">${escapeHtml(group)}</option>`).join('');
  element('group-filter').value = overview.groups.includes(previousGroup) ? previousGroup : '';
  element('known-groups').innerHTML = overview.groups.map((group) => `<option value="${escapeHtml(group)}"></option>`).join('');
  element('feed-url').value = new URL(publication.path, location.origin).href;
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
  element('source-rows').innerHTML = result.items.map((source) => `<tr><td class="check-cell"><input type="checkbox" data-select="${source.id}" aria-label="选择 ${escapeHtml(source.name)}"></td><td><div class="source-name"><span class="source-icon">JSON</span><div><strong title="${escapeHtml(source.name)}">${escapeHtml(source.name)}</strong><small title="${escapeHtml(safeHost(source.api))}">${escapeHtml(safeHost(source.api))}</small></div></div></td><td><span class="group-tag">${escapeHtml(source.group)}</span></td><td><span class="badge ${source.enabled ? '' : 'off'}">${source.enabled ? '● 已启用' : '○ 已停用'}</span><small class="health-text" title="${escapeHtml(source.health)}">${escapeHtml(source.health)}</small></td><td><div class="row-actions"><button data-action="edit-source" data-id="${source.id}">编辑</button><button data-action="check-source" data-id="${source.id}">检测</button><button data-action="add-rule" data-id="${source.id}">规则</button><button data-action="delete-source" data-id="${source.id}" class="danger">删除</button></div></td></tr>`).join('');
  element('source-empty').hidden = result.total > 0;
  element('source-rows').querySelectorAll('.source-icon').forEach((icon, index) => {
    const source = result.items[index];
    icon.textContent = ({ 0: 'XML', 1: 'JSON', 3: '插件' })[source.type];
    const check = icon.closest('tr').querySelector('[data-action="check-source"]');
    const scan = document.createElement('button');
    scan.dataset.action = 'ad-scan';
    scan.dataset.id = source.id;
    scan.textContent = '广告抽查';
    check.after(scan);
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

async function loadRules() {
  state.rules = await api('/api/rules');
  element('rule-cards').innerHTML = state.rules.length ? state.rules.map((rule) => `<article class="panel rule-card"><span class="eyebrow">${escapeHtml(rule.source_name)} · 仅预览</span><h3>${escapeHtml(rule.name)}</h3><p>最多删除 ${(rule.max_removed_ratio * 100).toFixed(0)}% 的总时长；超过即停止过滤。</p><pre>${escapeHtml(rule.patterns.join('\n'))}</pre><footer><button class="secondary" data-action="preview-rule" data-id="${rule.id}">预览清单 →</button><button class="text-button" data-action="edit-rule" data-id="${rule.id}">编辑</button><button class="text-button danger" data-action="delete-rule" data-id="${rule.id}">删除</button></footer></article>`).join('') : '<div class="panel empty"><div class="empty-symbol">⌁</div><h3>先确认广告，再记录特征</h3><p>在源库中点击某个源的“规则”，<br>为它保存已经确认的广告地址特征。</p><button class="secondary" data-view="sources">前往源库 →</button></div>';
}

function renderPublications() {
  const publication = state.publication;
  element('versions-empty').hidden = publication.versions.length > 0;
  element('version-rows').innerHTML = publication.versions.map((version) => `<tr><td><strong>v${version.id}</strong></td><td>${escapeHtml(localTime(version.created_at))}</td><td>${version.count} 个源</td><td><span class="badge ${version.id === publication.active ? '' : 'off'}">${version.id === publication.active ? '当前版本' : '历史版本'}</span></td><td>${version.id === publication.active ? '—' : `<button class="text-button" data-action="restore" data-id="${version.id}">恢复此版本</button>`}</td></tr>`).join('');
}

function renderEvents() {
  element('event-list').innerHTML = state.overview.events.length ? state.overview.events.map((event) => `<article class="event-item"><strong>${escapeHtml(event.action)}</strong><p>${escapeHtml(event.detail)}</p><time>${escapeHtml(localTime(event.created_at))}</time></article>`).join('') : '<div class="empty"><h3>暂时还没有操作记录</h3><p>新增源、发布配置或预览规则后，会在这里留下记录。</p></div>';
}

async function switchView(view) {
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
  action.dataset.action = view === 'publication' ? 'publish' : view === 'rules' ? 'go-sources' : 'add-source';
  action.textContent = view === 'publication' ? '↗ 发布当前配置' : view === 'rules' ? '前往源库创建规则' : '＋ 添加影视源';
  await refreshMeta();
  if (view === 'sources') await loadSources();
  if (view === 'rules') await loadRules();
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

async function action(name, id) {
  const source = state.sources.find((item) => item.id === id);
  if (name === 'add-source') sourceDialog();
  if (name === 'edit-source') sourceDialog(source);
  if (name === 'go-sources') await switchView('sources');
  if (name === 'logout') { await post('/api/logout'); showLogin(); }
  if (name === 'delete-source' && confirm(`删除“${source.name}”？关联的规则也会删除。已发布快照不受影响，需重新发布。`)) {
    await api(`/api/sources/${id}`, { method: 'DELETE' });
    await refreshMeta(); await loadSources(); notify('影视源已删除；发布配置后电视端才会更新');
  }
  if (name === 'check-source') {
    const result = await post(`/api/sources/${id}/check`);
    notify(`${source.name}：${result.health}。实际播放仍需客户端验证。`);
    await loadSources();
  }
  if (name === 'ad-scan') {
    const form = element('ad-scan-form');
    form.reset();
    form.dataset.sourceId = id;
    scanDialogId += 1;
    const plugin = source.type === 3;
    form.elements.playlist_url.required = plugin;
    element('ad-scan-source').textContent = source.name;
    element('ad-scan-url-label').textContent = plugin ? '点播 M3U8 地址（必填）' : '点播 M3U8 地址（选填）';
    element('ad-scan-help').textContent = plugin ? '在 TVBox 播放后填入实际媒体清单地址；不会运行插件。' : '留空时，抽查首页最多两部影片，每部只查一条线路的一个剧集。';
    element('ad-scan-result').textContent = '';
    element('ad-scan-dialog').showModal();
  }
  if (name === 'previous-page' || name === 'next-page') { state.page += name === 'next-page' ? 1 : -1; await loadSources(); }
  if (name === 'clear-selection') { state.selected.clear(); document.querySelectorAll('[data-select]').forEach((input) => { input.checked = false; }); renderSelection(); }
  if (name === 'batch-enable' || name === 'batch-disable') {
    await post('/api/sources/batch', { ids: [...state.selected], enabled: name === 'batch-enable' });
    await refreshMeta(); await loadSources(); notify('批量更新已保存，重新发布后生效');
  }
  if (name === 'publish' && confirm(`将当前 ${state.overview.enabled} 个启用源发布为新版本？${state.overview.enabled === 0 ? '当前为空配置，电视端将没有影视源。' : ''}`)) {
    const result = await post('/api/publication');
    await refreshMeta(); notify(`已发布 v${result.version}，包含 ${result.count} 个源`);
  }
  if (name === 'copy-feed') {
    if (!state.publication.active) { notify('请先发布一次配置，再复制订阅地址'); return; }
    const url = new URL(state.publication.path, location.origin).href;
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(url); notify('订阅地址已复制，请勿公开分享'); }
    else { await switchView('publication'); element('feed-url').type = 'text'; element('feed-url').select(); notify('当前浏览器不允许直接复制，请复制已选中的地址'); }
  }
  if (name === 'rotate' && confirm('重置后旧订阅地址立即失效，需要重新配置每台电视。确定继续？')) {
    await post('/api/publication/rotate'); await refreshMeta(); notify('地址已重置，请更新电视端配置');
  }
  if (name === 'restore' && confirm(`将订阅内容恢复为 v${id}？源库草稿不会改变。`)) {
    await post(`/api/publication/${id}/restore`); await refreshMeta(); notify(`已恢复发布版本 v${id}`);
  }
  if (name === 'import') {
    element('import-form').reset(); resetImportPreview(); element('import-dialog').showModal();
  }
  if (name === 'apply-import' && state.importConfig) {
    const result = await post('/api/import', { config: state.importConfig, apply: true });
    element('import-dialog').close(); state.page = 1; await refreshMeta(); await loadSources(); notify(`导入完成：新增 ${result.created}，覆盖 ${result.updated}；尚未发布`);
  }
  if (name === 'add-rule') {
    const form = element('rule-form'); form.reset(); form.elements.source_id.value = id;
    form.dataset.ruleId = '';
    form.querySelector('h2').textContent = '创建源专属规则';
    element('rule-source-name').textContent = `关联源：${source.name}（${source.key}）`;
    element('rule-dialog').showModal();
  }
  if (name === 'edit-rule') {
    const rule = state.rules.find((item) => item.id === id);
    const form = element('rule-form'); form.reset();
    form.dataset.ruleId = id;
    form.querySelector('h2').textContent = '编辑源专属规则';
    form.elements.source_id.value = rule.source_id;
    form.elements.name.value = rule.name;
    form.elements.patterns.value = rule.patterns.join('\n');
    form.elements.ratio.value = Math.round(rule.max_removed_ratio * 100);
    element('rule-source-name').textContent = `关联源：${rule.source_name}`;
    element('rule-dialog').showModal();
  }
  if (name === 'delete-rule' && confirm('删除这条预览规则？')) {
    await api(`/api/rules/${id}`, { method: 'DELETE' }); await loadRules(); notify('规则已删除');
  }
  if (name === 'preview-rule') {
    const rule = state.rules.find((item) => item.id === id);
    const form = element('preview-form'); form.reset(); form.elements.rule_id.value = id;
    state.preview = null; element('preview-result').hidden = true;
    element('preview-rule-name').textContent = `${rule.source_name} / ${rule.name} · 仅分析，不自动应用到播放`;
    element('preview-dialog').showModal();
  }
  if (name === 'download-preview' && state.preview?.safe) download(state.preview.manifest, 'boxapi-preview.m3u8', 'application/vnd.apple.mpegurl');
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
  try { if (view) await switchView(view.dataset.view); else await action(button.dataset.action, Number(button.dataset.id)); }
  catch (error) { notify(error.message || '网络连接失败，请重试', true); }
  finally {
    if (target.id === 'previous-page') target.disabled = state.page <= 1;
    else if (target.id === 'next-page') target.disabled = state.page * 25 >= state.sourceTotal;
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
    catch (error) { if (id === 'login-form') element('login-error').textContent = error.message; else notify(error.message || '操作失败，请重试', true); }
    finally { button.disabled = false; }
  });
}

onSubmit('login-form', async (form) => {
  element('login-error').textContent = '';
  await post('/auth/login', { password: form.elements.password.value });
  form.reset(); element('login-screen').hidden = true; element('workspace').hidden = false;
  await switchView('sources');
});

onSubmit('source-form', async (form) => {
  const values = Object.fromEntries(new FormData(form));
  const id = values.id; delete values.id;
  values.order = Number(values.order); values.enabled = form.elements.enabled.checked; values.searchable = form.elements.searchable.checked; values.type = Number(values.type);
  await api(id ? `/api/sources/${id}` : '/api/sources', { method: id ? 'PUT' : 'POST', body: JSON.stringify(values) });
  element('source-dialog').close(); await refreshMeta(); await loadSources(); notify('影视源已保存，发布后同步到电视端配置');
});

function resetImportPreview() {
  importRevision += 1;
  state.importConfig = null;
  element('apply-import').disabled = true;
  element('import-result').hidden = true;
}

onSubmit('import-form', async () => {
  resetImportPreview();
  const revision = importRevision;
  const url = element('import-url').value.trim();
  const text = element('import-json').value.trim();
  if (url && text) throw new Error('请只填写订阅地址或配置 JSON 其中一项');
  if (!url && !text) throw new Error('请填写订阅地址或导入配置 JSON');
  let config, result;
  if (url) {
    const response = await post('/api/import/subscription', { url });
    config = response.config;
    result = response.preview;
  } else {
    try { config = JSON.parse(text); } catch { throw new Error('JSON 格式有误，请检查引号、逗号和括号'); }
    result = await post('/api/import', { config });
  }
  if (revision !== importRevision || !element('import-dialog').open) return;
  const fields = (names) => names.length ? names.map((name) => `<code>${escapeHtml(name)}</code>`).join(' ') : '无';
  const globals = result.global_fields === null
    ? '<p>继续使用现有全局配置。</p>'
    : `<p>替换全局配置：${fields(result.global_fields)}</p>${result.removed_global_fields.length ? `<p class="danger">将移除：${fields(result.removed_global_fields)}</p>` : ''}`;
  element('import-result').hidden = false;
  element('import-result').innerHTML = `<strong>${result.format === 'tvbox' ? 'TVBox 单仓' : 'BoxAPI 备份'} · 新增 ${result.created} · 覆盖 ${result.updated} · 错误 ${result.errors.length}</strong>${globals}${result.live_count ? `<p>含 ${result.live_count} 组直播。</p>` : ''}${result.plugins ? `<p>含 ${result.plugins} 个插件源。请只发布可信配置；插件由客户端加载。</p>` : ''}${result.relative_paths ? '<p class="danger">检测到相对路径。迁移到新地址前，请确认插件或资源路径仍可访问。</p>' : ''}<p>${escapeHtml(result.note)}</p>${result.errors.slice(0, 30).map((error) => `<p class="danger">第 ${error.index} 项：${escapeHtml(error.message)}</p>`).join('')}`;
  if (!result.errors.length) { state.importConfig = config; element('apply-import').disabled = false; }
});

onSubmit('rule-form', async (form) => {
  const body = { name: form.elements.name.value, source_id: Number(form.elements.source_id.value), patterns: form.elements.patterns.value.split('\n').map((pattern) => pattern.trim()).filter(Boolean), max_removed_ratio: Number(form.elements.ratio.value) / 100 };
  const id = form.dataset.ruleId;
  await api(id ? `/api/rules/${id}` : '/api/rules', { method: id ? 'PUT' : 'POST', body: JSON.stringify(body) });
  element('rule-dialog').close(); await switchView('rules'); notify('规则已保存，仅用于预览，不会自动修改播放');
});

onSubmit('ad-scan-form', async (form) => {
  const dialogId = scanDialogId;
  const output = element('ad-scan-result');
  const input = form.elements.playlist_url;
  const playlistUrl = input.value.trim();
  const status = { clues: '发现线索', no_clues: '未发现线索', unavailable: '无法检测' };
  output.textContent = '正在抽查，最多等待 30 秒…';
  input.readOnly = true;
  try {
    const result = await post(`/api/sources/${form.dataset.sourceId}/ad-scan`, { playlist_url: playlistUrl || null });
    if (dialogId !== scanDialogId || !element('ad-scan-dialog').open) return;
    output.innerHTML = `<div class="notice"><strong>${status[result.status]}</strong><p>${result.pattern_count ? `已检查 ${result.pattern_count} 条地址特征及插播标记。` : '本源没有地址特征规则，只检查插播标记。'}未发现线索不代表无广告。</p></div><ul class="scan-samples">${result.samples.map((sample) => `<li><strong>${escapeHtml([sample.title, sample.episode, sample.route].filter(Boolean).join(' · '))}</strong><small>${status[sample.status]} · ${sample.reason ? escapeHtml(sample.reason) : `检查 ${sample.segment_count} 个分片，命中 ${sample.matched_count} 个（${sample.matched_seconds == null ? '时长未知' : `清单标注 ${sample.matched_seconds.toFixed(1)} 秒`}），插播标记 ${sample.marker_count} 个`}</small></li>`).join('')}</ul>`;
  } catch (error) {
    if (dialogId === scanDialogId && element('ad-scan-dialog').open) output.textContent = error.message || '抽查失败，请重试';
  } finally { input.readOnly = false; }
});

onSubmit('preview-form', async (form) => {
  state.preview = null; element('preview-result').hidden = true;
  const result = await post('/api/preview', { rule_id: Number(form.elements.rule_id.value), base_url: form.elements.base_url.value, manifest: form.elements.manifest.value });
  state.preview = result;
  element('preview-result').hidden = false;
  element('preview-result').innerHTML = `<div class="notice"><strong>${result.safe ? '分析完成' : '触发误删保护'} · 命中 ${result.matched_count} 个分片 / ${result.matched_seconds.toFixed(1)} 秒 / ${(result.removed_ratio * 100).toFixed(1)}%</strong><p>${escapeHtml(result.reason)}。完整时长 ${result.total_seconds.toFixed(1)} 秒。</p></div><div class="table-scroll"><table><thead><tr><th>序号</th><th>时长</th><th>分片地址</th><th>结果</th></tr></thead><tbody>${result.segments.map((segment) => `<tr class="${segment.matches.length ? 'match-row' : ''}"><td>${segment.index}</td><td>${segment.duration}s</td><td class="url-cell" title="${escapeHtml(segment.url)}">${escapeHtml(segment.url)}</td><td title="${escapeHtml(segment.matches.join(', '))}">${segment.matches.length ? '命中特征' : '保留'}</td></tr>`).join('')}</tbody></table></div><footer class="dialog-footer"><span class="muted">导出后请自行播放验证，电视端配置不会改变。</span><button type="button" class="primary" data-action="download-preview" ${result.safe ? '' : 'disabled'}>导出预览清单</button></footer>`;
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
element('import-url').addEventListener('input', resetImportPreview);
element('import-file').addEventListener('change', async (event) => {
  const file = event.target.files[0]; if (!file) return;
  resetImportPreview();
  const revision = importRevision;
  if (file.size > 2_000_000) { notify('文件超过 2 MB，请拆分后导入', true); return; }
  try {
    const text = await file.text();
    if (revision !== importRevision || !element('import-dialog').open) return;
    element('import-url').value = '';
    element('import-json').value = text;
  } catch { notify('读取文件失败，请重新选择', true); }
});
element('feed-url').addEventListener('click', (event) => { event.target.type = 'text'; event.target.select(); });
element('feed-url').addEventListener('blur', (event) => { event.target.type = 'password'; });
element('preview-form').addEventListener('input', () => { state.preview = null; element('preview-result').hidden = true; });
document.querySelectorAll('dialog').forEach((dialog) => dialog.addEventListener('close', () => { if (dialog.contains(element('toast'))) document.body.append(element('toast')); }));

(async () => {
  try { await api('/api/session'); element('workspace').hidden = false; await switchView('sources'); }
  catch (error) { showLogin(); if (error.message !== '请先登录') element('login-error').textContent = error.message; }
})();
