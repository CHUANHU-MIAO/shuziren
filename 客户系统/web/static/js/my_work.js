/* ========================================
   F2「我的工作」/ my_projects 页面交互脚本
   作用域：#myWorkPage 内的筛选、分页、重复项目提示、批量上传与删除确认。
   约束：
   - 后端 / 用户文本一律经 createElement + textContent 写入，不拼接标记字符串；
   - 只调用既有接口：GET /api/projects/search、POST /project/batch_upload；
   - 依赖 base.html 已加载的 window.UI（缺失时使用本地 DOM 兜底）。
   ======================================== */
(function (window, document) {
    'use strict';

    var SEARCH_URL = '/api/projects/search';
    var UPLOAD_URL = '/project/batch_upload';
    var EXPORT_URL = '/export_my_projects';
    var DETAIL_BASE = '/project/detail/';
    var PER_PAGE = 20;

    function toText(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function el(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function clear(node) {
        while (node.firstChild) node.removeChild(node.firstChild);
    }

    function icon(name) {
        var node = document.createElement('i');
        node.className = 'bi ' + name;
        node.setAttribute('aria-hidden', 'true');
        return node;
    }

    function safeId(value) {
        var n = Number(value);
        return (isFinite(n) && n > 0 && Math.floor(n) === n) ? n : null;
    }

    function normalizeFilter(value) {
        var v = toText(value);
        return (v === '' || v === 'all') ? 'all' : v;
    }

    function init() {
        var root = document.getElementById('myWorkPage');
        if (!root) return;

        var role = root.getAttribute('data-role') || 'engineer';
        var isVisitor = role === 'visitor';
        var showDuplicates = root.getAttribute('data-show-duplicates') === '1';
        var monthNames = {};
        try {
            monthNames = JSON.parse(root.getAttribute('data-month-names') || '{}') || {};
        } catch (e) {
            monthNames = {};
        }

        var yearEl = document.getElementById('myYear');
        var monthEl = document.getElementById('myMonth');
        var settlementEl = document.getElementById('mySettlement');
        var filterForm = document.getElementById('myFilterForm');
        var filterBtn = document.getElementById('myFilterBtn');
        var resetBtn = document.getElementById('myResetBtn');
        var tbody = document.getElementById('myProjectTbody');
        var tableScroll = document.getElementById('myTableScroll');
        var emptyFiltered = document.getElementById('myEmptyFiltered');
        var emptyNone = document.getElementById('myEmptyNone');
        var statsBadge = document.getElementById('myStatsBadge');
        var countText = document.getElementById('myCountText');
        var filterInfo = document.getElementById('myFilterInfo');
        var filterBadges = document.getElementById('myFilterBadges');
        var paginationEl = document.getElementById('myPagination');
        var exportLink = document.getElementById('myExportLink');
        var uploadInput = document.getElementById('batchUploadInput');
        var uploadBtn = document.getElementById('myBatchUploadBtn');
        var dupToggle = document.getElementById('myDupToggle');
        var dupDetail = document.getElementById('dupDetail');

        if (!tbody) return;

        /* ---------- 提示与异步状态 ---------- */

        function normalizeToastType(type) {
            if (type === 'success' || type === 'info' || type === 'warning' || type === 'error') return type;
            if (type === 'danger') return 'error';
            return 'info';
        }

        function fallbackToast(message, type, duration) {
            var region = document.getElementById('myWorkToastRegion');
            if (!region) {
                region = el('div', 'mw-toast-region');
                region.id = 'myWorkToastRegion';
                region.setAttribute('aria-live', 'polite');
                (document.body || document.documentElement).appendChild(region);
            }
            while (region.children.length >= 3) {
                region.removeChild(region.firstElementChild);
            }
            var node = el('div', 'mw-toast mw-toast--' + type);
            node.setAttribute('role', (type === 'error' || type === 'warning') ? 'alert' : 'status');
            node.appendChild(el('span', 'mw-toast__text', message));
            region.appendChild(node);
            window.setTimeout(function () {
                if (node.parentNode) node.parentNode.removeChild(node);
            }, duration);
        }

        function showToast(message, type, duration) {
            var t = normalizeToastType(type);
            var ms = (typeof duration === 'number' && duration > 0)
                ? duration
                : ((t === 'warning' || t === 'error') ? 6000 : 3500);
            if (window.UI && typeof window.UI.toast === 'function') {
                window.UI.toast(toText(message), t, ms);
                return;
            }
            fallbackToast(toText(message), t, ms);
        }

        function runBusy(button, task) {
            if (button && window.UI && typeof window.UI.busy === 'function') {
                return window.UI.busy(button, task);
            }
            if (button) button.disabled = true;
            var result;
            try {
                result = task();
            } catch (err) {
                if (button) button.disabled = false;
                return Promise.reject(err);
            }
            return Promise.resolve(result).then(function (value) {
                if (button) button.disabled = false;
                return value;
            }, function (err) {
                if (button) button.disabled = false;
                throw err;
            });
        }

        function fetchJson(url, options) {
            var opts = options || {};
            opts.credentials = 'same-origin';
            return window.fetch(url, opts).then(function (response) {
                return response.text().then(function (text) {
                    var data = null;
                    try {
                        data = text ? JSON.parse(text) : null;
                    } catch (e) {
                        data = null;
                    }
                    if (!response.ok) {
                        var message = (data && data.message) ? data.message : ('请求失败（' + response.status + '）');
                        var error = new Error(message);
                        error.status = response.status;
                        throw error;
                    }
                    if (data === null) {
                        throw new Error('服务返回内容无法识别，请稍后重试');
                    }
                    return data;
                });
            });
        }

        /* ---------- 筛选状态与 URL ---------- */

        function currentFilters() {
            return {
                year: normalizeFilter(yearEl ? yearEl.value : root.getAttribute('data-filter-year')),
                month: normalizeFilter(monthEl ? monthEl.value : root.getAttribute('data-filter-month')),
                settlement: isVisitor ? 'all' : normalizeFilter(settlementEl ? settlementEl.value : root.getAttribute('data-filter-settlement'))
            };
        }

        function hasActiveFilter(filters) {
            return filters.year !== 'all' || filters.month !== 'all' || filters.settlement !== 'all';
        }

        function buildSearchQuery(filters, page) {
            var params = new URLSearchParams();
            params.set('context', 'my');
            params.set('year', filters.year);
            params.set('month', filters.month);
            params.set('settlement', filters.settlement);
            params.set('page', String(page));
            params.set('per_page', String(PER_PAGE));
            return params.toString();
        }

        function buildPageUrl(filters, page) {
            var params = new URLSearchParams();
            if (filters.year !== 'all') params.set('year', filters.year);
            if (filters.month !== 'all') params.set('month', filters.month);
            if (filters.settlement !== 'all') params.set('settlement', filters.settlement);
            if (page > 1) params.set('page', String(page));
            var qs = params.toString();
            return '/my_projects' + (qs ? '?' + qs : '');
        }

        function buildExportUrl(filters) {
            var params = new URLSearchParams();
            if (filters.year !== 'all') params.set('year', filters.year);
            if (filters.month !== 'all') params.set('month', filters.month);
            if (filters.settlement !== 'all') params.set('settlement', filters.settlement);
            var qs = params.toString();
            return EXPORT_URL + (qs ? '?' + qs : '');
        }

        function buildDuplicateViewUrl(filters) {
            var params = new URLSearchParams();
            params.set('show_duplicates', '1');
            if (filters.year !== 'all') params.set('year', filters.year);
            if (filters.month !== 'all') params.set('month', filters.month);
            if (filters.settlement !== 'all') params.set('settlement', filters.settlement);
            return '/my_projects?' + params.toString();
        }

        function filtersFromLocation() {
            var params = new URLSearchParams(window.location.search || '');
            return {
                year: normalizeFilter(params.get('year')),
                month: normalizeFilter(params.get('month')),
                settlement: isVisitor ? 'all' : normalizeFilter(params.get('settlement'))
            };
        }

        function pageFromLocation() {
            var params = new URLSearchParams(window.location.search || '');
            var page = parseInt(params.get('page'), 10);
            return (isFinite(page) && page > 0) ? page : 1;
        }

        function syncSelects(filters) {
            if (yearEl) yearEl.value = filters.year;
            if (monthEl) monthEl.value = filters.month;
            if (settlementEl) settlementEl.value = filters.settlement;
        }

        /* ---------- 行与空状态渲染（全部 DOM API + textContent） ---------- */

        function linkWithId(id, prefix, suffix, className, text) {
            var safe = safeId(id);
            if (safe === null) return el('span', className, text);
            var link = el('a', className, text);
            link.setAttribute('href', prefix + safe + suffix);
            return link;
        }

        function buildDeleteForm(projectId, name) {
            var form = el('form', 'mw-inline-form js-mw-delete');
            form.setAttribute('method', 'post');
            form.setAttribute('action', '/project/delete');
            form.setAttribute('data-project-name', name);
            var idInput = document.createElement('input');
            idInput.type = 'hidden';
            idInput.name = 'id';
            idInput.value = toText(projectId);
            form.appendChild(idInput);
            var button = el('button', 'mw-icon-btn mw-icon-btn--danger');
            button.type = 'submit';
            button.setAttribute('title', '删除项目');
            button.setAttribute('aria-label', '删除项目 ' + name);
            button.appendChild(icon('bi-trash'));
            form.appendChild(button);
            return form;
        }

        function buildRow(row) {
            var r = row || {};
            var tr = document.createElement('tr');
            var pid = safeId(r.id);
            var name = toText(r.name) || '无标题';

            var idCell = el('td');
            idCell.appendChild(el('span', 'mw-id', toText(r.id)));
            tr.appendChild(idCell);

            var dateCell = el('td');
            if (r.start_date) dateCell.appendChild(el('span', 'mw-date', toText(r.start_date)));
            else dateCell.appendChild(el('span', 'mw-muted', '未设置'));
            tr.appendChild(dateCell);

            var nameCell = el('td');
            var nameLink = linkWithId(pid, DETAIL_BASE, '#reportCard',
                'mw-project-link' + (r.has_attachment ? ' has-attachment' : ''), name);
            nameLink.setAttribute('title', '进入项目工作台：' + name);
            nameCell.appendChild(nameLink);
            tr.appendChild(nameCell);

            var serviceCell = el('td');
            var serviceText = toText(r.service_content) || '-';
            var serviceSpan = el('span', 'mw-cell-clamp', serviceText);
            serviceSpan.setAttribute('title', toText(r.service_content));
            serviceCell.appendChild(serviceSpan);
            tr.appendChild(serviceCell);

            var ownerCell = el('td');
            var ownerText = toText(r.owner) || '-';
            var ownerSpan = el('span', 'mw-cell-clamp', ownerText);
            ownerSpan.setAttribute('title', toText(r.owner));
            ownerCell.appendChild(ownerSpan);
            tr.appendChild(ownerCell);

            var investCell = el('td');
            if (r.total_investment !== null && r.total_investment !== undefined
                && r.total_investment !== '' && r.total_investment !== '-') {
                investCell.appendChild(el('strong', 'mw-num', toText(r.total_investment)));
            } else {
                investCell.appendChild(el('span', 'mw-muted', '-'));
            }
            tr.appendChild(investCell);

            if (!isVisitor) {
                var settleCell = el('td');
                if (r.payment_settlement_status) {
                    var settleClass = r.payment_settlement_status === '已结提成'
                        ? 'mw-chip mw-chip--settled' : 'mw-chip mw-chip--unsettled';
                    settleCell.appendChild(el('span', settleClass, toText(r.payment_settlement_status)));
                } else {
                    settleCell.appendChild(el('span', 'mw-muted', '-'));
                }
                tr.appendChild(settleCell);
            }

            var actionCell = el('td');
            var actions = el('div', 'mw-row-actions');
            var viewLink = linkWithId(pid, DETAIL_BASE, '#reportCard', 'mw-icon-btn', '');
            viewLink.setAttribute('title', '进入项目工作台');
            viewLink.setAttribute('aria-label', '进入项目工作台查看 ' + name);
            viewLink.appendChild(icon('bi-eye'));
            actions.appendChild(viewLink);
            if (!isVisitor) {
                var editLink = linkWithId(pid, '/project/edit/', '', 'mw-icon-btn', '');
                editLink.setAttribute('title', '编辑项目');
                editLink.setAttribute('aria-label', '编辑项目 ' + name);
                editLink.appendChild(icon('bi-pencil'));
                actions.appendChild(editLink);
                actions.appendChild(buildDeleteForm(pid === null ? '' : pid, name));
            }
            actionCell.appendChild(actions);
            tr.appendChild(actionCell);

            var toolCell = el('td');
            var tools = el('div', 'mw-tool-links');
            tools.appendChild(linkWithId(pid, '/project/', '/investment', 'mw-tool-link mw-tool-link--investment', '投资估算'));
            tools.appendChild(linkWithId(pid, '/project/', '/energy', 'mw-tool-link mw-tool-link--energy', '能耗估算'));
            tools.appendChild(linkWithId(pid, '/project/', '/finance', 'mw-tool-link mw-tool-link--finance', '财务测算'));
            toolCell.appendChild(tools);
            tr.appendChild(toolCell);

            return tr;
        }

        function renderMyRows(rows) {
            var fragment = document.createDocumentFragment();
            for (var i = 0; i < rows.length; i++) {
                fragment.appendChild(buildRow(rows[i]));
            }
            clear(tbody);
            tbody.appendChild(fragment);
        }

        function updateEmptyState(total, filters) {
            var active = hasActiveFilter(filters);
            var empty = total === 0;
            if (tableScroll) tableScroll.hidden = empty;
            if (emptyFiltered) emptyFiltered.hidden = !(empty && active);
            if (emptyNone) emptyNone.hidden = !(empty && !active);
        }

        function updateCounts(total) {
            if (statsBadge) statsBadge.textContent = '共 ' + total + ' 个项目';
        }

        function renderFilterInfo(filters, total) {
            if (countText) countText.textContent = String(total);
            if (!filterInfo) return;
            var active = hasActiveFilter(filters);
            filterInfo.hidden = !active;
            if (!filterBadges) return;
            clear(filterBadges);
            if (!active) return;
            if (filters.year !== 'all') {
                filterBadges.appendChild(el('span', 'mw-chip mw-chip--info', filters.year + '年'));
            }
            if (filters.month !== 'all') {
                var key = String(parseInt(filters.month, 10));
                filterBadges.appendChild(el('span', 'mw-chip mw-chip--info', monthNames[key] || (filters.month + '月')));
            }
            if (filters.settlement !== 'all') {
                var cls = filters.settlement === '已结提成' ? 'mw-chip mw-chip--settled' : 'mw-chip mw-chip--unsettled';
                filterBadges.appendChild(el('span', cls, filters.settlement));
            }
        }

        function updateExportLink(filters) {
            if (exportLink) exportLink.setAttribute('href', buildExportUrl(filters));
        }

        /* ---------- 分页 ---------- */

        function goToPage(page, filters) {
            if (!isFinite(page) || page < 1) return;
            runSearch(filters, page, { push: true, focusPagination: true });
        }

        function renderPagination(pg, filters, focusCurrent) {
            if (!paginationEl) return;
            clear(paginationEl);
            var total = Number(pg && pg.total);
            var totalPages = Number(pg && pg.total_pages);
            var current = Number(pg && pg.page);
            if (!isFinite(total)) total = 0;
            if (!isFinite(totalPages)) totalPages = 0;
            if (!isFinite(current) || current < 1) current = 1;
            if (total <= 0 || totalPages <= 1) {
                paginationEl.hidden = true;
                return;
            }
            paginationEl.hidden = false;
            paginationEl.appendChild(el('span', 'mw-pagination__info',
                '第 ' + current + ' / ' + totalPages + ' 页 · 共 ' + total + ' 个项目'));
            var pagesWrap = el('div', 'mw-pagination__pages');
            paginationEl.appendChild(pagesWrap);

            var currentBtn = null;

            function makeBtn(label, target, disabled, ariaLabel, extraClass) {
                var btn = el('button', 'mw-page-btn' + (extraClass ? ' ' + extraClass : ''), label);
                btn.type = 'button';
                btn.disabled = Boolean(disabled);
                if (ariaLabel) btn.setAttribute('aria-label', ariaLabel);
                if (!disabled) {
                    btn.addEventListener('click', function () {
                        goToPage(target, filters);
                    });
                }
                pagesWrap.appendChild(btn);
                return btn;
            }

            makeBtn('上一页', current - 1, !pg.has_prev, '上一页');

            var wanted = [1, totalPages];
            for (var p = current - 1; p <= current + 1; p++) {
                if (p >= 1 && p <= totalPages) wanted.push(p);
            }
            wanted.sort(function (a, b) { return a - b; });
            var unique = [];
            for (var i = 0; i < wanted.length; i++) {
                if (unique.indexOf(wanted[i]) === -1) unique.push(wanted[i]);
            }
            var last = 0;
            for (var j = 0; j < unique.length; j++) {
                var num = unique[j];
                if (num - last > 1) {
                    pagesWrap.appendChild(el('span', 'mw-page-ellipsis', '…'));
                }
                if (num === current) {
                    currentBtn = makeBtn(String(num), num, false, '第 ' + num + ' 页', 'is-current');
                    currentBtn.setAttribute('aria-current', 'page');
                } else {
                    makeBtn(String(num), num, false, '第 ' + num + ' 页');
                }
                last = num;
            }

            makeBtn('下一页', current + 1, !pg.has_next, '下一页');

            if (focusCurrent && currentBtn) {
                try { currentBtn.focus(); } catch (e) { /* 忽略焦点异常 */ }
            }
        }

        /* ---------- 查询现有接口并渲染 ---------- */

        var requestSeq = 0;

        function runSearch(filters, page, options) {
            var opts = options || {};
            var seq = ++requestSeq;
            var url = SEARCH_URL + '?' + buildSearchQuery(filters, page);
            return fetchJson(url, { method: 'GET', headers: { 'Accept': 'application/json' } })
                .then(function (data) {
                    if (seq !== requestSeq) return;
                    if (!data || data.success !== true) {
                        showToast((data && data.message) || '加载项目列表失败，请稍后重试', 'error');
                        return;
                    }
                    var rows = Array.isArray(data.rows) ? data.rows : [];
                    var pg = data.pagination || {};
                    var total = Number(pg.total);
                    if (!isFinite(total)) total = rows.length;
                    var totalPages = Number(pg.total_pages);
                    if (!isFinite(totalPages)) totalPages = 0;
                    var current = Number(pg.page);
                    if (!isFinite(current) || current < 1) current = page;
                    if (rows.length === 0 && total > 0 && totalPages >= 1 && current > totalPages) {
                        return runSearch(filters, totalPages, opts);
                    }
                    renderMyRows(rows);
                    updateEmptyState(total, filters);
                    renderFilterInfo(filters, total);
                    updateCounts(total);
                    updateExportLink(filters);
                    renderPagination(pg, filters, opts.focusPagination === true);
                    if (opts.push === true) {
                        window.history.pushState({
                            year: filters.year,
                            month: filters.month,
                            settlement: filters.settlement,
                            page: current
                        }, '', buildPageUrl(filters, current));
                    }
                })
                .catch(function (err) {
                    if (seq !== requestSeq) return;
                    var message = (err && err.status && err.message)
                        ? err.message : '加载项目列表失败，请检查网络后重试';
                    showToast(message, 'error');
                });
        }

        function doMySearch() {
            var filters = currentFilters();
            if (showDuplicates) {
                // 重复项目视图只能由服务端按重复组过滤；筛选时回到服务端以保持该视图语义。
                window.location.assign(buildDuplicateViewUrl(filters));
                return;
            }
            runBusy(filterBtn, function () {
                return runSearch(filters, 1, { push: true });
            }).catch(function () { /* 错误已由提示反馈 */ });
        }

        function resetFilters(event) {
            if (event) event.preventDefault();
            if (yearEl) yearEl.value = 'all';
            if (monthEl) monthEl.value = 'all';
            if (settlementEl) settlementEl.value = 'all';
            if (showDuplicates) {
                window.location.assign('/my_projects');
                return;
            }
            runBusy(filterBtn, function () {
                return runSearch(currentFilters(), 1, { push: true });
            }).catch(function () { /* 错误已由提示反馈 */ });
        }

        /* ---------- 重复项目提示卡 ---------- */

        if (dupToggle && dupDetail) {
            dupToggle.addEventListener('click', function () {
                var expanded = !dupDetail.classList.contains('d-none');
                if (expanded) dupDetail.classList.add('d-none');
                else dupDetail.classList.remove('d-none');
                dupToggle.setAttribute('aria-expanded', expanded ? 'false' : 'true');
            });
        }

        /* ---------- 删除确认（统一页内确认，不在模板内联脚本） ---------- */

        document.addEventListener('submit', function (event) {
            var form = event.target;
            if (!form || !form.classList || !form.classList.contains('js-mw-delete')) return;
            if (form.getAttribute('data-mw-confirmed') === '1') return;
            event.preventDefault();
            if (form.getAttribute('data-mw-pending') === '1') return;
            var name = form.getAttribute('data-project-name') || '';
            var message = '确定要删除项目' + (name ? '「' + name + '」' : '') + '吗？\n\n此操作可由管理员在回收站恢复，不会永久丢失数据。';
            form.setAttribute('data-mw-pending', '1');
            var ask;
            if (window.UI && typeof window.UI.confirm === 'function') {
                ask = window.UI.confirm({
                    title: '删除项目',
                    message: message,
                    confirmText: '删除',
                    cancelText: '取消',
                    danger: true
                });
            } else {
                ask = Promise.resolve(window.confirm(message));
            }
            Promise.resolve(ask).then(function (ok) {
                form.removeAttribute('data-mw-pending');
                if (!ok) return;
                form.setAttribute('data-mw-confirmed', '1');
                if (window.HTMLFormElement && window.HTMLFormElement.prototype
                    && typeof window.HTMLFormElement.prototype.submit === 'function') {
                    window.HTMLFormElement.prototype.submit.call(form);
                } else {
                    form.submit();
                }
            }, function () {
                form.removeAttribute('data-mw-pending');
            });
        });

        /* ---------- 批量上传（POST /project/batch_upload，字段 file） ---------- */

        function uploadFile(file) {
            var formData = new FormData();
            formData.append('file', file);
            return fetchJson(UPLOAD_URL, { method: 'POST', body: formData })
                .then(function (data) {
                    if (!data || data.success !== true) {
                        showToast((data && data.message) || '上传失败，请检查文件后重试', 'error');
                        return;
                    }
                    var errors = Array.isArray(data.errors) ? data.errors : [];
                    var hasErrors = errors.length > 0;
                    var msg = toText(data.message) || '上传完成';
                    if (hasErrors) {
                        var shown = [];
                        for (var i = 0; i < errors.length && i < 5; i++) shown.push(toText(errors[i]));
                        msg += '，部分行导入失败：\n' + shown.join('\n');
                        if (errors.length > 5) msg += '\n...还有 ' + (errors.length - 5) + ' 行错误';
                    }
                    var dup = data.duplicates && Number(data.duplicates.group_count) > 0;
                    if (dup) {
                        msg += '\n\n⚠ 重复项目提醒：检测到 ' + data.duplicates.group_count + ' 组重复项目';
                        var groups = Array.isArray(data.duplicates.groups) ? data.duplicates.groups : [];
                        for (var j = 0; j < groups.length && j < 3; j++) {
                            var g = groups[j] || {};
                            var ids = Array.isArray(g.project_ids) ? g.project_ids : [];
                            msg += '\n· ' + toText(g.name) + '（' + toText(g.count) + '条重复，ID: #' + ids.join(', #') + '）';
                        }
                        if (groups.length > 3) msg += '\n· ...还有 ' + (groups.length - 3) + ' 组';
                    }
                    var warn = hasErrors || dup;
                    showToast(msg, warn ? 'warning' : 'success', warn ? 6000 : 3500);
                    var delay = warn ? 4000 : 1000;
                    window.setTimeout(function () { window.location.reload(); }, delay);
                })
                .catch(function (err) {
                    var message = (err && err.status && err.message)
                        ? err.message : '上传失败，请检查网络后重试';
                    showToast(message, 'error', 6000);
                })
                .then(function () { uploadInput.value = ''; });
        }

        if (uploadInput) {
            if (uploadBtn) {
                uploadBtn.addEventListener('click', function () {
                    uploadInput.click();
                });
            }
            uploadInput.addEventListener('change', function () {
                var file = uploadInput.files && uploadInput.files[0];
                if (!file) return;
                var start = function () { return uploadFile(file); };
                var run;
                if (uploadBtn && window.UI && typeof window.UI.busy === 'function') {
                    run = window.UI.busy(uploadBtn, start);
                } else {
                    if (uploadBtn) uploadBtn.disabled = true;
                    run = start().then(function () {
                        if (uploadBtn) uploadBtn.disabled = false;
                    }, function () {
                        if (uploadBtn) uploadBtn.disabled = false;
                    });
                }
                Promise.resolve(run).catch(function () { /* 错误已由提示反馈 */ });
            });
        }

        /* ---------- 事件绑定与初始化 ---------- */

        if (filterBtn) {
            filterBtn.addEventListener('click', function (event) {
                event.preventDefault();
                doMySearch();
            });
        }
        if (filterForm) {
            filterForm.addEventListener('submit', function (event) {
                event.preventDefault();
                doMySearch();
            });
        }
        if (resetBtn) resetBtn.addEventListener('click', resetFilters);

        window.addEventListener('popstate', function (event) {
            if (showDuplicates) {
                window.location.reload();
                return;
            }
            var filters;
            var page;
            if (event.state && typeof event.state === 'object') {
                filters = {
                    year: normalizeFilter(event.state.year),
                    month: normalizeFilter(event.state.month),
                    settlement: isVisitor ? 'all' : normalizeFilter(event.state.settlement)
                };
                page = parseInt(event.state.page, 10);
                if (!isFinite(page) || page < 1) page = 1;
            } else {
                filters = filtersFromLocation();
                page = pageFromLocation();
            }
            syncSelects(filters);
            runSearch(filters, page, { push: false });
        });

        // 普通视图启动时用现有接口按页刷新（服务端首屏行保留，无脚本或请求失败时仍可读）；
        // 重复项目视图保持服务端按重复组过滤后的结果。
        if (!showDuplicates) {
            runSearch(currentFilters(), pageFromLocation(), { push: false });
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})(window, document);
