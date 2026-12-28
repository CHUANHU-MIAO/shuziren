/* 报告工作区 · 编制助手（N1）前端逻辑
 * - 对话 / 待确认变更集（应用、放弃）/ 报告版本历史与时间线 / 章节版本栏的对比、回滚、下载。
 * - 所有后端与 AI 文本均通过 textContent 写入 DOM，不拼接 HTML 字符串。
 * - 依赖 report_workspace.js 暴露的 window.__rwGetContext()、window.__rwRefreshReport() 以及
 *   rw-context-change / rw-tab-change 自定义事件；不依赖任何第三方库。
 */
(function () {
    'use strict';

    var cfg = window.REPORT_WORKSPACE || {};
    var projectId = Number(cfg.projectId) || 0;
    var canEdit = !!cfg.canEdit;

    /* ---------- 文案 / 色调映射 ---------- */
    var SOURCE_TYPE_LABELS = {
        file: '资料', fact: '项目事实', field: '项目字段', calculation: '计算记录',
        version: '版本', change_set: '变更集', reference: '参考资料'
    };
    var CHANGE_SET_KIND_LABELS = { report_generation: '报告生成计划', section_modify: '章节修改建议' };
    var CHANGE_SET_STATUS_TONES = {
        '待确认': 'warn', 'pending': 'warn', '已应用': 'success', '已确认': 'success',
        '已放弃': 'neutral', '已过期': 'danger', '部分应用': 'warn'
    };
    var VERSION_SOURCE_LABELS = {
        assistant_change: '编制助手变更', rollback: '回滚', deliverable: '生成正式成果', manual: '手动快照'
    };
    var TIMELINE_TYPE_LABELS = {
        section_version: '章节版本', report_version: '报告版本', change_set: '变更集', review: '审核',
        deliverable: '正式成果', attachment: '资料附件', fact: '项目事实', calculation: '计算记录'
    };
    var TIMELINE_TYPE_TONES = {
        section_version: 'info', report_version: 'primary', change_set: 'warn', review: 'info',
        deliverable: 'success', attachment: 'neutral', fact: 'neutral', calculation: 'neutral'
    };

    /* ---------- 状态 ---------- */
    var assistant = {
        loading: false, loaded: false, loadError: '', sending: false,
        messages: [], pending: [], changeSets: {}, notices: {}
    };
    var versions = {
        seq: 0, loading: false, loaded: false, stale: true, error: '', reportId: null,
        currentCode: '', rows: [], selectedId: null,
        detail: null, detailLoading: false, detailError: '', detailToken: 0
    };
    var timeline = {
        seq: 0, loading: false, loaded: false, stale: true, error: '', rows: [], counts: null, filter: ''
    };
    var lastContext = { reportId: null, sectionId: null };
    var versionDiffSeq = 0;
    var initStarted = false;

    /* ---------- 基础工具 ---------- */
    function $(id) { return document.getElementById(id); }

    function make(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function clear(node) { if (node) node.replaceChildren(); }

    function badge(text, tone) {
        var node = make('span', 'rw-badge', text === undefined || text === null || text === '' ? '—' : text);
        node.setAttribute('data-tone', tone || 'neutral');
        return node;
    }

    function button(label, className, onClick) {
        var node = make('button', className, label);
        node.type = 'button';
        if (typeof onClick === 'function') node.addEventListener('click', onClick);
        return node;
    }

    function toast(message, type) {
        if (!message) return;
        var ui = window.UI || {};
        try {
            if (typeof ui.toast === 'function') { ui.toast(String(message), type || 'info'); return; }
        } catch (err) { /* 忽略 */ }
        try { console.warn('[编制助手] ' + message); } catch (e) { /* 忽略 */ }
    }

    async function confirmAction(options) {
        var ui = window.UI || {};
        if (typeof ui.confirm !== 'function') {
            toast('确认组件未就绪，请刷新页面后重试。', 'warn');
            return false;
        }
        try { return !!(await ui.confirm(options)); } catch (err) { return false; }
    }

    /* 防重复提交 + UI.busy；fn 返回 false 不提示错误 */
    async function withBusy(btn, fn) {
        if (btn && btn.dataset && btn.dataset.rwBusy === '1') return;
        if (btn && btn.dataset) btn.dataset.rwBusy = '1';
        try {
            var ui = window.UI || {};
            if (typeof ui.busy === 'function') await ui.busy(btn || null, fn);
            else await fn();
        } catch (err) {
            try { console.error(err); } catch (e) { /* 忽略 */ }
            toast('操作未完成，请稍后重试。', 'error');
        } finally {
            if (btn && btn.dataset) delete btn.dataset.rwBusy;
        }
    }

    /* 统一 JSON 请求：永不抛异常，返回 {ok, status, data} */
    async function api(method, url, body) {
        var options = { method: method || 'GET', credentials: 'same-origin', headers: { 'Accept': 'application/json' } };
        if (body !== undefined && body !== null) {
            options.headers['Content-Type'] = 'application/json';
            options.body = JSON.stringify(body);
        }
        var response;
        try { response = await fetch(url, options); } catch (err) {
            return { ok: false, status: 0, data: { success: false, error: '网络连接失败，请检查网络后重试。' } };
        }
        var text = '';
        try { text = await response.text(); } catch (err2) { text = ''; }
        var data = null;
        if (text) { try { data = JSON.parse(text); } catch (err3) { data = null; } }
        if (!data || typeof data !== 'object') {
            data = {
                success: false,
                error: response.ok ? '服务器返回了无法识别的内容，请稍后重试。'
                    : ('请求未成功（HTTP ' + response.status + '），请稍后重试。')
            };
        }
        return { ok: response.ok, status: response.status, data: data };
    }

    function errorMessage(res, fallback) {
        var label = fallback || '操作';
        if (res && res.data && typeof res.data.error === 'string' && res.data.error.trim()) return res.data.error.trim();
        if (res) {
            if (res.status === 403) return label + '失败：当前账号没有权限执行该操作。';
            if (res.status === 404) return label + '失败：目标记录不存在或已被删除。';
            if (res.status === 409) return label + '未完成：当前状态已变化或不满足条件，请刷新后重试。';
            if (res.status === 429) return '操作过于频繁，请稍后再试。';
            if (res.status === 0) return '网络连接失败，请检查网络后重试。';
        }
        return label + '失败，请稍后重试。';
    }

    function fmtDateTime(value, withSeconds) {
        if (!value) return '—';
        var d = new Date(value);
        if (isNaN(d.getTime())) return String(value);
        function pad(n) { return n < 10 ? '0' + n : String(n); }
        var text = d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' '
            + pad(d.getHours()) + ':' + pad(d.getMinutes());
        if (withSeconds) text += ':' + pad(d.getSeconds());
        return text;
    }

    function fmtNumber(value) {
        if (value === undefined || value === null || value === '') return '—';
        return String(value);
    }

    function currentCtx() {
        if (typeof window.__rwGetContext === 'function') {
            try {
                var ctx = window.__rwGetContext();
                if (ctx && typeof ctx === 'object') return ctx;
            } catch (err) { /* 忽略 */ }
        }
        return { projectId: projectId, reportId: null, reportName: '', sectionId: null, canEdit: canEdit };
    }

    function isVersionsTabActive() {
        var tab = $('rwTabVersions');
        return !!tab && tab.getAttribute('aria-selected') === 'true';
    }

    /* ==================================================================
     * 一、编制助手对话
     * ================================================================== */

    function updateContextHint(ctx) {
        var hint = $('assistantContextHint');
        if (!hint) return;
        ctx = ctx || currentCtx();
        if (!ctx.reportId) {
            hint.textContent = '当前未选择报告：可直接提问项目资料与事实，但无法引用具体章节。';
            return;
        }
        var parts = ['当前报告：' + (ctx.reportName || ('#' + ctx.reportId))];
        if (ctx.sectionId) {
            var sectionLabel = [ctx.sectionCode, ctx.sectionTitle].filter(Boolean).join(' ') || ('#' + ctx.sectionId);
            parts.push('章节 ' + sectionLabel);
        } else {
            parts.push('未选中章节（按全篇上下文提问）');
        }
        hint.textContent = '当前上下文：' + parts.join(' · ');
    }

    function findPending(id) {
        for (var i = 0; i < assistant.pending.length; i += 1) {
            var row = assistant.pending[i];
            if (row && row.id !== undefined && row.id !== null && String(row.id) === String(id)) return row;
        }
        return null;
    }

    function storeChangeSet(cs) {
        if (!cs || typeof cs !== 'object' || cs.id === undefined || cs.id === null) return;
        var key = String(cs.id);
        var existing = assistant.changeSets[key];
        if (existing && typeof existing === 'object') {
            // 合并：保留已有明细，服务端新字段覆盖旧值（应用后状态、已应用版本等）
            var merged = {};
            Object.keys(existing).forEach(function (k) { merged[k] = existing[k]; });
            Object.keys(cs).forEach(function (k) {
                var value = cs[k];
                if (value === undefined) return;
                if (k === 'items' && (!Array.isArray(value) || !value.length) && Array.isArray(merged.items) && merged.items.length) return;
                merged[k] = value;
            });
            assistant.changeSets[key] = merged;
        } else {
            assistant.changeSets[key] = cs;
        }
    }

    function changeSetFor(id, inlineCs) {
        if (id !== null && id !== undefined) {
            var stored = assistant.changeSets[String(id)];
            if (stored) return stored;
            var pending = findPending(id);
            if (pending) return pending;
        }
        if (inlineCs && typeof inlineCs === 'object') return inlineCs;
        return null;
    }

    function csPending(cs) {
        if (!cs) return false;
        var status = cs.status !== undefined && cs.status !== null ? String(cs.status) : '';
        return status === '待确认' || status === 'pending' || status === '待应用';
    }

    function csTone(status) {
        return CHANGE_SET_STATUS_TONES[String(status)] || 'neutral';
    }

    function setChangeSetNotice(id, lines) {
        assistant.notices[String(id)] = Array.isArray(lines) ? lines : [];
    }

    function showAssistantError(text) {
        var box = $('assistantError');
        if (!box) return;
        if (!text) { box.hidden = true; box.textContent = ''; return; }
        box.hidden = false;
        box.textContent = String(text);
        box.setAttribute('data-tone', 'error');
    }

    function clearAssistantError() { showAssistantError(''); }

    function renderSources(sources) {
        var wrap = make('div', 'rw-msg-sources');
        wrap.setAttribute('aria-label', '来源');
        sources.forEach(function (src) {
            if (src === undefined || src === null) return;
            var type = '';
            var label = '';
            if (typeof src === 'string') {
                label = src;
            } else if (typeof src === 'object') {
                type = src.type !== undefined && src.type !== null ? String(src.type) : '';
                label = src.label || src.title || src.name || '';
                if (!label) {
                    try { label = JSON.stringify(src); } catch (err) { label = '来源'; }
                }
            } else {
                label = String(src);
            }
            var chip = make('span', 'rw-source-chip',
                (type ? '[' + (SOURCE_TYPE_LABELS[type] || type) + '] ' : '') + String(label));
            chip.setAttribute('data-source-type', type || 'other');
            chip.title = type ? (SOURCE_TYPE_LABELS[type] || type) : '来源';
            wrap.appendChild(chip);
        });
        return wrap;
    }

    function renderChangeSetItem(item) {
        item = item || {};
        var wrap = make('section', 'rw-changeset-item');
        var head = make('div', 'rw-changeset-item-head');
        var title = [item.section_code, item.section_title].filter(Boolean).join(' ') || ('章节 #' + fmtNumber(item.section_id));
        head.appendChild(make('strong', 'rw-changeset-item-title', title));
        if (item.status !== undefined && item.status !== null && item.status !== '') {
            head.appendChild(badge(item.status, csTone(item.status)));
        }
        wrap.appendChild(head);

        var metaParts = [];
        if (item.base_version_number !== undefined && item.base_version_number !== null) metaParts.push('基于 V' + item.base_version_number);
        if (item.added !== undefined && item.added !== null) metaParts.push('+' + item.added);
        if (item.removed !== undefined && item.removed !== null) metaParts.push('-' + item.removed);
        if (item.applied_version_id !== undefined && item.applied_version_id !== null) metaParts.push('已写入版本 ID ' + item.applied_version_id);
        if (metaParts.length) wrap.appendChild(make('p', 'rw-card-meta', metaParts.join(' · ')));

        if (item.reason) wrap.appendChild(make('p', 'rw-card-note', '说明：' + item.reason));

        var diffText = '';
        if (item.diff_text !== undefined && item.diff_text !== null) diffText = String(item.diff_text);
        else if (item.new_content !== undefined && item.new_content !== null) diffText = '（未返回差异文本，以下为拟写入的新内容）\n' + String(item.new_content);
        var pre = make('pre', 'rw-pre rw-diff-pre', diffText || '（未返回差异文本）');
        pre.tabIndex = 0;
        wrap.appendChild(pre);
        return wrap;
    }

    function renderChangeSetCard(cs, sourceMsg) {
        cs = cs || {};
        var pending = csPending(cs);
        var statusText = cs.status !== undefined && cs.status !== null && cs.status !== '' ? String(cs.status) : '待确认';
        var card = make('article', 'rw-changeset');
        card.setAttribute('data-change-set-id', String(cs.id));
        card.setAttribute('data-status', statusText);
        card.setAttribute('data-pending', pending ? '1' : '0');

        var head = make('div', 'rw-changeset-head');
        head.appendChild(make('strong', 'rw-changeset-title', CHANGE_SET_KIND_LABELS[cs.kind] || cs.kind || '待确认变更'));
        head.appendChild(badge(statusText, csTone(statusText)));
        card.appendChild(head);

        var metaParts = [];
        if (cs.section_count !== undefined && cs.section_count !== null) metaParts.push('涉及 ' + cs.section_count + ' 个章节');
        else if (Array.isArray(cs.items)) metaParts.push('涉及 ' + cs.items.length + ' 个章节');
        if (cs.created_at) metaParts.push('创建于 ' + fmtDateTime(cs.created_at));
        if (cs.applied_at) metaParts.push('处理于 ' + fmtDateTime(cs.applied_at));
        if (metaParts.length) card.appendChild(make('p', 'rw-card-meta', metaParts.join(' · ')));

        card.appendChild(make('p', 'rw-changeset-reason', '原因：' + (cs.reason || '未记录')));
        if (cs.summary) card.appendChild(make('p', 'rw-changeset-summary', String(cs.summary)));

        var items = Array.isArray(cs.items) ? cs.items : [];
        if (items.length) {
            var list = make('div', 'rw-changeset-items');
            items.forEach(function (item) { list.appendChild(renderChangeSetItem(item)); });
            card.appendChild(list);
        } else if (pending) {
            card.appendChild(make('p', 'rw-card-note', '待确认：确认后将按变更集内容写入章节新版本，或为计划章节创建起草任务。'));
        }

        var notices = assistant.notices[String(cs.id)] || [];
        if (notices.length) {
            var resultBox = make('div', 'rw-changeset-result');
            resultBox.setAttribute('role', 'status');
            notices.forEach(function (line) {
                var text = line && typeof line === 'object' ? (line.text || '') : String(line || '');
                if (!text) return;
                var tone = line && typeof line === 'object' && line.tone ? line.tone : 'info';
                var p = make('p', 'rw-changeset-note', text);
                p.setAttribute('data-tone', tone);
                resultBox.appendChild(p);
            });
            card.appendChild(resultBox);
        }

        if (pending && canEdit) {
            var isPlan = cs.kind === 'report_generation';
            var actions = make('div', 'rw-changeset-actions');
            var applyBtn = button(isPlan ? '确认生成' : '应用', 'rw-btn rw-btn-primary rw-btn-sm', function () {
                applyChangeSet(cs.id, applyBtn);
            });
            var discardBtn = button('放弃', 'rw-btn rw-btn-outline rw-btn-danger rw-btn-sm', function () {
                discardChangeSet(cs.id, discardBtn);
            });
            actions.appendChild(applyBtn);
            actions.appendChild(discardBtn);
            card.appendChild(actions);
        } else if (pending && !canEdit) {
            card.appendChild(make('p', 'rw-card-note', '只读身份仅可查看，需由管理员或项目负责人确认。'));
        }
        return card;
    }

    function renderMessage(msg) {
        msg = msg || {};
        var role = msg.role === 'user' ? 'user' : 'assistant';
        var bubble = make('div', 'rw-msg rw-msg-' + role);
        if (msg.kind) bubble.setAttribute('data-kind', String(msg.kind));

        var roleEl = make('div', 'rw-msg-role', role === 'user' ? '我' : '编制助手');
        if (msg.created_at) roleEl.appendChild(make('span', 'rw-msg-time', fmtDateTime(msg.created_at)));
        bubble.appendChild(roleEl);

        var text = msg.content !== undefined && msg.content !== null ? String(msg.content) : '';
        if (text) bubble.appendChild(make('div', 'rw-msg-content', text));

        var meta = (msg.meta && typeof msg.meta === 'object') ? msg.meta : {};
        var sources = Array.isArray(meta.sources) ? meta.sources : (Array.isArray(msg.sources) ? msg.sources : []);
        if (sources.length) bubble.appendChild(renderSources(sources));

        var inlineCs = (msg.change_set && typeof msg.change_set === 'object') ? msg.change_set
            : (meta.change_set && typeof meta.change_set === 'object' ? meta.change_set : null);
        if (inlineCs && inlineCs.id !== undefined && inlineCs.id !== null) storeChangeSet(inlineCs);
        var csId = meta.change_set_id !== undefined && meta.change_set_id !== null ? meta.change_set_id
            : (inlineCs && inlineCs.id !== undefined && inlineCs.id !== null ? inlineCs.id : null);
        if (csId !== null && csId !== undefined) {
            var cs = changeSetFor(csId, inlineCs);
            if (cs) {
                var card = renderChangeSetCard(cs, msg);
                card.setAttribute('data-from-message', String(msg.id !== undefined && msg.id !== null ? msg.id : ''));
                bubble.appendChild(card);
                bubble.setAttribute('data-change-set-id', String(cs.id));
            }
        }
        return bubble;
    }

    function renderMessages() {
        var host = $('assistantMessages');
        if (!host) return;
        host.setAttribute('aria-busy', assistant.loading ? 'true' : 'false');
        clear(host);

        if (assistant.loading && !assistant.messages.length) {
            host.appendChild(make('p', 'rw-empty-note', '正在加载对话…'));
            return;
        }
        if (assistant.loadError && !assistant.messages.length) {
            var errorWrap = make('div', 'rw-assistant-state');
            errorWrap.appendChild(make('p', 'rw-empty-note', '对话加载失败：' + assistant.loadError));
            errorWrap.appendChild(button('重试', 'rw-btn rw-btn-outline rw-btn-sm', function () { loadAssistant(true); }));
            host.appendChild(errorWrap);
            return;
        }
        if (!assistant.messages.length) {
            host.appendChild(make('p', 'rw-empty-note', '还没有对话。可以询问项目资料、已确认事实或章节内容；需要修改正文时，助手会先给出待确认变更集。'));
        }

        var rendered = {};
        assistant.messages.forEach(function (msg) {
            if (!msg || typeof msg !== 'object') return;
            host.appendChild(renderMessage(msg));
            var meta = (msg.meta && typeof msg.meta === 'object') ? msg.meta : {};
            var inlineCs = (msg.change_set && typeof msg.change_set === 'object') ? msg.change_set
                : (meta.change_set && typeof meta.change_set === 'object' ? meta.change_set : null);
            var csId = meta.change_set_id !== undefined && meta.change_set_id !== null ? meta.change_set_id
                : (inlineCs && inlineCs.id !== undefined && inlineCs.id !== null ? inlineCs.id : null);
            if (csId !== null && csId !== undefined) rendered[String(csId)] = true;
        });

        // 待确认列表中未随消息出现的变更集，单独补一张卡，避免遗漏
        (assistant.pending || []).forEach(function (summary) {
            if (!summary || summary.id === undefined || summary.id === null) return;
            if (rendered[String(summary.id)]) return;
            if (!csPending(summary)) return;
            var cs = changeSetFor(summary.id, summary);
            host.appendChild(renderChangeSetCard(cs, null));
        });

        if (assistant.loadError && assistant.messages.length) {
            var loadErr = make('p', 'rw-inline-msg', '刷新对话失败：' + assistant.loadError);
            loadErr.setAttribute('data-tone', 'error');
            host.appendChild(loadErr);
        }
    }

    function scrollMessagesToBottom() {
        var host = $('assistantMessages');
        if (!host) return;
        host.scrollTop = host.scrollHeight;
    }

    function syncComposerState() {
        var sendBtn = $('assistantSendBtn');
        var input = $('assistantInput');
        if (sendBtn) {
            sendBtn.disabled = !canEdit || assistant.sending || !projectId;
            sendBtn.setAttribute('aria-busy', assistant.sending ? 'true' : 'false');
            sendBtn.textContent = assistant.sending ? '发送中…' : '发送';
        }
        if (input) input.readOnly = !!assistant.sending;
    }

    async function loadAssistant(force) {
        if (!projectId) {
            assistant.loadError = '缺少项目标识，无法加载对话。';
            renderMessages();
            return;
        }
        if (assistant.loading) return;
        if (assistant.loaded && !force) { renderMessages(); return; }
        assistant.loading = true;
        assistant.loadError = '';
        renderMessages();
        var res = await api('GET', '/api/ai/projects/' + projectId + '/assistant');
        assistant.loading = false;
        if (!res.ok || !res.data.success) {
            assistant.loadError = errorMessage(res, '加载对话失败');
            renderMessages();
            return;
        }
        var data = res.data.data || {};
        assistant.messages = Array.isArray(data.messages) ? data.messages : [];
        assistant.pending = Array.isArray(data.pending_change_sets) ? data.pending_change_sets : [];
        assistant.changeSets = {};
        assistant.messages.forEach(function (msg) {
            if (!msg || typeof msg !== 'object') return;
            var meta = (msg.meta && typeof msg.meta === 'object') ? msg.meta : {};
            var inlineCs = (msg.change_set && typeof msg.change_set === 'object') ? msg.change_set
                : (meta.change_set && typeof meta.change_set === 'object' ? meta.change_set : null);
            if (inlineCs && inlineCs.id !== undefined && inlineCs.id !== null) storeChangeSet(inlineCs);
        });
        assistant.loaded = true;
        assistant.loadError = '';
        renderMessages();
        scrollMessagesToBottom();
    }

    async function sendMessage() {
        if (!canEdit || assistant.sending) return;
        var input = $('assistantInput');
        if (!input) return;
        var content = String(input.value || '').trim();
        if (!content) {
            showAssistantError('请输入要发送的内容。');
            try { input.focus(); } catch (err) { /* 忽略 */ }
            return;
        }
        if (!projectId) {
            showAssistantError('缺少项目标识，无法发送消息。');
            return;
        }
        clearAssistantError();
        var ctx = currentCtx();
        assistant.sending = true;
        syncComposerState();
        try {
            var res = await api('POST', '/api/ai/projects/' + projectId + '/assistant/messages', {
                content: content,
                report_id: ctx.reportId !== undefined && ctx.reportId !== null ? Number(ctx.reportId) : null,
                section_id: ctx.sectionId !== undefined && ctx.sectionId !== null ? Number(ctx.sectionId) : null
            });
            if (!res.ok || !res.data.success) {
                var msg = errorMessage(res, '发送失败');
                showAssistantError(msg);
                toast(msg, 'error');
                return;
            }
            var data = res.data.data || {};
            var cs = data.change_set && typeof data.change_set === 'object' ? data.change_set : null;
            if (cs && cs.id !== undefined && cs.id !== null) storeChangeSet(cs);

            assistant.messages.push({
                id: 'local-user-' + Date.now(), role: 'user', content: content, kind: 'text',
                meta: {}, created_at: new Date().toISOString()
            });
            var reply = data.message && typeof data.message === 'object' ? data.message : null;
            if (reply) {
                reply.meta = reply.meta && typeof reply.meta === 'object' ? reply.meta : {};
                if (cs && cs.id !== undefined && cs.id !== null && (reply.meta.change_set_id === undefined || reply.meta.change_set_id === null)) {
                    reply.meta.change_set_id = cs.id;
                }
                assistant.messages.push(reply);
            } else {
                assistant.messages.push({
                    id: 'local-assistant-' + Date.now(), role: 'assistant',
                    content: cs ? '已生成待确认变更集，请在下方确认或放弃。' : '（助手未返回回复内容，请稍后重试或重新提问。）',
                    kind: cs ? 'change_set' : 'text',
                    meta: cs ? { change_set_id: cs.id } : {},
                    created_at: new Date().toISOString()
                });
            }
            if (cs && cs.id !== undefined && cs.id !== null) {
                assistant.pending = assistant.pending.filter(function (row) { return String(row.id) !== String(cs.id); });
                if (csPending(cs)) {
                    assistant.pending.push({
                        id: cs.id, kind: cs.kind, status: cs.status, reason: cs.reason,
                        section_count: cs.section_count, created_at: cs.created_at
                    });
                }
            }
            input.value = '';
            assistant.loaded = true;
            renderMessages();
            scrollMessagesToBottom();
        } finally {
            assistant.sending = false;
            syncComposerState();
        }
    }

    async function applyChangeSet(id, btn) {
        if (!canEdit) return;
        var cs = changeSetFor(id, null);
        if (!cs) { toast('变更集不存在或已刷新，请重新加载对话。', 'error'); return; }
        if (!csPending(cs)) return;
        var isPlan = cs.kind === 'report_generation';
        var ok = await confirmAction({
            title: isPlan ? '确认生成报告章节？' : '应用章节修改？',
            message: isPlan
                ? '将为计划中的章节创建 AI 起草任务；起草结果写入章节新版本后仍需人工审核。'
                : '将把待确认的章节修改保存为新的章节版本，并生成本次报告工作版本快照；已过期的修改会被跳过。',
            confirmText: isPlan ? '确认生成' : '应用变更',
            cancelText: '取消',
            danger: false
        });
        if (!ok) return;
        await withBusy(btn, async function () {
            var res = await api('POST', '/api/ai/assistant/change-sets/' + encodeURIComponent(id) + '/apply');
            if (!res.ok || !res.data.success) {
                var err = errorMessage(res, isPlan ? '确认生成失败' : '应用变更失败');
                setChangeSetNotice(id, [{ text: err, tone: 'error' }]);
                showAssistantError(err);
                toast(err, 'error');
                renderMessages();
                return;
            }
            clearAssistantError();
            var data = res.data.data || {};
            var updated = data.change_set && typeof data.change_set === 'object' ? data.change_set : null;
            if (updated) {
                storeChangeSet(updated);
            } else {
                var fallback = {};
                Object.keys(cs).forEach(function (k) { fallback[k] = cs[k]; });
                fallback.status = '已应用';
                fallback.applied_at = new Date().toISOString();
                storeChangeSet(fallback);
            }
            assistant.pending = assistant.pending.filter(function (row) { return String(row.id) !== String(id); });

            var lines = [];
            if (isPlan) {
                var tasks = Array.isArray(data.tasks) ? data.tasks : [];
                lines.push({
                    text: tasks.length ? ('已创建 ' + tasks.length + ' 个 AI 起草任务，可在下方「最近任务」查看进度。') : '生成计划已确认。',
                    tone: 'success'
                });
                tasks.forEach(function (task) {
                    var parts = [];
                    if (task && task.id !== undefined && task.id !== null) parts.push('任务 #' + task.id);
                    if (task && task.section_id !== undefined && task.section_id !== null) parts.push('章节 #' + task.section_id);
                    if (task && task.status) parts.push(String(task.status));
                    if (parts.length) lines.push({ text: '· ' + parts.join(' · '), tone: 'info' });
                });
            } else {
                var applied = Array.isArray(data.applied) ? data.applied : [];
                var stale = Array.isArray(data.stale) ? data.stale : [];
                if (applied.length) {
                    lines.push({ text: '已应用 ' + applied.length + ' 项章节变更，写入新版本。', tone: 'success' });
                    applied.forEach(function (row) {
                        var partsA = ['章节 #' + (row && row.section_id !== undefined ? row.section_id : '?')];
                        if (row && row.version_number !== undefined && row.version_number !== null) partsA.push('V' + row.version_number);
                        if (row && row.version_id !== undefined && row.version_id !== null) partsA.push('版本 ID ' + row.version_id);
                        if (row && row.item_id !== undefined && row.item_id !== null) partsA.push('item #' + row.item_id);
                        lines.push({ text: '· ' + partsA.join(' · '), tone: 'info' });
                    });
                }
                stale.forEach(function (row) {
                    lines.push({
                        text: '未应用 item #' + (row && row.item_id !== undefined ? row.item_id : '?') + '：' + ((row && row.reason) || '章节在方案生成后已被修改'),
                        tone: 'warn'
                    });
                });
                if (!applied.length && !stale.length) lines.push({ text: '变更集已处理。', tone: 'success' });
                if (data.snapshot && data.snapshot.snapshot_code) {
                    lines.push({ text: '已生成报告工作版本 ' + data.snapshot.snapshot_code + '。', tone: 'info' });
                }
            }
            setChangeSetNotice(id, lines);
            renderMessages();
            scrollMessagesToBottom();
            toast(isPlan ? '生成计划已确认。' : '章节修改已应用。', 'success');

            markAuxDataStale();
            if (isPlan && typeof window.__rwRefreshRecentTasks === 'function') {
                try { window.__rwRefreshRecentTasks(); } catch (err2) { /* 忽略 */ }
            }
            refreshReportView();
        });
    }

    async function discardChangeSet(id, btn) {
        if (!canEdit) return;
        var cs = changeSetFor(id, null);
        if (!cs || !csPending(cs)) return;
        var ok = await confirmAction({
            title: '放弃该变更集？',
            message: '放弃后不会修改任何章节正文，也不会创建起草任务；该变更集将标记为已放弃。',
            confirmText: '放弃',
            cancelText: '再想想',
            danger: true
        });
        if (!ok) return;
        await withBusy(btn, async function () {
            var res = await api('POST', '/api/ai/assistant/change-sets/' + encodeURIComponent(id) + '/discard');
            if (!res.ok || !res.data.success) {
                var err = errorMessage(res, '放弃变更集失败');
                setChangeSetNotice(id, [{ text: err, tone: 'error' }]);
                showAssistantError(err);
                toast(err, 'error');
                renderMessages();
                return;
            }
            clearAssistantError();
            var data = res.data.data || {};
            var updated = data.change_set && typeof data.change_set === 'object' ? data.change_set : null;
            if (!updated) {
                updated = {};
                Object.keys(cs).forEach(function (k) { updated[k] = cs[k]; });
                updated.status = '已放弃';
            }
            storeChangeSet(updated);
            assistant.pending = assistant.pending.filter(function (row) { return String(row.id) !== String(id); });
            setChangeSetNotice(id, [{ text: '已放弃该变更集，未修改任何章节正文。', tone: 'neutral' }]);
            renderMessages();
            scrollMessagesToBottom();
            toast('已放弃该变更集。', 'success');
            markAuxDataStale();
        });
    }

    /* 变更集应用/放弃后：刷新当前章节视图，并让版本历史/时间线在可见时或下次切入时重载 */
    function markAuxDataStale() {
        versions.stale = true;
        timeline.stale = true;
        if (isVersionsTabActive()) {
            ensureVersionsLoaded(true);
            ensureTimelineLoaded(true);
        }
    }

    function refreshReportView() {
        var ctx = currentCtx();
        if (typeof window.__rwRefreshReport === 'function') {
            window.__rwRefreshReport({ selectSectionId: ctx.sectionId || undefined }).then(function (okFlag) {
                if (!okFlag) toast('章节视图刷新失败，请手动刷新页面查看最新版本。', 'warn');
            });
        } else {
            toast('当前页面无法自动刷新章节，请刷新页面查看最新版本。', 'info');
        }
    }

    /* ==================================================================
     * 二、报告版本历史与项目时间线（版本历史页签）
     * ================================================================== */

    function setVersionMessage(text, tone) {
        var box = $('rwVersionMsg');
        if (!box) return;
        if (!text) { box.hidden = true; box.textContent = ''; return; }
        box.hidden = false;
        box.textContent = String(text);
        box.setAttribute('data-tone', tone || 'info');
    }

    function sectionLabel(row) {
        row = row || {};
        var label = [row.section_code, row.section_title].filter(Boolean).join(' ');
        if (label) return label;
        if (row.section_id !== undefined && row.section_id !== null) return '章节 #' + row.section_id;
        return '未命名章节';
    }

    function changedSectionSummary(row) {
        var changed = Array.isArray(row && row.changed_sections) ? row.changed_sections : [];
        var parts = changed.map(function (item) {
            item = item || {};
            var text = sectionLabel(item);
            if (item.from_version_number !== undefined && item.from_version_number !== null && item.to_version_number !== undefined && item.to_version_number !== null) {
                text += ' V' + item.from_version_number + '→V' + item.to_version_number;
            }
            var stat = [];
            if (item.added !== undefined && item.added !== null) stat.push('+' + item.added);
            if (item.removed !== undefined && item.removed !== null) stat.push('-' + item.removed);
            if (stat.length) text += '（' + stat.join(' / ') + '）';
            return text;
        });
        return parts.join('；');
    }

    function versionSectionCount(row) {
        if (!row) return 0;
        if (row.section_count !== undefined && row.section_count !== null) return Number(row.section_count) || 0;
        if (Array.isArray(row.changed_sections)) return row.changed_sections.length;
        if (Array.isArray(row.items)) return row.items.length;
        return 0;
    }

    function buildVersionItem(row) {
        row = row || {};
        var btn = make('button', 'rw-version-item');
        btn.type = 'button';
        btn.setAttribute('data-version-id', String(row.id));
        var selected = String(row.id) === String(versions.selectedId);
        btn.classList.toggle('is-selected', selected);
        btn.setAttribute('aria-pressed', selected ? 'true' : 'false');

        var head = make('div', 'rw-version-item-head');
        head.appendChild(make('strong', 'rw-version-code', row.snapshot_code || ('版本 #' + row.id)));
        if (row.snapshot_code && versions.currentCode && String(row.snapshot_code) === String(versions.currentCode)) {
            head.appendChild(badge('当前版本', 'primary'));
        }
        if (row.source_type) head.appendChild(badge(VERSION_SOURCE_LABELS[row.source_type] || row.source_type, 'neutral'));
        btn.appendChild(head);

        var metaParts = [];
        metaParts.push(fmtDateTime(row.created_at));
        metaParts.push(row.created_by_name || '操作者未记录');
        metaParts.push('变更章节 ' + versionSectionCount(row) + ' 章');
        if (Array.isArray(row.items)) metaParts.push('章节指针 ' + row.items.length + ' 个');
        btn.appendChild(make('p', 'rw-card-meta', metaParts.join(' · ')));
        btn.appendChild(make('p', 'rw-version-note', '原因/备注：' + (row.note || '未记录')));

        var summary = changedSectionSummary(row);
        if (summary) btn.appendChild(make('p', 'rw-version-summary', summary));

        btn.title = '查看 ' + (row.snapshot_code || ('版本 #' + row.id)) + ' 详情';
        return btn;
    }

    function renderVersionHistory() {
        var host = $('rwVersionHistory');
        if (!host) return;
        host.setAttribute('aria-busy', versions.loading ? 'true' : 'false');
        clear(host);
        var ctx = currentCtx();
        if (!ctx.reportId) {
            host.appendChild(make('p', 'rw-empty-note', '请先选择或创建报告后查看版本历史。'));
            return;
        }
        if (versions.loading && !versions.rows.length) {
            host.appendChild(make('p', 'rw-empty-note', '正在加载报告版本…'));
            return;
        }
        if (versions.error && !versions.rows.length) {
            var wrap = make('div', 'rw-version-state');
            wrap.appendChild(make('p', 'rw-empty-note', '版本历史加载失败：' + versions.error));
            wrap.appendChild(button('重试', 'rw-btn rw-btn-outline rw-btn-sm', function () { loadVersions(true); }));
            host.appendChild(wrap);
            return;
        }
        if (!versions.loaded && !versions.rows.length) {
            host.appendChild(make('p', 'rw-empty-note', '切换到本页签后加载版本历史。'));
            return;
        }
        if (versions.error) {
            var staleErr = make('p', 'rw-card-note', '刷新版本历史失败：' + versions.error + '（以下为上次加载结果）');
            staleErr.setAttribute('data-tone', 'error');
            host.appendChild(staleErr);
        }
        if (!versions.rows.length) {
            host.appendChild(make('p', 'rw-empty-note', '当前报告还没有工作版本。应用章节变更、回滚或生成正式成果后会自动形成版本。'));
            return;
        }
        versions.rows.forEach(function (row) { host.appendChild(buildVersionItem(row)); });
    }

    function renderVersionDetail() {
        var host = $('rwVersionDetail');
        if (!host) return;
        clear(host);
        if (versions.selectedId === null || versions.selectedId === undefined) {
            host.hidden = true;
            return;
        }
        host.hidden = false;
        if (versions.detailLoading) {
            host.appendChild(make('p', 'rw-empty-note', '正在加载版本详情…'));
            return;
        }
        if (versions.detailError) {
            var errWrap = make('div', 'rw-version-state');
            errWrap.appendChild(make('p', 'rw-empty-note', '版本详情加载失败：' + versions.detailError));
            errWrap.appendChild(button('重试', 'rw-btn rw-btn-outline rw-btn-sm', function () { loadVersionDetail(versions.selectedId); }));
            host.appendChild(errWrap);
            return;
        }
        var d = versions.detail;
        if (!d || typeof d !== 'object') { host.hidden = true; return; }

        var head = make('div', 'rw-version-detail-head');
        head.appendChild(make('strong', 'rw-version-detail-title', (d.snapshot_code || ('版本 #' + d.id)) + ' · 版本详情'));
        if (d.snapshot_code && versions.currentCode && String(d.snapshot_code) === String(versions.currentCode)) {
            head.appendChild(badge('当前版本', 'primary'));
        }
        host.appendChild(head);

        var metaParts = [];
        metaParts.push('创建于 ' + fmtDateTime(d.created_at, true));
        metaParts.push('操作者：' + (d.created_by_name || '未记录'));
        if (d.source_type) metaParts.push('来源：' + (VERSION_SOURCE_LABELS[d.source_type] || d.source_type));
        var parentId = parentSnapshotIdOf(d);
        if (parentId !== null) {
            var parentRow = (versions.rows || []).filter(function (row) { return String(row.id) === String(parentId); })[0];
            metaParts.push('上一版本：' + (parentRow && parentRow.snapshot_code ? parentRow.snapshot_code : ('快照 #' + parentId)));
        }
        host.appendChild(make('p', 'rw-card-meta', metaParts.join(' · ')));
        host.appendChild(make('p', 'rw-version-note', '原因/备注：' + (d.note || '未记录')));

        var actions = make('div', 'rw-version-detail-actions');
        var diffBtn = button('对比上一版', 'rw-btn rw-btn-outline rw-btn-sm', function () {
            compareReportSnapshots(parentId, d.id, diffHost, diffBtn);
        });
        if (parentId === null) {
            diffBtn.disabled = true;
            diffBtn.title = '这是最早的版本，没有上一版可对比';
        } else {
            diffBtn.title = '对比上一版本与本版本的章节变化';
        }
        actions.appendChild(diffBtn);
        if (canEdit) {
            var rollbackBtn = button('回滚到此版本', 'rw-btn rw-btn-outline rw-btn-danger rw-btn-sm', function () {
                rollbackToVersion(d, rollbackBtn);
            });
            rollbackBtn.title = '按该版本内容生成新版本，并创建新的报告工作版本';
            actions.appendChild(rollbackBtn);
        }
        var downloadBtn = button('下载此版本', 'rw-btn rw-btn-outline rw-btn-sm', function () {
            downloadReportVersion(d, downloadBtn);
        });
        downloadBtn.title = '下载该历史工作版本的 Markdown 附件（非正式成果）';
        actions.appendChild(downloadBtn);
        host.appendChild(actions);

        var diffHost = make('div', 'rw-version-diff');
        diffHost.id = 'rwReportVersionDiff';
        diffHost.hidden = true;
        host.appendChild(diffHost);

        var items = Array.isArray(d.items) ? d.items : [];
        if (!items.length) {
            host.appendChild(make('p', 'rw-empty-note', '该版本没有章节版本指针。'));
            return;
        }
        var changedIds = {};
        (Array.isArray(d.changed_sections) ? d.changed_sections : []).forEach(function (row) {
            if (row && row.section_id !== undefined && row.section_id !== null) changedIds[String(row.section_id)] = true;
        });
        var list = make('div', 'rw-version-sections');
        items.forEach(function (item) {
            item = item || {};
            var sec = make('section', 'rw-version-section');
            var secHead = make('div', 'rw-version-section-head');
            secHead.appendChild(make('strong', 'rw-version-section-title', sectionLabel(item)));
            var verLabel = item.version_number !== undefined && item.version_number !== null ? 'V' + item.version_number : ('版本 #' + fmtNumber(item.version_id));
            secHead.appendChild(badge(verLabel, changedIds[String(item.section_id)] ? 'info' : 'neutral'));
            if (changedIds[String(item.section_id)]) secHead.appendChild(make('span', 'rw-muted rw-small', '本版本有变更'));
            sec.appendChild(secHead);
            if (item.content !== undefined && item.content !== null && String(item.content) !== '') {
                var details = make('details', 'rw-details');
                details.appendChild(make('summary', '', '查看章节正文'));
                var pre = make('pre', 'rw-pre', String(item.content));
                pre.tabIndex = 0;
                details.appendChild(pre);
                sec.appendChild(details);
            }
            list.appendChild(sec);
        });
        host.appendChild(list);
    }

    function parentSnapshotIdOf(d) {
        d = d || {};
        if (d.parent_snapshot_id !== undefined && d.parent_snapshot_id !== null) return d.parent_snapshot_id;
        // 快照列表按 id 倒序；当前版本之后的一项即上一版
        var rows = versions.rows || [];
        for (var i = 0; i < rows.length; i += 1) {
            if (String(rows[i].id) === String(d.id)) {
                return i + 1 < rows.length ? rows[i + 1].id : null;
            }
        }
        return null;
    }

    function textOfDiff(value, depth) {
        depth = depth || 0;
        if (value === undefined || value === null) return '';
        if (typeof value === 'string') return value;
        if (Array.isArray(value)) {
            return value.map(function (row) {
                if (row === undefined || row === null) return '';
                if (typeof row === 'string') return row;
                if (typeof row === 'object' && row.line !== undefined) return String(row.line);
                if (typeof row === 'object' && row.text !== undefined) return String(row.text);
                try { return JSON.stringify(row); } catch (err) { return String(row); }
            }).join('\n');
        }
        if (typeof value === 'object' && depth < 2) {
            if (Array.isArray(value.lines)) return textOfDiff(value.lines, depth + 1);
            if (value.diff !== undefined) return textOfDiff(value.diff, depth + 1);
            if (value.diff_text !== undefined) return textOfDiff(value.diff_text, depth + 1);
        }
        try { return JSON.stringify(value, null, 2); } catch (err) { return String(value); }
    }

    /* 渲染报告级快照对比结果：兼容现有 added/removed/changed 结构，以及可选的 sections / diff */
    function renderSnapshotDiff(host, aId, bId, data) {
        if (!host) return;
        clear(host);
        data = data && typeof data === 'object' ? data : {};
        var aCode = data.a && data.a.snapshot_code ? data.a.snapshot_code : ('快照 #' + aId);
        var bCode = data.b && data.b.snapshot_code ? data.b.snapshot_code : ('快照 #' + bId);
        var head = make('div', 'rw-version-diff-head');
        head.appendChild(make('strong', 'rw-small', '快照对比：' + aCode + ' → ' + bCode));
        host.appendChild(head);

        var added = Array.isArray(data.added) ? data.added : [];
        var removed = Array.isArray(data.removed) ? data.removed : [];
        var changed = Array.isArray(data.changed) ? data.changed : [];
        var sections = Array.isArray(data.sections) ? data.sections : [];
        var lines = [];
        added.forEach(function (row) { lines.push('新增章节：' + sectionLabel(row)); });
        removed.forEach(function (row) { lines.push('删除章节：' + sectionLabel(row)); });
        changed.forEach(function (row) {
            row = row || {};
            var a = row.a || {};
            var b = row.b || {};
            var text = '变更章节：' + sectionLabel(row);
            if (a.version_number !== undefined || b.version_number !== undefined) {
                text += ' · V' + fmtNumber(a.version_number) + '（' + (a.section_status || '—') + '）→ V'
                    + fmtNumber(b.version_number) + '（' + (b.section_status || '—') + '）';
            }
            lines.push(text);
        });
        if (lines.length) {
            var pre = make('pre', 'rw-pre', lines.join('\n'));
            pre.tabIndex = 0;
            host.appendChild(pre);
        }

        sections.forEach(function (sec) {
            sec = sec || {};
            var wrap = make('div', 'rw-snapshot-diff-item');
            var metaParts = [sectionLabel(sec)];
            var aVer = sec.a && sec.a.version_number !== undefined ? sec.a.version_number
                : (sec.from_version_number !== undefined ? sec.from_version_number : sec.version_a);
            var bVer = sec.b && sec.b.version_number !== undefined ? sec.b.version_number
                : (sec.to_version_number !== undefined ? sec.to_version_number : sec.version_b);
            if (aVer !== undefined && aVer !== null) metaParts.push('V' + aVer + ' → ' + (bVer !== undefined && bVer !== null ? 'V' + bVer : '—'));
            if (sec.added !== undefined && sec.added !== null) metaParts.push('+' + sec.added);
            if (sec.removed !== undefined && sec.removed !== null) metaParts.push('-' + sec.removed);
            wrap.appendChild(make('p', 'rw-small rw-card-meta', metaParts.join(' · ')));
            var secDiff = textOfDiff(sec.diff_text !== undefined ? sec.diff_text : (sec.diff !== undefined ? sec.diff : sec.diff_lines));
            var secPre = make('pre', 'rw-pre', secDiff || '（本节无文本差异）');
            secPre.tabIndex = 0;
            wrap.appendChild(secPre);
            host.appendChild(wrap);
        });

        var diffText = data.diff !== undefined ? textOfDiff(data.diff) : (data.diff_text !== undefined ? textOfDiff(data.diff_text) : '');
        if (diffText) {
            var diffPre = make('pre', 'rw-pre', diffText);
            diffPre.tabIndex = 0;
            host.appendChild(diffPre);
        }

        if (!lines.length && !sections.length && !diffText) {
            var known = ['a', 'b', 'added', 'removed', 'changed', 'sections', 'diff', 'diff_text'];
            var hasOther = Object.keys(data).some(function (k) { return known.indexOf(k) < 0; });
            if (hasOther) {
                var raw = make('pre', 'rw-pre');
                try { raw.textContent = JSON.stringify(data, null, 2); } catch (err) { raw.textContent = String(data); }
                raw.tabIndex = 0;
                host.appendChild(raw);
            } else {
                host.appendChild(make('p', 'rw-muted rw-small', '两个版本没有章节差异。'));
            }
        }
    }

    async function compareReportSnapshots(parentId, versionId, host, btn) {
        if (parentId === null || parentId === undefined || !host) return;
        var rid = currentCtx().reportId;
        if (!rid) return;
        await withBusy(btn, async function () {
            host.hidden = false;
            clear(host);
            host.appendChild(make('p', 'rw-muted rw-small', '正在对比版本…'));
            var res = await api('GET', '/api/ai/reports/' + rid + '/snapshots/' + encodeURIComponent(parentId) + '/diff/' + encodeURIComponent(versionId));
            if (!host.isConnected) return;
            if (!versions.detail || String(versions.detail.id) !== String(versionId)) return;
            if (!res.ok || !res.data.success) {
                clear(host);
                var errBox = make('p', 'rw-card-note', '版本对比失败：' + errorMessage(res, '加载快照差异失败'));
                errBox.setAttribute('data-tone', 'error');
                host.appendChild(errBox);
                return;
            }
            renderSnapshotDiff(host, parentId, versionId, res.data.data || {});
        });
    }

    async function rollbackToVersion(d, btn) {
        if (!canEdit || !d) return;
        var rid = currentCtx().reportId;
        if (!rid) return;
        var code = d.snapshot_code || ('版本 #' + d.id);
        var ok = await confirmAction({
            title: '回滚到 ' + code + '？',
            message: '将按该版本内容为有变化的章节生成新版本，并创建一个新的报告工作版本；已锁定章节或会删除 304 必备章节时会被拒绝。比该版本多出的章节保留不动。',
            confirmText: '回滚到此版本',
            cancelText: '取消',
            danger: true
        });
        if (!ok) return;
        await withBusy(btn, async function () {
            var res = await api('POST', '/api/ai/reports/' + rid + '/versions/' + encodeURIComponent(d.id) + '/rollback');
            if (!res.ok || !res.data.success) {
                var err = errorMessage(res, '回滚版本失败');
                setVersionMessage(err, 'error');
                toast(err, 'error');
                return;
            }
            var data = res.data.data || {};
            var text = data.message || '版本回滚已处理。';
            if (!data.changed) {
                setVersionMessage(text, 'info');
                toast(text, 'info');
                return;
            }
            setVersionMessage(text, 'success');
            toast(text, 'success');
            if (data.snapshot && data.snapshot.id !== undefined && data.snapshot.id !== null) {
                versions.selectedId = data.snapshot.id;
            }
            await loadVersions(true);
            if (timeline.loaded || isVersionsTabActive()) loadTimeline(true);
            refreshReportView();
        });
    }

    async function downloadReportVersion(d, btn) {
        if (!d) return;
        var rid = currentCtx().reportId;
        if (!rid) return;
        var fallback = '历史版本-' + (d.snapshot_code || ('#' + d.id)) + '.md';
        await withBusy(btn, async function () {
            var err = await downloadFile('/api/ai/reports/' + rid + '/versions/' + encodeURIComponent(d.id) + '/download', fallback);
            if (err) { setVersionMessage(err, 'error'); toast(err, 'error'); }
        });
    }

    async function selectVersion(vid) {
        if (vid === null || vid === undefined) return;
        if (String(versions.selectedId) === String(vid) && versions.detail && String(versions.detail.id) === String(vid) && !versions.detailError) {
            renderVersionHistory();
            return;
        }
        versions.selectedId = vid;
        renderVersionHistory();
        var detailEl = $('rwVersionDetail');
        if (detailEl && typeof detailEl.scrollIntoView === 'function') {
            try { detailEl.scrollIntoView({ block: 'nearest' }); } catch (err) { /* 忽略 */ }
        }
        await loadVersionDetail(vid);
    }

    async function loadVersionDetail(vid) {
        var rid = currentCtx().reportId;
        if (!rid) return;
        var token = ++versions.detailToken;
        versions.detailLoading = true;
        versions.detailError = '';
        versions.detail = null;
        renderVersionDetail();
        var res = await api('GET', '/api/ai/reports/' + rid + '/versions/' + encodeURIComponent(vid));
        if (token !== versions.detailToken) return;
        if (String((currentCtx().reportId || '')) !== String(rid)) return;
        if (String(versions.selectedId) !== String(vid)) return;
        versions.detailLoading = false;
        if (!res.ok || !res.data.success) {
            versions.detailError = errorMessage(res, '加载版本详情失败');
            renderVersionDetail();
            return;
        }
        versions.detail = res.data.data || {};
        renderVersionDetail();
    }

    async function loadVersions(force) {
        var rid = currentCtx().reportId || null;
        if (!rid) {
            versions.seq += 1;
            versions.loading = false;
            versions.loaded = false;
            versions.stale = true;
            versions.error = '';
            versions.reportId = null;
            versions.rows = [];
            versions.selectedId = null;
            versions.detail = null;
            versions.detailLoading = false;
            versions.detailError = '';
            versions.detailToken += 1;
            renderVersionHistory();
            renderVersionDetail();
            return;
        }
        if (versions.loading) return;
        if (!force && versions.loaded && versions.reportId === rid && !versions.stale) return;
        var seq = ++versions.seq;
        versions.loading = true;
        versions.error = '';
        versions.reportId = rid;
        versions.detail = null;
        versions.detailLoading = false;
        versions.detailError = '';
        versions.detailToken += 1;
        renderVersionDetail();
        renderVersionHistory();
        var res = await api('GET', '/api/ai/reports/' + rid + '/versions');
        if (seq !== versions.seq) return;
        var nowRid = currentCtx().reportId || null;
        if (nowRid !== rid) {
            versions.loading = false;
            versions.stale = true;
            if (isVersionsTabActive()) ensureVersionsLoaded(true);
            return;
        }
        versions.loading = false;
        if (!res.ok || !res.data.success) {
            versions.error = errorMessage(res, '加载报告版本失败');
            versions.loaded = false;
            versions.stale = true;
            versions.rows = [];
            renderVersionHistory();
            return;
        }
        var data = res.data.data || {};
        var rows = Array.isArray(data.versions) ? data.versions.slice() : [];
        rows.sort(function (a, b) { return (Number(b && b.id) || 0) - (Number(a && a.id) || 0); });
        versions.rows = rows;
        versions.currentCode = data.current_version_code || '';
        versions.loaded = true;
        versions.stale = false;
        versions.error = '';
        var wanted = versions.selectedId;
        if (wanted !== null && wanted !== undefined && rows.some(function (row) { return String(row.id) === String(wanted); })) {
            versions.selectedId = wanted;
        } else {
            versions.selectedId = rows.length ? rows[0].id : null;
        }
        renderVersionHistory();
        if (versions.selectedId !== null && versions.selectedId !== undefined) await loadVersionDetail(versions.selectedId);
        else { versions.detail = null; renderVersionDetail(); }
    }

    function ensureVersionsLoaded(force) {
        var rid = currentCtx().reportId || null;
        if (!rid) {
            if (versions.reportId !== null || versions.rows.length) loadVersions(false);
            else renderVersionHistory();
            return;
        }
        if (versions.loading) return;
        if (!force && versions.loaded && versions.reportId === rid && !versions.stale) return;
        loadVersions(!!force);
    }

    /* ---------- 项目时间线 ---------- */

    function timelineTypeLabel(type) {
        return TIMELINE_TYPE_LABELS[type] || type || '事件';
    }

    function filteredTimelineRows() {
        var rows = Array.isArray(timeline.rows) ? timeline.rows : [];
        if (!timeline.filter) return rows;
        return rows.filter(function (row) { return row && String(row.type) === timeline.filter; });
    }

    function renderTimelineCounts(shown) {
        var el = $('rwTimelineCounts');
        if (!el) return;
        if (!timeline.loaded) {
            el.textContent = timeline.error ? '统计口径与数量暂不可用，请重试加载。' : '加载后显示统计口径与数量。';
            return;
        }
        var c = timeline.counts && typeof timeline.counts === 'object' ? timeline.counts : {};
        var text = '统计口径：项目累计 · 章节版本 ' + fmtNumber(c.section_versions)
            + ' · 报告版本 ' + fmtNumber(c.report_versions)
            + ' · 变更集 ' + fmtNumber(c.change_sets)
            + ' · 正式成果 ' + fmtNumber(c.deliverables)
            + '；当前展示 ' + fmtNumber(shown) + ' / ' + fmtNumber(timeline.rows.length) + ' 条事件。';
        el.textContent = text;
    }

    function renderTimelineEvent(ev) {
        ev = ev || {};
        var type = ev.type ? String(ev.type) : '';
        var li = make('li', 'rw-timeline-event');
        li.setAttribute('data-type', type);

        var head = make('div', 'rw-timeline-head');
        head.appendChild(badge(timelineTypeLabel(type), TIMELINE_TYPE_TONES[type] || 'neutral'));
        head.appendChild(make('time', 'rw-timeline-time', fmtDateTime(ev.time, true)));
        li.appendChild(head);
        li.appendChild(make('strong', 'rw-timeline-title', ev.title || '（未记录标题）'));
        if (ev.detail !== undefined && ev.detail !== null && String(ev.detail) !== '') {
            li.appendChild(make('p', 'rw-timeline-detail', String(ev.detail)));
        }
        var metaParts = ['操作者：' + (ev.actor || '未记录'), '原因：' + (ev.reason || '未记录')];
        if (ev.link_label) metaParts.push('关联：' + ev.link_label);
        li.appendChild(make('p', 'rw-card-meta', metaParts.join(' · ')));
        return li;
    }

    function renderTimeline() {
        var host = $('rwTimeline');
        if (!host) return;
        host.setAttribute('aria-busy', timeline.loading ? 'true' : 'false');
        clear(host);
        if (timeline.loading && !timeline.rows.length) {
            host.appendChild(make('p', 'rw-empty-note', '正在加载项目时间线…'));
            renderTimelineCounts(0);
            return;
        }
        if (timeline.error && !timeline.rows.length) {
            var wrap = make('div', 'rw-timeline-state');
            wrap.appendChild(make('p', 'rw-empty-note', '项目时间线加载失败：' + timeline.error));
            wrap.appendChild(button('重试', 'rw-btn rw-btn-outline rw-btn-sm', function () { loadTimeline(true); }));
            host.appendChild(wrap);
            renderTimelineCounts(0);
            return;
        }
        if (!timeline.loaded) {
            host.appendChild(make('p', 'rw-empty-note', '切换到本页签后加载项目时间线。'));
            renderTimelineCounts(0);
            return;
        }
        if (timeline.error) {
            var staleErr = make('p', 'rw-card-note', '刷新时间线失败：' + timeline.error + '（以下为上次加载结果）');
            staleErr.setAttribute('data-tone', 'error');
            host.appendChild(staleErr);
        }
        var rows = filteredTimelineRows();
        renderTimelineCounts(rows.length);
        if (!rows.length) {
            host.appendChild(make('p', 'rw-empty-note', timeline.filter ? '该项目暂无此类型的时间线事件。' : '项目暂无时间线事件。'));
            return;
        }
        var list = make('ol', 'rw-timeline-list');
        rows.forEach(function (row) { list.appendChild(renderTimelineEvent(row)); });
        host.appendChild(list);
    }

    async function loadTimeline(force) {
        if (timeline.loading) return;
        if (!force && timeline.loaded && !timeline.stale) return;
        if (!projectId) {
            timeline.error = '缺少项目标识，无法加载时间线。';
            timeline.loaded = false;
            timeline.stale = true;
            timeline.rows = [];
            renderTimeline();
            return;
        }
        var seq = ++timeline.seq;
        timeline.loading = true;
        timeline.error = '';
        renderTimeline();
        var res = await api('GET', '/api/ai/projects/' + projectId + '/timeline?limit=200');
        if (seq !== timeline.seq) return;
        timeline.loading = false;
        if (!res.ok || !res.data.success) {
            timeline.error = errorMessage(res, '加载项目时间线失败');
            timeline.loaded = false;
            timeline.stale = true;
            timeline.rows = [];
            renderTimeline();
            return;
        }
        var data = res.data.data || {};
        timeline.counts = data.counts && typeof data.counts === 'object' ? data.counts : {};
        var rows = Array.isArray(data.events) ? data.events.slice() : [];
        // 约定 time 为 YYYY-MM-DDTHH:MM:SS；按时间字符串倒序，无法比较时保持服务端顺序
        rows.sort(function (a, b) {
            var ta = a && a.time !== undefined && a.time !== null ? String(a.time) : '';
            var tb = b && b.time !== undefined && b.time !== null ? String(b.time) : '';
            if (ta === tb) return 0;
            return ta < tb ? 1 : -1;
        });
        timeline.rows = rows;
        timeline.loaded = true;
        timeline.stale = false;
        timeline.error = '';
        renderTimeline();
    }

    function ensureTimelineLoaded(force) {
        if (timeline.loading) return;
        if (!force && timeline.loaded && !timeline.stale) return;
        loadTimeline(!!force);
    }

    /* ==================================================================
     * 三、通用下载（带服务端文件名）
     * ================================================================== */

    async function downloadFile(url, fallbackName) {
        var response;
        try {
            response = await fetch(url, { method: 'GET', credentials: 'same-origin', headers: { 'Accept': '*/*' } });
        } catch (err) {
            return '网络连接失败，请检查网络后重试。';
        }
        if (!response.ok) {
            var msg = '下载失败（HTTP ' + response.status + '），请稍后重试。';
            try {
                var data = await response.json();
                if (data && typeof data.error === 'string' && data.error.trim()) msg = data.error.trim();
            } catch (err2) { /* 使用默认错误文案 */ }
            return msg;
        }
        // 服务端若以 JSON 错误体返回，不能保存成 .md
        var contentType = response.headers.get('Content-Type') || '';
        if (contentType.toLowerCase().indexOf('application/json') >= 0) {
            try {
                var body = await response.json();
                if (body && body.success === false) return (typeof body.error === 'string' && body.error.trim()) || '下载失败，请稍后重试。';
            } catch (err3) { /* 忽略：按文件处理 */ }
        }
        var blob;
        try { blob = await response.blob(); } catch (err4) { return '下载失败：文件内容读取失败，请稍后重试。'; }
        var name = fallbackName || 'download.md';
        var disposition = response.headers.get('Content-Disposition') || '';
        var star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
        var plain = /filename="?([^";]+)"?/i.exec(disposition);
        try {
            if (star && star[1]) name = decodeURIComponent(star[1]);
            else if (plain && plain[1]) name = plain[1];
        } catch (err5) { /* 使用默认文件名 */ }
        var link = document.createElement('a');
        var objectUrl = URL.createObjectURL(blob);
        link.href = objectUrl;
        link.download = name;
        link.style.display = 'none';
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(function () { try { URL.revokeObjectURL(objectUrl); } catch (err6) { /* 忽略 */ } }, 1500);
        return '';
    }

    /* ==================================================================
     * 四、章节版本栏：对比 / 回滚为新版本 / 下载
     * ================================================================== */

    function setVersionDiff(title, text, visible) {
        var box = $('rwVersionDiffResult');
        if (!box) return;
        if (!visible) {
            box.hidden = true;
            var preClear = $('rwVersionDiffPre');
            if (preClear) preClear.textContent = '';
            var titleClear = $('rwVersionDiffTitle');
            if (titleClear) titleClear.textContent = '';
            return;
        }
        var titleEl = $('rwVersionDiffTitle');
        if (titleEl) titleEl.textContent = title || '章节版本差异';
        var pre = $('rwVersionDiffPre');
        if (pre) pre.textContent = text || '（无差异内容）';
        box.hidden = false;
    }

    function hideVersionDiff() {
        versionDiffSeq += 1;
        setVersionDiff('', '', false);
    }

    function syncVersionBar(ctx) {
        ctx = ctx || currentCtx();
        var bar = $('rwVersionBar');
        var select = $('rwVersionSelect');
        var diffBtn = $('rwVersionDiffBtn');
        var restoreBtn = $('rwVersionRestoreBtn');
        var downloadBtn = $('rwVersionDownloadBtn');
        var usable = !!(bar && !bar.hidden && select && select.value && ctx.sectionId);

        if (diffBtn) {
            diffBtn.disabled = true;
            if (!usable) diffBtn.title = '请先选择章节版本';
            else if (!ctx.currentVersionId) diffBtn.title = '当前版本未知，暂不能对比，请刷新页面后重试';
            else if (String(select.value) === String(ctx.currentVersionId)) diffBtn.title = '当前已是当前版本，请选择历史版本后再对比';
            else { diffBtn.disabled = false; diffBtn.title = '对比当前版本与所选历史版本'; }
        }
        if (restoreBtn) {
            restoreBtn.hidden = !ctx.canEdit;
            restoreBtn.disabled = true;
            if (!ctx.canEdit) restoreBtn.title = '只读身份不能回滚版本';
            else if (!usable) restoreBtn.title = '请先选择章节版本';
            else if (ctx.sectionStatus === '已锁定') restoreBtn.title = '已锁定章节不可回滚版本';
            else if (ctx.currentVersionId && String(select.value) === String(ctx.currentVersionId)) restoreBtn.title = '所选已是当前版本，无需回滚';
            else { restoreBtn.disabled = false; restoreBtn.title = '把所选历史版本恢复为新的工作版本'; }
        }
        if (downloadBtn) {
            downloadBtn.disabled = !usable;
            downloadBtn.title = usable ? '下载所选版本的 Markdown 附件' : '请先选择章节版本';
        }
    }

    async function compareSectionVersions(btn) {
        var ctx = currentCtx();
        var select = $('rwVersionSelect');
        if (!ctx.sectionId || !select || !select.value) return;
        var sectionId = Number(ctx.sectionId);
        var selectedId = Number(select.value);
        var currentId = ctx.currentVersionId !== undefined && ctx.currentVersionId !== null ? Number(ctx.currentVersionId) : null;
        if (!currentId) { toast('当前版本未知，请刷新页面后重试。', 'warn'); syncVersionBar(ctx); return; }
        if (selectedId === currentId) { toast('请选择一个历史版本再对比。', 'info'); return; }
        await withBusy(btn, async function () {
            var seq = ++versionDiffSeq;
            setVersionDiff('章节版本对比：正在加载…', '', true);
            var res = await api('GET', '/api/ai/sections/' + sectionId + '/versions/' + currentId + '/diff/' + selectedId);
            var latest = currentCtx();
            var latestSelect = $('rwVersionSelect');
            if (seq !== versionDiffSeq || Number(latest.sectionId) !== sectionId || String(latest.currentVersionId || '') !== String(currentId)
                || !latestSelect || String(latestSelect.value) !== String(selectedId)) return;
            if (!res.ok || !res.data.success) {
                var err = errorMessage(res, '版本对比失败');
                setVersionDiff('章节版本对比失败', err, true);
                toast(err, 'error');
                return;
            }
            var data = res.data.data || {};
            var a = data.a && typeof data.a === 'object' ? data.a : {};
            var b = data.b && typeof data.b === 'object' ? data.b : {};
            var title = '章节版本对比：当前 V' + fmtNumber(a.version_number !== undefined ? a.version_number : '?')
                + ' → 历史 V' + fmtNumber(b.version_number !== undefined ? b.version_number : '?');
            if (data.changed_lines !== undefined && data.changed_lines !== null) title += '（变更行 ' + data.changed_lines + '）';
            var diffText = textOfDiff(data.diff);
            setVersionDiff(title, diffText || '两个版本内容相同，没有差异。', true);
        });
    }

    async function restoreSectionVersion(btn) {
        var ctx = currentCtx();
        var select = $('rwVersionSelect');
        if (!canEdit) return;
        if (!ctx.sectionId || !select || !select.value) return;
        var sectionId = Number(ctx.sectionId);
        var selectedId = Number(select.value);
        if (ctx.sectionStatus === '已锁定') { toast('已锁定章节不可回滚版本。', 'warn'); return; }
        if (ctx.currentVersionId && selectedId === Number(ctx.currentVersionId)) {
            toast('所选已是当前版本，无需回滚。', 'info');
            return;
        }
        var option = select.options && select.selectedIndex >= 0 ? select.options[select.selectedIndex] : null;
        var label = option && option.textContent ? option.textContent : ('版本 #' + selectedId);
        var ok = await confirmAction({
            title: '回滚为新版本？',
            message: '将把所选历史版本（' + label + '）的内容恢复为本章节的新工作版本；历史版本不会被删除或覆盖。',
            confirmText: '回滚为新版本',
            cancelText: '取消',
            danger: true
        });
        if (!ok) return;
        await withBusy(btn, async function () {
            var res = await api('POST', '/api/ai/sections/' + sectionId + '/versions/' + selectedId + '/restore');
            if (!res.ok || !res.data.success) {
                var err = errorMessage(res, '回滚版本失败');
                toast(err, 'error');
                return;
            }
            var v = res.data.data || {};
            var done = '已恢复为 ' + (v.version_number !== undefined && v.version_number !== null ? 'V' + v.version_number : '新版本') + '，历史版本保持不变。';
            toast(done, 'success');
            hideVersionDiff();
            versions.stale = true;
            timeline.stale = true;
            if (isVersionsTabActive()) { ensureVersionsLoaded(true); ensureTimelineLoaded(true); }
            if (typeof window.__rwRefreshReport === 'function') {
                var okRefresh = await window.__rwRefreshReport({ selectSectionId: sectionId });
                if (!okRefresh) toast('章节视图刷新失败，请手动刷新页面查看最新版本。', 'warn');
            } else {
                toast('请刷新页面查看最新版本。', 'info');
            }
        });
    }

    async function downloadSectionVersion(btn) {
        var ctx = currentCtx();
        var select = $('rwVersionSelect');
        if (!ctx.sectionId || !select || !select.value) return;
        var sectionId = Number(ctx.sectionId);
        var selectedId = Number(select.value);
        var fallback = '章节历史版本-' + sectionId + '-' + selectedId + '.md';
        await withBusy(btn, async function () {
            var err = await downloadFile('/api/ai/sections/' + sectionId + '/versions/' + selectedId + '/download', fallback);
            if (err) toast(err, 'error');
        });
    }

    /* ==================================================================
     * 五、事件绑定与初始化
     * ================================================================== */

    function bindAssistantEvents() {
        var form = $('assistantForm');
        if (form) form.addEventListener('submit', function (event) {
            event.preventDefault();
            sendMessage();
        });
        var input = $('assistantInput');
        if (input) {
            input.addEventListener('keydown', function (event) {
                if (event.key !== 'Enter') return;
                if (event.isComposing || event.keyCode === 229) return; // 输入法组字中不发送
                if (event.shiftKey && !(event.ctrlKey || event.metaKey)) return; // Shift+Enter 换行
                event.preventDefault();
                sendMessage();
            });
            input.addEventListener('input', function () { clearAssistantError(); });
        }
        var sendBtn = $('assistantSendBtn');
        if (sendBtn) {
            // 表单提交已覆盖点击；这里只处理 Send 按钮缺失 form 的兜底场景
            sendBtn.addEventListener('click', function (event) {
                if (event.target && event.target.form === form) return;
                event.preventDefault();
                sendMessage();
            });
        }
        syncComposerState();
    }

    function bindVersionsEvents() {
        var host = $('rwVersionHistory');
        if (host) host.addEventListener('click', function (event) {
            var target = event.target && event.target.closest ? event.target.closest('.rw-version-item[data-version-id]') : null;
            if (!target || !host.contains(target)) return;
            var vid = target.getAttribute('data-version-id');
            if (vid !== null && vid !== '') selectVersion(vid);
        });
        var refreshBtn = $('rwVersionRefreshBtn');
        if (refreshBtn) refreshBtn.addEventListener('click', function () {
            setVersionMessage('', 'info');
            loadVersions(true);
        });
        var timelineRefresh = $('rwTimelineRefreshBtn');
        if (timelineRefresh) timelineRefresh.addEventListener('click', function () { loadTimeline(true); });
        var filter = $('rwTimelineFilter');
        if (filter) filter.addEventListener('change', function () {
            timeline.filter = filter.value || '';
            renderTimeline();
        });
    }

    function bindVersionBarEvents() {
        var diffBtn = $('rwVersionDiffBtn');
        if (diffBtn) diffBtn.addEventListener('click', function () { compareSectionVersions(diffBtn); });
        var restoreBtn = $('rwVersionRestoreBtn');
        if (restoreBtn) restoreBtn.addEventListener('click', function () { restoreSectionVersion(restoreBtn); });
        var downloadBtn = $('rwVersionDownloadBtn');
        if (downloadBtn) downloadBtn.addEventListener('click', function () { downloadSectionVersion(downloadBtn); });
        var closeBtn = $('rwVersionDiffClose');
        if (closeBtn) closeBtn.addEventListener('click', hideVersionDiff);
        var select = $('rwVersionSelect');
        if (select) select.addEventListener('change', function () {
            hideVersionDiff();
            syncVersionBar(currentCtx());
        });
    }

    function onTabChange(event) {
        var name = event && event.detail ? event.detail.name : '';
        if (name !== 'versions') return;
        ensureVersionsLoaded(false);
        ensureTimelineLoaded(false);
    }

    function onContextChange(event) {
        var ctx = event && event.detail ? event.detail : currentCtx();
        var rid = ctx.reportId !== undefined && ctx.reportId !== null ? Number(ctx.reportId) : null;
        var sid = ctx.sectionId !== undefined && ctx.sectionId !== null ? Number(ctx.sectionId) : null;
        var reportChanged = rid !== lastContext.reportId;
        var sectionChanged = sid !== lastContext.sectionId;
        lastContext.reportId = rid;
        lastContext.sectionId = sid;

        updateContextHint(ctx);
        if (sectionChanged) hideVersionDiff();
        syncVersionBar(ctx);

        if (reportChanged) {
            versions.seq += 1;
            versions.loading = false;
            versions.loaded = false;
            versions.stale = true;
            versions.error = '';
            versions.reportId = rid;
            versions.rows = [];
            versions.selectedId = null;
            versions.detail = null;
            versions.detailLoading = false;
            versions.detailError = '';
            versions.detailToken += 1;
            timeline.seq += 1;
            timeline.loading = false;
            timeline.loaded = false;
            timeline.stale = true;
            timeline.error = '';
            timeline.rows = [];
            timeline.counts = null;
            setVersionMessage('', 'info');
            renderVersionHistory();
            renderVersionDetail();
            renderTimeline();
            if (isVersionsTabActive()) {
                ensureVersionsLoaded(true);
                ensureTimelineLoaded(true);
            }
        }
    }

    function init() {
        if (initStarted) return;
        initStarted = true;
        var ctx = currentCtx();
        lastContext.reportId = ctx.reportId !== undefined && ctx.reportId !== null ? Number(ctx.reportId) : null;
        lastContext.sectionId = ctx.sectionId !== undefined && ctx.sectionId !== null ? Number(ctx.sectionId) : null;

        window.addEventListener('rw-context-change', onContextChange);
        window.addEventListener('rw-tab-change', onTabChange);

        bindAssistantEvents();
        bindVersionsEvents();
        bindVersionBarEvents();

        updateContextHint(ctx);
        syncVersionBar(ctx);
        renderVersionDetail();

        loadAssistant(false);
        if (isVersionsTabActive()) onTabChange({ detail: { name: 'versions' } });
        else {
            renderVersionHistory();
            renderTimeline();
        }
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
