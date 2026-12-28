/* 报告工作区（F1）前端逻辑
 * - 只读契约：window.REPORT_WORKSPACE = {projectId, initialReportId, role, isOwner, canEdit, canReview}
 * - 所有后端 / AI 文本均通过 textContent 写入 DOM，不拼接 HTML 字符串。
 * - API 统一经 api() 发出并解析错误；异步按钮统一经 withBusy() 调用 window.UI.busy。
 */
(function () {
    'use strict';

    var cfg = window.REPORT_WORKSPACE || {};
    var projectId = Number(cfg.projectId) || 0;
    var canEdit = !!cfg.canEdit;
    var canReview = !!cfg.canReview;
    var isAdmin = cfg.role === 'admin';
    var syncInFlight = {};
    var removeRetryInFlight = {};
    var initialReportId = (cfg.initialReportId !== undefined && cfg.initialReportId !== null) ? Number(cfg.initialReportId) : null;

    /* ---------- 温和兜底：合并后 window.UI 由 base.html 提供 ---------- */
    var providedUI = window.UI || {};
    var ui = {
        toast: typeof providedUI.toast === 'function' ? providedUI.toast.bind(providedUI) : function (message) {
            try { console.warn('[报告工作区] ' + message); } catch (err) { /* 忽略 */ }
        },
        confirm: typeof providedUI.confirm === 'function' ? providedUI.confirm.bind(providedUI) : function () { return Promise.resolve(false); },
        busy: typeof providedUI.busy === 'function' ? providedUI.busy.bind(providedUI) : function (button, task) { return Promise.resolve().then(task); }
    };

    /* ---------- 常量（与后端状态机对齐） ---------- */
    var SECTION_TONES = {
        '待编制': 'neutral', '待资料': 'warn', '编制中': 'info', 'AI初稿完成': 'info', 'AI审查中': 'info',
        '待人工审核': 'warn', '退回修改': 'danger', '已审核': 'success', '已锁定': 'neutral'
    };
    var REPORT_TONES = {
        '待编制': 'neutral', '资料准备中': 'info', '编制中': 'info', '审核中': 'warn',
        '待确认': 'warn', '已完成': 'success', '已暂停': 'neutral'
    };
    // 与 report_service._ALLOWED_REPORT_TRANSITIONS 对齐
    var REPORT_NEXT = {
        '待编制': ['资料准备中', '编制中', '已暂停'],
        '资料准备中': ['编制中', '已暂停'],
        '编制中': ['审核中', '已暂停'],
        '审核中': ['待确认', '编制中', '已暂停'],
        '待确认': ['已完成', '审核中'],
        '已完成': [],
        '已暂停': ['编制中', '资料准备中']
    };
    var SECTION_SENDABLE = ['编制中', 'AI初稿完成', 'AI审查中', '退回修改', '待资料'];
    var SECTION_REVIEWABLE = ['待人工审核', 'AI审查中', '已审核'];
    var REVIEWED = ['已审核', '已锁定'];
    var REVIEW_DESC = {
        '通过': '章节变为「已审核」，版本审核状态为通过。',
        '退回修改': '章节变为「退回修改」，编制人可修改后重新送审。',
        '需要补充资料': '章节变为「待资料」，补充资料后重新编制并送审。'
    };
    var DELIVERABLE_TONES = { '已生成': 'success', '已归档': 'primary', '已废止': 'neutral' };
    var FOLLOWUP_TONES = { '待跟进': 'warn', '已跟进': 'success', '已取消': 'neutral' };
    var TASK_TONES = { '已完成': 'success', '失败': 'danger', '已取消': 'neutral', '等待人工': 'warn', '执行中': 'info', '排队中': 'info', '待执行': 'info' };
    var TASK = { draft: 'wf-11-report-section-drafting', quality: 'wf-12-report-quality-review' };
    var JOB_STOP = ['已完成', '失败', '已取消', '等待人工'];
    var POLL_MS = 3000;
    var DATA_TYPE_LABELS = { fact: '项目事实', calculation: '计算记录', file: '资料文件' };
    // 与 report_models.DEPENDENCY_TYPES / IMPACT_STATUSES 对齐；确认接口只接受下列 5 个处理结果
    var DEPENDENCY_TYPE_LABELS = { direct: '直接依赖', indirect: '间接依赖', logical: '逻辑依赖', template: '模板依赖' };
    var DEPENDENCY_RESOLVE_STATUSES = ['无影响', '确认受影响', '待重新计算', '待重新编制', '已重新审核'];
    var DEPENDENCY_STATUS_TONES = {
        '无影响': 'success', '可能受影响': 'warn', '确认受影响': 'danger',
        '待重新计算': 'info', '待重新编制': 'primary', '已重新审核': 'success'
    };

    /* ---------- 状态 ---------- */
    var state = {
        reports: null,              // null = 尚未加载成功；[] = 确实没有报告
        report: null,
        tree: [],
        flat: new Map(),
        selectedSectionId: null,
        versions: [],
        viewVersionId: null,
        loadingVersions: false,
        versionsError: '',
        editing: null,              // {sectionId, baseVersionId, originalContent}
        filter: 'all',
        collapsed: new Set(),
        reportSwitchSeq: 0,
        sectionSeq: 0,
        dataSeq: 0,
        activeTab: 'review',
        saving: false,
        sending: false,
        savingReview: false,
        advancing: false,
        outlineMobileOpen: false,
        deliverables: null,
        deliverablesLoading: false,
        deliverablesError: '',
        deliverablesSeq: 0,
        syncPollTimer: null,
        followups: null,
        followupsLoading: false,
        followupsError: '',
        followupsSeq: 0,
        consistency: null,
        dependencies: [],           // 当前选中章节的数据依赖（GET /sections/<sid>/dependencies）
        dependenciesLoading: false,
        dependenciesError: '',
        dependenciesSectionId: null,
        dependenciesSeq: 0,
        recentTasks: [],
        recentTasksLoading: false,
        recentTasksError: '',
        tasksSeq: 0,
        jobs: { draft: null, quality: null },
        createErrors: { draft: null, quality: null },
        quality: null,
        draftOutcome: null,
        initError: ''
    };

    /* ---------- 基础工具 ---------- */
    function $(id) { return document.getElementById(id); }

    function make(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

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

    function setBadge(node, text, tone) {
        if (!node) return;
        node.textContent = text === undefined || text === null || text === '' ? '—' : String(text);
        node.setAttribute('data-tone', tone || 'neutral');
    }

    function clear(node) { if (node) node.replaceChildren(); }

    function toast(message, type) {
        if (!message) return;
        try { ui.toast(String(message), type || 'info'); } catch (err) { try { console.warn(String(message)); } catch (e) { /* 忽略 */ } }
    }

    /* 统一异步按钮包装：防重复提交 + UI.busy + 兜底错误提示 + 结束后回调（重算按钮可用状态） */
    async function withBusy(btn, fn, onDone) {
        if (btn && btn.dataset && btn.dataset.rwBusy === '1') return;
        if (btn && btn.dataset) btn.dataset.rwBusy = '1';
        try {
            await ui.busy(btn || null, fn);
        } catch (err) {
            try { console.error(err); } catch (e) { /* 忽略 */ }
            toast('操作未完成，请稍后重试。', 'error');
        } finally {
            if (btn && btn.dataset) delete btn.dataset.rwBusy;
            if (typeof onDone === 'function') {
                try { onDone(); } catch (err2) { try { console.error(err2); } catch (e) { /* 忽略 */ } }
            }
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
        try {
            response = await fetch(url, options);
        } catch (err) {
            return { ok: false, status: 0, data: { success: false, error: '网络连接失败，请检查网络后重试。' } };
        }
        var text = '';
        try { text = await response.text(); } catch (err2) { text = ''; }
        var data = null;
        if (text) { try { data = JSON.parse(text); } catch (err3) { data = null; } }
        if (!data || typeof data !== 'object') {
            data = {
                success: false,
                error: response.ok ? '服务器返回了无法识别的内容，请稍后重试。' : ('请求未成功（HTTP ' + response.status + '），请稍后重试。')
            };
        }
        return { ok: response.ok, status: response.status, data: data };
    }

    function errorMessage(res, fallback) {
        var label = fallback || '操作';
        if (res && res.data && typeof res.data.error === 'string' && res.data.error.trim()) return res.data.error.trim();
        var status = res ? res.status : 0;
        if (status === 401) return '登录已失效，请重新登录后再试。';
        if (status === 403) return '没有权限执行该操作，或登录已失效，请刷新页面后重试。';
        if (status === 404) return '内容不存在或已被删除，请刷新页面后重试。';
        if (status === 409) return label + '未完成：当前状态已变化或不满足条件，请刷新后重试。';
        if (status === 429) return '操作过于频繁，请稍后再试。';
        if (status === 503) return '所需服务暂不可用，请稍后重试。';
        if (status === 0) return '网络连接失败，请检查网络后重试。';
        return label + '失败，请稍后重试。';
    }

    function fmtTime(value) {
        if (!value) return '—';
        var d = new Date(value);
        if (isNaN(d.getTime())) return String(value);
        function pad(n) { return n < 10 ? '0' + n : String(n); }
        return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    }

    function safePretty(value) {
        if (typeof value === 'string') return value;
        try { return JSON.stringify(value, null, 2); } catch (err) { return String(value); }
    }

    function sessionGet(key) {
        try { return window.sessionStorage.getItem(key) || ''; } catch (err) { return ''; }
    }
    function sessionSet(key, value) {
        try { window.sessionStorage.setItem(key, String(value)); } catch (err) { /* 禁用存储时忽略 */ }
    }

    function isReviewed(status) { return REVIEWED.indexOf(status) >= 0; }

    function focusQuietly(node) {
        if (!node || typeof node.focus !== 'function') return;
        try { node.focus(); } catch (err) { /* 忽略 */ }
    }

    function isNarrow() {
        try {
            if (typeof window.matchMedia === 'function') return window.matchMedia('(max-width: 1199.98px)').matches;
        } catch (err) { /* 忽略 */ }
        return window.innerWidth < 1200;
    }

    /* ---------- 全局消息 ---------- */
    function showGlobalError(message, retryFn) {
        var box = $('rwGlobalError');
        if (!box) return;
        clear(box);
        box.hidden = false;
        box.appendChild(document.createTextNode(message + ' '));
        if (typeof retryFn === 'function') box.appendChild(button('重试', 'rw-linkbtn', function () { retryFn(); }));
    }
    function clearGlobalError() {
        var box = $('rwGlobalError');
        if (!box) return;
        clear(box);
        box.hidden = true;
    }
    function setReportMsg(text, tone) {
        var box = $('rwReportMsg');
        if (!box) return;
        clear(box);
        if (!text) { box.hidden = true; box.removeAttribute('data-tone'); return; }
        box.hidden = false;
        box.setAttribute('data-tone', tone || 'info');
        box.appendChild(document.createTextNode(text));
    }
    function setSectionMessage(text, tone, opts) {
        var box = $('rwSectionMsg');
        if (!box) return;
        clear(box);
        if (!text) { box.hidden = true; box.removeAttribute('data-tone'); return; }
        box.hidden = false;
        box.setAttribute('data-tone', tone || 'info');
        box.appendChild(document.createTextNode(text));
        if (opts && typeof opts.retry === 'function') {
            var wrap = make('span', 'rw-inline-actions');
            wrap.appendChild(button('重试', 'rw-btn rw-btn-outline rw-btn-sm', function () { opts.retry(); }));
            box.appendChild(wrap);
        }
    }

    /* ---------- 报告列表 / 顶部条 ---------- */
    function findReport(id) {
        if (!id || !Array.isArray(state.reports)) return null;
        for (var i = 0; i < state.reports.length; i += 1) {
            if (Number(state.reports[i].id) === Number(id)) return state.reports[i];
        }
        return null;
    }

    function updateReportEntry(report) {
        if (!report || !Array.isArray(state.reports)) return;
        var replaced = false;
        for (var i = 0; i < state.reports.length; i += 1) {
            if (Number(state.reports[i].id) === Number(report.id)) { state.reports[i] = report; replaced = true; break; }
        }
        if (!replaced) state.reports.unshift(report);
    }

    function renderReportSelect(selectedId) {
        var select = $('rwReportSelect');
        if (!select) return;
        clear(select);
        var rows = Array.isArray(state.reports) ? state.reports : [];
        if (!rows.length) {
            var placeholder = make('option', '', '尚未创建报告');
            placeholder.value = '';
            select.appendChild(placeholder);
            select.disabled = true;
            return;
        }
        select.disabled = false;
        rows.forEach(function (row) {
            var label = row.report_name || ('报告 #' + row.id);
            if (row.report_status) label += '（' + row.report_status + '）';
            var option = make('option', '', label);
            option.value = String(row.id);
            select.appendChild(option);
        });
        if (selectedId && findReport(selectedId)) select.value = String(selectedId);
    }

    function updateAdvanceButton() {
        var btn = $('rwAdvanceBtn');
        if (!btn) return;
        var report = state.report;
        var legalNext = report ? (REPORT_NEXT[report.report_status] || []) : [];
        var disabled = !report || !canEdit || !legalNext.length || !!state.advancing;
        btn.disabled = disabled;
        if (!report) btn.title = '请先选择或创建报告';
        else if (!legalNext.length) btn.title = '当前报告状态没有可推进的下一阶段';
        else btn.removeAttribute('title');
        if (disabled) closeAdvanceMenu();
    }

    function renderReportHeader(report) {
        var statusEl = $('rwReportStatus');
        var versionEl = $('rwReportVersion');
        if (!report) {
            setBadge(statusEl, state.initError ? '加载失败' : '加载中…', state.initError ? 'danger' : 'neutral');
            if (versionEl) versionEl.textContent = '';
            updateAdvanceButton();
            return;
        }
        setBadge(statusEl, report.report_status || '—', REPORT_TONES[report.report_status] || 'neutral');
        if (versionEl) {
            var parts = [];
            if (report.current_version) parts.push('工作版本 ' + report.current_version);
            if (report.report_type) parts.push(report.report_type);
            versionEl.textContent = parts.join(' · ');
        }
        updateAdvanceButton();
    }

    function closeAdvanceMenu() {
        var menu = $('rwAdvanceMenu');
        var btn = $('rwAdvanceBtn');
        if (menu) menu.hidden = true;
        if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    function toggleAdvanceMenu() {
        var btn = $('rwAdvanceBtn');
        var menu = $('rwAdvanceMenu');
        if (!btn || !menu || !state.report) return;
        if (!menu.hidden) { closeAdvanceMenu(); btn.focus(); return; }
        var legalNext = REPORT_NEXT[state.report.report_status] || [];
        if (!legalNext.length) return;
        clear(menu);
        legalNext.forEach(function (status) {
            var item = make('button', 'rw-menu-item', status);
            item.type = 'button';
            item.setAttribute('role', 'menuitem');
            item.addEventListener('click', function () {
                closeAdvanceMenu();
                requestAdvanceStatus(status);
            });
            menu.appendChild(item);
        });
        menu.hidden = false;
        btn.setAttribute('aria-expanded', 'true');
        focusQuietly(menu.querySelector('button'));
    }

    function onAdvanceClick() {
        if (!state.report || !canEdit) return;
        var legalNext = REPORT_NEXT[state.report.report_status] || [];
        if (!legalNext.length) return;
        if (legalNext.length === 1) requestAdvanceStatus(legalNext[0]);
        else toggleAdvanceMenu();
    }

    async function requestAdvanceStatus(newStatus) {
        if (!state.report || !canEdit) return;
        var report = state.report;
        var legalNext = REPORT_NEXT[report.report_status] || [];
        if (legalNext.indexOf(newStatus) < 0) {
            setReportMsg('当前状态不能变更为「' + newStatus + '」。', 'error');
            return;
        }
        if (newStatus === '已完成') {
            var okDone = await ui.confirm({
                title: '将报告状态变更为「已完成」？',
                message: '变为已完成后，系统会自动生成约 4 天后的跟进记录；「已完成」不可再变更。请确认报告与正式成果已就绪。',
                confirmText: '确认完成',
                cancelText: '取消'
            });
            if (!okDone) return;
        } else if (newStatus === '已暂停') {
            var okPause = await ui.confirm({
                title: '暂停报告编制？',
                message: '报告状态将变为「已暂停」，之后可通过「推进下一阶段」恢复为编制中或资料准备中。',
                confirmText: '确认暂停',
                cancelText: '取消'
            });
            if (!okPause) return;
        }
        var advBtn = $('rwAdvanceBtn');
        await withBusy(advBtn, async function () {
            state.advancing = true;
            try {
                setReportMsg('', 'info');
                var res = await api('PATCH', '/api/ai/reports/' + report.id + '/status', { report_status: newStatus });
                if (!res.ok || !res.data.success) {
                    var msg = errorMessage(res, '变更报告状态失败');
                    setReportMsg(msg, 'error');
                    toast(msg, 'error');
                    return;
                }
                var updated = res.data.data || {};
                if (!updated.id) updated = Object.assign({}, report, { report_status: newStatus });
                state.report = updated;
                updateReportEntry(updated);
                renderReportSelect(updated.id);
                renderReportHeader(updated);
                var finalStatus = updated.report_status || newStatus;
                var doneMsg = '报告状态已更新为「' + finalStatus + '」。';
                if (finalStatus === '已完成') doneMsg += ' 系统已生成约 4 天后的跟进记录，可在「成果与跟进」查看。';
                setReportMsg(doneMsg, 'success');
                toast(doneMsg, 'success');
                if (finalStatus === '已完成') loadFollowups(updated.id);
            } finally {
                state.advancing = false;
            }
        }, function () { updateAdvanceButton(); });
    }

    /* ---------- 新建报告 ---------- */
    function showCreateError(text) {
        var box = $('rwCreateError');
        if (!box) return;
        if (!text) { box.hidden = true; box.textContent = ''; return; }
        box.textContent = text;
        box.hidden = false;
    }

    function openCreateForm() {
        var form = $('rwCreateForm');
        var btn = $('rwNewReportBtn');
        if (!form || !canEdit) return;
        form.hidden = false;
        if (btn) btn.setAttribute('aria-expanded', 'true');
        showCreateError('');
        if (isNarrow() && state.report) { /* 仍然展开顶部表单，便于立即填写 */ }
        focusQuietly($('rwCreateName'));
    }

    function closeCreateForm(restoreFocus) {
        var form = $('rwCreateForm');
        var btn = $('rwNewReportBtn');
        if (!form) return;
        form.hidden = true;
        showCreateError('');
        if (btn) {
            btn.setAttribute('aria-expanded', 'false');
            if (restoreFocus) focusQuietly(btn);
        }
    }

    function submitCreate() {
        var form = $('rwCreateForm');
        var nameInput = $('rwCreateName');
        var templateInput = $('rwCreateTemplate');
        var submitBtn = $('rwCreateSubmit');
        if (!form || !nameInput || !canEdit) return;
        var name = nameInput.value.trim();
        if (!name) {
            showCreateError('请输入报告名称。');
            focusQuietly(nameInput);
            return;
        }
        var template = templateInput ? templateInput.value : 'government';
        if (template !== 'government' && template !== 'enterprise') template = 'government';
        withBusy(submitBtn, async function () {
            showCreateError('');
            var res = await api('POST', '/api/ai/projects/' + projectId + '/reports', { report_name: name, template_type: template });
            if (!res.ok || !res.data.success) {
                var msg = errorMessage(res, '创建报告失败');
                showCreateError(msg);
                toast(msg, 'error');
                return;
            }
            var report = res.data.data || {};
            nameInput.value = '';
            closeCreateForm(false);
            toast('已创建报告「' + (report.report_name || name) + '」，并按 304 号大纲生成章节。', 'success');
            await refreshReports({ preferId: report.id });
        });
    }

    /* ---------- 大纲 ---------- */
    function leafSections() {
        var leaves = [];
        state.tree.forEach(function (chapter) {
            var kids = Array.isArray(chapter.children) ? chapter.children : [];
            if (kids.length) kids.forEach(function (kid) { leaves.push(kid); });
            else leaves.push(chapter);
        });
        return leaves;
    }

    function firstUnreviewedLeafId() {
        var leaves = leafSections();
        for (var i = 0; i < leaves.length; i += 1) {
            if (!isReviewed(leaves[i].section_status)) return Number(leaves[i].id);
        }
        return null;
    }

    function firstLeafId() {
        var leaves = leafSections();
        return leaves.length ? Number(leaves[0].id) : null;
    }

    function chapterContains(chapter, sectionId) {
        if (!chapter || !sectionId) return false;
        if (Number(chapter.id) === Number(sectionId)) return true;
        var kids = Array.isArray(chapter.children) ? chapter.children : [];
        for (var i = 0; i < kids.length; i += 1) {
            if (Number(kids[i].id) === Number(sectionId)) return true;
        }
        return false;
    }

    function matchesFilter(status, filter) {
        if (filter === 'all') return true;
        if (filter === 'todo') return !isReviewed(status);
        if (filter === 'review') return status === '待人工审核';
        if (filter === 'reviewed') return isReviewed(status);
        return true;
    }

    function updateFilterChips() {
        var body = $('rwOutlineBody');
        if (!body) return;
        var chips = body.querySelectorAll('.rw-chip[data-filter]');
        Array.prototype.forEach.call(chips, function (chip) {
            var active = chip.getAttribute('data-filter') === state.filter;
            chip.classList.toggle('is-active', active);
            chip.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
    }

    function setFilter(filter) {
        if (['all', 'todo', 'review', 'reviewed'].indexOf(filter) < 0) return;
        state.filter = filter;
        if (filter !== 'all') {
            state.tree.forEach(function (chapter) {
                var kids = Array.isArray(chapter.children) ? chapter.children : [];
                for (var i = 0; i < kids.length; i += 1) {
                    if (matchesFilter(kids[i].section_status, filter)) { state.collapsed.delete(Number(chapter.id)); break; }
                }
            });
        }
        updateFilterChips();
        renderOutline();
    }

    function toggleChapter(id) {
        var key = Number(id);
        if (state.collapsed.has(key)) state.collapsed.delete(key);
        else state.collapsed.add(key);
        renderOutline();
    }

    function outlineItemButton(section, isChapter, selected) {
        var classes = 'rw-outline-item ' + (isChapter ? 'rw-chapter-btn' : 'rw-child-btn') + (selected ? ' is-selected' : '');
        var btn = make('button', classes);
        btn.type = 'button';
        btn.setAttribute('data-action', 'select-section');
        btn.setAttribute('data-section-id', String(section.id));
        if (selected) btn.setAttribute('aria-current', 'true');
        btn.appendChild(make('span', 'rw-item-code', section.section_code || ''));
        btn.appendChild(make('span', 'rw-item-title', section.section_title || '未命名章节'));
        btn.appendChild(badge(section.section_status || '—', SECTION_TONES[section.section_status] || 'neutral'));
        return btn;
    }

    function buildOutlineEmpty(title, note, actionLabel, actionName) {
        var wrap = make('div', 'rw-outline-empty');
        wrap.appendChild(make('p', 'rw-outline-empty-title', title));
        if (note) wrap.appendChild(make('p', '', note));
        if (actionLabel && actionName) {
            var b = button(actionLabel, 'rw-btn rw-btn-outline rw-btn-sm', null);
            b.setAttribute('data-action', actionName);
            wrap.appendChild(b);
        }
        return wrap;
    }

    function renderOutline() {
        var host = $('rwOutline');
        var progressEl = $('rwOutlineProgress');
        if (!host) return;
        updateFilterChips();
        clear(host);

        if (!state.report) {
            if (progressEl) progressEl.textContent = state.reports && state.reports.length === 0 ? '尚无报告' : '尚未选择报告';
            if (state.initError) {
                if (progressEl) progressEl.textContent = '加载失败';
                host.appendChild(make('p', 'rw-empty-note', '报告加载失败，请点击上方「重试」。'));
            } else if (state.reports && state.reports.length === 0) {
                host.appendChild(buildOutlineEmpty(
                    '尚未创建报告',
                    canEdit ? '使用上方「新建报告」创建报告，系统会按 304 号大纲自动生成章节。' : '请等待项目负责人创建报告。',
                    canEdit ? '新建报告' : null,
                    canEdit ? 'open-create' : null
                ));
            } else {
                host.appendChild(make('p', 'rw-empty-note', '请选择报告。'));
            }
            return;
        }

        var leaves = leafSections();
        var reviewedCount = leaves.filter(function (s) { return isReviewed(s.section_status); }).length;
        if (progressEl) progressEl.textContent = leaves.length ? ('已审核 ' + reviewedCount + ' / 共 ' + leaves.length + ' 个叶子') : '暂无章节';

        if (!state.tree.length) {
            host.appendChild(buildOutlineEmpty('该报告暂无章节', '章节由 AI 起草回写或手工创建（请查看现有报告工作流）。', '重新加载章节', 'reload-report'));
            return;
        }

        var filter = state.filter;
        var shown = 0;
        state.tree.forEach(function (chapter) {
            var kids = Array.isArray(chapter.children) ? chapter.children : [];
            var visibleKids = filter === 'all' ? kids.slice() : kids.filter(function (kid) { return matchesFilter(kid.section_status, filter); });
            var chapterVisible;
            if (filter === 'all') chapterVisible = true;
            else if (kids.length) chapterVisible = matchesFilter(chapter.section_status, filter) || visibleKids.length > 0;
            else chapterVisible = matchesFilter(chapter.section_status, filter);
            if (!chapterVisible) return;
            shown += 1;

            var selectedChapter = Number(state.selectedSectionId) === Number(chapter.id);
            var chapterEl = make('section', 'rw-chapter');
            var row = make('div', 'rw-chapter-row');
            if (kids.length && visibleKids.length) {
                var expanded = !state.collapsed.has(Number(chapter.id));
                var toggle = make('button', 'rw-toggle');
                toggle.type = 'button';
                toggle.setAttribute('data-action', 'toggle-chapter');
                toggle.setAttribute('data-section-id', String(chapter.id));
                toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
                toggle.setAttribute('aria-controls', 'rw-kids-' + chapter.id);
                toggle.setAttribute('aria-label', (expanded ? '收起' : '展开') + ' ' + (chapter.section_code || '') + ' ' + (chapter.section_title || '') + ' 的子章节');
                var chev = make('span', 'rw-chev');
                chev.setAttribute('aria-hidden', 'true');
                toggle.appendChild(chev);
                row.appendChild(toggle);
            } else {
                var spacer = make('span', 'rw-toggle-spacer');
                spacer.setAttribute('aria-hidden', 'true');
                row.appendChild(spacer);
            }
            row.appendChild(outlineItemButton(chapter, true, selectedChapter));
            chapterEl.appendChild(row);

            if (kids.length && visibleKids.length) {
                var expandedNow = !state.collapsed.has(Number(chapter.id));
                var list = make('ul', 'rw-children');
                list.id = 'rw-kids-' + chapter.id;
                list.hidden = !expandedNow;
                visibleKids.forEach(function (kid) {
                    var li = make('li');
                    li.appendChild(outlineItemButton(kid, false, Number(state.selectedSectionId) === Number(kid.id)));
                    list.appendChild(li);
                });
                chapterEl.appendChild(list);
            }
            host.appendChild(chapterEl);
        });

        if (!shown) {
            host.appendChild(buildOutlineEmpty('当前筛选下没有章节', '可以切换到其他状态查看。', '查看全部章节', 'show-all'));
        }
    }

    /* ---------- 左侧折叠（<1200px） ---------- */
    function syncOutlineToggle() {
        var body = $('rwOutlineBody');
        var toggle = $('rwOutlineToggle');
        var text = $('rwOutlineToggleText');
        if (!body || !toggle) return;
        if (!isNarrow()) {
            body.hidden = false;
            toggle.setAttribute('aria-expanded', 'true');
            if (text) text.textContent = '收起章节';
            return;
        }
        var open = !!state.outlineMobileOpen;
        body.hidden = !open;
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (text) text.textContent = open ? '收起章节' : '展开章节';
    }

    function toggleOutlineMobile() {
        if (!isNarrow()) return;
        state.outlineMobileOpen = !state.outlineMobileOpen;
        syncOutlineToggle();
        if (state.outlineMobileOpen) {
            var first = $('rwOutline') && $('rwOutline').querySelector('button[data-action="select-section"]');
            if (first) focusQuietly(first);
        }
    }

    /* ---------- 报告数据加载 ---------- */
    function applyTree(sections) {
        state.tree = Array.isArray(sections) ? sections : [];
        state.flat = new Map();
        state.tree.forEach(function (chapter) {
            if (!chapter || chapter.id === undefined || chapter.id === null) return;
            state.flat.set(Number(chapter.id), chapter);
            var kids = Array.isArray(chapter.children) ? chapter.children : [];
            kids.forEach(function (kid) {
                if (kid && kid.id !== undefined && kid.id !== null) state.flat.set(Number(kid.id), kid);
            });
        });
    }

    function rememberReport(id) {
        if (id) sessionSet('rw:report:' + projectId, id);
    }

    function rememberSection(reportId, sectionId) {
        if (reportId && sectionId) sessionSet('rw:section:' + reportId, sectionId);
    }

    function hashMode() {
        var hash = window.location.hash || '';
        if (/^#sec-\d+$/.test(hash)) return 'section';
        if (hash === '#deliverables') return 'deliverables';
        return null;
    }

    function hashSectionId() {
        var m = /^#sec-(\d+)$/.exec(window.location.hash || '');
        return m ? Number(m[1]) : null;
    }

    function syncUrl(reportId, sectionId, opts) {
        opts = opts || {};
        var path = window.location.pathname;
        var m = /^(.*\/report)(?:\/\d+)?\/?$/.exec(path);
        if (m) path = m[1] + (reportId ? '/' + reportId : '');
        else if (reportId) path = path.replace(/\/+$/, '') + '/' + reportId;
        // #deliverables 是右栏深链：章节自动选中/刷新时保留，不由章节同步改写
        var keepDeliverables = opts.keepHash ||
            (!!sectionId && hashMode() === 'deliverables');
        var hash = keepDeliverables ? (window.location.hash || '') :
            (sectionId ? '#sec-' + sectionId : '');
        var target = path + window.location.search + hash;
        if (target === window.location.pathname + window.location.search + window.location.hash) return;
        try { window.history.replaceState(null, '', target); } catch (err) { /* 忽略：不影响页面功能 */ }
    }

    async function refreshReports(opts) {
        opts = opts || {};
        var res = await api('GET', '/api/ai/projects/' + projectId + '/reports');
        if (!res.ok || !res.data.success) {
            var msg = errorMessage(res, '加载报告列表失败');
            if (opts.initial && state.reports === null) {
                state.initError = msg;
                state.reports = [];
                showGlobalError(msg, function () {
                    state.initError = '';
                    clearGlobalError();
                    renderReportHeader(null);
                    var host = $('rwOutline'); if (host) host.replaceChildren(make('p', 'rw-empty-note', '正在加载报告…'));
                    refreshReports({ initial: true });
                });
                renderReportHeader(null);
                renderReportSelect(null);
                renderOutline();
                return;
            }
            toast(msg, 'error');
            return;
        }
        state.initError = '';
        var rows = Array.isArray(res.data.data) ? res.data.data : [];
        state.reports = rows;

        var currentId = state.report ? Number(state.report.id) : null;
        var want = (opts.preferId !== undefined && opts.preferId !== null && opts.preferId !== '') ? Number(opts.preferId) : null;
        var targetId = null;
        if (want && findReport(want)) targetId = want;
        else if (currentId && findReport(currentId)) targetId = currentId;
        else {
            var saved = Number(sessionGet('rw:report:' + projectId));
            if (saved && findReport(saved)) targetId = saved;
            else if (rows.length) targetId = Number(rows[0].id);
        }
        renderReportSelect(targetId);
        if (targetId) {
            if (!state.report || Number(state.report.id) !== targetId) {
                await loadReport(targetId, opts);
            } else {
                updateReportEntry(state.report);
                renderReportHeader(state.report);
                renderOutline();
            }
        } else {
            // 没有任何报告
            state.report = null;
            state.tree = [];
            state.flat = new Map();
            state.selectedSectionId = null;
            state.versions = [];
            state.editing = null;
            state.deliverables = null;
            state.followups = null;
            state.consistency = null;
            setReportMsg('', 'info');
            renderReportHeader(null);
            renderReportSelect(null);
            renderOutline();
            clearSectionPane({ keepHash: true });
            renderDeliverables();
            renderFollowups();
            renderConsistencyBox();
            renderReviewPanel();
            updateAiButtons();
            notifyContextChange();
        }
    }

    function clearSectionPane(opts) {
        opts = opts || {};
        state.sectionSeq += 1;
        state.selectedSectionId = null;
        state.versions = [];
        state.viewVersionId = null;
        state.editing = null;
        state.loadingVersions = false;
        state.versionsError = '';
        // 清空当前章节的数据依赖并作废在途请求，避免旧章节数据残留
        state.dependenciesSeq += 1;
        state.dependencies = [];
        state.dependenciesLoading = false;
        state.dependenciesError = '';
        state.dependenciesSectionId = null;
        setDependencyMessage('', 'info');
        setSectionMessage('', 'info');
        var empty = $('rwSectionEmpty');
        var pane = $('rwSectionPane');
        if (empty) empty.hidden = false;
        if (pane) pane.hidden = true;
        if (!opts.keepHash) syncUrl(state.report ? state.report.id : null, null);
        renderReviewPanel();
        renderDependenciesPanel();
        updateAiButtons();
    }

    async function loadReport(id, opts) {
        opts = opts || {};
        id = Number(id);
        if (!id) return;
        if (state.saving) {
            toast('正在保存章节，请稍候…', 'info');
            renderReportSelect(state.report ? state.report.id : null);
            return;
        }
        var seq = ++state.reportSwitchSeq;
        state.dataSeq += 1;
        state.sectionSeq += 1;
        state.report = null;
        state.tree = [];
        state.flat = new Map();
        state.selectedSectionId = null;
        state.versions = [];
        state.viewVersionId = null;
        state.editing = null;
        state.loadingVersions = false;
        state.versionsError = '';
        state.consistency = null;
        state.createErrors = { draft: null, quality: null };
        state.deliverables = null;
        state.deliverablesLoading = true;
        state.deliverablesError = '';
        state.deliverablesSeq += 1;
        state.followups = null;
        state.followupsLoading = true;
        state.followupsError = '';
        state.followupsSeq += 1;
        clearGlobalError();
        setReportMsg('', 'info');
        setSectionMessage('', 'info');
        setDeliverableMessage('', 'info');
        setFollowupMessage('', 'info');
        var select = $('rwReportSelect');
        if (select && findReport(id)) select.value = String(id);
        renderReportHeader(null);
        renderOutline();
        clearSectionPane({ keepHash: true });
        renderConsistencyBox();
        renderQualityResult();
        renderDraftOutcome();
        renderJob('draft');
        renderJob('quality');
        renderDeliverables();
        renderFollowups();
        renderReviewPanel();

        var res = await api('GET', '/api/ai/reports/' + id);
        if (seq !== state.reportSwitchSeq) return;
        if (!res.ok || !res.data.success) {
            state.deliverablesLoading = false;
            state.followupsLoading = false;
            var msg = errorMessage(res, '加载报告失败');
            var progressEl = $('rwOutlineProgress');
            if (progressEl) progressEl.textContent = '未能加载';
            var host = $('rwOutline');
            if (host) host.replaceChildren(make('p', 'rw-empty-note', '报告未能打开：' + msg));
            setBadge($('rwReportStatus'), '加载失败', 'danger');
            showGlobalError(msg, function () { clearGlobalError(); loadReport(id, opts); });
            renderDeliverables();
            renderFollowups();
            updateAiButtons();
            notifyContextChange();
            return;
        }
        var detail = res.data.data || {};
        var report = detail.report || null;
        if (!report) {
            var noReportMsg = '报告数据不完整，请稍后重试。';
            var host2 = $('rwOutline');
            if (host2) host2.replaceChildren(make('p', 'rw-empty-note', noReportMsg));
            setBadge($('rwReportStatus'), '加载失败', 'danger');
            showGlobalError(noReportMsg, function () { clearGlobalError(); loadReport(id, opts); });
            state.deliverablesLoading = false;
            state.followupsLoading = false;
            notifyContextChange();
            return;
        }
        state.report = report;
        updateReportEntry(report);
        applyTree(detail.sections);
        rememberReport(id);

        var hashId = (opts.hashSectionId !== undefined && opts.hashSectionId !== null) ? Number(opts.hashSectionId) : hashSectionId();
        var saved = Number(sessionGet('rw:section:' + id));
        var target = null;
        if (hashId && state.flat.has(hashId)) target = hashId;
        else if (saved && state.flat.has(saved)) target = saved;
        else if (firstUnreviewedLeafId()) target = firstUnreviewedLeafId();
        else if (firstLeafId()) target = firstLeafId();

        state.collapsed = new Set();
        state.tree.forEach(function (chapter) {
            var kids = Array.isArray(chapter.children) ? chapter.children : [];
            if (kids.length && kids.every(function (kid) { return isReviewed(kid.section_status); }) && !(target && chapterContains(chapter, target))) {
                state.collapsed.add(Number(chapter.id));
            }
        });
        if (isNarrow()) state.outlineMobileOpen = false;
        syncOutlineToggle();
        renderReportSelect(id);
        renderReportHeader(report);
        renderOutline();
        syncUrl(id, null, { keepHash: hashMode() === 'deliverables' });

        state.deliverablesLoading = true;
        state.followupsLoading = true;
        renderDeliverables();
        renderFollowups();
        loadDeliverables(id);
        loadFollowups(id);
        // 最近任务为项目级，由 init 与任务动作后的显式调用负责刷新；loadReport 不重复请求。
        if (hashMode() === 'deliverables') setActiveTab('output', false);

        if (target) await loadSection(target, { viewVersionId: null, userInitiated: false });
        else clearSectionPane({ keepHash: hashMode() === 'deliverables' });
        updateAiButtons();
        notifyContextChange();
    }

    /* 重新拉取当前报告（含章节树），并按需重载选中章节的版本；不改变当前报告与右侧页签 */
    async function refreshReportData(opts) {
        opts = opts || {};
        var rid = state.report ? Number(state.report.id) : null;
        if (!rid) return false;
        var token = ++state.dataSeq;
        var res = await api('GET', '/api/ai/reports/' + rid);
        if (token !== state.dataSeq || !state.report || Number(state.report.id) !== rid) return false;
        if (!res.ok || !res.data.success) {
            var msg = errorMessage(res, '重新加载报告失败');
            toast(msg, 'error');
            var fallbackId = opts.selectSectionId !== undefined && opts.selectSectionId !== null ? Number(opts.selectSectionId) : state.selectedSectionId;
            if (fallbackId && state.flat.has(Number(fallbackId))) await loadSection(Number(fallbackId), { viewVersionId: opts.viewVersionId || null });
            notifyContextChange();
            return false;
        }
        var detail = res.data.data || {};
        var report = detail.report || null;
        if (!report) { toast('重新加载报告失败，请稍后重试。', 'error'); return false; }
        state.report = report;
        updateReportEntry(report);
        applyTree(detail.sections);
        var prevSelected = state.selectedSectionId ? Number(state.selectedSectionId) : null;
        renderReportSelect(rid);
        renderReportHeader(report);
        renderOutline();

        var target = (opts.selectSectionId !== undefined && opts.selectSectionId !== null) ? Number(opts.selectSectionId) : prevSelected;
        if (target !== null && !state.flat.has(target)) target = null;
        if (target !== null) {
            if (state.editing && Number(state.editing.sectionId) === target && isEditorDirty()) {
                // 不覆盖正在编辑的未保存内容，仅刷新章节状态与右栏
                renderSectionPane();
                renderReviewPanel();
                notifyContextChange();
                return true;
            }
            await loadSection(target, { viewVersionId: opts.viewVersionId || null, userInitiated: false });
        } else {
            clearSectionPane({ keepHash: hashMode() === 'deliverables' });
        }
        notifyContextChange();
        return true;
    }

    /* ---------- 章节选中 / 版本 / 编辑 / 送审 ---------- */
    async function selectSection(id, opts) {
        opts = opts || {};
        id = Number(id);
        if (!state.report || !state.flat.has(id)) return;
        if (state.saving) { toast('正在保存章节，请稍候…', 'info'); return; }
        if (id === state.selectedSectionId && !opts.force) {
            if (isNarrow()) { state.outlineMobileOpen = false; syncOutlineToggle(); }
            return;
        }
        if (state.editing && Number(state.editing.sectionId) !== id && isEditorDirty()) {
            var ok = await ui.confirm({
                title: '放弃未保存的修改？',
                message: '切换章节后，当前编辑区尚未保存的正文修改将丢失。',
                confirmText: '放弃修改并切换',
                cancelText: '继续编辑',
                danger: true
            });
            if (!ok) return;
            state.editing = null;
        }
        await loadSection(id, { userInitiated: !!opts.userInitiated });
    }

    async function loadSection(id, opts) {
        opts = opts || {};
        id = Number(id);
        var section = state.flat.get(id);
        if (!section || !state.report) return;
        var seq = ++state.sectionSeq;
        state.selectedSectionId = id;
        state.editing = null;
        state.versions = [];
        state.viewVersionId = null;
        state.loadingVersions = true;
        state.versionsError = '';
        state.createErrors.draft = null;
        renderJob('draft');
        rememberSection(state.report.id, id);
        if (section.parent_section_id !== null && section.parent_section_id !== undefined) state.collapsed.delete(Number(section.parent_section_id));
        renderOutline();
        syncUrl(state.report.id, id);
        setSectionMessage('', 'info');
        if (isNarrow()) { state.outlineMobileOpen = false; syncOutlineToggle(); }
        renderSectionPane();
        renderReviewPanel();
        updateAiButtons();
        notifyContextChange();
        // 数据依赖独立加载：先进入加载态，不阻塞正文版本与审核；回包按 dependenciesSeq + 当前章节校验
        loadDependencies(id);

        var res = await api('GET', '/api/ai/sections/' + id + '/versions');
        if (seq !== state.sectionSeq || state.selectedSectionId !== id) return;
        state.loadingVersions = false;
        if (!res.ok || !res.data.success) {
            var msg = errorMessage(res, '加载章节版本失败');
            state.versions = [];
            state.versionsError = msg;
            renderSectionPane();
            renderReviewPanel();
            setSectionMessage('正文加载失败：' + msg, 'error', { retry: function () { loadSection(id, { userInitiated: false }); } });
            notifyContextChange();
            return;
        }
        state.versionsError = '';
        var versions = Array.isArray(res.data.data) ? res.data.data.slice() : [];
        versions.sort(function (a, b) { return (Number(b.version_number) || 0) - (Number(a.version_number) || 0); });
        state.versions = versions;
        var meta = state.flat.get(id) || section;
        var current = null;
        if (meta.current_version_id !== undefined && meta.current_version_id !== null) {
            current = versions.filter(function (v) { return Number(v.id) === Number(meta.current_version_id); })[0] || null;
        }
        if (!current && versions.length) current = versions[0];
        var wantView = (opts.viewVersionId !== undefined && opts.viewVersionId !== null) ? Number(opts.viewVersionId) : null;
        var viewId = null;
        if (wantView && versions.some(function (v) { return Number(v.id) === wantView; })) viewId = wantView;
        else if (current) viewId = Number(current.id);
        state.viewVersionId = viewId;
        renderSectionPane();
        renderReviewPanel();
        notifyContextChange();
        updateAiButtons();
        if (opts.userInitiated && isNarrow()) {
            var pane = $('rwSectionPane');
            if (pane && typeof pane.scrollIntoView === 'function') {
                try { pane.scrollIntoView({ block: 'start' }); } catch (err) { /* 忽略 */ }
            }
        }
    }

    function currentVersionOf(section) {
        if (!section || !Array.isArray(state.versions) || !state.versions.length) return null;
        if (section.current_version_id !== undefined && section.current_version_id !== null) {
            var found = state.versions.filter(function (v) { return Number(v.id) === Number(section.current_version_id); })[0];
            if (found) return found;
        }
        return state.versions[0];
    }

    function isEditorDirty() {
        if (!state.editing) return false;
        var ta = $('rwEditContent');
        return !!ta && ta.value !== state.editing.originalContent;
    }

    function showEditError(text) {
        var box = $('rwEditError');
        var ta = $('rwEditContent');
        if (!box) return;
        if (!text) { box.hidden = true; box.textContent = ''; if (ta) ta.removeAttribute('aria-invalid'); return; }
        box.textContent = text;
        box.hidden = false;
        if (ta) ta.setAttribute('aria-invalid', 'true');
    }

    /* ---------- 正文阅读渲染（只读展示；不修改 state.versions / 数据库原始 Markdown） ---------- */
    var REPORT_SOURCE_MARK_RE = /【(?:已有事实|AI分析|外部资料|待确认)】/g;
    /* 括号内“已确认/已核实”标注只去标注、保留正文句子其余内容 */
    var REPORT_CONFIRMED_TAG_RE = /[（(【\[]\s*[^（）()【】\[\]]{0,20}(?:已确认|已核实)[^（）()【】\[\]]{0,20}\s*[）)】\]]/g;
    /* 标题与表格单元格例外：先剥离“（待确认/待核实/待补充/已确认）”标注，保留真实数值后再剔除残余过程词 */
    var REPORT_STATUS_TAG_RE = /[（(【\[]\s*[^（）()【】\[\]]{0,20}(?:待确认|待核实|待补充|已确认|已核实|未确认)[^（）()【】\[\]]{0,20}\s*[）)】\]]/g;
    var REPORT_PROCESS_TOKENS = [
        '待确认', '资料未提供', '未记载', '暂无法列示', '任务授权材料', '检索资料',
        '核验状态', '须由项目单位提供证明材料', '需由项目单位提供'
    ];
    /* “待建设单位确认/待项目单位明确/待主管部门核实”等未定事项表达 */
    var REPORT_PENDING_ACTION_RE = /待[^，。；、！？!?,\s]{0,12}(?:确认|核实|明确|补充|定稿)/;
    var REPORT_PENDING_HEADING_RE = /待确认事项(?:清单)?/;
    var REPORT_EMPTY_TEXT = '（本版本暂无可展示的正文内容）';

    function reportSplitSentences(text) {
        var value = String(text === undefined || text === null ? '' : text);
        var sentenceEnds = '。！？!?；;';
        var trailingMarks = '。！？!?；;”’"」』';
        var sentences = [];
        var buf = '';
        for (var i = 0; i < value.length; i++) {
            var ch = value.charAt(i);
            buf += ch;
            if (sentenceEnds.indexOf(ch) >= 0) {
                while (i + 1 < value.length && trailingMarks.indexOf(value.charAt(i + 1)) >= 0) {
                    i++;
                    buf += value.charAt(i);
                }
                sentences.push(buf);
                buf = '';
            }
        }
        if (buf) sentences.push(buf);
        return sentences;
    }

    function reportHasProcessText(text) {
        var value = String(text || '');
        for (var i = 0; i < REPORT_PROCESS_TOKENS.length; i++) {
            if (value.indexOf(REPORT_PROCESS_TOKENS[i]) >= 0) return true;
        }
        return REPORT_PENDING_ACTION_RE.test(value);
    }

    function cleanReportSentences(value) {
        var sentences = reportSplitSentences(value);
        var kept = [];
        for (var i = 0; i < sentences.length; i++) {
            if (!reportHasProcessText(sentences[i])) kept.push(sentences[i]);
        }
        return kept.join('').replace(/[ \t]{2,}/g, ' ').trim();
    }

    /* 正文/列表：含过程词的句子整句剔除（含“待确认”的句子不显示） */
    function cleanReportInlineText(text) {
        var value = String(text === undefined || text === null ? '' : text);
        value = value.replace(REPORT_SOURCE_MARK_RE, '');
        value = value.replace(REPORT_CONFIRMED_TAG_RE, '');
        return cleanReportSentences(value);
    }

    /* 标题/表格单元格：先去除状态标注（避免“10000 万元（待确认）”整格丢失），再剔除残余过程句 */
    function cleanReportTokenText(text) {
        var value = String(text === undefined || text === null ? '' : text);
        value = value.replace(REPORT_SOURCE_MARK_RE, '');
        value = value.replace(REPORT_STATUS_TAG_RE, '');
        return cleanReportSentences(value);
    }

    function normalizeReportHeading(value) {
        return String(value === undefined || value === null ? '' : value)
            .replace(/^[\s#*_`]+/, '')
            .replace(/[\s#*_`]+$/, '')
            .replace(/[\s\u3000]+/g, '')
            .replace(/[、.．:：]/g, '')
            .toLowerCase();
    }

    function isDuplicateSectionHeading(headingText, section) {
        var heading = normalizeReportHeading(headingText);
        if (!heading || !section) return false;
        var code = normalizeReportHeading(section.section_code || '');
        var title = normalizeReportHeading(section.section_title || '');
        if (!code && !title) return false;
        var combined = normalizeReportHeading((section.section_code || '') + '' + (section.section_title || ''));
        return heading === combined || (!!title && heading === title) || (!!code && heading === code);
    }

    function splitReportTableRow(line) {
        var text = String(line === undefined || line === null ? '' : line).trim();
        if (text.charAt(0) === '|') text = text.slice(1);
        if (text.charAt(text.length - 1) === '|') text = text.slice(0, -1);
        var cells = text.split('|');
        var out = [];
        for (var i = 0; i < cells.length; i++) out.push(cells[i].trim());
        return out;
    }

    function isReportTableSeparatorRow(cells) {
        if (!cells || !cells.length) return false;
        for (var i = 0; i < cells.length; i++) {
            if (!/^:?-{3,}:?$/.test(cells[i])) return false;
        }
        return true;
    }

    /* 阅读前清洗（与 Word 正文清理同口径，仅作用于展示文本，不改原始版本内容）：
     * 1) 剥离内部来源标记，保留正文；2) 去掉【来源引用】及其后引用条目块；
     * 3) 去掉“待确认事项/清单”整节；4) 去括号状态标注后按句剔除过程/占位话术；
     * 5) 跳过与当前章节编号/标题重复的 Markdown 标题。 */
    function cleanReportMarkdown(text, section) {
        var lines = String(text === undefined || text === null ? '' : text)
            .replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n').split('\n');
        var out = [];
        var skippingPending = false;
        var pendingLevel = 0;
        var skippingSource = false;
        for (var i = 0; i < lines.length; i++) {
            var trimmed = lines[i].trim();
            if (skippingSource) {
                if (!trimmed) { skippingSource = false; out.push(''); continue; }
                if (!/^#{1,6}\s+/.test(trimmed)) continue;
                skippingSource = false;
            }
            if (skippingPending) {
                var pendingHeading = /^(#{1,6})\s+/.exec(trimmed);
                if (!pendingHeading || pendingHeading[1].length > pendingLevel) continue;
                skippingPending = false;
            }
            var refIndex = trimmed.indexOf('【来源引用】');
            if (refIndex >= 0) {
                var beforeRef = trimmed.slice(0, refIndex).replace(/^#{1,6}\s*/, '').trim();
                skippingSource = true;
                if (!beforeRef) continue;
                trimmed = beforeRef;
            }
            if (!trimmed) {
                if (out.length && out[out.length - 1] !== '') out.push('');
                continue;
            }
            var headingMatch = /^(#{1,6})\s+(.*)$/.exec(trimmed);
            if (headingMatch && REPORT_PENDING_HEADING_RE.test(headingMatch[2])) {
                skippingPending = true;
                pendingLevel = headingMatch[1].length;
                continue;
            }
            if (!headingMatch && /^(?:\*\*)?\s*待确认事项(?:清单)?\s*(?:\*\*)?\s*[:：]?\s*$/.test(trimmed)) {
                skippingPending = true;
                pendingLevel = 7;  /* 普通行标题：跳到下一个 Markdown 标题或结尾 */
                continue;
            }
            if (headingMatch && isDuplicateSectionHeading(headingMatch[2], section)) continue;
            if (trimmed.charAt(0) === '|') {
                var cells = splitReportTableRow(trimmed);
                if (isReportTableSeparatorRow(cells)) {
                    out.push('| ' + cells.join(' | ') + ' |');
                    continue;
                }
                var cleanedCells = [];
                var anyCell = false;
                for (var c = 0; c < cells.length; c++) {
                    var cleanedCell = cleanReportTokenText(cells[c]);
                    cleanedCells.push(cleanedCell);
                    if (cleanedCell) anyCell = true;
                }
                if (!anyCell) continue;
                out.push('| ' + cleanedCells.join(' | ') + ' |');
                continue;
            }
            if (headingMatch) {
                var cleanedHeading = cleanReportTokenText(trimmed);
                if (!cleanedHeading || /^#{1,6}\s*$/.test(cleanedHeading)) continue;
                out.push(cleanedHeading);
                continue;
            }
            var cleaned = cleanReportInlineText(trimmed);
            if (!cleaned) continue;
            out.push(cleaned);
        }
        return out.join('\n');
    }

    /* 行内加粗/斜体：只用 DOM 文本节点与 strong/em 构建；不解析下划线斜体，避免误伤蛇形标识符 */
    function appendReportInline(parent, text) {
        var value = String(text === undefined || text === null ? '' : text);
        var patterns = [
            { re: /\*\*([^*]+?)\*\*/, tag: 'strong' },
            { re: /__([^_]+?)__/, tag: 'strong' },
            { re: /\*([^*\n]+?)\*/, tag: 'em' }
        ];
        var pos = 0;
        while (pos < value.length) {
            var best = null;
            for (var i = 0; i < patterns.length; i++) {
                var matcher = new RegExp(patterns[i].re.source, 'g');
                matcher.lastIndex = pos;
                var found = matcher.exec(value);
                if (found && (!best || found.index < best.index)) {
                    best = { index: found.index, length: found[0].length, inner: found[1], tag: patterns[i].tag };
                }
            }
            if (!best) break;
            if (best.index > pos) parent.appendChild(document.createTextNode(value.slice(pos, best.index)));
            var el = document.createElement(best.tag);
            appendReportInline(el, best.inner);
            parent.appendChild(el);
            pos = best.index + best.length;
        }
        if (pos < value.length) parent.appendChild(document.createTextNode(value.slice(pos)));
    }

    function appendReportTable(host, rowLines) {
        var rows = [];
        var width = 0;
        for (var r = 0; r < rowLines.length; r++) {
            var cells = splitReportTableRow(rowLines[r]);
            rows.push(cells);
            if (cells.length > width) width = cells.length;
        }
        if (rows.length < 2 || width < 1 || !isReportTableSeparatorRow(rows[1])) {
            /* 非法表格语法退化为普通段落，不丢失内容（与 Word 生成一致） */
            for (var f = 0; f < rowLines.length; f++) {
                var fallback = make('p', 'rw-md-p');
                appendReportInline(fallback, rowLines[f]);
                host.appendChild(fallback);
            }
            return;
        }
        var wrap = make('div', 'rw-md-table-wrap');
        var table = make('table', 'rw-md-table');
        var thead = document.createElement('thead');
        var headRow = document.createElement('tr');
        for (var hc = 0; hc < width; hc++) {
            var th = make('th', '');
            th.setAttribute('scope', 'col');
            appendReportInline(th, rows[0][hc] || '');
            headRow.appendChild(th);
        }
        thead.appendChild(headRow);
        table.appendChild(thead);
        var tbody = document.createElement('tbody');
        for (var br = 2; br < rows.length; br++) {
            var tr = document.createElement('tr');
            for (var bc = 0; bc < width; bc++) {
                var td = make('td', '');
                appendReportInline(td, rows[br][bc] || '');
                tr.appendChild(td);
            }
            tbody.appendChild(tr);
        }
        table.appendChild(tbody);
        wrap.appendChild(table);
        host.appendChild(wrap);
    }

    function renderReportMarkdown(host, markdown) {
        if (!host) return 0;
        var lines = String(markdown === undefined || markdown === null ? '' : markdown).split('\n');
        var index = 0;
        var listNode = null;
        var listType = '';
        var appended = 0;
        function closeList() { listNode = null; listType = ''; }
        while (index < lines.length) {
            var trimmed = lines[index].trim();
            if (!trimmed) { closeList(); index++; continue; }
            if (trimmed.charAt(0) === '|') {
                closeList();
                var block = [];
                while (index < lines.length && lines[index].trim().charAt(0) === '|') {
                    block.push(lines[index].trim());
                    index++;
                }
                appendReportTable(host, block);
                appended++;
                continue;
            }
            var heading = /^(#{1,6})\s+(.*)$/.exec(trimmed);
            if (heading) {
                closeList();
                var headingText = heading[2].replace(/\s+#+\s*$/, '').trim();
                var depth = Math.min(heading[1].length, 4);
                var tag = 'h' + Math.min(heading[1].length + 2, 6);
                var headingNode = make(tag, 'rw-md-heading rw-md-h' + depth);
                appendReportInline(headingNode, headingText);
                host.appendChild(headingNode);
                appended++;
                index++;
                continue;
            }
            if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
                closeList();
                host.appendChild(make('hr', 'rw-md-hr'));
                appended++;
                index++;
                continue;
            }
            if (trimmed.charAt(0) === '>') {
                closeList();
                var quote = make('blockquote', 'rw-md-quote');
                while (index < lines.length && lines[index].trim().charAt(0) === '>') {
                    var quoteLine = make('p', 'rw-md-quote-p');
                    appendReportInline(quoteLine, lines[index].trim().replace(/^>\s?/, ''));
                    quote.appendChild(quoteLine);
                    index++;
                }
                host.appendChild(quote);
                appended++;
                continue;
            }
            var unordered = /^[-*+]\s+(.+)$/.exec(trimmed);
            if (unordered) {
                if (listType !== 'ul') {
                    listNode = make('ul', 'rw-md-list');
                    host.appendChild(listNode);
                    listType = 'ul';
                }
                var ulItem = make('li', '');
                appendReportInline(ulItem, unordered[1]);
                listNode.appendChild(ulItem);
                appended++;
                index++;
                continue;
            }
            var ordered = /^(\d+)[.)]\s+(.+)$/.exec(trimmed) || /^(\d+)、\s*(.+)$/.exec(trimmed);
            if (ordered) {
                if (listType !== 'ol') {
                    listNode = make('ol', 'rw-md-list rw-md-ol');
                    var start = Number(ordered[1]);
                    if (start && start !== 1) listNode.setAttribute('start', String(start));
                    host.appendChild(listNode);
                    listType = 'ol';
                }
                var olItem = make('li', '');
                appendReportInline(olItem, ordered[2]);
                listNode.appendChild(olItem);
                appended++;
                index++;
                continue;
            }
            closeList();
            var para = make('p', 'rw-md-p');
            appendReportInline(para, trimmed);
            host.appendChild(para);
            appended++;
            index++;
        }
        return appended;
    }

    function renderReportContent(host, content, section) {
        if (!host) return;
        clear(host);
        var cleaned = cleanReportMarkdown(content, section);
        var appended = renderReportMarkdown(host, cleaned);
        if (!appended) host.appendChild(make('p', 'rw-content-empty', REPORT_EMPTY_TEXT));
    }

    function renderSectionPane() {
        var empty = $('rwSectionEmpty');
        var pane = $('rwSectionPane');
        if (!empty || !pane) return;
        var section = state.selectedSectionId ? state.flat.get(Number(state.selectedSectionId)) : null;
        if (!section) {
            empty.hidden = false;
            pane.hidden = true;
            return;
        }
        empty.hidden = true;
        pane.hidden = false;

        var report = state.report || {};
        var crumb = $('rwSectionCrumb');
        if (crumb) crumb.textContent = report.report_name ? ('《' + report.report_name + '》') : '';
        var title = $('rwSectionTitle');
        if (title) title.textContent = ((section.section_code || '') + ' ' + (section.section_title || '')).trim() || '未命名章节';
        setBadge($('rwSectionStatus'), section.section_status || '—', SECTION_TONES[section.section_status] || 'neutral');

        var editing = !!(state.editing && Number(state.editing.sectionId) === Number(section.id));
        var editBtn = $('rwEditBtn');
        var sendBtn = $('rwSendBtn');
        var lockedHint = $('rwLockedHint');
        var sendable = SECTION_SENDABLE.indexOf(section.section_status) >= 0;
        if (editBtn) {
            var showEdit = canEdit && section.section_status !== '已锁定' && !editing;
            editBtn.hidden = !showEdit;
            editBtn.disabled = !showEdit || state.loadingVersions || !!state.saving || !!state.sending;
            if (showEdit && (state.loadingVersions || state.saving || state.sending)) editBtn.title = state.loadingVersions ? '正在加载版本信息…' : '正在处理，请稍候…';
            else if (showEdit) editBtn.removeAttribute('title');
        }
        if (sendBtn) {
            var showSend = canEdit && sendable && !editing;
            sendBtn.hidden = !showSend;
            sendBtn.disabled = !showSend || state.loadingVersions || !!state.sending || !!state.saving;
            sendBtn.textContent = (section.section_status === '退回修改' || section.section_status === '待资料') ? '重新送审' : '送审';
            if (showSend && state.loadingVersions) sendBtn.title = '正在加载版本信息…';
            else if (showSend) sendBtn.removeAttribute('title');
        }
        if (lockedHint) lockedHint.hidden = section.section_status !== '已锁定';

        var editForm = $('rwEditForm');
        var versionBar = $('rwVersionBar');
        var reader = $('rwReader');
        var noVersion = $('rwNoVersion');
        var content = $('rwContent');
        if (editing) {
            if (editForm) editForm.hidden = false;
            if (versionBar) versionBar.hidden = true;
            if (reader) reader.hidden = true;
            if (noVersion) noVersion.hidden = true;
            return;
        }
        if (editForm) editForm.hidden = true;
        if (state.loadingVersions) {
            if (versionBar) versionBar.hidden = true;
            if (noVersion) noVersion.hidden = true;
            if (reader) { reader.hidden = false; reader.setAttribute('aria-busy', 'true'); }
            if (content) {
                content.className = 'rw-content rw-content-empty';
                content.textContent = '正在加载正文…';
            }
            return;
        }
        if (reader) reader.removeAttribute('aria-busy');
        if (state.versionsError) {
            if (versionBar) versionBar.hidden = true;
            if (reader) reader.hidden = true;
            if (noVersion) noVersion.hidden = true;
            return;
        }
        if (!state.versions.length) {
            if (versionBar) versionBar.hidden = true;
            if (reader) reader.hidden = true;
            if (noVersion) noVersion.hidden = false;
            var hint = $('rwNoVersionHint');
            if (hint) hint.textContent = canEdit
                ? '可点击上方「编辑」手工撰写，或使用右侧「AI 助手」起草本章；保存后会生成 V1。'
                : '等待项目负责人编制，或使用 AI 助手起草本章。';
            return;
        }

        var select = $('rwVersionSelect');
        if (select) {
            clear(select);
            state.versions.forEach(function (v) {
                var isCurrent = section.current_version_id !== undefined && section.current_version_id !== null && Number(v.id) === Number(section.current_version_id);
                var opt = make('option', '', 'V' + v.version_number + ' · ' + (v.review_status || '未审核') + (isCurrent ? '（当前版本）' : ''));
                opt.value = String(v.id);
                select.appendChild(opt);
            });
        }
        var current = currentVersionOf(section);
        var viewVersion = state.versions.filter(function (v) { return Number(v.id) === Number(state.viewVersionId); })[0] || null;
        if (!viewVersion) {
            viewVersion = current || state.versions[0];
            state.viewVersionId = viewVersion ? Number(viewVersion.id) : null;
        }
        if (select && state.viewVersionId !== null) select.value = String(state.viewVersionId);
        var isCurrentView = !!viewVersion && section.current_version_id !== undefined && section.current_version_id !== null && Number(viewVersion.id) === Number(section.current_version_id);
        if (versionBar) versionBar.hidden = false;
        setBadge($('rwVersionFlag'), isCurrentView ? '当前版本' : '历史版本 · 只读', isCurrentView ? 'primary' : 'warn');
        var metaParts = [];
        if (viewVersion) {
            metaParts.push('审核状态：' + (viewVersion.review_status || '未审核'));
            if (viewVersion.created_at) metaParts.push('创建于 ' + fmtTime(viewVersion.created_at));
            if (viewVersion.change_summary) metaParts.push('修改说明：' + viewVersion.change_summary);
            if (viewVersion.generated_by_task_id) metaParts.push('由 AI 起草任务写入');
        }
        if (!isCurrentView && current) metaParts.push('正在查看历史版本；点击「编辑」会以当前版本 V' + current.version_number + ' 为基础保存为新版本。');
        var metaEl = $('rwVersionMeta');
        if (metaEl) metaEl.textContent = metaParts.join(' · ');
        if (noVersion) noVersion.hidden = true;
        if (reader) reader.hidden = false;
        if (content) {
            if (viewVersion && viewVersion.content) {
                content.className = 'rw-content rw-prose';
                renderReportContent(content, viewVersion.content, section);
            } else {
                content.className = 'rw-content rw-content-empty';
                content.textContent = '（本版本暂无正文内容）';
            }
        }
    }

    function beginEdit() {
        if (!canEdit) return;
        var section = state.flat.get(Number(state.selectedSectionId));
        if (!section) return;
        if (section.section_status === '已锁定') { setSectionMessage('已锁定章节不可编辑。', 'warn'); return; }
        if (state.loadingVersions || state.saving || state.sending) return;
        var base = null;
        if (section.current_version_id !== undefined && section.current_version_id !== null) {
            base = state.versions.filter(function (v) { return Number(v.id) === Number(section.current_version_id); })[0] || null;
        }
        if (!base && state.versions.length) base = state.versions[0];
        state.editing = {
            sectionId: Number(section.id),
            baseVersionId: base ? Number(base.id) : null,
            originalContent: base ? (base.content || '') : ''
        };
        var ta = $('rwEditContent');
        var summary = $('rwEditSummary');
        if (ta) ta.value = state.editing.originalContent;
        if (summary) summary.value = '';
        showEditError('');
        renderSectionPane();
        if (ta) {
            focusQuietly(ta);
            try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (err) { /* 忽略 */ }
        }
    }

    function cancelEdit() {
        if (!state.editing) return;
        state.editing = null;
        showEditError('');
        renderSectionPane();
        renderReviewPanel();
        focusQuietly($('rwEditBtn'));
    }

    async function saveEdit() {
        if (!state.editing || state.saving || !canEdit) return;
        var sectionId = Number(state.editing.sectionId);
        var section = state.flat.get(sectionId);
        if (!section) return;
        var ta = $('rwEditContent');
        var content = ta ? ta.value : '';
        if (!content.trim()) {
            showEditError('正文内容不能为空。');
            focusQuietly(ta);
            return;
        }
        var summaryEl = $('rwEditSummary');
        var summary = summaryEl ? summaryEl.value.trim() : '';
        var payload = { content: content, content_format: 'markdown' };
        // 来源引用沿用当前版本；没有当前版本时交给后端沿用上一版
        var currentVersion = null;
        if (section.current_version_id !== undefined && section.current_version_id !== null) {
            currentVersion = state.versions.filter(function (v) { return Number(v.id) === Number(section.current_version_id); })[0] || null;
        }
        if (currentVersion) payload.source_reference = Array.isArray(currentVersion.source_reference) ? currentVersion.source_reference : [];
        if (summary) payload.change_summary = summary;
        var saveBtn = $('rwSaveBtn');
        await withBusy(saveBtn, async function () {
            state.saving = true;
            try {
                setSectionMessage('', 'info');
                var res = await api('POST', '/api/ai/sections/' + sectionId + '/versions', payload);
                if (!res.ok || !res.data.success) {
                    var msg = errorMessage(res, '保存失败');
                    showEditError(msg);
                    toast(msg, 'error');
                    return;
                }
                var version = res.data.data || {};
                var label = version.version_number !== undefined && version.version_number !== null ? ('V' + version.version_number) : '新版本';
                state.editing = null;
                showEditError('');
                toast('已保存为 ' + label + '。', 'success');
                var ok = await refreshReportData({ selectSectionId: sectionId, viewVersionId: version.id });
                if (ok) setSectionMessage('已保存为 ' + label + '，来源引用沿用当前版本。', 'success');
            } finally {
                state.saving = false;
            }
        }, function () {
            renderSectionPane();
            updateAiButtons();
        });
    }

    async function sendForReview() {
        if (!canEdit || !state.report || state.sending || state.saving) return;
        var section = state.flat.get(Number(state.selectedSectionId));
        if (!section) return;
        var status = section.section_status;
        if (SECTION_SENDABLE.indexOf(status) < 0) {
            setSectionMessage('当前章节状态为「' + status + '」，暂不能送审。', 'warn');
            return;
        }
        var btn = $('rwSendBtn');
        await withBusy(btn, async function () {
            state.sending = true;
            try {
                setSectionMessage('', 'info');
                var sid = Number(section.id);
                if (status === '退回修改' || status === '待资料') {
                    var first = await api('POST', '/api/ai/sections/' + sid + '/status', { section_status: '编制中' });
                    if (!first.ok || !first.data.success) {
                        var firstMsg = errorMessage(first, '送审失败');
                        setSectionMessage(firstMsg, 'error');
                        toast(firstMsg, 'error');
                        return;
                    }
                    var second = await api('POST', '/api/ai/sections/' + sid + '/status', { section_status: '待人工审核' });
                    if (!second.ok || !second.data.success) {
                        var secondMsg = errorMessage(second, '送审失败');
                        toast(secondMsg, 'error');
                        var okPartial = await refreshReportData({ selectSectionId: sid });
                        if (okPartial) setSectionMessage('章节已转为「编制中」，但送审未成功：' + secondMsg, 'error');
                        return;
                    }
                } else {
                    var res = await api('POST', '/api/ai/sections/' + sid + '/status', { section_status: '待人工审核' });
                    if (!res.ok || !res.data.success) {
                        var msg = errorMessage(res, '送审失败');
                        setSectionMessage(msg, 'error');
                        toast(msg, 'error');
                        return;
                    }
                }
                toast('章节已送审，等待审核。', 'success');
                var ok = await refreshReportData({ selectSectionId: sid });
                if (ok) setSectionMessage('章节已送审，状态：待人工审核。管理员或项目创建者可在右侧「审核」中处理。', 'success');
            } finally {
                state.sending = false;
            }
        }, function () {
            renderSectionPane();
        });
    }

    /* ---------- 章节合并（局部更新，不丢失编辑区） ---------- */
    function mergeSection(section) {
        if (!section || section.id === undefined || section.id === null) return;
        var existing = state.flat.get(Number(section.id));
        if (!existing) return;
        Object.keys(section).forEach(function (key) {
            if (key === 'children') return;
            existing[key] = section[key];
        });
    }

    /* ---------- 右栏页签 ---------- */
    var TABS = [
        { name: 'review', tab: 'rwTabReview', panel: 'rwPanelReview' },
        { name: 'ai', tab: 'rwTabAi', panel: 'rwPanelAi' },
        { name: 'versions', tab: 'rwTabVersions', panel: 'rwPanelVersions' },
        { name: 'output', tab: 'rwTabOutput', panel: 'rwPanelOutput' }
    ];

    /* ---------- 对外上下文钩子（供 report_workspace_assistant.js 等扩展脚本使用） ---------- */
    function currentContext() {
        var section = (state.report && state.selectedSectionId !== null && state.selectedSectionId !== undefined)
            ? state.flat.get(Number(state.selectedSectionId)) : null;
        return {
            projectId: projectId,
            reportId: state.report ? Number(state.report.id) : null,
            reportName: state.report ? (state.report.report_name || '') : '',
            sectionId: state.selectedSectionId !== null && state.selectedSectionId !== undefined ? Number(state.selectedSectionId) : null,
            sectionCode: section ? (section.section_code || '') : '',
            sectionTitle: section ? (section.section_title || '') : '',
            sectionStatus: section ? (section.section_status || '') : '',
            currentVersionId: (section && section.current_version_id !== undefined && section.current_version_id !== null)
                ? Number(section.current_version_id) : null,
            canEdit: !!canEdit,
            activeTab: state.activeTab
        };
    }

    function notifyContextChange() {
        try {
            window.dispatchEvent(new CustomEvent('rw-context-change', { detail: currentContext() }));
        } catch (err) { /* 忽略：不影响主流程 */ }
    }

    window.__rwGetContext = currentContext;
    window.__rwRefreshReport = function (opts) { return refreshReportData(opts || {}); };
    window.__rwRefreshRecentTasks = loadRecentTasks;

    function setActiveTab(name, focusTab) {
        if (!TABS.some(function (t) { return t.name === name; })) name = 'review';
        state.activeTab = name;
        TABS.forEach(function (item) {
            var tab = $(item.tab);
            var panel = $(item.panel);
            var selected = item.name === name;
            if (tab) {
                tab.classList.toggle('is-active', selected);
                tab.setAttribute('aria-selected', selected ? 'true' : 'false');
                tab.tabIndex = selected ? 0 : -1;
                if (selected && focusTab) focusQuietly(tab);
            }
            if (panel) panel.hidden = !selected;
        });
        if (name === 'output') ensureOutputLoaded();
        try {
            window.dispatchEvent(new CustomEvent('rw-tab-change', { detail: { name: name } }));
        } catch (err) { /* 忽略：不影响主流程 */ }
    }

    function ensureOutputLoaded() {
        if (!state.report) return;
        if (state.deliverables === null && !state.deliverablesLoading) loadDeliverables(state.report.id);
        if (state.followups === null && !state.followupsLoading) loadFollowups(state.report.id);
    }

    function onTabKeydown(event) {
        var key = event.key;
        if (['ArrowRight', 'ArrowLeft', 'ArrowDown', 'ArrowUp', 'Home', 'End'].indexOf(key) < 0) return;
        var order = TABS.map(function (t) { return t.name; });
        var idx = order.indexOf(state.activeTab);
        if (idx < 0) idx = 0;
        if (key === 'ArrowRight' || key === 'ArrowDown') idx = (idx + 1) % order.length;
        else if (key === 'ArrowLeft' || key === 'ArrowUp') idx = (idx - 1 + order.length) % order.length;
        else if (key === 'Home') idx = 0;
        else if (key === 'End') idx = order.length - 1;
        event.preventDefault();
        setActiveTab(order[idx], true);
    }

    /* ---------- 审核面板 ---------- */
    function noteBox(text) { return make('p', 'rw-note', text); }

    function renderReviewPanel() {
        var body = $('rwReviewBody');
        if (!body) return;
        clear(body);
        if (!state.report) {
            body.appendChild(make('p', 'rw-empty-note', '请先选择或创建报告。'));
            return;
        }
        var section = state.selectedSectionId ? state.flat.get(Number(state.selectedSectionId)) : null;
        if (!section) {
            body.appendChild(make('p', 'rw-empty-note', '请选择左侧章节后查看审核信息。'));
            return;
        }
        if (state.loadingVersions) {
            body.appendChild(make('p', 'rw-empty-note', '正在加载版本信息…'));
            return;
        }

        var dl = make('dl', 'rw-meta-list');
        function addMeta(label, value) {
            var row = make('div', 'rw-meta-row');
            row.appendChild(make('dt', '', label));
            row.appendChild(make('dd', '', value));
            dl.appendChild(row);
        }
        addMeta('章节', ((section.section_code || '') + ' ' + (section.section_title || '')).trim() || '未命名章节');
        addMeta('章节状态', section.section_status || '—');
        var current = currentVersionOf(section);
        if (current) addMeta('当前版本', 'V' + current.version_number + ' · ' + (current.review_status || '未审核'));
        else addMeta('当前版本', state.versionsError ? '加载失败' : '暂无正文版本');
        if (state.viewVersionId !== null && current && Number(state.viewVersionId) !== Number(current.id)) {
            var viewing = state.versions.filter(function (v) { return Number(v.id) === Number(state.viewVersionId); })[0];
            if (viewing) addMeta('正在查看', 'V' + viewing.version_number + '（历史版本）');
        }
        body.appendChild(dl);

        if (state.versionsError) {
            body.appendChild(noteBox('版本信息加载失败，请重试。'));
            body.appendChild(button('重新加载版本', 'rw-btn rw-btn-outline rw-btn-sm', function () {
                loadSection(Number(section.id), { userInitiated: false });
            }));
            return;
        }

        if (!canReview) {
            body.appendChild(noteBox('仅管理员或项目创建者可审核。你当前可以查看正文与审核状态。'));
            return;
        }

        if (!state.versions.length) {
            body.appendChild(noteBox('本章节还没有正文版本，暂无可审核的内容。请先完成起草并送审。'));
            return;
        }
        if (section.current_version_id === undefined || section.current_version_id === null || !current || Number(current.id) !== Number(section.current_version_id)) {
            body.appendChild(noteBox('当前章节没有标记可审核的当前版本，请刷新后重试。'));
            return;
        }
        if (SECTION_REVIEWABLE.indexOf(section.section_status) < 0) {
            var text;
            if (section.section_status === '已锁定') text = '当前章节已锁定，为最终状态，不可再审核。';
            else if (section.section_status === '退回修改' || section.section_status === '待资料') text = '当前章节状态为「' + section.section_status + '」，需编制人修改并重新送审后再审核。';
            else text = '当前章节状态为「' + section.section_status + '」，尚未进入待审核环节。章节送审后，可在此审核当前版本。';
            body.appendChild(noteBox(text));
            return;
        }

        if (section.section_status === '已审核') {
            body.appendChild(noteBox('该章节已审核通过。如需调整结论，可重新审核当前版本，新的审核记录会保留历史。'));
        } else if (section.section_status === 'AI审查中') {
            body.appendChild(noteBox('该章节正在 AI 审查中，你可以直接给出人工审核结论。'));
        }
        body.appendChild(make('p', 'rw-small rw-muted', '正在审核：V' + current.version_number + '（' + (current.review_status || '未审核') + '）。审核结论会同步更新章节状态，并保留审核记录。'));

        var form = make('form', 'rw-form rw-review-form');
        form.noValidate = true;
        form.id = 'rwReviewForm';
        var fs = make('fieldset', 'rw-radio-group');
        fs.appendChild(make('legend', '', '审核结论'));
        ['通过', '退回修改', '需要补充资料'].forEach(function (result) {
            var label = make('label', 'rw-radio');
            var input = make('input');
            input.type = 'radio';
            input.name = 'review_result';
            input.value = result;
            label.appendChild(input);
            var span = make('span', 'rw-radio-text');
            span.appendChild(make('strong', '', result));
            span.appendChild(make('small', '', REVIEW_DESC[result]));
            label.appendChild(span);
            fs.appendChild(label);
        });
        form.appendChild(fs);

        var field = make('div', 'rw-field');
        var lab = make('label', 'rw-label', '审核备注');
        lab.htmlFor = 'rwReviewComment';
        field.appendChild(lab);
        var ta = make('textarea', 'rw-textarea rw-textarea-note');
        ta.id = 'rwReviewComment';
        ta.rows = 3;
        ta.maxLength = 1000;
        ta.setAttribute('placeholder', '选择退回修改或需要补充资料时，请写明原因或需要补充的资料。');
        ta.setAttribute('aria-describedby', 'rwReviewHint rwReviewError');
        field.appendChild(ta);
        var hint = make('p', 'rw-muted rw-small', '退回修改或需要补充资料时必填；通过时可选填。');
        hint.id = 'rwReviewHint';
        field.appendChild(hint);
        form.appendChild(field);

        var err = make('p', 'rw-inline-error', '');
        err.id = 'rwReviewError';
        err.setAttribute('role', 'alert');
        err.hidden = true;
        form.appendChild(err);

        var actions = make('div', 'rw-form-actions');
        var submit = button('提交审核结果', 'rw-btn rw-btn-primary', null);
        submit.type = 'submit';
        actions.appendChild(submit);
        form.appendChild(actions);

        form.addEventListener('input', function () {
            err.hidden = true;
            err.textContent = '';
            Array.prototype.forEach.call(form.querySelectorAll('[aria-invalid="true"]'), function (node) { node.removeAttribute('aria-invalid'); });
        });
        form.addEventListener('submit', function (event) {
            event.preventDefault();
            submitReview(Number(section.id), Number(current.id), form, err);
        });
        body.appendChild(form);
    }

    function showReviewError(errEl, message, focusEl) {
        if (errEl) { errEl.textContent = message; errEl.hidden = false; }
        if (focusEl) { try { focusEl.setAttribute('aria-invalid', 'true'); } catch (e) { /* 忽略 */ } focusQuietly(focusEl); }
    }

    async function submitReview(sectionId, versionId, form, errEl) {
        if (!canReview || state.savingReview || !form) return;
        var checked = form.querySelector('input[name="review_result"]:checked');
        var commentEl = form.querySelector('#rwReviewComment');
        if (!checked) {
            showReviewError(errEl, '请选择审核结果。', form.querySelector('input[name="review_result"]'));
            return;
        }
        var result = checked.value;
        var comment = commentEl ? (commentEl.value || '').trim() : '';
        if (result !== '通过' && !comment) {
            showReviewError(errEl, '请填写审核备注，说明需要修改或补充的内容。', commentEl);
            return;
        }
        if (result === '退回修改') {
            var okBack = await ui.confirm({
                title: '确认退回修改？',
                message: '章节状态将变为「退回修改」，编制人可修改正文后重新送审。审核记录会保留。',
                confirmText: '退回修改',
                cancelText: '取消',
                danger: true
            });
            if (!okBack) return;
        } else if (result === '需要补充资料') {
            var okMore = await ui.confirm({
                title: '确认需要补充资料？',
                message: '章节状态将变为「待资料」，补充资料后可重新编制并送审。审核记录会保留。',
                confirmText: '标记为待补充资料',
                cancelText: '取消'
            });
            if (!okMore) return;
        }
        var submitBtn = form.querySelector('button[type="submit"]');
        await withBusy(submitBtn, async function () {
            state.savingReview = true;
            try {
                var res = await api('POST', '/api/ai/sections/' + sectionId + '/versions/' + versionId + '/review', {
                    review_result: result,
                    review_comment: comment
                });
                if (!res.ok || !res.data.success) {
                    var msg = errorMessage(res, '提交审核失败');
                    showReviewError(errEl, msg, commentEl);
                    toast(msg, 'error');
                    return;
                }
                var updatedSection = res.data.data && res.data.data.section ? res.data.data.section : null;
                var doneMsg = result === '通过'
                    ? '审核已通过，章节标记为「已审核」。'
                    : (result === '退回修改' ? '已退回修改，章节状态更新为「退回修改」。' : '已标记为需要补充资料，章节状态更新为「待资料」。');
                toast(doneMsg, 'success');
                if (isEditorDirty()) {
                    if (updatedSection) mergeSection(updatedSection);
                    state.versions.forEach(function (v) { if (Number(v.id) === Number(versionId)) v.review_status = result; });
                    renderOutline();
                    renderSectionPane();
                    renderReviewPanel();
                    setSectionMessage(doneMsg + ' 当前编辑区有未保存的修改，保存时会生成新版本，请留意重新送审。', 'warn');
                    return;
                }
                var ok = await refreshReportData({ selectSectionId: sectionId });
                if (ok) setSectionMessage(doneMsg, 'success');
            } finally {
                state.savingReview = false;
            }
        }, function () { renderSectionPane(); });
    }

    /* ---------- 数据依赖与影响（F4 C9-1） ---------- */
    /* 仅管理员或项目创建者可确认处理结果；其它可读用户只读查看。后端仍是最终权限边界。 */
    function canResolveDependencies() {
        return cfg.role === 'admin' || cfg.isOwner === true;
    }

    function depDataTypeLabel(type) {
        if (type === undefined || type === null || type === '') return '未知类型';
        if (Object.prototype.hasOwnProperty.call(DATA_TYPE_LABELS, type)) return DATA_TYPE_LABELS[type];
        return String(type);
    }

    function depRelationLabel(type) {
        if (type === undefined || type === null || type === '') return '—';
        if (Object.prototype.hasOwnProperty.call(DEPENDENCY_TYPE_LABELS, type)) return DEPENDENCY_TYPE_LABELS[type];
        return String(type);
    }

    function depStatusTone(status) {
        if (Object.prototype.hasOwnProperty.call(DEPENDENCY_STATUS_TONES, status)) return DEPENDENCY_STATUS_TONES[status];
        return 'neutral';
    }

    function depStatusLabel(status) {
        if (status === undefined || status === null || status === '') return '未知状态';
        return String(status);
    }

    function countPendingDependencies(rows) {
        var pending = 0;
        (Array.isArray(rows) ? rows : []).forEach(function (dep) {
            if (dep && dep.impact_status === '可能受影响') pending += 1;
        });
        return pending;
    }

    function setDependencySummary(text) {
        var node = $('rwDepSummary');
        if (node) node.textContent = text || '';
    }

    function updateDependencySummary() {
        if (!state.report || !state.selectedSectionId) { setDependencySummary(''); return; }
        if (state.dependenciesLoading) { setDependencySummary('正在加载数据依赖…'); return; }
        if (state.dependenciesError) { setDependencySummary('未能加载本章节的数据依赖。'); return; }
        var rows = Array.isArray(state.dependencies) ? state.dependencies : [];
        setDependencySummary('共 ' + rows.length + ' 项数据依赖，未处理 ' + countPendingDependencies(rows) + ' 项（状态为「可能受影响」）。');
    }

    function setDependencyMessage(text, tone) {
        var box = $('rwDepMsg');
        if (!box) return;
        clear(box);
        if (!text) { box.hidden = true; box.removeAttribute('data-tone'); return; }
        box.hidden = false;
        box.setAttribute('data-tone', tone || 'info');
        box.appendChild(document.createTextNode(text));
    }

    async function loadDependencies(sectionId) {
        sectionId = Number(sectionId);
        var seq = ++state.dependenciesSeq;
        if (!sectionId || !state.report || state.selectedSectionId !== sectionId) return;
        state.dependenciesSectionId = sectionId;
        state.dependencies = [];
        state.dependenciesLoading = true;
        state.dependenciesError = '';
        setDependencyMessage('', 'info');
        renderDependenciesPanel();
        var res = await api('GET', '/api/ai/sections/' + sectionId + '/dependencies');
        // 请求序号 + 当前章节 + 回包章节三重校验：切章/切报告/清空后的过期响应一律忽略
        if (seq !== state.dependenciesSeq || !state.report || state.selectedSectionId !== sectionId || state.dependenciesSectionId !== sectionId) return;
        state.dependenciesLoading = false;
        if (!res || !res.ok || !res.data || !res.data.success) {
            state.dependencies = [];
            state.dependenciesError = errorMessage(res, '加载章节数据依赖失败');
            renderDependenciesPanel();
            return;
        }
        var rows = Array.isArray(res.data.data) ? res.data.data : null;
        if (!rows) {
            state.dependencies = [];
            state.dependenciesError = '依赖列表格式异常，请重试。';
            renderDependenciesPanel();
            return;
        }
        state.dependencies = rows.filter(function (row) { return row && typeof row === 'object'; });
        state.dependenciesError = '';
        renderDependenciesPanel();
    }

    function renderDependenciesPanel() {
        var panel = $('rwDependenciesPanel');
        var host = $('rwDependencies');
        if (!panel || !host) return;
        var section = state.report && state.selectedSectionId ? state.flat.get(Number(state.selectedSectionId)) : null;
        if (!section) {
            panel.hidden = true;
            host.setAttribute('aria-busy', 'false');
            clear(host);
            setDependencySummary('');
            setDependencyMessage('', 'info');
            return;
        }
        panel.hidden = false;
        clear(host);
        host.setAttribute('aria-busy', state.dependenciesLoading ? 'true' : 'false');
        if (state.dependenciesLoading) {
            updateDependencySummary();
            host.appendChild(make('p', 'rw-empty-note rw-dep-loading', '正在加载本章节的数据依赖…'));
            return;
        }
        if (state.dependenciesError) {
            updateDependencySummary();
            var errWrap = make('div', 'rw-dep-load-error');
            errWrap.setAttribute('role', 'alert');
            errWrap.appendChild(make('p', 'rw-dep-load-error-text', '数据依赖加载失败：' + state.dependenciesError));
            errWrap.appendChild(button('重试', 'rw-btn rw-btn-outline rw-btn-sm rw-dep-retry', function () {
                var sid = state.selectedSectionId !== null && state.selectedSectionId !== undefined ? Number(state.selectedSectionId) : null;
                if (sid && state.report) loadDependencies(sid);
            }));
            host.appendChild(errWrap);
            return;
        }
        updateDependencySummary();
        var rows = Array.isArray(state.dependencies) ? state.dependencies : [];
        if (!canResolveDependencies()) {
            host.appendChild(make('p', 'rw-note rw-dep-readonly-note', '仅管理员或项目创建者可确认影响处理结果。'));
        }
        if (!rows.length) {
            host.appendChild(make('p', 'rw-empty-note rw-dep-empty', '本章节尚未登记数据依赖。'));
            return;
        }
        var list = make('ul', 'rw-dep-items');
        list.setAttribute('aria-label', '本章节的数据依赖');
        rows.forEach(function (dep, index) {
            list.appendChild(buildDependencyItem(dep, index));
        });
        host.appendChild(list);
    }

    function buildDependencyItem(dep, index) {
        dep = dep && typeof dep === 'object' ? dep : {};
        var sectionId = state.selectedSectionId !== null && state.selectedSectionId !== undefined ? Number(state.selectedSectionId) : null;
        var item = make('li', 'rw-dep-item');
        if (dep.id !== undefined && dep.id !== null) item.setAttribute('data-dep-id', String(dep.id));
        var head = make('div', 'rw-dep-item-head');
        var objectText = depDataTypeLabel(dep.data_type);
        if (dep.data_ref_id !== undefined && dep.data_ref_id !== null && dep.data_ref_id !== '') objectText += ' #' + dep.data_ref_id;
        head.appendChild(make('p', 'rw-dep-object', objectText));
        var statusBadge = badge(depStatusLabel(dep.impact_status), depStatusTone(dep.impact_status));
        statusBadge.classList.add('rw-dep-status');
        head.appendChild(statusBadge);
        item.appendChild(head);

        var meta = make('dl', 'rw-dep-meta');
        function addMetaRow(label, value, extraClass) {
            var row = make('div', 'rw-dep-meta-row');
            row.appendChild(make('dt', '', label));
            row.appendChild(make('dd', extraClass || '', value));
            meta.appendChild(row);
        }
        addMetaRow('依赖关系', depRelationLabel(dep.dependency_type));
        var noteText = dep.impact_note === undefined || dep.impact_note === null ? '' : String(dep.impact_note);
        addMetaRow('影响备注', noteText.trim() ? noteText : '—', 'rw-dep-note-text');
        if (dep.marked_at) addMetaRow('标记时间', fmtTime(dep.marked_at), 'rw-dep-time');
        if (dep.resolved_at) addMetaRow('确认时间', fmtTime(dep.resolved_at), 'rw-dep-time');
        item.appendChild(meta);

        if (canResolveDependencies() && dep.id !== undefined && dep.id !== null && sectionId) {
            item.appendChild(buildDependencyForm(dep, index, sectionId));
        }
        return item;
    }

    function buildDependencyForm(dep, index, sectionId) {
        var rawId = dep && dep.id !== undefined && dep.id !== null ? String(dep.id) : '';
        var key = rawId.replace(/[^0-9A-Za-z_-]/g, '') || ('idx' + index);
        var statusId = 'rwDepStatus-' + key;
        var noteId = 'rwDepNote-' + key;
        var hintId = 'rwDepHint-' + key;
        var errorId = 'rwDepError-' + key;
        var form = make('form', 'rw-dep-form');
        form.noValidate = true;
        form.autocomplete = 'off';
        form.setAttribute('data-dep-id', rawId);

        var statusField = make('div', 'rw-field rw-dep-field');
        var statusLabel = make('label', 'rw-label', '处理结果');
        statusLabel.htmlFor = statusId;
        statusField.appendChild(statusLabel);
        var select = make('select', 'rw-select rw-dep-select');
        select.id = statusId;
        select.name = 'impact_status';
        select.autocomplete = 'off';
        select.setAttribute('aria-describedby', hintId + ' ' + errorId);
        var placeholder = make('option', '', '请选择处理结果…');
        placeholder.value = '';
        select.appendChild(placeholder);
        DEPENDENCY_RESOLVE_STATUSES.forEach(function (status) {
            var opt = make('option', '', status);
            opt.value = status;
            select.appendChild(opt);
        });
        // 当前状态已是合法处理结果时预选；「可能受影响」等非可提交状态初始为空占位
        select.value = DEPENDENCY_RESOLVE_STATUSES.indexOf(dep.impact_status) >= 0 ? dep.impact_status : '';
        statusField.appendChild(select);
        form.appendChild(statusField);

        var noteField = make('div', 'rw-field rw-dep-field');
        var noteLabel = make('label', 'rw-label', '处理备注（可选）');
        noteLabel.htmlFor = noteId;
        noteField.appendChild(noteLabel);
        var noteInput = make('textarea', 'rw-textarea rw-dep-note-input');
        noteInput.id = noteId;
        noteInput.name = 'impact_note';
        noteInput.rows = 2;
        noteInput.setAttribute('maxlength', '500');
        noteInput.setAttribute('autocomplete', 'off');
        noteInput.setAttribute('placeholder', '可填写处理依据或后续安排（最多 500 字）');
        noteInput.setAttribute('aria-describedby', hintId + ' ' + errorId);
        noteInput.value = dep.impact_note === undefined || dep.impact_note === null ? '' : String(dep.impact_note);
        noteField.appendChild(noteInput);
        form.appendChild(noteField);

        var hint = make('p', 'rw-muted rw-small rw-dep-hint', '保存只更新本条依赖的处理结果与备注，不会自动改写正文、创建任务或变更审核状态。');
        hint.id = hintId;
        form.appendChild(hint);

        var err = make('p', 'rw-inline-error rw-dep-error', '');
        err.id = errorId;
        err.setAttribute('role', 'alert');
        err.hidden = true;
        form.appendChild(err);

        var actions = make('div', 'rw-dep-actions');
        var saveBtn = button('保存确认', 'rw-btn rw-btn-primary rw-btn-sm rw-dep-save', null);
        saveBtn.type = 'submit';
        actions.appendChild(saveBtn);
        form.appendChild(actions);

        form.addEventListener('input', function () {
            err.hidden = true;
            err.textContent = '';
            select.removeAttribute('aria-invalid');
        });
        form.addEventListener('change', function () {
            err.hidden = true;
            err.textContent = '';
            select.removeAttribute('aria-invalid');
        });
        form.addEventListener('submit', function (event) {
            event.preventDefault();
            submitDependency(form, dep.id, Number(sectionId));
        });
        return form;
    }

    async function submitDependency(form, depId, sectionId) {
        if (!form || !canResolveDependencies()) return;
        if (form.dataset && form.dataset.rwDepBusy === '1') return;
        if (!state.report || Number(state.selectedSectionId) !== Number(sectionId) || Number(state.dependenciesSectionId) !== Number(sectionId)) return;
        var select = form.querySelector('select[name="impact_status"]');
        var noteInput = form.querySelector('textarea[name="impact_note"]');
        var errEl = form.querySelector('.rw-dep-error');
        var saveBtn = form.querySelector('.rw-dep-save');
        if (!select) return;
        var status = select.value;
        if (DEPENDENCY_RESOLVE_STATUSES.indexOf(status) < 0) {
            if (errEl) { errEl.textContent = '请选择处理结果后再保存。'; errEl.hidden = false; }
            select.setAttribute('aria-invalid', 'true');
            focusQuietly(select);
            return;
        }
        var listSeq = state.dependenciesSeq;
        var payload = { impact_status: status };
        var note = noteInput ? String(noteInput.value || '').trim() : '';
        if (note) payload.impact_note = note;
        if (form.dataset) form.dataset.rwDepBusy = '1';
        form.setAttribute('aria-busy', 'true');
        if (saveBtn) { saveBtn.disabled = true; saveBtn.setAttribute('aria-busy', 'true'); }
        select.disabled = true;
        if (noteInput) noteInput.disabled = true;
        if (errEl) { errEl.textContent = ''; errEl.hidden = true; }
        select.removeAttribute('aria-invalid');

        var res = await api('POST', '/api/ai/dependencies/' + encodeURIComponent(String(depId)) + '/resolve', payload);
        var current = listSeq === state.dependenciesSeq && !!state.report
            && Number(state.selectedSectionId) === Number(sectionId)
            && Number(state.dependenciesSectionId) === Number(sectionId);
        if (!current) return; // 已切换章节/报告或重新加载：忽略过期回包，不覆盖新章节面板
        var updated = res && res.data ? res.data.data : null;
        var rows = Array.isArray(state.dependencies) ? state.dependencies : [];
        var index = -1;
        for (var i = 0; i < rows.length; i += 1) {
            if (rows[i] && Number(rows[i].id) === Number(depId)) { index = i; break; }
        }
        if (res && res.ok && res.data && res.data.success && updated && typeof updated === 'object' && index >= 0) {
            var merged = Object.assign({}, rows[index], updated);
            if (merged.id === undefined || merged.id === null) merged.id = depId;
            state.dependencies[index] = merged;
            var item = form.closest ? form.closest('.rw-dep-item') : null;
            var host = item ? item.parentNode : null;
            if (item && host) {
                var newItem = buildDependencyItem(merged, index);
                host.replaceChild(newItem, item);
                var newSelect = newItem.querySelector('select[name="impact_status"]');
                if (newSelect) focusQuietly(newSelect);
            } else {
                renderDependenciesPanel();
            }
            updateDependencySummary();
            setDependencyMessage('已更新影响处理结果。', 'success');
            toast('已更新影响处理结果', 'success');
            return;
        }
        var msg = errorMessage(res, '保存影响处理结果失败');
        if (errEl) { errEl.textContent = msg; errEl.hidden = false; }
        if (form.dataset) form.dataset.rwDepBusy = '';
        form.removeAttribute('aria-busy');
        if (saveBtn) { saveBtn.disabled = false; saveBtn.removeAttribute('aria-busy'); }
        select.disabled = false;
        if (noteInput) noteInput.disabled = false;
        toast(msg, 'error');
    }

    /* ---------- AI 助手：任务、轮询、结果 ---------- */
    function isJobActive(job) { return !!(job && JOB_STOP.indexOf(job.status || '') < 0); }

    function stopJobTimer(job) {
        if (job && job.timer) { clearTimeout(job.timer); job.timer = null; }
    }

    function renderDraftHint() {
        var hint = $('rwDraftHint');
        if (!hint) return;
        if (!canEdit) { hint.textContent = ''; return; }
        var section = state.selectedSectionId ? state.flat.get(Number(state.selectedSectionId)) : null;
        hint.textContent = (state.report && section)
            ? ('将为「' + ((section.section_code || '') + ' ' + (section.section_title || '')).trim() + '」生成起草草稿，结果写入章节新版本。')
            : '请先在左侧选择章节。';
    }

    function updateAiButtons() {
        var draftBtn = $('rwDraftBtn');
        if (draftBtn) {
            var section = state.selectedSectionId ? state.flat.get(Number(state.selectedSectionId)) : null;
            var draftActive = isJobActive(state.jobs.draft);
            var draftDisabled = !canEdit || !state.report || !section || draftActive;
            draftBtn.disabled = draftDisabled;
            var draftReason = '';
            if (!canEdit) draftReason = '仅管理员或项目负责人可发起 AI 起草';
            else if (!state.report) draftReason = '请先选择或创建报告';
            else if (!section) draftReason = '请先在左侧选择要起草的章节';
            else if (draftActive) draftReason = '已有起草任务正在进行，请等待完成';
            if (draftReason) draftBtn.title = draftReason; else draftBtn.removeAttribute('title');
        }
        var qualityBtn = $('rwQualityBtn');
        if (qualityBtn) {
            var qualityActive = isJobActive(state.jobs.quality);
            var qualityDisabled = !canEdit || !state.report || qualityActive;
            qualityBtn.disabled = qualityDisabled;
            var qualityReason = '';
            if (!canEdit) qualityReason = '仅管理员或项目负责人可发起质量审查';
            else if (!state.report) qualityReason = '请先选择报告';
            else if (qualityActive) qualityReason = '已有质量审查任务正在进行，请等待完成';
            if (qualityReason) qualityBtn.title = qualityReason; else qualityBtn.removeAttribute('title');
        }
        renderDraftHint();
    }

    function cleanTaskName(parts) {
        return parts.join(' ').replace(/\s+/g, ' ').trim();
    }

    async function submitDraftTask(target, btn) {
        if (!canEdit) return;
        target = target || {};
        var reportId = target.reportId !== undefined && target.reportId !== null ? Number(target.reportId) : (state.report ? Number(state.report.id) : null);
        var sectionId = target.sectionId !== undefined && target.sectionId !== null ? Number(target.sectionId) : (state.selectedSectionId ? Number(state.selectedSectionId) : null);
        if (!reportId || !sectionId) { toast('请先选择报告与章节。', 'info'); return; }
        if (isJobActive(state.jobs.draft)) { toast('已有起草任务正在进行，请等待完成。', 'info'); return; }
        var section = state.flat.get(sectionId);
        var code = target.sectionCode !== undefined && target.sectionCode !== null && target.sectionCode !== '' ? target.sectionCode : (section ? (section.section_code || '') : '');
        var title = target.sectionTitle !== undefined && target.sectionTitle !== null && target.sectionTitle !== '' ? target.sectionTitle : (section ? (section.section_title || '') : '');
        var taskName = cleanTaskName(['AI 起草章节', code, title || ('章节 ' + sectionId)]);
        await withBusy(btn || $('rwDraftBtn'), async function () {
            state.createErrors.draft = null;
            var res = await api('POST', '/api/ai/tasks', {
                project_id: projectId,
                task_type: TASK.draft,
                task_name: taskName,
                workflow_code: TASK.draft,
                input_payload: { report_id: reportId, section_id: sectionId }
            });
            if (!res.ok || !res.data.success) {
                var msg = errorMessage(res, '创建 AI 起草任务失败');
                state.createErrors.draft = msg;
                renderJob('draft');
                toast(msg, 'error');
                return;
            }
            var task = res.data.data || {};
            startJob('draft', {
                taskId: task.id,
                status: task.status || '待执行',
                taskName: task.task_name || taskName,
                error: task.error_message || '',
                reportId: reportId,
                sectionId: sectionId,
                sectionCode: code,
                sectionTitle: title
            });
            toast('已创建起草任务 #' + task.id + '，正在自动跟踪进度。', 'info');
            loadRecentTasks();
        }, function () { updateAiButtons(); });
    }

    async function submitQualityTask(reportId, btn) {
        if (!canEdit) return;
        var rid = reportId !== undefined && reportId !== null ? Number(reportId) : (state.report ? Number(state.report.id) : null);
        if (!rid) { toast('请先选择报告。', 'info'); return; }
        if (isJobActive(state.jobs.quality)) { toast('已有质量审查任务正在进行，请等待完成。', 'info'); return; }
        var rep = findReport(rid);
        var reportName = rep ? (rep.report_name || '') : '';
        if (!reportName && state.report && Number(state.report.id) === rid) reportName = state.report.report_name || '';
        var taskName = cleanTaskName(['AI 质量审查', reportName || ('报告 ' + rid)]);
        await withBusy(btn || $('rwQualityBtn'), async function () {
            state.createErrors.quality = null;
            var res = await api('POST', '/api/ai/tasks', {
                project_id: projectId,
                task_type: TASK.quality,
                task_name: taskName,
                workflow_code: TASK.quality,
                input_payload: { report_id: rid }
            });
            if (!res.ok || !res.data.success) {
                var msg = errorMessage(res, '创建 AI 质量审查任务失败');
                state.createErrors.quality = msg;
                renderJob('quality');
                toast(msg, 'error');
                return;
            }
            var task = res.data.data || {};
            state.quality = null;
            renderQualityResult();
            startJob('quality', {
                taskId: task.id,
                status: task.status || '待执行',
                taskName: task.task_name || taskName,
                error: task.error_message || '',
                reportId: rid,
                sectionId: null
            });
            toast('已创建质量审查任务 #' + task.id + '，正在自动跟踪进度。', 'info');
            loadRecentTasks();
        }, function () { updateAiButtons(); });
    }

    function startJob(kind, data) {
        var old = state.jobs[kind];
        if (old) {
            stopJobTimer(old);
            old.stopped = true;
        }
        var job = {
            kind: kind,
            taskId: Number(data.taskId),
            status: data.status || '待执行',
            taskName: data.taskName || '',
            error: data.error || '',
            note: data.note || '',
            reportId: data.reportId !== undefined && data.reportId !== null ? Number(data.reportId) : null,
            sectionId: data.sectionId !== undefined && data.sectionId !== null ? Number(data.sectionId) : null,
            sectionCode: data.sectionCode || '',
            sectionTitle: data.sectionTitle || '',
            polling: false,
            finished: false,
            stopped: false,
            timer: null,
            pollError: '',
            deferredRefresh: false,
            renderedOnce: true
        };
        job.finished = JOB_STOP.indexOf(job.status) >= 0;
        job.stopped = job.finished;
        state.jobs[kind] = job;
        if (state.createErrors) state.createErrors[kind] = null;
        if (kind === 'draft') { state.draftOutcome = null; renderDraftOutcome(); }
        if (kind === 'quality' && !job.finished) { state.quality = null; renderQualityResult(); }
        renderJob(kind);
        updateAiButtons();
        if (!job.finished) pollJob(kind);
    }

    function schedulePoll(kind, delay) {
        var job = state.jobs[kind];
        if (!job || job.stopped || job.finished) return;
        if (job.timer) { clearTimeout(job.timer); job.timer = null; }
        if (document.hidden) return;
        job.timer = setTimeout(function () {
            job.timer = null;
            pollJob(kind);
        }, delay === undefined ? POLL_MS : delay);
    }

    async function pollJob(kind) {
        var job = state.jobs[kind];
        if (!job || job.stopped || job.finished || job.polling) return;
        job.polling = true;
        var res;
        try {
            res = await api('GET', '/api/ai/tasks/' + job.taskId);
        } catch (err) {
            res = { ok: false, status: 0, data: { success: false, error: '网络连接失败' } };
        }
        job.polling = false;
        if (state.jobs[kind] !== job || job.stopped) return;
        if (res.ok && res.data && res.data.success && res.data.data) {
            var task = res.data.data;
            var newStatus = task.status || job.status;
            var statusChanged = newStatus !== job.status;
            var hadPollError = !!job.pollError;
            job.status = newStatus;
            job.taskName = task.task_name || job.taskName;
            job.error = task.error_message || '';
            job.pollError = '';
            if (JOB_STOP.indexOf(newStatus) >= 0) { finishJob(kind, task); return; }
            if (statusChanged || hadPollError) {
                renderJob(kind);
                updateAiButtons();
            }
            schedulePoll(kind);
            return;
        }
        var status = res ? (res.status || 0) : 0;
        if (status === 400 || status === 401 || status === 403 || status === 404) {
            job.status = '失败';
            job.error = errorMessage(res, '查询任务状态失败');
            job.finished = true;
            job.stopped = true;
            renderJob(kind);
            updateAiButtons();
            loadRecentTasks();
            toast('任务状态查询失败：' + job.error, 'error');
            return;
        }
        var msg = errorMessage(res, '查询任务状态失败');
        if (job.pollError !== msg) {
            job.pollError = msg;
            renderJob(kind);
        }
        schedulePoll(kind);
    }

    function retryJob(kind, job, btn) {
        if (!job || !canEdit) return;
        if (kind === 'draft') {
            submitDraftTask({
                reportId: job.reportId,
                sectionId: job.sectionId,
                sectionCode: job.sectionCode || undefined,
                sectionTitle: job.sectionTitle || undefined
            }, btn);
        } else {
            submitQualityTask(job.reportId, btn);
        }
    }

    function finishJob(kind, task) {
        var job = state.jobs[kind];
        if (!job) return;
        stopJobTimer(job);
        job.stopped = true;
        job.finished = true;
        job.polling = false;
        job.status = task.status || job.status;
        job.error = task.error_message || job.error || '';
        job.taskName = task.task_name || job.taskName;
        if (JOB_STOP.indexOf(job.status) < 0) job.status = '失败';
        if (job.status === '失败') {
            toast((kind === 'draft' ? 'AI 起草任务' : '质量审查任务') + ' #' + job.taskId + ' 执行失败。', 'error');
        } else if (job.status === '已完成') {
            toast((kind === 'draft' ? 'AI 起草任务' : '质量审查任务') + ' #' + job.taskId + ' 已完成。', 'success');
        } else if (job.status === '等待人工') {
            toast('任务 #' + job.taskId + ' 需要人工确认，已停止自动刷新。', 'warning');
        } else if (job.status === '已取消') {
            toast('任务 #' + job.taskId + ' 已取消。', 'info');
        }
        renderJob(kind);
        updateAiButtons();
        loadRecentTasks();

        if (kind === 'quality') {
            if (job.status === '已完成' || job.status === '等待人工') {
                if (task.result_payload !== undefined && task.result_payload !== null && task.result_payload !== '') {
                    showQualityResult(task, job.reportId);
                } else if (job.status === '等待人工') {
                    job.note = '任务等待人工确认，但尚未返回可展示的结果。';
                    renderJob(kind);
                }
            }
            return;
        }

        if (job.status !== '已完成') return;
        var currentReportId = state.report ? Number(state.report.id) : null;
        if (job.reportId && currentReportId && job.reportId === currentReportId) {
            if (isEditorDirty()) {
                job.deferredRefresh = true;
                job.note = '起草结果已回写为新版本，但当前编辑区有未保存的修改，已暂缓刷新以免覆盖。请保存或取消编辑后，点击「刷新正文」。';
                renderJob(kind);
                return;
            }
            job.note = '已刷新章节与正文版本，请查看新草稿后送审。';
            renderJob(kind);
            refreshReportData({ selectSectionId: job.sectionId || state.selectedSectionId || undefined }).then(function (ok) {
                if (ok && state.jobs[kind] === job) {
                    job.note = '已刷新章节与正文版本，请查看新草稿后送审。';
                    job.deferredRefresh = false;
                    renderJob(kind);
                }
            });
        } else {
            job.note = '起草结果已写入对应报告。打开该报告即可查看新版本。';
            renderJob(kind);
        }
    }

    function renderJob(kind) {
        var box = $(kind === 'draft' ? 'rwDraftJob' : 'rwQualityJob');
        if (!box) return;
        clear(box);
        var createErr = state.createErrors ? state.createErrors[kind] : null;
        if (createErr) {
            var errCard = make('div', 'rw-job-card');
            errCard.setAttribute('data-status', '失败');
            errCard.appendChild(make('p', 'rw-job-note rw-error-text', '任务创建失败：' + createErr));
            box.appendChild(errCard);
        }
        var job = state.jobs[kind];
        if (!job) return;
        var stopped = JOB_STOP.indexOf(job.status) >= 0;
        var card = make('div', 'rw-job-card');
        card.setAttribute('data-status', stopped ? job.status : '进行中');
        var head = make('div', 'rw-job-head');
        head.appendChild(make('strong', 'rw-job-title', '任务 #' + job.taskId));
        head.appendChild(badge(job.status || '—', TASK_TONES[job.status] || 'info'));
        card.appendChild(head);
        if (job.taskName) card.appendChild(make('p', 'rw-job-note', job.taskName));

        if (!stopped) {
            var active = make('p', 'rw-job-active');
            var spinner = make('span', 'rw-spinner');
            spinner.setAttribute('aria-hidden', 'true');
            active.appendChild(spinner);
            var activeText = job.status === '执行中'
                ? ('任务 #' + job.taskId + ' 执行中…')
                : ('任务 #' + job.taskId + ' 已提交，正在等待执行…');
            active.appendChild(make('span', '', activeText + '（当前状态：' + job.status + '）'));
            card.appendChild(active);
            card.appendChild(make('p', 'rw-job-note', '每 3 秒自动刷新状态；完成后会自动更新相关数据。'));
            if (job.pollError) card.appendChild(make('p', 'rw-job-note rw-warn-text', job.pollError + ' 将自动重试。'));
        } else if (job.status === '失败') {
            card.appendChild(make('p', 'rw-job-note rw-error-text', '失败原因：' + (job.error || '未返回具体原因')));
            var actions = make('div', 'rw-job-actions');
            var retryBtn = button('重试', 'rw-btn rw-btn-outline rw-btn-sm', function (event) {
                retryJob(kind, job, event && event.currentTarget ? event.currentTarget : retryBtn);
            });
            actions.appendChild(retryBtn);
            card.appendChild(actions);
        } else if (job.status === '已取消') {
            card.appendChild(make('p', 'rw-job-note', '任务已取消，未生成新内容。'));
        } else if (job.status === '等待人工') {
            card.appendChild(make('p', 'rw-job-note rw-warn-text', kind === 'quality'
                ? '任务需要人工确认，已停止自动刷新。下方展示当前返回结果，请人工核对。'
                : '任务需要人工确认，已停止自动刷新。请核对章节版本或稍后重新发起。'));
            if (job.note) card.appendChild(make('p', 'rw-job-note', job.note));
        } else if (job.status === '已完成') {
            card.appendChild(make('p', 'rw-job-note rw-success-text', kind === 'quality'
                ? '质量审查已完成，结果见下方。'
                : '起草任务已完成。'));
            if (job.note) card.appendChild(make('p', 'rw-job-note', job.note));
            if (kind === 'draft') {
                var currentReportId = state.report ? Number(state.report.id) : null;
                if (job.reportId && currentReportId && job.reportId === currentReportId) {
                    if (job.deferredRefresh) {
                        var refreshActions = make('div', 'rw-job-actions');
                        refreshActions.appendChild(button('刷新正文', 'rw-btn rw-btn-outline rw-btn-sm', function (event) {
                            var b = event && event.currentTarget ? event.currentTarget : null;
                            withBusy(b, async function () {
                                if (isEditorDirty()) {
                                    var okDiscard = await ui.confirm({
                                        title: '放弃未保存的修改并刷新正文？',
                                        message: '刷新会用 AI 起草的新版本替换编辑区内容，当前未保存的正文修改将丢失。',
                                        confirmText: '放弃修改并刷新',
                                        cancelText: '继续编辑',
                                        danger: true
                                    });
                                    if (!okDiscard) return;
                                }
                                job.deferredRefresh = false;
                                job.note = '';
                                var ok = await refreshReportData({ selectSectionId: job.sectionId || state.selectedSectionId || undefined });
                                if (ok) {
                                    toast('已刷新章节与正文版本。', 'success');
                                    setSectionMessage('AI 起草已完成，正文已更新为新的当前版本，请查看后送审。', 'success');
                                }
                                renderJob(kind);
                            });
                        }));
                        card.appendChild(refreshActions);
                    }
                } else if (job.reportId && findReport(job.reportId)) {
                    var switchActions = make('div', 'rw-job-actions');
                    switchActions.appendChild(button('打开该报告', 'rw-btn rw-btn-outline rw-btn-sm', function () {
                        switchReport(job.reportId, job.sectionId);
                    }));
                    card.appendChild(switchActions);
                }
            }
        }
        box.appendChild(card);
    }

    function renderDraftOutcome() {
        var box = $('rwDraftOutcome');
        if (!box) return;
        clear(box);
        var o = state.draftOutcome;
        if (!o) return;
        var card = make('div', 'rw-job-card');
        card.setAttribute('data-status', o.status || '');
        var head = make('div', 'rw-job-head');
        head.appendChild(make('strong', 'rw-job-title', '任务 #' + o.taskId));
        head.appendChild(badge('起草章节', 'info'));
        head.appendChild(badge(o.status || '—', TASK_TONES[o.status] || 'neutral'));
        card.appendChild(head);
        if (o.taskName) card.appendChild(make('p', 'rw-job-note', o.taskName));
        if (o.status === '失败') card.appendChild(make('p', 'rw-job-note rw-error-text', '失败原因：' + (o.error || '未返回具体原因')));
        else if (o.status === '已完成') card.appendChild(make('p', 'rw-job-note', '任务已完成，起草内容已写入对应章节的新版本；在左侧选择对应章节即可查看正文。'));
        else if (o.status === '已取消') card.appendChild(make('p', 'rw-job-note', '任务已取消，未生成新内容。'));
        else card.appendChild(make('p', 'rw-job-note rw-warn-text', '该任务当前状态为「' + (o.status || '未知') + '」，可点击「最近任务」再次查看。'));
        box.appendChild(card);
    }

    async function loadRecentTasks() {
        var seq = ++state.tasksSeq;
        state.recentTasksLoading = true;
        if (!state.recentTasks.length) renderRecentTasks();
        var res = await api('GET', '/api/ai/tasks?project_id=' + encodeURIComponent(String(projectId)) + '&limit=50&include_summary=0');
        if (seq !== state.tasksSeq) return;
        state.recentTasksLoading = false;
        if (!res.ok || !res.data.success) {
            state.recentTasksError = errorMessage(res, '加载最近任务失败');
            renderRecentTasks();
            return;
        }
        var rows = Array.isArray(res.data.data) ? res.data.data : [];
        state.recentTasksError = '';
        state.recentTasks = rows.filter(function (t) {
            if (!t) return false;
            var type = t.task_type || t.workflow_code || '';
            return type === TASK.draft || type === TASK.quality;
        }).slice(0, 5);
        renderRecentTasks();
    }

    function renderRecentTasks() {
        var list = $('rwRecentTasks');
        var empty = $('rwRecentEmpty');
        if (!list || !empty) return;
        clear(list);
        if (state.recentTasksError) {
            empty.hidden = false;
            empty.textContent = '最近任务加载失败：' + state.recentTasksError;
            list.hidden = true;
            return;
        }
        if (!state.recentTasks.length) {
            empty.hidden = false;
            empty.textContent = state.recentTasksLoading ? '加载中…' : '暂无报告相关的 AI 任务。';
            list.hidden = true;
            return;
        }
        empty.hidden = true;
        list.hidden = false;
        state.recentTasks.forEach(function (task) {
            var li = make('li');
            var btn = make('button', 'rw-task-item');
            btn.type = 'button';
            var main = make('span', 'rw-task-main');
            main.appendChild(make('span', 'rw-task-id', '任务 #' + task.id));
            main.appendChild(make('span', 'rw-task-name', task.task_name || '报告 AI 任务'));
            main.appendChild(badge(task.status || '—', TASK_TONES[task.status] || 'neutral'));
            btn.appendChild(main);
            var type = task.task_type || task.workflow_code || '';
            var kindLabel = type === TASK.quality ? '质量审查' : '起草章节';
            btn.appendChild(make('span', 'rw-task-meta', kindLabel + ' · 创建于 ' + fmtTime(task.created_at)));
            btn.addEventListener('click', function () { openRecentTask(task, btn); });
            li.appendChild(btn);
            list.appendChild(li);
        });
    }

    async function openRecentTask(task, btn) {
        if (!btn || btn.disabled) return;
        btn.disabled = true;
        btn.setAttribute('aria-busy', 'true');
        try {
            var res = await api('GET', '/api/ai/tasks/' + Number(task.id));
            if (!res.ok || !res.data.success) { toast(errorMessage(res, '加载任务详情失败'), 'error'); return; }
            var detail = res.data.data || {};
            var type = detail.task_type || detail.workflow_code || task.task_type || task.workflow_code || '';
            var kind = type === TASK.quality ? 'quality' : 'draft';
            var payload = (detail.input_payload && typeof detail.input_payload === 'object') ? detail.input_payload : {};
            var stopped = JOB_STOP.indexOf(detail.status || '') >= 0;
            var detailPayloadReportId = payload.report_id !== undefined && payload.report_id !== null ? Number(payload.report_id) : null;
            if (kind === 'quality') {
                if (!stopped) {
                    adoptTask('quality', detail, payload);
                    toast('正在跟踪该质量审查任务。', 'info');
                } else {
                    var prev = state.jobs.quality;
                    if (prev) { stopJobTimer(prev); prev.stopped = true; }
                    state.jobs.quality = {
                        kind: 'quality', taskId: Number(detail.id), status: detail.status || '已完成', taskName: detail.task_name || '',
                        error: detail.error_message || '', note: '', reportId: detailPayloadReportId,
                        sectionId: null, sectionCode: '', sectionTitle: '', polling: false, finished: true, stopped: true,
                        timer: null, pollError: '', deferredRefresh: false, fromRecent: true
                    };
                    renderJob('quality');
                    updateAiButtons();
                    if (detail.status === '已完成' || detail.status === '等待人工') {
                        if (detail.result_payload !== undefined && detail.result_payload !== null && detail.result_payload !== '') {
                            showQualityResult(detail, detailPayloadReportId);
                        } else if (detail.status === '失败') {
                            toast('任务失败：' + (detail.error_message || '未返回具体原因'), 'error');
                        } else {
                            toast('该任务没有可展示的审查结果。', 'info');
                        }
                    } else if (detail.status === '失败') {
                        toast('任务失败：' + (detail.error_message || '未返回具体原因'), 'error');
                    } else {
                        toast('该任务已取消，没有审查结果。', 'info');
                    }
                    var qbox = $('rwQualityResult');
                    if (qbox && !qbox.hidden && typeof qbox.scrollIntoView === 'function') {
                        try { qbox.scrollIntoView({ block: 'nearest' }); } catch (err) { /* 忽略 */ }
                    }
                }
            } else {
                if (!stopped) {
                    adoptTask('draft', detail, payload);
                    toast('正在跟踪该起草任务。', 'info');
                } else {
                    state.draftOutcome = {
                        taskId: Number(detail.id), taskName: detail.task_name || '', status: detail.status || '',
                        error: detail.error_message || '', reportId: detailPayloadReportId
                    };
                    renderDraftOutcome();
                    if (detail.status === '失败') toast('任务失败：' + (detail.error_message || '未返回具体原因'), 'error');
                    else if (detail.status === '已完成') toast('该起草任务已完成，内容已写入对应章节的新版本。', 'info');
                    else if (detail.status === '等待人工') toast('该起草任务需要人工确认，请在任务结果中核对。', 'warning');
                    else toast('该起草任务状态：' + (detail.status || '未知'), 'info');
                }
            }
            if (stopped) loadRecentTasks();
        } finally {
            btn.disabled = false;
            btn.removeAttribute('aria-busy');
        }
    }

    function adoptTask(kind, detail, payload) {
        var existing = state.jobs[kind];
        if (existing) { stopJobTimer(existing); existing.stopped = true; }
        var sid = payload.section_id !== undefined && payload.section_id !== null ? Number(payload.section_id) : null;
        var rid = payload.report_id !== undefined && payload.report_id !== null ? Number(payload.report_id) : (state.report ? Number(state.report.id) : null);
        var sec = sid !== null ? state.flat.get(sid) : null;
        startJob(kind, {
            taskId: detail.id,
            status: detail.status || '待执行',
            taskName: detail.task_name || '',
            error: detail.error_message || '',
            reportId: rid,
            sectionId: sid,
            sectionCode: sec ? (sec.section_code || '') : '',
            sectionTitle: sec ? (sec.section_title || '') : '',
            fromRecent: true
        });
    }

    /* ---------- 质量审查结果 ---------- */
    function parseQualityProblems(payload) {
        var outer = payload;
        if (typeof outer === 'string') {
            try { outer = JSON.parse(outer); } catch (err) { return { items: null, raw: payload, title: null }; }
        }
        if (!outer || typeof outer !== 'object') return { items: null, raw: payload, title: null };
        var title = typeof outer.report_title === 'string' ? outer.report_title : null;
        var problems = outer.problems;
        if (problems === undefined && Array.isArray(outer)) problems = outer;
        if (typeof problems === 'string') {
            try { problems = JSON.parse(problems); } catch (err2) { return { items: null, raw: problems, title: title }; }
        }
        if (problems && !Array.isArray(problems) && typeof problems === 'object') {
            if (Array.isArray(problems.problems)) problems = problems.problems;
            else if (Array.isArray(problems.items)) problems = problems.items;
        }
        if (Array.isArray(problems)) return { items: problems, raw: null, title: title };
        return { items: null, raw: problems !== undefined && problems !== null ? problems : outer, title: title };
    }

    function qualityField(item, keys) {
        if (!item || typeof item !== 'object') return undefined;
        for (var i = 0; i < keys.length; i += 1) {
            if (item[keys[i]] !== undefined && item[keys[i]] !== null) return item[keys[i]];
        }
        return undefined;
    }

    function qualityCellText(value) {
        if (value === undefined || value === null || value === '') return '—';
        if (typeof value === 'object') return safePretty(value);
        if (typeof value === 'boolean') return value ? '是' : '否';
        return String(value);
    }

    function isTruthyFlag(value) {
        if (value === true) return true;
        if (value === false || value === undefined || value === null) return false;
        var s = String(value).trim().toLowerCase();
        return !(s === '' || s === '0' || s === 'false' || s === 'no' || s === '否');
    }

    function levelTone(level) {
        var s = String(level === undefined || level === null ? '' : level).trim().toLowerCase();
        if (/高|严重|致命|high|critical|major|blocker|severe/.test(s)) return 'danger';
        if (/中|medium|moderate|warn/.test(s)) return 'warn';
        return 'neutral';
    }

    function findSectionForQuality(item, sectionText) {
        if (!state.flat.size) return null;
        if (item && typeof item === 'object') {
            if (item.section_id !== undefined && item.section_id !== null) {
                var byId = state.flat.get(Number(item.section_id));
                if (byId) return byId;
            }
            var code = item.section_code !== undefined && item.section_code !== null ? String(item.section_code).trim() : '';
            if (code) {
                var foundByCode = null;
                state.flat.forEach(function (s) { if (!foundByCode && String(s.section_code || '') === code) foundByCode = s; });
                if (foundByCode) return foundByCode;
            }
            var title = item.section_title !== undefined && item.section_title !== null ? String(item.section_title).trim() : '';
            if (title) {
                var foundByTitle = null;
                state.flat.forEach(function (s) { if (!foundByTitle && String(s.section_title || '') === title) foundByTitle = s; });
                if (foundByTitle) return foundByTitle;
            }
        }
        if (typeof sectionText === 'string') {
            var m = /^\s*(\d+(?:\.\d+)?)/.exec(sectionText);
            if (m) {
                var found = null;
                state.flat.forEach(function (s) { if (!found && String(s.section_code || '') === m[1]) found = s; });
                if (found) return found;
            }
            var trimmed = sectionText.trim();
            if (trimmed) {
                var byExact = null;
                state.flat.forEach(function (s) {
                    if (!byExact && (String(s.section_title || '') === trimmed || String(s.section_title || '') === trimmed.replace(/^\d+(?:\.\d+)?\s*/, ''))) byExact = s;
                });
                if (byExact) return byExact;
            }
        }
        return null;
    }

    function showQualityResult(task, reportId) {
        state.quality = {
            taskId: Number(task.id),
            taskName: task.task_name || '',
            status: task.status || '',
            payload: task.result_payload,
            error: task.error_message || '',
            reportId: reportId !== undefined && reportId !== null ? Number(reportId) : ((task.input_payload && task.input_payload.report_id) ? Number(task.input_payload.report_id) : null)
        };
        renderQualityResult();
    }

    function buildQualityProblem(item, index) {
        var card = make('article', 'rw-problem');
        var head = make('div', 'rw-problem-head');
        head.appendChild(make('span', 'rw-problem-index', '#' + (index + 1)));
        if (!item || typeof item !== 'object' || Array.isArray(item)) {
            card.appendChild(head);
            card.appendChild(make('p', 'rw-problem-text', qualityCellText(item)));
            return card;
        }
        var level = qualityField(item, ['level', '等级', 'severity']);
        if (level !== undefined && level !== '') head.appendChild(badge('等级：' + qualityCellText(level), levelTone(level)));
        var needHuman = qualityField(item, ['need_human', '需人工确认', 'requires_human']);
        if (isTruthyFlag(needHuman)) head.appendChild(badge('需人工确认', 'warn'));
        card.appendChild(head);

        var sectionVal = qualityField(item, ['section', '章节', 'section_code', 'section_title']);
        if (sectionVal !== undefined && sectionVal !== '') {
            var sectionText = qualityCellText(sectionVal);
            var row = make('div', 'rw-problem-row');
            row.appendChild(make('span', 'rw-problem-label', '章节'));
            row.appendChild(make('span', 'rw-problem-text', sectionText));
            var matched = findSectionForQuality(item, typeof sectionVal === 'string' ? sectionVal : sectionText);
            if (matched) {
                var sid = Number(matched.id);
                var actions = make('div', 'rw-problem-actions');
                actions.appendChild(button('定位章节 ' + (matched.section_code || ''), 'rw-jump', function () { jumpToSection(sid); }));
                row.appendChild(actions);
            }
            card.appendChild(row);
        }
        var issue = qualityField(item, ['issue', '问题', 'problem', 'description']);
        var issueRow = make('div', 'rw-problem-row');
        issueRow.appendChild(make('span', 'rw-problem-label', '问题'));
        issueRow.appendChild(make('span', 'rw-problem-text', qualityCellText(issue)));
        card.appendChild(issueRow);
        var suggestion = qualityField(item, ['suggestion', '建议', 'advice']);
        if (suggestion !== undefined && suggestion !== '') {
            var sugRow = make('div', 'rw-problem-row');
            sugRow.appendChild(make('span', 'rw-problem-label', '建议'));
            sugRow.appendChild(make('span', 'rw-problem-text', qualityCellText(suggestion)));
            card.appendChild(sugRow);
        }
        return card;
    }

    function renderQualityResult() {
        var box = $('rwQualityResult');
        if (!box) return;
        clear(box);
        var q = state.quality;
        if (!q) { box.hidden = true; return; }
        box.hidden = false;
        var head = make('div', 'rw-quality-head');
        head.appendChild(make('h4', 'rw-quality-title', '质量审查结果'));
        head.appendChild(badge(q.status || '—', TASK_TONES[q.status] || 'neutral'));
        head.appendChild(make('span', 'rw-task-id', '任务 #' + q.taskId));
        box.appendChild(head);
        if (q.taskName) box.appendChild(make('p', 'rw-small rw-muted', q.taskName));
        if (q.reportId && state.report && Number(q.reportId) !== Number(state.report.id)) {
            var other = findReport(q.reportId);
            box.appendChild(make('p', 'rw-note', '该结果属于报告「' + (other ? other.report_name : ('#' + q.reportId)) + '」，当前正在查看其他报告；请切换报告后结合正文核对。'));
        }
        if (q.error && (q.status === '失败' || q.status === '已取消')) {
            box.appendChild(make('p', 'rw-job-note rw-error-text', (q.status === '失败' ? '任务失败：' : '任务已取消：') + (q.error || '未返回具体原因')));
            if (q.payload === undefined || q.payload === null || q.payload === '') return;
        }
        if (q.payload === undefined || q.payload === null || q.payload === '') {
            box.appendChild(make('p', 'rw-empty-note', q.status === '等待人工' ? '任务需要人工确认，但尚未返回可展示的结果。' : '任务尚未返回结果。'));
            return;
        }
        var parsed = parseQualityProblems(q.payload);
        if (parsed.title) box.appendChild(make('p', 'rw-small rw-muted', '报告：' + parsed.title));
        if (parsed.items) {
            if (!parsed.items.length) {
                box.appendChild(make('p', 'rw-job-note rw-success-text', '未发现质量问题。'));
            } else {
                box.appendChild(make('p', 'rw-small rw-muted', '共发现 ' + parsed.items.length + ' 条问题或建议：'));
                parsed.items.forEach(function (item, idx) { box.appendChild(buildQualityProblem(item, idx)); });
            }
            var details = make('details', 'rw-details');
            details.appendChild(make('summary', '', '查看原始输出'));
            details.appendChild(make('pre', 'rw-pre', safePretty(q.payload)));
            box.appendChild(details);
        } else {
            box.appendChild(make('p', 'rw-job-note rw-warn-text', '返回结果中未包含可识别的问题清单，以下为原始输出，请人工核对：'));
            var rawVal = parsed.raw !== undefined && parsed.raw !== null ? parsed.raw : q.payload;
            box.appendChild(make('pre', 'rw-pre', typeof rawVal === 'string' ? rawVal : safePretty(rawVal)));
        }
    }

    /* ---------- 定位章节（问题清单 / 一致性清单） ---------- */
    function jumpToSection(sectionId) {
        var id = Number(sectionId);
        if (!state.flat.has(id)) return;
        selectSection(id, { userInitiated: true });
    }

    /* ---------- 正式成果：一致性 / 生成 / PDF / 下载 / 归档 / 废止 ---------- */
    function setDeliverableMessage(text, tone) {
        var box = $('rwDeliverableMsg');
        if (!box) return;
        clear(box);
        if (!text) { box.hidden = true; box.removeAttribute('data-tone'); return; }
        box.hidden = false;
        box.setAttribute('data-tone', tone || 'info');
        box.appendChild(document.createTextNode(text));
    }
    function setFollowupMessage(text, tone) {
        var box = $('rwFollowupMsg');
        if (!box) return;
        clear(box);
        if (!text) { box.hidden = true; box.removeAttribute('data-tone'); return; }
        box.hidden = false;
        box.setAttribute('data-tone', tone || 'info');
        box.appendChild(document.createTextNode(text));
    }

    async function loadDeliverables(rid) {
        rid = Number(rid);
        if (!rid) { state.deliverables = []; renderDeliverables(); return; }
        var seq = ++state.deliverablesSeq;
        state.deliverablesLoading = true;
        state.deliverablesError = '';
        if (state.deliverables === null) renderDeliverables();
        var res = await api('GET', '/api/ai/reports/' + rid + '/deliverables');
        if (seq !== state.deliverablesSeq || !state.report || Number(state.report.id) !== rid) return;
        state.deliverablesLoading = false;
        if (!res.ok || !res.data.success) {
            state.deliverablesError = errorMessage(res, '加载正式成果失败');
            if (state.deliverables === null) state.deliverables = [];
            renderDeliverables();
            return;
        }
        state.deliverables = Array.isArray(res.data.data) ? res.data.data : [];
        renderDeliverables();
    }

    function renderDeliverables() {
        var host = $('rwDeliverables');
        if (!host) return;
        clear(host);
        if (!state.report) { host.appendChild(make('p', 'rw-empty-note', '请先选择或创建报告后查看正式成果。')); return; }
        if (state.deliverables === null) { host.appendChild(make('p', 'rw-empty-note', state.deliverablesError ? ('正式成果加载失败：' + state.deliverablesError + '。') : '加载中…')); return; }
        if (state.deliverablesError) {
            var errWrap = make('div', 'rw-empty-note');
            errWrap.appendChild(document.createTextNode('正式成果加载失败：' + state.deliverablesError + ' '));
            errWrap.appendChild(button('重试', 'rw-linkbtn', function () { if (state.report) loadDeliverables(state.report.id); }));
            host.appendChild(errWrap);
            return;
        }
        var rows = Array.isArray(state.deliverables) ? state.deliverables : [];
        if (!rows.length) {
            host.appendChild(make('p', 'rw-empty-note', '暂无正式成果。全部章节完成审核并通过生成前检查后，可在此生成 Word 正式成果。'));
            return;
        }
        var syncPending = false;
        rows.forEach(function (row) {
            host.appendChild(buildDeliverableCard(row));
            var sy = row && row.dify_sync;
            if (sy && (sy.status === '待同步' || sy.status === '同步中' || sy.status === '索引中'
                    || sy.status === '待移除' || sy.status === '移除中')) syncPending = true;
        });
        if (syncPending) scheduleSyncRefresh(Number(state.report.id));
    }

    /* 知识库同步为异步派生流程：存在待同步/同步中/索引中成果时，定时刷新公开状态 */
    function scheduleSyncRefresh(rid) {
        if (state.syncPollTimer) clearTimeout(state.syncPollTimer);
        state.syncPollTimer = setTimeout(function () {
            state.syncPollTimer = null;
            if (state.report && Number(state.report.id) === rid) loadDeliverables(rid);
        }, 3000);
    }

    function buildDeliverableCard(row) {
        var rid = Number(state.report.id);
        var did = Number(row.id);
        var status = row.deliverable_status || '—';
        var voided = status === '已废止';
        var card = make('article', 'rw-card');
        card.setAttribute('data-status', status);
        var head = make('div', 'rw-card-head');
        head.appendChild(make('strong', 'rw-card-title', row.deliverable_code || ('成果 #' + did)));
        head.appendChild(badge(status, DELIVERABLE_TONES[status] || 'neutral'));
        card.appendChild(head);
        var meta = ['生成于 ' + fmtTime(row.created_at)];
        if (row.report_version) meta.push('工作版本 ' + row.report_version);
        if (row.archived_at) meta.push('归档于 ' + fmtTime(row.archived_at));
        card.appendChild(make('p', 'rw-card-meta', meta.join(' · ')));
        if (voided) card.appendChild(make('p', 'rw-card-note', '已废止，仅供留存，不可下载或转换。'));

        /* C13：知识库同步为派生副本，只读展示公开状态与脱敏失败原因（不含任何密钥） */
        var sync = (row && row.dify_sync && typeof row.dify_sync === 'object') ? row.dify_sync : null;
        var syncStatus = sync && sync.status ? String(sync.status) : '';
        if (syncStatus) {
            var syncMeta = '知识库同步：' + syncStatus;
            if (syncStatus === '已同步' && sync.synced_at) syncMeta += ' · ' + fmtTime(sync.synced_at);
            else if (syncStatus === '同步中' || syncStatus === '索引中') syncMeta += ' · 后台处理中，稍后自动刷新';
            else if (syncStatus === '待移除' || syncStatus === '移除中') syncMeta += ' · 后台处理中，稍后自动刷新';
            else if (syncStatus === '已移除') {
                if (sync.removed_at) syncMeta += ' · ' + fmtTime(sync.removed_at);
                if (sync.remove_result === 'not_found_treated_as_removed') syncMeta += ' · 知识库侧已不存在';
            }
            card.appendChild(make('p', 'rw-card-meta rw-sync-status', syncMeta));
            if ((syncStatus === '失败' || syncStatus === '移除失败') && sync.last_error) {
                card.appendChild(make('p', 'rw-card-note rw-sync-error',
                    (syncStatus === '移除失败' ? '移除失败：' : '同步失败：') + sync.last_error));
            }
        }

        var actions = make('div', 'rw-card-actions');
        if (!voided) {
            if (canEdit && !row.pdf_path) {
                actions.appendChild(button('转换为 PDF', 'rw-btn rw-btn-outline rw-btn-sm', function (event) {
                    convertDeliverablePdf(rid, did, event.currentTarget);
                }));
            }
            if (row.word_path) {
                actions.appendChild(button('下载 Word', 'rw-btn rw-btn-outline rw-btn-sm', function (event) {
                    downloadFile('/api/ai/reports/' + rid + '/deliverables/' + did + '/download', '正式成果.docx', event.currentTarget);
                }));
            }
            if (row.pdf_path) {
                actions.appendChild(button('下载 PDF', 'rw-btn rw-btn-outline rw-btn-sm', function (event) {
                    downloadFile('/api/ai/reports/' + rid + '/deliverables/' + did + '/pdf/download', '正式成果.pdf', event.currentTarget);
                }));
            }
            if (canEdit && status === '已生成') {
                actions.appendChild(button('归档', 'rw-btn rw-btn-outline rw-btn-sm', function (event) {
                    archiveDeliverable(rid, did, row.deliverable_code, event.currentTarget);
                }));
            }
            if (canReview && (status === '已生成' || status === '已归档')) {
                actions.appendChild(button('废止', 'rw-btn rw-btn-outline rw-btn-danger rw-btn-sm', function (event) {
                    voidDeliverable(rid, did, row.deliverable_code, event.currentTarget);
                }));
            }
            /* C13：仅管理员可对“已归档”成果手动触发知识库同步；其它角色只读状态 */
            if (isAdmin && status === '已归档' && syncStatus !== '已同步') {
                var syncBusy = syncStatus === '待同步' || syncStatus === '同步中' || syncStatus === '索引中';
                var syncLabel = syncBusy
                    ? ('知识库' + syncStatus + '…')
                    : (syncStatus === '失败' ? '重试同步到知识库' : '同步到知识库');
                var syncBtn = button(syncLabel, 'rw-btn rw-btn-outline rw-btn-sm rw-sync-btn', function (event) {
                    syncDeliverable(rid, did, row.deliverable_code, event.currentTarget);
                });
                if (syncBusy) {
                    syncBtn.disabled = true;
                    syncBtn.setAttribute('aria-busy', 'true');
                }
                actions.appendChild(syncBtn);
            }
        }
        /* C13 Phase 2：管理员可对已标记“待移除/移除失败”的派生文档重试移除（不会重建文档） */
        if (isAdmin && sync && sync.document_id && (syncStatus === '待移除' || syncStatus === '移除失败')) {
            actions.appendChild(button('重试移除知识库文档', 'rw-btn rw-btn-outline rw-btn-sm rw-remove-retry-btn', function (event) {
                retryRemoveDeliverable(rid, did, row.deliverable_code, event.currentTarget);
            }));
        }
        if (actions.children.length) card.appendChild(actions);
        return card;
    }

    function appendChecksLine(parent, checks) {
        if (!checks || typeof checks !== 'object') return;
        var parts = [];
        if (typeof checks.unreviewed === 'number') parts.push('未审核章节 ' + checks.unreviewed + ' 个');
        if (typeof checks.missing_source_refs === 'number') parts.push('来源引用空缺 ' + checks.missing_source_refs + ' 个');
        if (typeof checks.unhandled_dependencies === 'number') parts.push('未处理依赖 ' + checks.unhandled_dependencies + ' 项');
        if (typeof checks.empty_sections === 'number') parts.push('已审核但无正文 ' + checks.empty_sections + ' 个');
        if (typeof checks.leaf_section_count === 'number') parts.push('叶子章节共 ' + checks.leaf_section_count + ' 个');
        if (parts.length) parent.appendChild(make('p', 'rw-check-line', '检查结果：' + parts.join('，') + '。'));
    }

    function dataTypeLabel(type) {
        return DATA_TYPE_LABELS[type] || '数据对象';
    }

    function dependencyText(dep) {
        var parts = [dataTypeLabel(dep.data_type)];
        if (dep.data_ref_id !== undefined && dep.data_ref_id !== null) parts.push('#' + dep.data_ref_id);
        var text = parts.join(' ');
        if (dep.impact_status) text += ' · ' + dep.impact_status;
        if (dep.section_code) text += '（章节 ' + dep.section_code + '）';
        return text;
    }

    function renderGenerationProblems(data) {
        var box = $('rwDeliverableMsg');
        if (!box) return;
        clear(box);
        box.hidden = false;
        box.setAttribute('data-tone', 'error');
        box.appendChild(make('p', 'rw-check-head is-warn', (data && data.error) ? data.error : '正式成果生成前检查未通过'));
        var problems = data && Array.isArray(data.problems) ? data.problems : [];
        if (problems.length) {
            box.appendChild(make('p', 'rw-check-line', '请先处理以下 ' + problems.length + ' 类问题：'));
            var list = make('ul', 'rw-list');
            problems.forEach(function (p) {
                var li = make('li');
                var head = p && p.message ? String(p.message) : '存在未满足的生成条件';
                li.appendChild(make('span', '', head));
                var sub = null;
                function ensureSub() { if (!sub) { sub = make('ul', 'rw-list'); li.appendChild(sub); } return sub; }
                if (p && Array.isArray(p.sections) && p.sections.length) {
                    p.sections.forEach(function (s) {
                        var sli = make('li');
                        sli.textContent = (((s.section_code || '') + ' ' + (s.section_title || '')).trim() || '未命名章节') + (s.section_status ? '（' + s.section_status + '）' : '');
                        ensureSub().appendChild(sli);
                    });
                }
                if (p && Array.isArray(p.dependencies) && p.dependencies.length) {
                    p.dependencies.forEach(function (d) {
                        var dli = make('li');
                        dli.textContent = dependencyText(d || {});
                        ensureSub().appendChild(dli);
                    });
                }
                list.appendChild(li);
            });
            box.appendChild(list);
        }
        appendChecksLine(box, data && data.checks);
    }

    function sectionRefNode(s, withStatus) {
        var code = s && s.section_code ? String(s.section_code) : '';
        var title = s && s.section_title ? String(s.section_title) : '';
        var status = withStatus && s && s.section_status ? String(s.section_status) : '';
        var text = ((code + ' ' + title).trim() || '未命名章节') + (status ? '（' + status + '）' : '');
        var li = make('li');
        li.appendChild(document.createTextNode(text));
        var sid = s && s.section_id !== undefined && s.section_id !== null ? Number(s.section_id) : NaN;
        if (!isNaN(sid) && state.flat.has(sid)) {
            li.appendChild(document.createTextNode(' '));
            li.appendChild(button('定位章节', 'rw-jump', function () { jumpToSection(sid); }));
        }
        return li;
    }

    function renderConsistencyBox() {
        var box = $('rwConsistencyBox');
        if (!box) return;
        clear(box);
        var c = state.consistency;
        if (!c) { box.hidden = true; return; }
        box.hidden = false;
        if (c.error) {
            var errWrap = make('div', 'rw-check-result');
            errWrap.appendChild(make('p', 'rw-check-head is-warn', '生成前检查未完成'));
            errWrap.appendChild(make('p', 'rw-check-line', c.error));
            box.appendChild(errWrap);
            return;
        }
        var unreviewed = Array.isArray(c.unreviewed_sections) ? c.unreviewed_sections : [];
        var missing = Array.isArray(c.missing_source_refs) ? c.missing_source_refs : [];
        var deps = Array.isArray(c.unhandled_dependencies) ? c.unhandled_dependencies : [];
        var ok = !unreviewed.length && !missing.length && !deps.length;
        var wrap = make('div', 'rw-check-result');
        wrap.appendChild(make('p', 'rw-check-head ' + (ok ? 'is-ok' : 'is-warn'), ok ? '检查通过，可以生成正式成果。' : '检查发现需处理的问题，暂不建议生成正式成果。'));
        var summary = [];
        if (typeof c.leaf_section_count === 'number') summary.push('叶子章节 ' + c.leaf_section_count + ' 个');
        summary.push('未审核章节 ' + unreviewed.length + ' 个');
        summary.push('来源引用空缺 ' + missing.length + ' 个');
        summary.push('未处理依赖 ' + deps.length + ' 项');
        wrap.appendChild(make('p', 'rw-check-line', summary.join('，') + '。'));
        if (ok) {
            wrap.appendChild(make('p', 'rw-check-line', c.ready_for_confirm ? '结论：章节审核与数据依赖均已就绪，可提交确认。' : '结论：请结合章节状态确认后再提交。'));
        } else {
            if (unreviewed.length) {
                wrap.appendChild(make('p', 'rw-check-sub', '未审核章节（可点击「定位章节」跳转）'));
                var ul1 = make('ul', 'rw-list');
                unreviewed.forEach(function (s) { ul1.appendChild(sectionRefNode(s, true)); });
                wrap.appendChild(ul1);
            }
            if (missing.length) {
                wrap.appendChild(make('p', 'rw-check-sub', '已审核但缺少来源引用的章节'));
                var ul2 = make('ul', 'rw-list');
                missing.forEach(function (s) { ul2.appendChild(sectionRefNode(s, false)); });
                wrap.appendChild(ul2);
            }
            if (deps.length) {
                wrap.appendChild(make('p', 'rw-check-sub', '未处理的数据变化影响'));
                var ul3 = make('ul', 'rw-list');
                deps.forEach(function (d) {
                    var li = make('li');
                    li.appendChild(document.createTextNode(dependencyText(d || {})));
                    var sid = d && d.section_id !== undefined && d.section_id !== null ? Number(d.section_id) : NaN;
                    if (!isNaN(sid) && state.flat.has(sid)) {
                        li.appendChild(document.createTextNode(' '));
                        li.appendChild(button('定位章节', 'rw-jump', function () { jumpToSection(sid); }));
                    }
                    ul3.appendChild(li);
                });
                wrap.appendChild(ul3);
            }
        }
        if (c.status_counts && typeof c.status_counts === 'object') {
            var keys = Object.keys(c.status_counts);
            if (keys.length) wrap.appendChild(make('p', 'rw-check-line', '章节状态分布：' + keys.map(function (k) { return k + ' ' + c.status_counts[k]; }).join(' / ')));
        }
        box.appendChild(wrap);
    }

    async function checkConsistency(btn) {
        if (!state.report) return;
        var rid = Number(state.report.id);
        await withBusy(btn, async function () {
            setDeliverableMessage('', 'info');
            var res = await api('GET', '/api/ai/reports/' + rid + '/consistency');
            if (!state.report || Number(state.report.id) !== rid) return;
            if (!res.ok || !res.data.success) {
                var msg = errorMessage(res, '生成前检查失败');
                state.consistency = { error: msg };
                renderConsistencyBox();
                toast(msg, 'error');
                return;
            }
            state.consistency = res.data.data || {};
            renderConsistencyBox();
        });
    }

    async function generateDeliverable(btn) {
        if (!canEdit || !state.report) return;
        var rid = Number(state.report.id);
        var ok = await ui.confirm({
            title: '生成 Word 正式成果？',
            message: '系统会先检查章节审核、来源引用与数据依赖；通过后保存当前工作版本快照并生成 Word 正式成果。未通过时会列出问题清单。',
            confirmText: '生成 Word 成果',
            cancelText: '取消'
        });
        if (!ok) return;
        await withBusy(btn, async function () {
            setDeliverableMessage('', 'info');
            var res = await api('POST', '/api/ai/reports/' + rid + '/deliverables', {});
            if (!state.report || Number(state.report.id) !== rid) return;
            if (res.ok && res.data.success) {
                var d = res.data.data || {};
                var doneMsg = '正式成果已生成' + (d.deliverable_code ? '：' + d.deliverable_code : '') + '。可下载 Word，或转换为 PDF。';
                setDeliverableMessage(doneMsg, 'success');
                toast(doneMsg, 'success');
                if (d.report_version && state.report && Number(state.report.id) === rid) {
                    state.report.current_version = d.report_version;
                    updateReportEntry(state.report);
                    renderReportHeader(state.report);
                }
                await loadDeliverables(rid);
                return;
            }
            if (res.status === 409) {
                renderGenerationProblems(res.data || {});
                toast('生成前检查未通过，请查看问题清单。', 'error');
                return;
            }
            var msg = errorMessage(res, '生成正式成果失败');
            setDeliverableMessage(msg, 'error');
            toast(msg, 'error');
        });
    }

    async function convertDeliverablePdf(rid, did, btn) {
        await withBusy(btn, async function () {
            setDeliverableMessage('', 'info');
            var res = await api('POST', '/api/ai/reports/' + rid + '/deliverables/' + did + '/pdf');
            if (!state.report || Number(state.report.id) !== rid) return;
            if (res.ok && res.data.success) {
                setDeliverableMessage('PDF 已生成，可下载查看。', 'success');
                toast('PDF 已生成。', 'success');
                await loadDeliverables(rid);
                return;
            }
            var msg = res.status === 503 ? '转换服务暂不可用，请稍后重试或联系管理员。' : errorMessage(res, 'PDF 转换失败');
            setDeliverableMessage(msg, 'error');
            toast(msg, 'error');
        });
    }

    async function archiveDeliverable(rid, did, code, btn) {
        var ok = await ui.confirm({
            title: '归档正式成果？',
            message: '「' + (code || '该成果') + '」归档后状态将变为「已归档」，不可重复归档；归档记录会保留。',
            confirmText: '确认归档',
            cancelText: '取消'
        });
        if (!ok) return;
        await withBusy(btn, async function () {
            var res = await api('PATCH', '/api/ai/reports/' + rid + '/deliverables/' + did + '/archive');
            if (!state.report || Number(state.report.id) !== rid) return;
            if (res.ok && res.data.success) {
                var msg = '正式成果 ' + (code || '') + ' 已归档。';
                setDeliverableMessage(msg, 'success');
                toast(msg, 'success');
                await loadDeliverables(rid);
                return;
            }
            var err = errorMessage(res, '归档失败');
            setDeliverableMessage(err, 'error');
            toast(err, 'error');
        });
    }

    async function syncDeliverable(rid, did, code, btn) {
        if (!isAdmin) return;
        var key = rid + ':' + did;
        if (syncInFlight[key]) return;
        syncInFlight[key] = true;
        try {
            await withBusy(btn, async function () {
                setDeliverableMessage('正在提交知识库同步请求…', 'info');
                var res = await api('POST', '/api/ai/reports/' + rid + '/deliverables/' + did + '/knowledge/sync', {});
                if (!state.report || Number(state.report.id) !== rid) return;
                if (res.ok && res.data && res.data.success) {
                    var msg = res.data.queued === false
                        ? '该成果已在知识库同步流程中或已同步，无需重复提交。'
                        : '已提交知识库同步（' + (code || '正式成果') + '），后台将异步处理并刷新状态。';
                    setDeliverableMessage(msg, 'success');
                    toast(msg, 'success');
                    await loadDeliverables(rid);
                    scheduleSyncRefresh(rid);
                    return;
                }
                var err = errorMessage(res, '提交知识库同步失败');
                setDeliverableMessage(err, 'error');
                toast(err, 'error');
                await loadDeliverables(rid);
            });
        } finally {
            delete syncInFlight[key];
        }
    }

    async function retryRemoveDeliverable(rid, did, code, btn) {
        if (!isAdmin) return;
        var key = rid + ':' + did;
        if (removeRetryInFlight[key]) return;
        removeRetryInFlight[key] = true;
        try {
            await withBusy(btn, async function () {
                setDeliverableMessage('正在提交知识库派生文档移除重试…', 'info');
                var res = await api('POST', '/api/ai/reports/' + rid + '/deliverables/' + did + '/knowledge/remove-retry', {});
                if (!state.report || Number(state.report.id) !== rid) return;
                if (res.ok && res.data && res.data.success) {
                    var msg = res.data.queued === false
                        ? '该成果的知识库派生文档已在待移除队列中，无需重复提交。'
                        : '已提交知识库派生文档移除重试（' + (code || '正式成果') + '），后台将异步处理并刷新状态。';
                    setDeliverableMessage(msg, 'success');
                    toast(msg, 'success');
                    await loadDeliverables(rid);
                    scheduleSyncRefresh(rid);
                    return;
                }
                var err = errorMessage(res, '重试移除知识库派生文档失败');
                setDeliverableMessage(err, 'error');
                toast(err, 'error');
                await loadDeliverables(rid);
            });
        } finally {
            delete removeRetryInFlight[key];
        }
    }

    async function voidDeliverable(rid, did, code, btn) {
        if (!canReview) return;
        var ok = await ui.confirm({
            title: '废止正式成果？',
            message: '「' + (code || '该成果') + '」废止后将解除成果保护，状态变为「已废止」，不再提供下载；成果文件与记录仍会保留，且无法恢复。',
            confirmText: '确认废止',
            cancelText: '取消',
            danger: true
        });
        if (!ok) return;
        await withBusy(btn, async function () {
            var res = await api('POST', '/api/ai/reports/' + rid + '/deliverables/' + did + '/void', {});
            if (!state.report || Number(state.report.id) !== rid) return;
            if (res.ok && res.data.success) {
                var msg = '正式成果 ' + (code || '') + ' 已废止。';
                setDeliverableMessage(msg, 'success');
                toast(msg, 'success');
                await loadDeliverables(rid);
                return;
            }
            var err = errorMessage(res, '废止失败');
            setDeliverableMessage(err, 'error');
            toast(err, 'error');
        });
    }

    async function downloadFile(url, fallbackName, btn) {
        await withBusy(btn, async function () {
            var response;
            try {
                response = await fetch(url, { credentials: 'same-origin', headers: { 'Accept': '*/*' } });
            } catch (err) {
                var netMsg = '下载失败：网络连接失败，请检查网络后重试。';
                setDeliverableMessage(netMsg, 'error');
                toast(netMsg, 'error');
                return;
            }
            if (!response.ok) {
                var message = response.status === 403 ? '没有权限下载该成果，或登录已失效。' : ('下载失败（HTTP ' + response.status + '），请稍后重试。');
                try {
                    var data = await response.json();
                    if (data && data.error) message = data.error;
                } catch (err2) { /* 保留状态码提示 */ }
                setDeliverableMessage(message, 'error');
                toast(message, 'error');
                return;
            }
            var blob;
            try { blob = await response.blob(); } catch (err3) {
                var readMsg = '下载失败：文件内容读取失败，请稍后重试。';
                setDeliverableMessage(readMsg, 'error');
                toast(readMsg, 'error');
                return;
            }
            /* 优先使用服务端 Content-Disposition 给出的文件名（新命名：YYYYMMDD-HHMM+项目+报告类型），
             * 仅响应头缺失/无法解析时才退回兜底名，避免覆盖服务端命名。 */
            var name = fallbackName || 'download';
            var disposition = response.headers.get('Content-Disposition') || '';
            var star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
            var plain = /filename="?([^";]+)"?/i.exec(disposition);
            try {
                if (star && star[1]) name = decodeURIComponent(star[1]);
                else if (plain && plain[1]) name = plain[1];
            } catch (err4) { /* 使用默认文件名 */ }
            var link = document.createElement('a');
            var objectUrl = URL.createObjectURL(blob);
            link.href = objectUrl;
            link.download = name;
            link.style.display = 'none';
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(function () { try { URL.revokeObjectURL(objectUrl); } catch (err5) { /* 忽略 */ } }, 1500);
        });
    }

    /* ---------- 跟进 ---------- */
    async function loadFollowups(rid) {
        rid = Number(rid);
        if (!rid) { state.followups = []; renderFollowups(); return; }
        var seq = ++state.followupsSeq;
        state.followupsLoading = true;
        state.followupsError = '';
        if (state.followups === null) renderFollowups();
        var res = await api('GET', '/api/ai/reports/' + rid + '/followups');
        if (seq !== state.followupsSeq || !state.report || Number(state.report.id) !== rid) return;
        state.followupsLoading = false;
        if (!res.ok || !res.data.success) {
            state.followupsError = errorMessage(res, '加载跟进记录失败');
            if (state.followups === null) state.followups = [];
            renderFollowups();
            return;
        }
        state.followups = Array.isArray(res.data.data) ? res.data.data : [];
        renderFollowups();
    }

    function renderFollowups() {
        var host = $('rwFollowups');
        if (!host) return;
        clear(host);
        if (!state.report) { host.appendChild(make('p', 'rw-empty-note', '请先选择或创建报告后查看跟进记录。')); return; }
        if (state.followups === null) { host.appendChild(make('p', 'rw-empty-note', state.followupsError ? ('跟进记录加载失败：' + state.followupsError + '。') : '加载中…')); return; }
        if (state.followupsError) {
            var errWrap = make('div', 'rw-empty-note');
            errWrap.appendChild(document.createTextNode('跟进记录加载失败：' + state.followupsError + ' '));
            errWrap.appendChild(button('重试', 'rw-linkbtn', function () { if (state.report) loadFollowups(state.report.id); }));
            host.appendChild(errWrap);
            return;
        }
        var rows = Array.isArray(state.followups) ? state.followups : [];
        if (!rows.length) {
            host.appendChild(make('p', 'rw-empty-note', '报告状态变为已完成后自动生成约 4 天后的跟进。'));
            return;
        }
        rows.forEach(function (row) { host.appendChild(buildFollowupCard(row)); });
    }

    function buildFollowupCard(row) {
        var rid = Number(state.report.id);
        var fid = Number(row.id);
        var code = row.followup_code || ('跟进 #' + fid);
        var status = row.status || '—';
        var card = make('article', 'rw-card');
        card.setAttribute('data-status', status);
        var head = make('div', 'rw-card-head');
        head.appendChild(make('strong', 'rw-card-title', code));
        head.appendChild(badge(status, FOLLOWUP_TONES[status] || 'neutral'));
        card.appendChild(head);
        card.appendChild(make('p', 'rw-card-meta', '计划时间 ' + fmtTime(row.scheduled_at) + ' · 执行时间 ' + (row.executed_at ? fmtTime(row.executed_at) : '—')));
        if (row.followup_note) card.appendChild(make('p', 'rw-card-note', '备注：' + row.followup_note));

        if (status === '待跟进') {
            if (canReview) {
                var actions = make('div', 'rw-card-actions');
                actions.appendChild(button('立即执行', 'rw-btn rw-btn-outline rw-btn-sm', function (event) {
                    followupAction(fid, 'execute', code, event.currentTarget);
                }));
                actions.appendChild(button('取消', 'rw-btn rw-btn-outline rw-btn-danger rw-btn-sm', function (event) {
                    followupAction(fid, 'cancel', code, event.currentTarget);
                }));
                card.appendChild(actions);
            }
            card.appendChild(make('p', 'rw-card-note', '待跟进：计划时间到达后由系统自动核实；管理员或项目创建者可提前执行或取消。'));
        } else if (status === '已跟进') {
            var detailsWrap = make('div', 'rw-card-details');
            detailsWrap.hidden = true;
            var pre = make('pre', 'rw-pre');
            pre.textContent = (row.checks !== undefined && row.checks !== null) ? safePretty(row.checks) : '暂无核实明细。';
            detailsWrap.appendChild(pre);
            var toggleBtn = button('查看核实结果', 'rw-btn rw-btn-outline rw-btn-sm', null);
            toggleBtn.setAttribute('aria-expanded', 'false');
            toggleBtn.addEventListener('click', function () {
                var show = !!detailsWrap.hidden;
                detailsWrap.hidden = !show;
                toggleBtn.setAttribute('aria-expanded', show ? 'true' : 'false');
                toggleBtn.textContent = show ? '收起核实结果' : '查看核实结果';
            });
            var actionsDone = make('div', 'rw-card-actions');
            actionsDone.appendChild(toggleBtn);
            card.appendChild(actionsDone);
            card.appendChild(detailsWrap);
        } else if (status === '已取消') {
            card.appendChild(make('p', 'rw-card-note', '该跟进已取消，不再执行。'));
        }
        return card;
    }

    async function followupAction(followupId, action, code, btn) {
        if (!canReview || !state.report) return;
        var rid = Number(state.report.id);
        var isExecute = action === 'execute';
        var ok;
        if (isExecute) {
            ok = await ui.confirm({
                title: '立即执行跟进核实？',
                message: '系统会读取最新业务记录与项目文件并生成核实结果，不会修改审批、合同、应收款或回款状态。',
                confirmText: '立即执行',
                cancelText: '取消'
            });
        } else {
            ok = await ui.confirm({
                title: '取消该待跟进记录？',
                message: '取消后该记录不可再执行，也不会自动重新生成。',
                confirmText: '取消跟进',
                cancelText: '再想想',
                danger: true
            });
        }
        if (!ok) return;
        await withBusy(btn, async function () {
            var res = await api('POST', '/api/ai/followups/' + followupId + '/' + action);
            if (!state.report || Number(state.report.id) !== rid) return;
            if (res.ok && res.data.success) {
                var msg = isExecute ? ('跟进 ' + (code || '') + ' 已执行完成。') : ('跟进 ' + (code || '') + ' 已取消。');
                setFollowupMessage(msg, 'success');
                toast(msg, 'success');
                await loadFollowups(rid);
                return;
            }
            var err = errorMessage(res, isExecute ? '执行跟进失败' : '取消跟进失败');
            setFollowupMessage(err, 'error');
            toast(err, 'error');
        });
    }

    async function refreshFollowups(btn) {
        if (!state.report) return;
        await withBusy(btn, async function () {
            await loadFollowups(state.report.id);
            if (!state.followupsError) setFollowupMessage('已刷新跟进记录。', 'info');
        });
    }

    /* ---------- 报告切换 ---------- */
    async function switchReport(reportId, sectionId) {
        var rid = Number(reportId);
        if (!rid || (state.report && Number(state.report.id) === rid)) {
            if (rid && sectionId) selectSection(Number(sectionId), { userInitiated: true });
            return;
        }
        if (state.saving) { toast('正在保存章节，请稍候…', 'info'); return; }
        if (state.editing && isEditorDirty()) {
            var ok = await ui.confirm({
                title: '放弃未保存的修改？',
                message: '切换报告后，当前编辑区尚未保存的正文修改将丢失。',
                confirmText: '放弃修改并切换',
                cancelText: '继续编辑',
                danger: true
            });
            if (!ok) return;
            state.editing = null;
        }
        await loadReport(rid, { hashSectionId: sectionId ? Number(sectionId) : null });
    }

    async function onReportSelectChange() {
        var select = $('rwReportSelect');
        if (!select) return;
        var val = Number(select.value);
        var currentId = state.report ? Number(state.report.id) : null;
        if (!val || val === currentId) return;
        if (state.saving) {
            toast('正在保存章节，请稍候…', 'info');
            select.value = currentId ? String(currentId) : '';
            return;
        }
        if (state.editing && isEditorDirty()) {
            var ok = await ui.confirm({
                title: '放弃未保存的修改？',
                message: '切换报告后，当前编辑区尚未保存的正文修改将丢失。',
                confirmText: '放弃修改并切换',
                cancelText: '继续编辑',
                danger: true
            });
            if (!ok) {
                select.value = currentId ? String(currentId) : '';
                return;
            }
            state.editing = null;
        }
        await loadReport(val);
    }

    /* ---------- 轮询可见性 / 卸载 ---------- */
    function pauseJobTimers() {
        ['draft', 'quality'].forEach(function (kind) {
            var job = state.jobs[kind];
            if (job && job.timer) { clearTimeout(job.timer); job.timer = null; }
        });
    }

    function resumeJobPolling() {
        ['draft', 'quality'].forEach(function (kind) {
            var job = state.jobs[kind];
            if (job && !job.finished && !job.stopped && !job.polling) {
                if (job.timer) { clearTimeout(job.timer); job.timer = null; }
                pollJob(kind);
            }
        });
    }

    /* ---------- 事件绑定 ---------- */
    function bindEvents() {
        var reportSelect = $('rwReportSelect');
        if (reportSelect) reportSelect.addEventListener('change', onReportSelectChange);

        var newBtn = $('rwNewReportBtn');
        if (newBtn) newBtn.addEventListener('click', function () {
            var form = $('rwCreateForm');
            if (form && form.hidden) openCreateForm(); else closeCreateForm(true);
        });
        var createCancel = $('rwCreateCancel');
        if (createCancel) createCancel.addEventListener('click', function () { closeCreateForm(true); });
        var createForm = $('rwCreateForm');
        if (createForm) createForm.addEventListener('submit', function (event) { event.preventDefault(); submitCreate(); });
        var createName = $('rwCreateName');
        if (createName) createName.addEventListener('input', function () { showCreateError(''); });
        var createFormEsc = function (event) { if (event.key === 'Escape') { event.preventDefault(); closeCreateForm(true); } };
        if (createForm) createForm.addEventListener('keydown', createFormEsc);

        var advanceBtn = $('rwAdvanceBtn');
        if (advanceBtn) advanceBtn.addEventListener('click', onAdvanceClick);
        var advanceMenu = $('rwAdvanceMenu');
        if (advanceMenu) advanceMenu.addEventListener('keydown', function (event) {
            var items = Array.prototype.slice.call(advanceMenu.querySelectorAll('button'));
            var idx = items.indexOf(document.activeElement);
            if (event.key === 'ArrowDown') { event.preventDefault(); if (items.length) focusQuietly(items[(idx + 1 + items.length) % items.length]); }
            else if (event.key === 'ArrowUp') { event.preventDefault(); if (items.length) focusQuietly(items[(idx - 1 + items.length) % items.length]); }
            else if (event.key === 'Escape') { event.preventDefault(); closeAdvanceMenu(); focusQuietly(advanceBtn); }
            else if (event.key === 'Tab') { closeAdvanceMenu(); }
        });
        document.addEventListener('click', function (event) {
            var menu = $('rwAdvanceMenu');
            var btn = $('rwAdvanceBtn');
            if (!menu || menu.hidden) return;
            var t = event.target;
            if (menu.contains(t) || (btn && btn.contains(t))) return;
            closeAdvanceMenu();
        });
        document.addEventListener('keydown', function (event) {
            if (event.key !== 'Escape') return;
            var menu = $('rwAdvanceMenu');
            if (menu && !menu.hidden) { closeAdvanceMenu(); focusQuietly($('rwAdvanceBtn')); }
        });

        var outline = $('rwOutline');
        if (outline) outline.addEventListener('click', function (event) {
            var target = event.target && event.target.closest ? event.target.closest('button[data-action]') : null;
            if (!target || !outline.contains(target)) return;
            var action = target.getAttribute('data-action');
            var rawId = target.getAttribute('data-section-id');
            var id = rawId ? Number(rawId) : null;
            if (action === 'select-section' && id) selectSection(id, { userInitiated: true });
            else if (action === 'toggle-chapter' && id) toggleChapter(id);
            else if (action === 'open-create') openCreateForm();
            else if (action === 'show-all') setFilter('all');
            else if (action === 'reload-report') refreshReportData({});
        });
        var outlineBody = $('rwOutlineBody');
        if (outlineBody) outlineBody.addEventListener('click', function (event) {
            var target = event.target && event.target.closest ? event.target.closest('.rw-chip[data-filter]') : null;
            if (!target) return;
            setFilter(target.getAttribute('data-filter'));
        });
        var outlineToggle = $('rwOutlineToggle');
        if (outlineToggle) outlineToggle.addEventListener('click', toggleOutlineMobile);

        var editBtn = $('rwEditBtn');
        if (editBtn) editBtn.addEventListener('click', beginEdit);
        var editCancel = $('rwEditCancel');
        if (editCancel) editCancel.addEventListener('click', cancelEdit);
        var editForm = $('rwEditForm');
        if (editForm) editForm.addEventListener('submit', function (event) { event.preventDefault(); saveEdit(); });
        var editContent = $('rwEditContent');
        if (editContent) {
            editContent.addEventListener('input', function () { showEditError(''); });
            editContent.addEventListener('keydown', function (event) {
                if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); saveEdit(); }
            });
        }
        var sendBtn = $('rwSendBtn');
        if (sendBtn) sendBtn.addEventListener('click', sendForReview);
        var versionSelect = $('rwVersionSelect');
        if (versionSelect) versionSelect.addEventListener('change', function () {
            state.viewVersionId = Number(versionSelect.value);
            renderSectionPane();
            renderReviewPanel();
            notifyContextChange();
        });

        TABS.forEach(function (item) {
            var tab = $(item.tab);
            if (tab) tab.addEventListener('click', function () { setActiveTab(item.name, false); });
        });
        var tablist = document.querySelector('.rw-page .rw-tabs[role="tablist"]');
        if (tablist) tablist.addEventListener('keydown', onTabKeydown);

        var draftBtn = $('rwDraftBtn');
        if (draftBtn) draftBtn.addEventListener('click', function () { submitDraftTask(null, draftBtn); });
        var qualityBtn = $('rwQualityBtn');
        if (qualityBtn) qualityBtn.addEventListener('click', function () { submitQualityTask(null, qualityBtn); });

        var consistencyBtn = $('rwConsistencyBtn');
        if (consistencyBtn) consistencyBtn.addEventListener('click', function () { checkConsistency(consistencyBtn); });
        var generateBtn = $('rwGenerateBtn');
        if (generateBtn) generateBtn.addEventListener('click', function () { generateDeliverable(generateBtn); });
        var followupRefresh = $('rwFollowupRefresh');
        if (followupRefresh) followupRefresh.addEventListener('click', function () { refreshFollowups(followupRefresh); });

        document.addEventListener('visibilitychange', function () {
            if (document.hidden) pauseJobTimers();
            else resumeJobPolling();
        });
        window.addEventListener('pagehide', pauseJobTimers);
        window.addEventListener('beforeunload', pauseJobTimers);
        window.addEventListener('pageshow', function (event) { if (event && event.persisted) resumeJobPolling(); });
        window.addEventListener('hashchange', function () {
            if (hashMode() === 'deliverables') {
                setActiveTab('output', false);
                return;
            }
            var id = hashSectionId();
            if (id && state.report && state.flat.has(id) && Number(state.selectedSectionId) !== id) {
                selectSection(id, { force: false, userInitiated: false });
            }
        });
        try {
            if (typeof window.matchMedia === 'function') {
                var mq = window.matchMedia('(max-width: 1199.98px)');
                var onMediaChange = function () {
                    if (!mq.matches) state.outlineMobileOpen = false;
                    syncOutlineToggle();
                };
                if (typeof mq.addEventListener === 'function') mq.addEventListener('change', onMediaChange);
                else if (typeof mq.addListener === 'function') mq.addListener(onMediaChange);
            }
        } catch (err) { /* 忽略：不影响其他功能 */ }
    }

    /* ---------- 启动 ---------- */
    function init() {
        bindEvents();
        var select = $('rwReportSelect');
        if (select && !select.options.length) {
            var loadingOption = make('option', '', '正在加载报告…');
            loadingOption.value = '';
            select.appendChild(loadingOption);
            select.disabled = true;
        }
        syncOutlineToggle();
        setActiveTab('review', false);
        renderReportHeader(null);
        renderReviewPanel();
        renderDeliverables();
        renderFollowups();
        renderRecentTasks();
        renderJob('draft');
        renderJob('quality');
        renderDraftOutcome();
        updateAiButtons();
        loadRecentTasks();
        refreshReports({ initial: true, preferId: initialReportId, hashSectionId: hashSectionId() });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
