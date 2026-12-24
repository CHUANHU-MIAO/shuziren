/* ============================================================
   项目工作台（F1）交互脚本
   页面：/project/detail/<id>（project_detail.html）
   职责：
   1. 阶段进度推导 + 下一步建议 + 报告摘要（只读，来自现有 API）；
   2. 资料与依据（上传/解析、候选事实、计算记录）；
   3. AI 任务（列表、结果、引用、取消/继续/重试、高级发起）；
   4. 页签（hash 定位 + 键盘）与统一反馈。
   约束：
   - 不修改后端状态机与 API 契约；按钮只调用既有 API；
   - 用户/AI/后端文本一律 textContent / DOM API 写入，不拼 innerHTML；
   - 不使用原生 alert/confirm/prompt，交互反馈走 window.UI（缺省时本文件提供 DOM 兜底）。
   ============================================================ */
(function () {
    'use strict';

    var WB = window.WORKBENCH || {};
    var PID = Number(WB.projectId) || 0;
    var URLS = WB.urls || {};
    var REPORT_BASE = WB.reportBase || ('/project/' + PID + '/report');
    var CALC_ENGINE_NAMES = { investment: '投资估算', finance: '财务测算', energy: '能耗测算' };
    var ACTIVE_TASK_STATES = ['待执行', '排队中', '执行中'];
    var REVIEWED_SECTION_STATES = ['已审核', '已锁定'];
    var EFFECTIVE_DELIVERABLE_STATES = ['已生成', '已归档'];
    var STAGE_ORDER = ['docs', 'facts', 'sections', 'review', 'deliverables', 'archive'];

    // ---------------------------------------------------------------------
    // window.UI 兜底（合并后主分支由 ux-base 提供 window.UI，本兜底只在缺失时生效）
    // ---------------------------------------------------------------------
    function fallbackToast(message, type, duration) {
        var region = document.getElementById('wb-fallback-toasts');
        if (!region) {
            region = document.createElement('div');
            region.id = 'wb-fallback-toasts';
            region.className = 'wb-fallback-toasts';
            region.setAttribute('role', 'status');
            region.setAttribute('aria-live', 'polite');
            document.body.appendChild(region);
        }
        var item = document.createElement('div');
        item.className = 'wb-fallback-toast wb-fallback-toast--' + (type || 'info');
        item.textContent = message === null || message === undefined ? '' : String(message);
        region.appendChild(item);
        window.setTimeout(function () {
            if (item.parentNode) item.parentNode.removeChild(item);
        }, (typeof duration === 'number' && duration > 0) ? duration : 3500);
    }

    function fallbackConfirm(options) {
        var opts = (typeof options === 'string') ? { message: options } : (options || {});
        return new Promise(function (resolve) {
            if (!window.HTMLDialogElement || typeof window.HTMLDialogElement.prototype.showModal !== 'function') {
                resolve(false);
                return;
            }
            var dialog = document.createElement('dialog');
            dialog.className = 'wb-fallback-dialog';
            var title = document.createElement('h2');
            title.className = 'wb-fallback-dialog-title';
            title.textContent = opts.title ? String(opts.title) : '请确认';
            dialog.appendChild(title);
            if (opts.message) {
                var message = document.createElement('p');
                message.className = 'wb-fallback-dialog-message';
                message.textContent = String(opts.message);
                dialog.appendChild(message);
            }
            var actions = document.createElement('div');
            actions.className = 'wb-fallback-dialog-actions';
            var cancel = document.createElement('button');
            cancel.type = 'button';
            cancel.className = 'wb-btn wb-btn-outline';
            cancel.textContent = opts.cancelText || '取消';
            var confirm = document.createElement('button');
            confirm.type = 'button';
            confirm.className = 'wb-btn ' + (opts.danger ? 'wb-btn-danger' : 'wb-btn-primary');
            confirm.textContent = opts.confirmText || '确认';
            actions.appendChild(cancel);
            actions.appendChild(confirm);
            dialog.appendChild(actions);
            var settled = false;
            function finish(value) {
                if (settled) return;
                settled = true;
                if (dialog.parentNode) dialog.parentNode.removeChild(dialog);
                resolve(value);
            }
            cancel.addEventListener('click', function () { finish(false); });
            confirm.addEventListener('click', function () { finish(true); });
            dialog.addEventListener('cancel', function (event) { event.preventDefault(); finish(false); });
            document.body.appendChild(dialog);
            try { dialog.showModal(); } catch (e) { finish(false); return; }
            try { (opts.danger ? cancel : confirm).focus(); } catch (e2) { /* 忽略 */ }
        });
    }

    function fallbackBusy(button, task) {
        if (!button || button.nodeType !== 1) return Promise.resolve().then(task);
        var children = Array.prototype.slice.call(button.childNodes).map(function (node) { return node.cloneNode(true); });
        var wasDisabled = button.disabled;
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.replaceChildren();
        var label = document.createElement('span');
        label.textContent = '处理中…';
        button.appendChild(label);
        return Promise.resolve().then(task).finally(function () {
            if (!button.isConnected) return;
            button.replaceChildren.apply(button, children);
            button.disabled = wasDisabled;
            button.removeAttribute('aria-busy');
        });
    }

    function fallbackSafeHref(value) {
        if (typeof value !== 'string') return '#';
        if (/[\u0000-\u001F\u007F]/.test(value)) return '#';
        if (value.indexOf('\\') !== -1) return '#';
        if (value.charAt(0) === '/' && value.charAt(1) !== '/' && value.charAt(1) !== '\\') return value;
        if (value.charAt(0) === '#') return value;
        return '#';
    }

    var ui = window.UI || {
        toast: fallbackToast,
        confirm: fallbackConfirm,
        busy: fallbackBusy,
        safeHref: fallbackSafeHref
    };

    // ---------------------------------------------------------------------
    // 通用 DOM / 请求助手
    // ---------------------------------------------------------------------
    function $(id) { return document.getElementById(id); }
    function clear(node) { if (node) node.replaceChildren(); }

    function makeEl(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function makeBtn(label, className, handler) {
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'wb-btn wb-btn-sm ' + (className || '');
        button.textContent = label;
        button.addEventListener('click', function (event) {
            if (typeof handler === 'function') handler(event, button);
        });
        return button;
    }

    function makePre(text, maxHeight) {
        var pre = makeEl('pre', 'wb-pre');
        pre.style.maxHeight = (maxHeight || 220) + 'px';
        pre.textContent = text === null || text === undefined ? '' : String(text);
        return pre;
    }

    function setText(id, text) {
        var node = $(id);
        if (node) node.textContent = text === null || text === undefined ? '' : String(text);
    }

    function fmtIsoTime(value) {
        if (!value) return '—';
        return String(value).replace('T', ' ').replace(/Z$/, '').slice(0, 16);
    }

    function fmtShortTime(value) {
        if (!value) return '—';
        var text = String(value).replace('T', ' ').replace(/Z$/, '');
        return text.length >= 16 ? text.slice(5, 16) : text;
    }

    function toDisplayJson(value) {
        if (value === null || value === undefined || value === '') return '（无）';
        if (typeof value === 'string') {
            try { return JSON.stringify(JSON.parse(value), null, 2); }
            catch (e) { return value; }
        }
        try { return JSON.stringify(value, null, 2); }
        catch (e2) { return String(value); }
    }

    function formatFileSize(bytes) {
        var size = Number(bytes) || 0;
        if (size < 1024) return size + ' B';
        if (size < 1024 * 1024) return (size / 1024).toFixed(1) + ' KB';
        return (size / (1024 * 1024)).toFixed(1) + ' MB';
    }

    function isSuccess(res) {
        return !!(res && res.ok && res.data && res.data.success);
    }

    function errorText(res, fallback) {
        if (res && res.data && res.data.error) return String(res.data.error);
        if (res && res.status === 403) return (fallback || '操作') + '失败：无权限或登录已失效（403）';
        if (res && res.status === 409) return (fallback || '操作') + '失败：存在未满足的前置条件（409）';
        if (res && res.status === 503) return (fallback || '操作') + '失败：依赖服务不可用（503）';
        return (fallback || '请求失败') + '（HTTP ' + (res ? res.status : 0) + '）';
    }

    async function requestJson(url, options) {
        var opts = Object.assign({}, options || {});
        opts.headers = Object.assign({ 'Accept': 'application/json' }, (options && options.headers) || {});
        try {
            var response = await fetch(url, opts);
            var data = null;
            try { data = await response.json(); } catch (e) { data = null; }
            return { ok: response.ok, status: response.status, data: data || {} };
        } catch (err) {
            return { ok: false, status: 0, data: { success: false, error: '网络请求失败，请检查网络后重试' } };
        }
    }

    function safeHref(value) {
        return ui.safeHref ? ui.safeHref(value) : fallbackSafeHref(value);
    }

    // ---------------------------------------------------------------------
    // 工作台状态
    // ---------------------------------------------------------------------
    var state = {
        reportsError: false,
        reports: [],
        report: null,
        detail: null,
        detailError: false,
        deliverables: [],
        deliverablesError: false,
        followups: [],
        followupsError: false,
        calcs: [],
        calcError: false,
        docsTotal: Number(WB.docsTotal) || 0,
        docsParsed: Number(WB.docsParsed) || 0,
        factsTotal: Number(WB.factsTotal) || 0,
        factsPending: Number(WB.factsPending) || 0
    };
    var taskState = { open: {}, pollTimer: null, lastTasks: [], actionBusy: {} };

    function collectLeafSections(nodes, out) {
        var result = out || [];
        (nodes || []).forEach(function (node) {
            var children = Array.isArray(node.children) ? node.children : [];
            if (children.length) {
                collectLeafSections(children, result);
            } else {
                result.push(node);
            }
        });
        return result;
    }

    function reportStatusTone(status) {
        if (status === '已完成') return 'success';
        if (status === '审核中' || status === '待确认') return 'warning';
        if (status === '编制中' || status === '资料准备中') return 'info';
        return 'neutral';
    }

    function parseTone(status) {
        if (status === '已完成') return 'success';
        if (status === '失败') return 'danger';
        if (status === '需OCR' || status === '解析中') return 'warning';
        return 'neutral';
    }

    function buildView() {
        var stages = {};
        var calcRows = state.calcError ? [] : state.calcs;
        var calcPending = calcRows.filter(function (row) {
            return row.needs_human_confirm && !row.confirmed_at;
        }).length;
        var pendingTotal = state.factsPending + calcPending;

        // 资料
        if (state.docsTotal === 0) {
            stages.docs = { state: 'pending', text: '待上传资料' };
        } else if (state.docsParsed >= state.docsTotal) {
            stages.docs = { state: 'done', text: '已解析 ' + state.docsParsed + ' 份' };
        } else if (state.docsParsed > 0) {
            stages.docs = { state: 'active', text: '已解析 ' + state.docsParsed + '/' + state.docsTotal + ' 份' };
        } else {
            stages.docs = { state: 'active', text: '待解析 ' + state.docsTotal + ' 份' };
        }

        // 事实 / 计算
        if (pendingTotal > 0) {
            stages.facts = { state: 'warn', text: '待确认 ' + pendingTotal + ' 项' };
        } else if (state.calcError && state.factsTotal === 0) {
            stages.facts = { state: 'neutral', text: '计算记录暂不可用' };
        } else if (state.factsTotal > 0 || calcRows.length > 0) {
            var factParts = [];
            if (state.factsTotal > 0) factParts.push('事实 ' + state.factsTotal + ' 条');
            if (calcRows.length > 0) factParts.push('计算 ' + calcRows.length + ' 条');
            stages.facts = {
                state: 'done',
                text: factParts.join(' · ') + (state.calcError ? ' · 计算暂不可用' : '')
            };
        } else {
            stages.facts = { state: 'pending', text: '暂无事实与计算' };
        }

        var leaves = [];
        if (state.report && state.detail && Array.isArray(state.detail.sections)) {
            leaves = collectLeafSections(state.detail.sections, []);
        }
        var reviewed = leaves.filter(function (section) {
            return REVIEWED_SECTION_STATES.indexOf(section.section_status) >= 0;
        }).length;
        var pendingReview = leaves.filter(function (section) {
            return section.section_status === '待人工审核';
        }).length;
        var total = leaves.length;
        var effective = state.deliverables.filter(function (row) {
            return EFFECTIVE_DELIVERABLE_STATES.indexOf(row.deliverable_status) >= 0;
        });
        var archived = state.deliverables.filter(function (row) {
            return row.deliverable_status === '已归档';
        });
        var followupPending = state.followups.filter(function (row) {
            return row.status === '待跟进';
        }).length;
        var followupDone = state.followups.filter(function (row) {
            return row.status === '已跟进';
        }).length;

        if (state.reportsError) {
            stages.sections = { state: 'neutral', text: '暂不可用' };
            stages.review = { state: 'neutral', text: '暂不可用' };
            stages.deliverables = { state: 'neutral', text: '暂不可用' };
            stages.archive = { state: 'neutral', text: '暂不可用' };
        } else if (!state.report) {
            stages.sections = { state: 'pending', text: '尚未创建报告' };
            stages.review = { state: 'pending', text: '—' };
            stages.deliverables = { state: 'pending', text: '未生成' };
            stages.archive = { state: 'pending', text: '—' };
        } else {
            if (state.detailError) {
                stages.sections = { state: 'neutral', text: '章节暂不可用' };
                stages.review = { state: 'neutral', text: '暂不可用' };
            } else if (total === 0) {
                stages.sections = { state: 'active', text: '待初始化章节' };
                stages.review = { state: 'pending', text: '暂无章节' };
            } else {
                stages.sections = reviewed >= total
                    ? { state: 'done', text: '已审核 ' + reviewed + '/' + total }
                    : { state: 'active', text: '已审核 ' + reviewed + '/' + total };
                if (pendingReview > 0) {
                    stages.review = { state: 'warn', text: '待审核 ' + pendingReview + ' 章' };
                } else if (reviewed >= total) {
                    stages.review = { state: 'done', text: '全部已审核' };
                } else {
                    stages.review = { state: 'pending', text: '暂无待审' };
                }
            }

            if (state.deliverablesError) {
                stages.deliverables = { state: 'neutral', text: '成果暂不可用' };
            } else if (archived.length) {
                stages.deliverables = { state: 'done', text: '已归档 ' + archived.length + ' 份' };
            } else if (effective.length) {
                stages.deliverables = { state: 'active', text: '已生成，待归档' };
            } else {
                stages.deliverables = { state: 'pending', text: '未生成' };
            }

            if (archived.length) {
                if (state.followupsError) {
                    stages.archive = { state: 'done', text: '已归档 · 跟进暂不可用' };
                } else if (followupPending > 0) {
                    stages.archive = { state: 'active', text: '已归档 · 待跟进 ' + followupPending };
                } else if (followupDone > 0) {
                    stages.archive = { state: 'done', text: '已归档 · 已跟进' };
                } else {
                    stages.archive = { state: 'done', text: '已归档' };
                }
            } else if (!state.deliverablesError && effective.length) {
                stages.archive = { state: 'pending', text: '待归档' };
            } else {
                stages.archive = { state: 'pending', text: '—' };
            }
        }

        var action;
        if (state.reportsError) {
            action = {
                title: '进度暂不可用，请刷新',
                desc: '报告进度读取失败。请刷新页面重试；也可以直接打开报告工作区继续操作。',
                cta: '打开报告工作区',
                href: REPORT_BASE
            };
        } else if (!state.report) {
            action = {
                title: '还没有可研报告',
                desc: '先创建可研报告，系统会按 304 号大纲初始化章节，再逐章编制与送审。',
                cta: '开始编制报告',
                href: REPORT_BASE
            };
        } else {
            var rid = state.report.id;
            var reportUrl = REPORT_BASE + '/' + rid;
            var firstPending = leaves.filter(function (section) {
                return section.section_status === '待人工审核';
            })[0];
            if (!state.detailError && pendingReview > 0) {
                action = {
                    title: '审核 ' + pendingReview + ' 个待审章节',
                    desc: '这些章节已提交人工审核；通过后才计入已审核，退回则回到编制。',
                    cta: '审核 ' + pendingReview + ' 个待审章节',
                    href: firstPending ? (reportUrl + '#sec-' + firstPending.id) : reportUrl
                };
            } else if (!state.detailError && total > 0 && reviewed >= total && effective.length === 0) {
                action = {
                    title: '生成正式成果',
                    desc: '所有章节已审核。进入工作区生成 Word 正式成果，并按需转 PDF、归档。',
                    cta: '生成正式成果',
                    href: reportUrl + '#deliverables'
                };
            } else {
                var desc;
                if (state.detailError) {
                    desc = '章节与审核进度暂时读取失败；可刷新本页，或进入报告工作区重试。';
                } else if (total === 0) {
                    desc = '报告还没有章节，进入工作区初始化章节大纲后开始编制。';
                } else if (reviewed >= total) {
                    desc = '全部章节已审核。可继续修订报告，或查看成果与跟进记录。';
                } else if (reviewed > 0) {
                    desc = '章节已审核 ' + reviewed + '/' + total + '，继续编制或送审剩余章节。';
                } else {
                    desc = '继续编写章节，完成后提交人工审核。';
                }
                action = { title: '继续编制报告', desc: desc, cta: '继续编制报告', href: reportUrl };
            }
        }
        action.href = safeHref(action.href);

        var currentStage = null;
        if (!state.reportsError) {
            for (var i = 0; i < STAGE_ORDER.length; i += 1) {
                var key = STAGE_ORDER[i];
                if (stages[key] && stages[key].state !== 'done') {
                    currentStage = key;
                    break;
                }
            }
        }
        return {
            stages: stages,
            leaves: leaves,
            total: total,
            reviewed: reviewed,
            pendingReview: pendingReview,
            effective: effective,
            action: action,
            currentStage: currentStage
        };
    }

    function renderStages(view) {
        STAGE_ORDER.forEach(function (key) {
            var item = document.querySelector('.wb-stage[data-stage="' + key + '"]');
            if (!item) return;
            var data = view.stages[key] || { state: 'neutral', text: '—' };
            item.setAttribute('data-state', data.state);
            var status = item.querySelector('.wb-stage-status');
            if (status) status.textContent = data.text;
            var isCurrent = key === view.currentStage;
            item.setAttribute('data-current', isCurrent ? 'true' : 'false');
            if (isCurrent) item.setAttribute('aria-current', 'step');
            else item.removeAttribute('aria-current');
        });
    }

    function renderNextStep(view) {
        var hint = $('wbStageHint');
        var card = $('reportCard');
        if (hint) {
            if (state.reportsError) hint.textContent = '进度暂不可用，请刷新';
            else if (!card) hint.textContent = state.report ? ('当前报告：' + (state.report.report_status || '—')) : '尚未创建报告';
            else hint.textContent = '下一步：' + view.action.title;
        }
        if (!card) return;

        setText('wbNextTitle', view.action.title);
        setText('wbNextDesc', view.action.desc);
        var link = $('wbNextLink');
        if (link) {
            link.href = view.action.href;
            link.textContent = view.action.cta;
            link.hidden = false;
        }

        var statusEl = $('wbReportStatus');
        if (state.reportsError) {
            setText('wbReportName', '加载失败');
            if (statusEl) { statusEl.textContent = '—'; statusEl.setAttribute('data-tone', 'neutral'); }
            setText('wbReportVersion', '—');
            setText('wbReportReview', '—');
            setText('wbReportDeliverable', '—');
            return;
        }
        if (!state.report) {
            setText('wbReportName', '尚未创建报告');
            if (statusEl) { statusEl.textContent = '—'; statusEl.setAttribute('data-tone', 'neutral'); }
            setText('wbReportVersion', '—');
            setText('wbReportReview', '—');
            setText('wbReportDeliverable', '—');
            return;
        }
        setText('wbReportName', state.report.report_name || ('报告 #' + state.report.id));
        if (statusEl) {
            statusEl.textContent = state.report.report_status || '—';
            statusEl.setAttribute('data-tone', reportStatusTone(state.report.report_status));
        }
        setText('wbReportVersion', state.report.current_version || '—');
        if (state.detailError) {
            setText('wbReportReview', '—');
        } else {
            setText('wbReportReview', view.reviewed + ' / ' + view.total
                + (view.pendingReview > 0 ? '（待审 ' + view.pendingReview + '）' : ''));
        }
        if (state.deliverablesError) {
            setText('wbReportDeliverable', '暂不可用');
        } else if (state.deliverables.length) {
            var latest = state.deliverables[0] || {};
            setText('wbReportDeliverable', (latest.deliverable_code || ('#' + latest.id)) + ' · ' + (latest.deliverable_status || '—'));
        } else {
            setText('wbReportDeliverable', '尚未生成');
        }
    }

    function refreshView() {
        var view = buildView();
        renderStages(view);
        renderNextStep(view);
    }

    // ---------------------------------------------------------------------
    // 阶段进度数据加载（失败降级，不阻塞页面其它区域）
    // ---------------------------------------------------------------------
    async function loadProgress() {
        var calcPromise = requestJson(URLS.calculations || ('/api/service/projects/' + PID + '/calculations'));
        var reportsPromise = requestJson(URLS.reports || ('/api/ai/projects/' + PID + '/reports'));

        var calcRes = await calcPromise;
        if (isSuccess(calcRes)) {
            state.calcError = false;
            state.calcs = Array.isArray(calcRes.data.data) ? calcRes.data.data : [];
        } else {
            state.calcError = true;
            state.calcs = [];
        }
        renderCalcs();

        var reportsRes = await reportsPromise;
        if (!isSuccess(reportsRes)) {
            state.reportsError = true;
            state.reports = [];
            state.report = null;
            state.detail = null;
            state.detailError = false;
            state.deliverables = [];
            state.deliverablesError = false;
            state.followups = [];
            state.followupsError = false;
            refreshView();
            return;
        }
        state.reportsError = false;
        state.reports = Array.isArray(reportsRes.data.data) ? reportsRes.data.data : [];
        state.report = state.reports.length ? state.reports[0] : null;
        state.detail = null;
        state.detailError = false;
        state.deliverables = [];
        state.deliverablesError = false;
        state.followups = [];
        state.followupsError = false;
        if (state.report) {
            var rid = state.report.id;
            var results = await Promise.all([
                requestJson('/api/ai/reports/' + rid),
                requestJson('/api/ai/reports/' + rid + '/deliverables'),
                requestJson('/api/ai/reports/' + rid + '/followups')
            ]);
            var detailRes = results[0];
            var deliverablesRes = results[1];
            var followupsRes = results[2];
            if (isSuccess(detailRes)) {
                state.detail = detailRes.data.data || {};
                state.detailError = false;
                if (state.detail.report) state.report = Object.assign({}, state.report, state.detail.report);
            } else {
                state.detailError = true;
            }
            if (isSuccess(deliverablesRes)) {
                state.deliverables = Array.isArray(deliverablesRes.data.data) ? deliverablesRes.data.data : [];
                state.deliverablesError = false;
            } else {
                state.deliverablesError = true;
            }
            if (isSuccess(followupsRes)) {
                state.followups = Array.isArray(followupsRes.data.data) ? followupsRes.data.data : [];
                state.followupsError = false;
            } else {
                state.followupsError = true;
            }
        }
        refreshView();
    }

    // ---------------------------------------------------------------------
    // 计算记录（加载 / 渲染 / 确认）
    // ---------------------------------------------------------------------
    function calcNeedsConfirm(row) {
        return !!(row && row.needs_human_confirm && !row.confirmed_at);
    }

    function calcSummary(row) {
        var d = row.display_result || {};
        if (row.engine === 'investment') {
            return d.fees_total_wan !== null && d.fees_total_wan !== undefined
                ? ('其他费用五项合计 ' + d.fees_total_wan + ' 万元') : '—';
        }
        if (row.engine === 'finance') {
            return d.irr_display
                ? ('IRR ' + d.irr_display + ' / 回收期 ' + (d.payback_display || '—')) : '—';
        }
        if (row.engine === 'energy') {
            return d.total_eq_tce !== null && d.total_eq_tce !== undefined
                ? ('当量值合计 ' + d.total_eq_tce + ' tce') : '—';
        }
        return '—';
    }

    function renderCalcs() {
        var wrap = $('calcsTableWrap');
        if (!wrap) return;
        clear(wrap);
        if (state.calcError) {
            wrap.appendChild(makeEl('p', 'wb-text-danger wb-empty', '计算记录加载失败，请刷新重试。'));
            return;
        }
        if (!state.calcs.length) {
            wrap.appendChild(makeEl('p', 'wb-empty', '暂无计算记录。AI 任务或预览试算产生记录后在此展示。'));
            return;
        }
        var canManage = !!WB.canManageFacts;
        var tableWrap = makeEl('div', 'wb-table-wrap');
        var table = makeEl('table', 'wb-table');
        var caption = makeEl('caption', 'wb-visually-hidden', '项目计算记录');
        table.appendChild(caption);
        var thead = document.createElement('thead');
        var headRow = document.createElement('tr');
        ['引擎', '口径版本', '结果摘要', '状态', '时间'].forEach(function (label) {
            var th = makeEl('th', '', label);
            th.scope = 'col';
            headRow.appendChild(th);
        });
        if (canManage) {
            var opTh = makeEl('th', '', '操作');
            opTh.scope = 'col';
            headRow.appendChild(opTh);
        }
        thead.appendChild(headRow);
        table.appendChild(thead);
        var tbody = document.createElement('tbody');
        state.calcs.forEach(function (row) {
            var tr = document.createElement('tr');
            tr.appendChild(makeEl('td', '', CALC_ENGINE_NAMES[row.engine] || row.engine || '—'));
            var verTd = makeEl('td');
            verTd.appendChild(makeEl('small', 'wb-muted', row.formula_version || '—'));
            tr.appendChild(verTd);
            var summaryTd = makeEl('td');
            var summaryText = row.status === '成功' ? calcSummary(row) : (row.error_code || '失败');
            summaryTd.appendChild(makeEl('small', '', summaryText));
            if (row.status !== '成功' && row.error_message) {
                summaryTd.appendChild(makeEl('small', 'wb-muted wb-block-hint', row.error_message));
            }
            tr.appendChild(summaryTd);
            var statusTd = makeEl('td');
            var needsConfirm = calcNeedsConfirm(row);
            var tone = row.status === '成功' ? (needsConfirm ? 'warning' : 'success') : 'danger';
            var statusText = row.status === '成功' ? (needsConfirm ? '需人工确认' : '成功') : '失败';
            var badge = makeEl('span', 'wb-badge', statusText);
            badge.setAttribute('data-tone', tone);
            statusTd.appendChild(badge);
            tr.appendChild(statusTd);
            var timeTd = makeEl('td');
            timeTd.appendChild(makeEl('small', 'wb-muted', fmtIsoTime(row.created_at)));
            tr.appendChild(timeTd);
            if (canManage) {
                var opsTd = makeEl('td');
                if (needsConfirm) {
                    var confirmBtn = makeBtn('确认', 'wb-btn-outline', function (event, btn) {
                        confirmCalc(row.id, btn);
                    });
                    opsTd.appendChild(confirmBtn);
                } else if (row.confirmed_at) {
                    opsTd.appendChild(makeEl('small', 'wb-muted', '已确认'));
                } else {
                    opsTd.appendChild(makeEl('small', 'wb-muted', '—'));
                }
                tr.appendChild(opsTd);
            }
            tbody.appendChild(tr);
        });
        table.appendChild(tbody);
        tableWrap.appendChild(table);
        wrap.appendChild(tableWrap);
    }

    async function reloadCalculations() {
        var res = await requestJson(URLS.calculations || ('/api/service/projects/' + PID + '/calculations'));
        if (isSuccess(res)) {
            state.calcError = false;
            state.calcs = Array.isArray(res.data.data) ? res.data.data : [];
        } else {
            state.calcError = true;
            state.calcs = [];
        }
        renderCalcs();
        refreshView();
    }

    async function confirmCalc(recordId, button) {
        var ok = await ui.confirm({
            title: '确认计算记录',
            message: '确认已核实该计算记录的参数缺口？修正后须重新发起计算，本操作不改变数值。',
            confirmText: '确认',
            cancelText: '取消'
        });
        if (!ok) return;
        await ui.busy(button || null, async function () {
            var res = await requestJson('/api/service/calculations/' + recordId + '/confirm', { method: 'POST' });
            if (!isSuccess(res)) {
                ui.toast(errorText(res, '确认失败'), 'error', 6000);
                return;
            }
            ui.toast('计算记录已确认', 'success');
            await reloadCalculations();
        });
    }

    // ---------------------------------------------------------------------
    // 资料文件：上传、解析
    // ---------------------------------------------------------------------
    var selectedFiles = [];
    var fileInputClicked = false;

    function initUpload() {
        var uploadArea = $('uploadArea');
        var fileInput = $('files');
        var filePreview = $('filePreview');
        var uploadForm = $('uploadForm');
        var uploadBtn = $('uploadBtn');
        if (!uploadArea || !fileInput || !uploadForm) return;

        window.openFileDialog = function () {
            if (fileInputClicked) return;
            fileInputClicked = true;
            fileInput.click();
            window.setTimeout(function () { fileInputClicked = false; }, 150);
        };

        uploadArea.addEventListener('click', function (event) {
            var target = event.target;
            if (target && target.closest && target.closest('button, a, input, label, select')) return;
            window.openFileDialog();
        });
        uploadArea.addEventListener('dragover', function (event) {
            event.preventDefault();
            uploadArea.classList.add('is-dragover');
        });
        uploadArea.addEventListener('dragleave', function (event) {
            event.preventDefault();
            uploadArea.classList.remove('is-dragover');
        });
        uploadArea.addEventListener('drop', function (event) {
            event.preventDefault();
            event.stopPropagation();
            uploadArea.classList.remove('is-dragover');
            if (event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files.length) {
                updateFileList(Array.prototype.slice.call(event.dataTransfer.files));
            }
        });
        fileInput.addEventListener('change', function () {
            updateFileList(Array.prototype.slice.call(fileInput.files || []));
        });

        function fileIconClass(name) {
            var ext = String(name || '').split('.').pop().toLowerCase();
            if (ext === 'pdf') return 'bi bi-file-earmark-pdf wb-file-icon--pdf';
            if (ext === 'doc' || ext === 'docx') return 'bi bi-file-earmark-word wb-file-icon--word';
            if (ext === 'xls' || ext === 'xlsx') return 'bi bi-file-earmark-excel wb-file-icon--excel';
            if (['png', 'jpg', 'jpeg', 'gif', 'webp'].indexOf(ext) >= 0) return 'bi bi-file-earmark-image wb-file-icon--image';
            if (['zip', 'rar', '7z'].indexOf(ext) >= 0) return 'bi bi-file-earmark-zip wb-file-icon--zip';
            return 'bi bi-file-earmark-text';
        }

        function updateFileList(files) {
            selectedFiles = files || [];
            if (filePreview) {
                clear(filePreview);
                selectedFiles.forEach(function (file, index) {
                    var item = makeEl('div', 'wb-file-preview-item');
                    var icon = document.createElement('i');
                    icon.className = fileIconClass(file.name);
                    icon.setAttribute('aria-hidden', 'true');
                    var name = makeEl('span', 'wb-file-preview-name', file.name);
                    var size = makeEl('span', 'wb-file-preview-size', formatFileSize(file.size));
                    var removeBtn = document.createElement('button');
                    removeBtn.type = 'button';
                    removeBtn.className = 'wb-icon-btn';
                    removeBtn.setAttribute('aria-label', '移除 ' + file.name);
                    removeBtn.textContent = '移除';
                    removeBtn.addEventListener('click', function (event) {
                        event.stopPropagation();
                        var next = selectedFiles.slice();
                        next.splice(index, 1);
                        updateFileList(next);
                    });
                    item.appendChild(icon);
                    item.appendChild(name);
                    item.appendChild(size);
                    item.appendChild(removeBtn);
                    filePreview.appendChild(item);
                });
            }
            if (uploadBtn) uploadBtn.disabled = false;
            if (selectedFiles.length && typeof DataTransfer !== 'undefined') {
                try {
                    var dataTransfer = new DataTransfer();
                    selectedFiles.forEach(function (file) { dataTransfer.items.add(file); });
                    fileInput.files = dataTransfer.files;
                } catch (e) { /* 浏览器不支持时仍可依赖 change 事件已选中的文件 */ }
            }
        }

        window.clearFileList = function () {
            selectedFiles = [];
            updateFileList([]);
            try { fileInput.value = ''; } catch (e) { /* 忽略 */ }
            if (filePreview) clear(filePreview);
        };

        uploadForm.addEventListener('submit', function (event) {
            if (!selectedFiles.length) {
                event.preventDefault();
                ui.toast('请先选择要上传的文件', 'warning');
                return;
            }
            if (uploadBtn) {
                uploadBtn.disabled = true;
                uploadBtn.setAttribute('aria-busy', 'true');
                uploadBtn.textContent = '上传中…';
            }
        });
    }

    async function parseAttachment(fileId, button) {
        var ok = await ui.confirm({
            title: '解析文件',
            message: '开始解析该文件？原文件不会被修改，解析结果仅用于提取资料与候选事实。',
            confirmText: '开始解析',
            cancelText: '取消'
        });
        if (!ok) return;
        var finishedTask = null;
        try {
            await ui.busy(button || null, async function () {
                var res = await requestJson('/api/ai/files/' + fileId + '/parse', { method: 'POST' });
                if (!isSuccess(res)) {
                    ui.toast(errorText(res, '解析失败'), 'error', 6000);
                    return;
                }
                finishedTask = res.data.data || {};
            });
        } catch (err) {
            ui.toast('解析失败：' + (err && err.message ? err.message : '请稍后重试'), 'error', 6000);
            return;
        }
        if (finishedTask) {
            var failed = finishedTask.status === '失败';
            ui.toast('解析结果：' + (finishedTask.status || '已提交'), failed ? 'error' : 'success', failed ? 6000 : 3500);
            applyParseResult(fileId, finishedTask);
        }
    }

    function applyParseResult(fileId, task) {
        var item = document.querySelector('[data-wb-file="' + Number(fileId) + '"]');
        if (!item) return;
        var status = task.status || '已完成';
        item.setAttribute('data-parse-status', status);
        var badge = item.querySelector('[data-parse-badge]');
        if (badge) {
            badge.textContent = status;
            badge.setAttribute('data-tone', parseTone(status));
        }
        var errorEl = item.querySelector('[data-parse-error]');
        if (errorEl) {
            errorEl.textContent = task.error_message || '';
            errorEl.hidden = !task.error_message;
        }
        var label = item.querySelector('[data-parse-btn-label]');
        if (label) label.textContent = (status === '失败' || status === '需OCR') ? '重新解析' : '解析';
        var files = document.querySelectorAll('[data-wb-file]');
        var parsed = 0;
        Array.prototype.forEach.call(files, function (el) {
            if (el.getAttribute('data-parse-status') === '已完成') parsed += 1;
        });
        state.docsTotal = files.length;
        state.docsParsed = parsed;
        setText('wbParsedCount', String(parsed));
        setText('wbTotalDocs', String(files.length));
        refreshView();
    }

    // ---------------------------------------------------------------------
    // 候选事实：确认 / 退回 / 批量确认 / 行内编辑
    // ---------------------------------------------------------------------
    function adjustFactsPending(delta) {
        if (!delta) return;
        state.factsPending = Math.max(0, state.factsPending + delta);
        setText('wbFactsPending', String(state.factsPending));
        refreshView();
    }

    async function factAction(factId, action) {
        if (action !== 'verify' && action !== 'revert') return;
        var badge = $('factStatus' + factId);
        var previous = badge ? badge.textContent.trim() : '';
        var ops = $('factOps' + factId);
        var button = ops ? ops.querySelector('button') : null;
        await ui.busy(button || null, async function () {
            var res = await requestJson('/api/ai/facts/' + factId + '/' + action, { method: 'POST' });
            if (!isSuccess(res)) {
                ui.toast(errorText(res, '操作失败'), 'error', 6000);
                return;
            }
            var data = res.data.data || {};
            var nextStatus = data.verification_status || (action === 'verify' ? '已确认' : '待确认');
            if (window.applyFactStatus) window.applyFactStatus(factId, nextStatus);
            adjustFactsPending((nextStatus !== '已确认' ? 1 : 0) - (previous !== '已确认' ? 1 : 0));
            ui.toast(action === 'verify' ? '已确认为正式事实' : '已退回为待确认', 'success');
        });
    }

    async function verifyAllFacts(button) {
        var btn = button || $('verifyAllBtn');
        if (!btn) return;
        var ids = [];
        try { ids = JSON.parse(btn.dataset.ids || '[]'); } catch (e) { ids = []; }
        if (!Array.isArray(ids) || !ids.length) return;
        var ok = await ui.confirm({
            title: '全部确认',
            message: '将 ' + ids.length + ' 条待确认事实全部确认为正式事实？确认后可在每行「退回」撤销。',
            confirmText: '全部确认',
            cancelText: '取消'
        });
        if (!ok) return;
        await ui.busy(btn, async function () {
            var url = btn.dataset.api || URLS.factsBatch || ('/api/ai/projects/' + PID + '/facts/verify-batch');
            var res = await requestJson(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ fact_ids: ids })
            });
            if (!isSuccess(res)) {
                ui.toast(errorText(res, '批量确认失败'), 'error', 6000);
                return;
            }
            var data = res.data.data || {};
            ids.forEach(function (id) {
                if (window.applyFactStatus) window.applyFactStatus(id, '已确认');
            });
            var verified = (data.verified !== undefined && data.verified !== null) ? Number(data.verified) : ids.length;
            adjustFactsPending(-(verified || 0));
            ui.toast('已确认 ' + verified + ' 条' + (data.skipped ? '，跳过 ' + data.skipped + ' 条' : ''), 'success');
        });
    }

    function restoreFactCell(cell, raw, unit) {
        var value = (raw !== undefined && raw !== null && raw !== '') ? String(raw) : '—';
        cell.replaceChildren(document.createTextNode(value + (unit ? ' ' + unit : '')));
        cell.dataset.raw = raw === undefined || raw === null ? '' : String(raw);
    }

    function editFact(factId) {
        var cell = $('factValue' + factId);
        if (!cell) return;
        var existingInput = cell.querySelector('input');
        if (existingInput) { existingInput.focus(); return; }
        var unit = cell.dataset.unit || '';
        var raw = cell.dataset.raw || '';
        var badge = $('factStatus' + factId);
        var previous = badge ? badge.textContent.trim() : '';
        var editor = makeEl('div', 'wb-fact-editor');
        var input = document.createElement('input');
        input.type = 'text';
        input.className = 'wb-input wb-input-sm';
        input.value = raw;
        input.setAttribute('aria-label', '新的事实值');
        var actions = makeEl('div', 'wb-row-actions');
        var saveBtn = makeBtn('保存', 'wb-btn-primary', function () {
            saveFactEdit(factId, cell, input, saveBtn, previous);
        });
        var cancelBtn = makeBtn('取消', 'wb-btn-outline', function () {
            restoreFactCell(cell, cell.dataset.raw || '', cell.dataset.unit || '');
        });
        actions.appendChild(saveBtn);
        actions.appendChild(cancelBtn);
        editor.appendChild(input);
        if (unit) editor.appendChild(makeEl('span', 'wb-muted wb-fact-unit', unit));
        editor.appendChild(actions);
        cell.replaceChildren(editor);
        input.addEventListener('keydown', function (event) {
            if (event.key === 'Enter') {
                event.preventDefault();
                saveFactEdit(factId, cell, input, saveBtn, previous);
            } else if (event.key === 'Escape') {
                event.preventDefault();
                restoreFactCell(cell, cell.dataset.raw || '', cell.dataset.unit || '');
            }
        });
        input.focus();
    }

    async function saveFactEdit(factId, cell, input, saveBtn, previousStatus) {
        var value = input.value.trim();
        if (!value) {
            ui.toast('请输入新的事实值', 'warning');
            input.focus();
            return;
        }
        await ui.busy(saveBtn, async function () {
            var res = await requestJson('/api/ai/facts/' + factId, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ fact_value: value })
            });
            if (!isSuccess(res)) {
                ui.toast(errorText(res, '编辑失败'), 'error', 6000);
                return;
            }
            var data = res.data.data || {};
            var nextStatus = data.verification_status || previousStatus || '待确认';
            var raw = (data.fact_value !== undefined && data.fact_value !== null) ? String(data.fact_value) : value;
            restoreFactCell(cell, raw, cell.dataset.unit || '');
            if (window.applyFactStatus) window.applyFactStatus(factId, nextStatus);
            adjustFactsPending((nextStatus !== '已确认' ? 1 : 0) - (previousStatus !== '已确认' ? 1 : 0));
            ui.toast('事实已保存', 'success');
        });
    }

    // ---------------------------------------------------------------------
    // AI 任务：列表 / 结果 / 引用 / 取消、继续、重试 / 高级发起
    // ---------------------------------------------------------------------
    function taskTone(status) {
        if (status === '已完成') return 'success';
        if (status === '失败') return 'danger';
        if (status === '等待人工') return 'warning';
        if (status === '执行中' || status === '排队中') return 'info';
        return 'neutral';
    }

    function canManageTask(task) {
        if (WB.role === 'admin' || WB.isOwner) return true;
        return Number(task && task.initiator_user_id) === Number(WB.currentUserId);
    }

    function renderTaskRows(tasks) {
        var tbody = $('aiTaskTbody');
        if (!tbody) return;
        clear(tbody);
        tasks.forEach(function (task) {
            var tr = makeEl('tr', 'wb-task-row');
            tr.setAttribute('data-task-id', String(task.id));
            var taskTd = makeEl('td');
            taskTd.appendChild(makeEl('span', 'wb-task-name', task.task_name || ('任务 #' + task.id)));
            var meta = makeEl('span', 'wb-task-meta');
            meta.appendChild(makeEl('span', 'wb-task-id', '#' + task.id));
            meta.appendChild(document.createTextNode(' · ' + (task.task_type || '')));
            taskTd.appendChild(meta);
            tr.appendChild(taskTd);

            var statusTd = makeEl('td');
            var badge = makeEl('span', 'wb-badge', task.status || '—');
            badge.setAttribute('data-task-status', '');
            badge.setAttribute('data-tone', taskTone(task.status));
            statusTd.appendChild(badge);
            tr.appendChild(statusTd);

            var summaryTd = makeEl('td', 'wb-task-summary');
            if (task.error_message) {
                summaryTd.appendChild(makeEl('span', 'wb-text-danger', task.error_message));
            } else if (task.result_summary) {
                summaryTd.textContent = String(task.result_summary).slice(0, 160);
            } else {
                summaryTd.appendChild(makeEl('span', 'wb-muted', '—'));
            }
            tr.appendChild(summaryTd);

            var timeTd = makeEl('td');
            timeTd.appendChild(makeEl('small', 'wb-muted', fmtShortTime(task.created_at)));
            tr.appendChild(timeTd);

            var opsTd = makeEl('td');
            var ops = makeEl('div', 'wb-row-actions');
            ops.appendChild(makeBtn('查看结果', 'wb-btn-outline', function () { viewTaskResult(task.id); }));
            ops.appendChild(makeBtn('引用', 'wb-btn-outline', function () { showCitations(task.id); }));
            if (canManageTask(task)) {
                if (['待执行', '排队中', '等待人工'].indexOf(task.status) >= 0) {
                    ops.appendChild(makeBtn('取消', 'wb-btn-outline-danger', function (event, btn) {
                        aiTaskAction(task.id, 'cancel', btn);
                    }));
                }
                if (task.status === '等待人工') {
                    ops.appendChild(makeBtn('确认继续', 'wb-btn-success', function (event, btn) {
                        aiTaskAction(task.id, 'resume', btn);
                    }));
                }
                if (task.status === '失败' || task.status === '已取消') {
                    ops.appendChild(makeBtn('重试', 'wb-btn-outline', function (event, btn) {
                        aiTaskAction(task.id, 'retry', btn);
                    }));
                }
            }
            opsTd.appendChild(ops);
            tr.appendChild(opsTd);
            tbody.appendChild(tr);

            var resultRow = makeEl('tr', 'wb-task-result-row');
            resultRow.id = 'taskResultRow' + task.id;
            resultRow.setAttribute('data-task-result', String(task.id));
            resultRow.hidden = true;
            var resultTd = makeEl('td');
            resultTd.colSpan = 5;
            var body = makeEl('div', 'wb-task-result-body');
            body.id = 'taskResult' + task.id;
            resultTd.appendChild(body);
            resultRow.appendChild(resultTd);
            tbody.appendChild(resultRow);
        });
        Object.keys(taskState.open).forEach(function (id) {
            if (!taskState.open[id]) return;
            if (!$('taskResultRow' + id)) { delete taskState.open[id]; return; }
            openTaskResult(id);
        });
    }

    function scheduleTaskPoll(tasks) {
        if (taskState.pollTimer) {
            window.clearTimeout(taskState.pollTimer);
            taskState.pollTimer = null;
        }
        var list = tasks || taskState.lastTasks || [];
        taskState.lastTasks = list;
        var hasActive = list.some(function (task) {
            return ACTIVE_TASK_STATES.indexOf(task.status) >= 0;
        });
        if (!hasActive) return;
        taskState.pollTimer = window.setTimeout(function () {
            taskState.pollTimer = null;
            refreshTaskList({ silent: true });
        }, 5000);
    }

    async function refreshTaskList(options) {
        var opts = options || {};
        var base = URLS.tasks || '/api/ai/tasks';
        var res = await requestJson(base + '?project_id=' + encodeURIComponent(PID) + '&limit=20');
        if (!isSuccess(res)) {
            if (!opts.silent) ui.toast(errorText(res, '加载 AI 任务失败'), 'error', 6000);
            scheduleTaskPoll();
            return;
        }
        var tasks = Array.isArray(res.data.data) ? res.data.data : [];
        renderTaskRows(tasks);
        var wrap = $('aiTaskTableWrap');
        var empty = $('aiTaskEmpty');
        if (wrap) wrap.hidden = tasks.length === 0;
        if (empty) empty.hidden = tasks.length > 0;
        setText('wbTabTaskCount', String(tasks.length));
        scheduleTaskPoll(tasks);
    }

    async function openTaskResult(taskId) {
        var row = $('taskResultRow' + taskId);
        var box = $('taskResult' + taskId);
        if (!row || !box) return;
        row.hidden = false;
        taskState.open[taskId] = true;
        clear(box);
        box.appendChild(makeEl('div', 'wb-muted', '加载中…'));
        var res = await requestJson('/api/ai/tasks/' + taskId);
        var currentRow = $('taskResultRow' + taskId);
        var currentBox = $('taskResult' + taskId);
        if (!currentRow || !currentBox || currentRow.hidden) return;
        clear(currentBox);
        if (!isSuccess(res)) {
            currentBox.appendChild(makeEl('div', 'wb-text-danger', errorText(res, '加载任务详情失败')));
            return;
        }
        renderTaskResult(currentBox, res.data.data || {}, taskId);
    }

    function viewTaskResult(taskId) {
        var row = $('taskResultRow' + taskId);
        if (!row) return;
        if (!row.hidden) {
            row.hidden = true;
            taskState.open[taskId] = false;
            return;
        }
        openTaskResult(taskId);
    }

    async function aiTaskAction(taskId, action, button) {
        var busyKey = taskId + ':' + action;
        if (taskState.actionBusy[busyKey]) return;
        taskState.actionBusy[busyKey] = true;
        try {
            await ui.busy(button || null, async function () {
                var res = await requestJson('/api/ai/tasks/' + taskId + '/' + action, { method: 'POST' });
                if (!isSuccess(res)) {
                    ui.toast(errorText(res, '操作失败'), 'error', 6000);
                    return;
                }
                var data = res.data.data || {};
                var message = action === 'cancel' ? '任务已取消'
                    : action === 'resume' ? '任务已继续排队'
                        : action === 'retry' ? ('已创建重试任务' + (data.id ? ' #' + data.id : ''))
                            : '操作已完成';
                ui.toast(message, 'success');
                await refreshTaskList();
            });
        } finally {
            delete taskState.actionBusy[busyKey];
        }
    }

    function initTaskForm() {
        var form = $('aiTaskForm');
        if (!form) return;
        var msgBox = $('aiTaskFormMsg');
        var inputEl = $('aiTaskInput');
        var submitBtn = $('aiTaskSubmit');

        function showFormMessage(text) {
            if (!msgBox) return;
            msgBox.textContent = text || '';
            msgBox.hidden = !text;
        }

        form.addEventListener('submit', async function (event) {
            event.preventDefault();
            showFormMessage('');
            var formData = new FormData(form);
            var taskType = String(formData.get('task_type') || '').trim();
            var taskName = String(formData.get('task_name') || '').trim();
            if (!taskType || !taskName) {
                showFormMessage('请填写任务类型与任务名称。');
                ui.toast('请填写任务类型与任务名称', 'warning');
                return;
            }
            var inputPayload;
            try {
                inputPayload = JSON.parse(String(formData.get('input_json') || '{}'));
                if (!inputPayload || typeof inputPayload !== 'object' || Array.isArray(inputPayload)) {
                    throw new Error('not-object');
                }
            } catch (e) {
                showFormMessage('工作流输入必须是合法的 JSON 对象。');
                if (inputEl) {
                    inputEl.setAttribute('aria-invalid', 'true');
                    inputEl.focus();
                }
                ui.toast('工作流输入必须是合法 JSON', 'error', 6000);
                return;
            }
            if (inputEl) inputEl.removeAttribute('aria-invalid');
            await ui.busy(submitBtn || null, async function () {
                var res = await requestJson(URLS.tasks || '/api/ai/tasks', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        project_id: PID,
                        task_type: taskType,
                        task_name: taskName,
                        workflow_code: formData.get('workflow_code'),
                        priority: formData.get('priority'),
                        input_payload: inputPayload
                    })
                });
                if (!isSuccess(res)) {
                    var message = errorText(res, '创建 AI 任务失败');
                    showFormMessage(message);
                    ui.toast(message, 'error', 6000);
                    return;
                }
                var task = res.data.data || {};
                ui.toast('任务 #' + (task.id !== undefined ? task.id : '') + ' 已创建，请在任务列表查看结果', 'success');
                form.reset();
                if (inputEl) inputEl.removeAttribute('aria-invalid');
                await refreshTaskList();
            });
        });
    }

    // ---- 任务结果查看（WF-12 问题清单 / result_payload / steps / workflow_runs / logs） ----
    function parseQualityProblems(payload) {
        var outer = payload;
        if (typeof outer === 'string') {
            try { outer = JSON.parse(outer); }
            catch (e) { return { items: null, raw: payload, title: null }; }
        }
        if (!outer || typeof outer !== 'object') return { items: null, raw: payload, title: null };
        var title = outer.report_title || null;
        var problems = outer.problems;
        if (problems === undefined && Array.isArray(outer)) problems = outer;
        if (typeof problems === 'string') {
            try { problems = JSON.parse(problems); }
            catch (e2) { return { items: null, raw: problems, title: title }; }
        }
        if (problems && !Array.isArray(problems) && typeof problems === 'object') {
            if (Array.isArray(problems.problems)) problems = problems.problems;
            else if (Array.isArray(problems.items)) problems = problems.items;
        }
        if (Array.isArray(problems)) return { items: problems, raw: null, title: title };
        return {
            items: null,
            raw: problems !== undefined && problems !== null ? problems : outer,
            title: title
        };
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
        if (typeof value === 'object') return JSON.stringify(value);
        if (typeof value === 'boolean') return value ? '是' : '否';
        return String(value);
    }

    function renderQualityReviewResult(container, payload) {
        var parsed = parseQualityProblems(payload);
        if (parsed.title) container.appendChild(makeEl('div', 'wb-muted wb-small wb-block-hint', '报告：' + parsed.title));
        if (parsed.items) {
            if (!parsed.items.length) {
                container.appendChild(makeEl('div', 'wb-muted wb-small', '未发现质量问题（problems 为空）。'));
            } else {
                var wrap = makeEl('div', 'wb-table-wrap');
                var table = makeEl('table', 'wb-table wb-table-sm');
                var thead = document.createElement('thead');
                var headRow = document.createElement('tr');
                ['等级', '章节', '问题', '建议', 'need_human'].forEach(function (label) {
                    headRow.appendChild(makeEl('th', '', label));
                });
                thead.appendChild(headRow);
                table.appendChild(thead);
                var tbody = document.createElement('tbody');
                parsed.items.forEach(function (item) {
                    var tr = document.createElement('tr');
                    [
                        qualityField(item, ['level', '等级', 'severity']),
                        qualityField(item, ['section', '章节', 'section_code', 'section_title']),
                        qualityField(item, ['issue', '问题', 'problem', 'description']),
                        qualityField(item, ['suggestion', '建议', 'advice']),
                        qualityField(item, ['need_human', '需人工确认', 'requires_human'])
                    ].forEach(function (value) {
                        tr.appendChild(makeEl('td', '', qualityCellText(value)));
                    });
                    tbody.appendChild(tr);
                });
                table.appendChild(tbody);
                wrap.appendChild(table);
                container.appendChild(wrap);
            }
            var detail = document.createElement('details');
            detail.className = 'wb-details wb-details--inline';
            detail.appendChild(makeEl('summary', '', '查看原始输出'));
            detail.appendChild(makePre(toDisplayJson(payload), 180));
            container.appendChild(detail);
            return;
        }
        container.appendChild(makeEl('div', 'wb-text-warning wb-small', 'result_payload.problems 无法解析为问题清单，以下为原始输出：'));
        container.appendChild(makePre(typeof parsed.raw === 'string' ? parsed.raw : toDisplayJson(parsed.raw), 220));
    }

    function appendTechnicalDetails(container, title, value) {
        if (!Array.isArray(value) || !value.length) return;
        var details = document.createElement('details');
        details.className = 'wb-details wb-details--inline';
        details.appendChild(makeEl('summary', '', title + '（' + value.length + '）'));
        details.appendChild(makePre(JSON.stringify(value, null, 2), 200));
        container.appendChild(details);
    }

    function renderTaskResult(box, data, taskId) {
        box.appendChild(makeEl('div', 'wb-task-result-title',
            '任务 #' + (data.id !== undefined ? data.id : taskId) + ' · ' + (data.task_name || '')
            + '（' + (data.status || '') + '）'));
        if (data.workflow_code) box.appendChild(makeEl('div', 'wb-muted wb-small', '工作流：' + data.workflow_code));
        if (data.error_message) {
            box.appendChild(makeEl('div', 'wb-alert wb-alert--danger', '错误信息：' + data.error_message));
        }
        box.appendChild(makeEl('h4', 'wb-result-subtitle', '执行结果'));
        if (data.workflow_code === 'wf-12-report-quality-review') {
            renderQualityReviewResult(box, data.result_payload);
        } else if (data.result_payload !== null && data.result_payload !== undefined && data.result_payload !== '') {
            box.appendChild(makePre(toDisplayJson(data.result_payload), 260));
        } else if (data.result_summary) {
            box.appendChild(makePre(data.result_summary, 260));
        } else {
            box.appendChild(makeEl('div', 'wb-muted', '（暂无结果，任务可能尚未执行）'));
        }
        appendTechnicalDetails(box, '步骤（steps）', data.steps);
        appendTechnicalDetails(box, '工作流运行（workflow_runs）', data.workflow_runs);
        appendTechnicalDetails(box, '任务日志（logs）', data.logs);
    }

    // ---- 任务引用与知识来源（只读，来自任务详情 API） ----
    async function showCitations(taskId) {
        var panel = $('citationPanel');
        var content = $('citationContent');
        var label = $('citationTaskLabel');
        if (!panel || !content) return;
        content.textContent = '加载中…';
        panel.hidden = false;
        var res = await requestJson('/api/ai/tasks/' + taskId);
        if (!isSuccess(res)) {
            content.textContent = errorText(res, '加载引用失败');
            return;
        }
        var data = res.data.data || {};
        if (label) label.textContent = '（任务 #' + taskId + ' · ' + (data.status || '') + '）';
        clear(content);

        var cite = data.citations || { items: [], text_sources: [], note: '' };
        var items = Array.isArray(cite.items) ? cite.items : [];
        if (items.length) {
            content.appendChild(makeEl('h4', 'wb-result-subtitle', '检索命中引用'));
            var wrap = makeEl('div', 'wb-table-wrap');
            var table = makeEl('table', 'wb-table wb-table-sm');
            var thead = document.createElement('thead');
            var headRow = document.createElement('tr');
            ['来源/标题', '版本文号', '有效性', '命中片段'].forEach(function (text) {
                var th = makeEl('th', '', text);
                th.scope = 'col';
                headRow.appendChild(th);
            });
            thead.appendChild(headRow);
            table.appendChild(thead);
            var tbody = document.createElement('tbody');
            items.forEach(function (item) {
                var tr = document.createElement('tr');
                [item.title, item.version, item.validity, item.snippet].forEach(function (value) {
                    tr.appendChild(makeEl('td', '', value || '—（输出未提供）'));
                });
                tbody.appendChild(tr);
            });
            table.appendChild(tbody);
            wrap.appendChild(table);
            content.appendChild(wrap);
        } else {
            content.appendChild(makeEl('p', 'wb-muted wb-small', '本次任务未返回检索命中引用。'));
        }
        var textSources = Array.isArray(cite.text_sources) ? cite.text_sources : [];
        if (textSources.length) {
            content.appendChild(makeEl('h4', 'wb-result-subtitle', '文本来源说明'));
            textSources.forEach(function (source) {
                content.appendChild(makeEl('p', 'wb-muted wb-small', (source.label || '') + '：' + (source.text || '')));
            });
        }
        if (cite.note) content.appendChild(makeEl('p', 'wb-text-warning wb-small', cite.note));

        var kb = data.knowledge_base || { sources: [], note: '' };
        content.appendChild(makeEl('h4', 'wb-result-subtitle', '当前知识库收录来源（非本次命中）'));
        var sourceList = Array.isArray(kb.sources) ? kb.sources : [];
        if (sourceList.length) {
            var ul = document.createElement('ul');
            ul.className = 'wb-citation-list';
            sourceList.forEach(function (source) {
                ul.appendChild(makeEl('li', 'wb-small',
                    (source.name || '—') + '｜' + (source.version || '—') + '｜' + (source.validity || '—')));
            });
            content.appendChild(ul);
        } else {
            content.appendChild(makeEl('p', 'wb-muted wb-small', '暂无知识库来源。'));
        }
        if (kb.policy_standard_lookup) {
            content.appendChild(makeEl('p', 'wb-muted wb-small',
                '政策标准查询渠道：' + (kb.policy_standard_lookup.name || '—') + ' — ' + (kb.policy_standard_lookup.role || '')));
        }
        if (kb.note) content.appendChild(makeEl('p', 'wb-muted wb-small', kb.note));
    }

    // ---------------------------------------------------------------------
    // 页签（role=tab + aria-selected + 键盘 + hash）
    // ---------------------------------------------------------------------
    function initTabs() {
        var tabs = Array.prototype.slice.call(document.querySelectorAll('.wb-tab[role="tab"]'));
        if (!tabs.length) return;

        function activateTab(tab, options) {
            var opts = options || {};
            tabs.forEach(function (item) {
                var selected = item === tab;
                item.setAttribute('aria-selected', selected ? 'true' : 'false');
                item.tabIndex = selected ? 0 : -1;
                var panel = document.getElementById(item.getAttribute('aria-controls'));
                if (panel) panel.hidden = !selected;
            });
            if (opts.updateHash) {
                try {
                    var baseUrl = window.location.pathname + window.location.search;
                    window.history.replaceState(null, '', baseUrl + '#' + tab.dataset.tab);
                } catch (e) { /* 忽略 */ }
            }
            if (opts.focus) {
                try { tab.focus(); } catch (e2) { /* 忽略 */ }
            }
            if (!opts.initial && tab.dataset.tab === 'tasks') {
                refreshTaskList({ silent: true });
            }
        }

        function tabForHash() {
            var hash = String(window.location.hash || '').replace(/^#/, '').toLowerCase();
            var aliases = {
                'files': 'files', 'docs': 'files', 'materials': 'files', 'facts': 'files', 'calcs': 'files',
                'deliverables': 'deliverables', 'outputs': 'deliverables',
                'tasks': 'tasks', 'ai-tasks': 'tasks', 'archive': 'archive', 'logs': 'logs'
            };
            var key = aliases[hash];
            if (!key) return null;
            for (var i = 0; i < tabs.length; i += 1) {
                if (tabs[i].dataset.tab === key) return tabs[i];
            }
            return null;
        }

        tabs.forEach(function (tab, index) {
            tab.addEventListener('click', function () { activateTab(tab, { updateHash: true }); });
            tab.addEventListener('keydown', function (event) {
                var next = null;
                if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
                    next = tabs[(index + 1) % tabs.length];
                } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
                    next = tabs[(index - 1 + tabs.length) % tabs.length];
                } else if (event.key === 'Home') {
                    next = tabs[0];
                } else if (event.key === 'End') {
                    next = tabs[tabs.length - 1];
                }
                if (next) {
                    event.preventDefault();
                    activateTab(next, { focus: true, updateHash: true });
                }
            });
        });

        var initialTab = tabForHash() || tabs[0];
        activateTab(initialTab, { initial: true });
        window.addEventListener('hashchange', function () {
            var tab = tabForHash();
            if (tab) activateTab(tab, {});
        });
    }

    // ---------------------------------------------------------------------
    // 删除文件：使用页内确认，不用原生 confirm
    // ---------------------------------------------------------------------
    function initDeleteForms() {
        document.addEventListener('submit', function (event) {
            var form = event.target;
            if (!form || !form.matches || !form.matches('form[data-wb-confirm-delete]')) return;
            event.preventDefault();
            var filename = form.getAttribute('data-filename') || '该文件';
            var button = form.querySelector('button[type="submit"]');
            ui.confirm({
                title: '删除文件',
                message: '确定删除文件「' + filename + '」吗？删除后无法恢复。',
                confirmText: '删除',
                cancelText: '取消',
                danger: true
            }).then(function (ok) {
                if (!ok) return;
                if (button) {
                    button.disabled = true;
                    button.setAttribute('aria-busy', 'true');
                }
                if (typeof form.submit === 'function') form.submit();
            });
        });
    }

    // ---------------------------------------------------------------------
    // 初始化
    // ---------------------------------------------------------------------
    function init() {
        initTabs();
        initUpload();
        initDeleteForms();
        initTaskForm();
        // 旧页面的全局入口保留同名，供模板内联 onclick 与历史调用继续使用。
        window.openFileDialog = window.openFileDialog || function () { /* initUpload 未执行（无表单） */ };
        window.parseAttachment = parseAttachment;
        window.reparseFile = function (fileId, button) { return parseAttachment(fileId, button); };
        window.factAction = factAction;
        window.verifyAllFacts = verifyAllFacts;
        window.editFact = editFact;
        window.confirmCalc = confirmCalc;
        window.aiTaskAction = aiTaskAction;
        window.viewTaskResult = viewTaskResult;
        window.showCitations = showCitations;
        refreshTaskList({ silent: true });
        loadProgress();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
