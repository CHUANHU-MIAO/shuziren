/* ========================================
   F3c-7 项目管理（/admin/projects）页面交互脚本
   作用域：#adminProjectsPage。
   约束：
   - 查询仍走 GET /api/projects/search?context=admin&page=&per_page=20&keyword=&start_date=&end_date=
     &contract_status=&payment_status=&payment_group=&invoice_status=（字段/顺序与旧实现一致）；
   - 动态行、筛选徽标、分页全部用 createElement + textContent / DOM API 构建，不拼 HTML；
   - 分页使用真实 <button> + addEventListener；无 JS 时服务端表格与分页链接仍可用；
   - 失败保留旧表格与已填条件，用 UI.toast（缺失时退回页内提示）告知；
   - 初始化不重绘服务端行，只用服务端注入的 JSON 恢复分页状态与筛选。
   ======================================== */
(function (window, document) {
    'use strict';

    var PAGE_ID = 'adminProjectsPage';
    var API_URL = '/api/projects/search';
    var EXPORT_URL = '/admin/projects/export';
    var ADMIN_URL = '/admin/projects';
    var PER_PAGE = 20;
    var REQUEST_TIMEOUT_MS = 15000;
    var FILTER_KEYS = ['keyword', 'start_date', 'end_date', 'contract_status', 'payment_group', 'payment_status', 'invoice_status'];
    var API_KEYS = ['keyword', 'start_date', 'end_date', 'contract_status', 'payment_status', 'payment_group', 'invoice_status'];
    var PAYMENT_GROUP_LABELS = {
        received: '已收账款（已结款 + 已结清 + 部分结清）',
        receivable: '应收账款（未结款 + 未结算 + 部分结清）'
    };
    var PAYMENT_STATUS_LABELS = {
        received: '已结款',
        receivable: '未结款',
        '已结款': '已结款',
        '已结清': '已结清',
        '部分结清': '部分结清',
        '未结款': '未结款',
        '未结': '未结款',
        '未结算': '未结算'
    };

    var els = {};
    var state = {
        filters: emptyFilters(),
        page: 1,
        requestId: 0,
        busy: false
    };

    function emptyFilters() {
        return {
            keyword: '', start_date: '', end_date: '', contract_status: '',
            payment_group: '', payment_status: '', invoice_status: ''
        };
    }

    function toText(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function toInt(value, fallback) {
        var number = parseInt(value, 10);
        return isFinite(number) ? number : fallback;
    }

    function normalizePage(value, fallback) {
        var page = toInt(value, fallback);
        return page >= 1 ? page : fallback;
    }

    function normalizeFilters(source) {
        var filters = emptyFilters();
        if (!source || typeof source !== 'object') return filters;
        for (var i = 0; i < FILTER_KEYS.length; i += 1) {
            var key = FILTER_KEYS[i];
            filters[key] = toText(source[key]);
        }
        return filters;
    }

    function normalizePagination(source, fallbackPage) {
        var data = source && typeof source === 'object' ? source : {};
        var current = normalizePage(data.current_page !== undefined ? data.current_page : data.page, fallbackPage);
        var total = Math.max(0, toInt(data.total, 0));
        var totalPages = Math.max(0, toInt(data.total_pages, 0));
        return {
            current_page: current,
            total_pages: totalPages,
            total: total,
            has_prev: data.has_prev === true,
            has_next: data.has_next === true,
            prev_num: normalizePage(data.prev_num, Math.max(1, current - 1)),
            next_num: normalizePage(data.next_num, current + 1)
        };
    }

    function hasAnyFilter(filters) {
        for (var i = 0; i < FILTER_KEYS.length; i += 1) {
            if (filters[FILTER_KEYS[i]]) return true;
        }
        return false;
    }

    function paymentStatusLabel(value) {
        return PAYMENT_STATUS_LABELS[value] || value;
    }

    function buildChips(filters) {
        var chips = [];
        if (filters.keyword) chips.push({ text: '关键词：' + filters.keyword, tone: 'info' });
        if (filters.start_date) chips.push({ text: '从 ' + filters.start_date, tone: 'primary' });
        if (filters.end_date) chips.push({ text: '至 ' + filters.end_date, tone: 'primary' });
        if (filters.contract_status) chips.push({ text: filters.contract_status, tone: '' });
        if (filters.payment_group === 'received') chips.push({ text: PAYMENT_GROUP_LABELS.received, tone: 'success' });
        else if (filters.payment_group === 'receivable') chips.push({ text: PAYMENT_GROUP_LABELS.receivable, tone: 'warning' });
        if (filters.payment_status) chips.push({ text: paymentStatusLabel(filters.payment_status), tone: '' });
        if (filters.invoice_status) chips.push({ text: filters.invoice_status, tone: '' });
        return chips;
    }

    function notifyError(message) {
        var text = toText(message) || '加载项目列表失败，请稍后重试。';
        var shown = false;
        if (window.UI && typeof window.UI.toast === 'function') {
            try {
                window.UI.toast(text, 'error', 6000);
                shown = true;
            } catch (error) {
                shown = false;
            }
        }
        if (!shown && els.notice) {
            els.notice.textContent = text;
            els.notice.hidden = false;
            try {
                els.notice.focus();
            } catch (error) {
                /* 提示已写入可读区域 */
            }
        }
    }

    function clearNotice() {
        if (!els.notice) return;
        els.notice.hidden = true;
        els.notice.textContent = '';
    }

    function setBusy(busy, trigger) {
        state.busy = !!busy;
        var buttons = [els.filterBtn, els.searchBtn];
        for (var i = 0; i < buttons.length; i += 1) {
            var button = buttons[i];
            if (!button) continue;
            button.disabled = state.busy;
            if (state.busy) button.setAttribute('aria-busy', 'true');
            else button.removeAttribute('aria-busy');
            var label = button.querySelector('.ap-btn__label');
            var spinner = button.querySelector('.ap-spinner');
            var idle = button.getAttribute('data-idle-label') || '';
            if (label) {
                if (state.busy && button === trigger) label.textContent = '查询中…';
                else label.textContent = idle;
            }
            if (spinner) spinner.hidden = !(state.busy && button === trigger);
        }
        if (els.resetBtn) {
            if (state.busy) els.resetBtn.setAttribute('aria-disabled', 'true');
            else els.resetBtn.removeAttribute('aria-disabled');
            els.resetBtn.classList.toggle('is-disabled', state.busy);
        }
        if (els.tableArea) {
            if (state.busy) els.tableArea.setAttribute('aria-busy', 'true');
            else els.tableArea.removeAttribute('aria-busy');
        }
        if (els.root) els.root.classList.toggle('is-busy', state.busy);
    }

    function fetchProjects(url) {
        var controller = null;
        var timer = null;
        var options = {
            method: 'GET',
            headers: { 'Accept': 'application/json' },
            credentials: 'same-origin'
        };
        if (typeof window.AbortController === 'function') {
            controller = new window.AbortController();
            options.signal = controller.signal;
            timer = window.setTimeout(function () { controller.abort(); }, REQUEST_TIMEOUT_MS);
        }
        function clearTimer() {
            if (timer !== null) {
                window.clearTimeout(timer);
                timer = null;
            }
        }
        return window.fetch(url, options).then(function (response) {
            return response.json().catch(function () { return null; }).then(function (data) {
                clearTimer();
                if (!response.ok) {
                    var message = data && data.message ? String(data.message) : '';
                    var httpError = new Error(message || ('HTTP ' + response.status));
                    httpError.status = response.status;
                    throw httpError;
                }
                return data;
            });
        }, function (error) {
            clearTimer();
            throw error;
        });
    }

    function readFiltersFromForm() {
        var filters = emptyFilters();
        filters.keyword = els.keyword ? els.keyword.value.trim() : '';
        filters.start_date = els.startDate ? els.startDate.value : '';
        filters.end_date = els.endDate ? els.endDate.value : '';
        filters.contract_status = els.contractStatus ? els.contractStatus.value : '';
        filters.payment_status = els.paymentStatus ? els.paymentStatus.value : '';
        filters.invoice_status = els.invoiceStatus ? els.invoiceStatus.value : '';
        filters.payment_group = state.filters.payment_group || '';
        return filters;
    }

    function applyFiltersToForm(filters) {
        var values = normalizeFilters(filters);
        if (els.keyword) els.keyword.value = values.keyword;
        if (els.startDate) els.startDate.value = values.start_date;
        if (els.endDate) els.endDate.value = values.end_date;
        if (els.contractStatus) els.contractStatus.value = values.contract_status;
        if (els.paymentStatus) els.paymentStatus.value = values.payment_status;
        if (els.invoiceStatus) els.invoiceStatus.value = values.invoice_status;
        if (els.paymentGroup) els.paymentGroup.value = values.payment_group;
    }

    function resetFilters() {
        if (els.keyword) els.keyword.value = '';
        if (els.startDate) els.startDate.value = '';
        if (els.endDate) els.endDate.value = '';
        if (els.contractStatus) els.contractStatus.value = '';
        if (els.paymentStatus) els.paymentStatus.value = '';
        if (els.invoiceStatus) els.invoiceStatus.value = '';
        if (els.paymentGroup) els.paymentGroup.value = '';
        state.filters.payment_group = '';
    }

    function buildQuery(filters) {
        var parts = [];
        for (var i = 0; i < FILTER_KEYS.length; i += 1) {
            var key = FILTER_KEYS[i];
            var value = filters[key] ? String(filters[key]) : '';
            if (value) parts.push(key + '=' + encodeURIComponent(value));
        }
        return parts.join('&');
    }

    function updateExportHref(filters) {
        if (!els.exportBtn) return;
        var query = buildQuery(filters);
        els.exportBtn.setAttribute('href', EXPORT_URL + (query ? '?' + query : ''));
    }

    function renderFilterInfo(filters, total) {
        if (els.filterChips) {
            while (els.filterChips.firstChild) els.filterChips.removeChild(els.filterChips.firstChild);
            var chips = buildChips(filters);
            for (var i = 0; i < chips.length; i += 1) {
                var chip = document.createElement('span');
                chip.className = 'ap-chip' + (chips[i].tone ? ' ap-chip--' + chips[i].tone : '');
                chip.textContent = chips[i].text;
                els.filterChips.appendChild(chip);
            }
        }
        if (els.countText) els.countText.textContent = String(total);
        if (els.filterInfo) els.filterInfo.hidden = !hasAnyFilter(filters);
    }

    function makeIcon(name) {
        var icon = document.createElement('i');
        icon.className = 'bi ' + name;
        icon.setAttribute('aria-hidden', 'true');
        return icon;
    }

    function makeDash() {
        var dash = document.createElement('span');
        dash.className = 'ap-muted';
        dash.textContent = '-';
        return dash;
    }

    function makeTextSpan(className, text) {
        var span = document.createElement('span');
        span.className = className;
        span.textContent = toText(text);
        return span;
    }

    function makeBadge(text, tone) {
        var badge = document.createElement('span');
        badge.className = 'ap-badge ap-badge--' + (tone || 'neutral');
        badge.textContent = toText(text);
        return badge;
    }

    function contractTone(status) {
        if (status === '已签订') return 'success';
        if (status === '未签订') return 'warning';
        return 'neutral';
    }

    function paymentTone(status) {
        if (status === '已结款' || status === '已结清') return 'success';
        if (status === '部分结清') return 'info';
        if (status === '未结款' || status === '未结' || status === '未结算') return 'warning';
        return 'neutral';
    }

    function invoiceTone(status) {
        if (status === '已开票') return 'success';
        if (status === '部分开票') return 'info';
        if (status === '未开票') return 'warning';
        return 'neutral';
    }

    function makePlainAmount(value, className) {
        if (value === null || value === undefined || value === '' || value === '-') return makeDash();
        if (typeof value === 'number' && !isFinite(value)) return makeDash();
        var number = Number(value);
        if (isFinite(number) && number === 0) return makeDash();
        return makeTextSpan(className, value);
    }

    function makeFixedAmount(value, className) {
        var number = Number(value);
        if (!isFinite(number) || number <= 0) return makeDash();
        return makeTextSpan(className, number.toFixed(2));
    }

    function makeActionLink(href, icon, ariaLabel, title, positive) {
        var link = document.createElement('a');
        link.className = 'ap-icon-btn' + (positive ? ' ap-icon-btn--positive' : '');
        link.setAttribute('href', href);
        link.setAttribute('title', title);
        link.setAttribute('aria-label', ariaLabel);
        link.appendChild(makeIcon(icon));
        return link;
    }

    function buildEmptyState(filters) {
        var hasFilter = hasAnyFilter(filters);
        var empty = document.createElement('div');
        empty.className = 'ap-empty';
        empty.id = 'admEmptyState';

        var icon = document.createElement('span');
        icon.className = 'ap-empty__icon';
        icon.setAttribute('aria-hidden', 'true');
        icon.appendChild(makeIcon('bi-clipboard-x'));
        empty.appendChild(icon);

        var title = document.createElement('h3');
        title.className = 'ap-empty__title';
        title.textContent = '暂无项目数据';
        empty.appendChild(title);

        var text = document.createElement('p');
        text.className = 'ap-empty__text';
        text.textContent = hasFilter ? '当前筛选条件下没有找到匹配的项目' : '系统中还没有任何项目记录';
        empty.appendChild(text);

        var actions = document.createElement('div');
        actions.className = 'ap-empty__actions';
        if (hasFilter) {
            var resetLink = document.createElement('a');
            resetLink.className = 'ap-btn ap-btn--secondary';
            resetLink.setAttribute('href', ADMIN_URL);
            resetLink.appendChild(makeIcon('bi-arrow-clockwise'));
            resetLink.appendChild(document.createTextNode(' 重置筛选'));
            actions.appendChild(resetLink);
        }
        var addLink = document.createElement('a');
        addLink.className = 'ap-btn ap-btn--primary';
        addLink.setAttribute('href', '/project/add');
        addLink.appendChild(makeIcon('bi-plus'));
        addLink.appendChild(document.createTextNode(' 新增项目'));
        actions.appendChild(addLink);
        empty.appendChild(actions);
        return empty;
    }

    function buildHeaderRow(filters) {
        var columns = [
            { label: '项目开始时间' }, { label: '项目名称' },
            { label: '总投资(万元)', num: true }, { label: '合同金额(万元)', num: true },
            { label: '合同情况' }, { label: '结款状态' }
        ];
        var showSettled = !(filters.payment_group === 'receivable' || filters.payment_status === 'receivable');
        var showReceivable = !(filters.payment_group === 'received' || filters.payment_status === 'received');
        if (showSettled) columns.push({ label: '已结账款(万元)', num: true });
        if (showReceivable) columns.push({ label: '未结账款(万元)', num: true });
        columns.push({ label: '项目支出(万元)', num: true }, { label: '发票情况' },
            { label: '业主联系人' }, { label: '联系电话' }, { label: '操作' });
        return { columns: columns, showSettled: showSettled, showReceivable: showReceivable };
    }

    function buildRow(row, showSettled, showReceivable) {
        var tr = document.createElement('tr');
        var id = toText(row.id);
        var name = row.name ? toText(row.name) : '-';
        tr.setAttribute('data-project-row', id);

        var startTd = document.createElement('td');
        if (row.start_date_full) startTd.appendChild(makeTextSpan('ap-date', row.start_date_full));
        else startTd.appendChild(makeTextSpan('ap-missing', '未填写'));
        tr.appendChild(startTd);

        var nameTd = document.createElement('td');
        var nameLink = document.createElement('a');
        nameLink.className = 'ap-name-link';
        nameLink.setAttribute('href', '/project/detail/' + encodeURIComponent(id));
        nameLink.setAttribute('title', name);
        nameLink.textContent = name;
        nameTd.appendChild(nameLink);
        tr.appendChild(nameTd);

        var investTd = document.createElement('td');
        investTd.className = 'ap-num';
        investTd.appendChild(makePlainAmount(row.total_investment, 'ap-amount ap-amount--invest'));
        tr.appendChild(investTd);

        var contractTd = document.createElement('td');
        contractTd.className = 'ap-num';
        contractTd.appendChild(makePlainAmount(row.contract_amount, 'ap-amount'));
        tr.appendChild(contractTd);

        var contractStatusTd = document.createElement('td');
        if (row.contract_status) contractStatusTd.appendChild(makeBadge(row.contract_status, contractTone(row.contract_status)));
        else contractStatusTd.appendChild(makeDash());
        tr.appendChild(contractStatusTd);

        var paymentStatusTd = document.createElement('td');
        if (row.payment_status) paymentStatusTd.appendChild(makeBadge(row.payment_status, paymentTone(row.payment_status)));
        else paymentStatusTd.appendChild(makeDash());
        tr.appendChild(paymentStatusTd);

        if (showSettled) {
            var settledTd = document.createElement('td');
            settledTd.className = 'ap-num';
            settledTd.appendChild(makeFixedAmount(row.received_amt, 'ap-amount ap-amount--settled'));
            tr.appendChild(settledTd);
        }
        if (showReceivable) {
            var receivableTd = document.createElement('td');
            receivableTd.className = 'ap-num';
            receivableTd.appendChild(makeFixedAmount(row.receivable_amt, 'ap-amount ap-amount--receivable'));
            tr.appendChild(receivableTd);
        }

        var expenseTd = document.createElement('td');
        expenseTd.className = 'ap-num';
        var expense = Number(row.project_expense);
        if (isFinite(expense) && expense > 0) expenseTd.appendChild(makeTextSpan('ap-amount ap-amount--expense', (expense / 10000).toFixed(2)));
        else expenseTd.appendChild(makeDash());
        tr.appendChild(expenseTd);

        var invoiceTd = document.createElement('td');
        if (row.invoice_status) invoiceTd.appendChild(makeBadge(row.invoice_status, invoiceTone(row.invoice_status)));
        else invoiceTd.appendChild(makeDash());
        tr.appendChild(invoiceTd);

        var ownerTd = document.createElement('td');
        var owner = row.owner_name ? toText(row.owner_name) : '-';
        var ownerSpan = makeTextSpan('ap-contact', owner);
        if (row.owner_name) ownerSpan.setAttribute('title', owner);
        ownerTd.appendChild(ownerSpan);
        tr.appendChild(ownerTd);

        var phoneTd = document.createElement('td');
        phoneTd.appendChild(makeTextSpan('ap-phone', row.owner_phone ? row.owner_phone : '-'));
        tr.appendChild(phoneTd);

        var actionsTd = document.createElement('td');
        var actions = document.createElement('div');
        actions.className = 'ap-actions';
        var encodedId = encodeURIComponent(id);
        actions.appendChild(makeActionLink('/project/detail/' + encodedId, 'bi-eye',
            '查看项目 ' + name + ' 详情', '查看详情', false));
        actions.appendChild(makeActionLink('/project/edit/' + encodedId, 'bi-pencil',
            '编辑项目 ' + name, '编辑项目', false));
        actions.appendChild(makeActionLink('/project/' + encodedId + '/investment', 'bi-currency-dollar',
            '查看项目 ' + name + ' 的投资估算', '投资估算', true));
        actions.appendChild(makeActionLink('/project/' + encodedId + '/energy', 'bi-lightning',
            '查看项目 ' + name + ' 的能耗测算', '能耗测算', true));
        actionsTd.appendChild(actions);
        tr.appendChild(actionsTd);
        return tr;
    }

    function buildTable(rows, filters) {
        var header = buildHeaderRow(filters);
        var wrapper = document.createElement('div');
        wrapper.className = 'ap-table-wrap';
        wrapper.setAttribute('role', 'region');
        wrapper.setAttribute('aria-labelledby', 'projectListTitle');
        wrapper.setAttribute('tabindex', '0');

        var table = document.createElement('table');
        table.className = 'ap-table';
        var caption = document.createElement('caption');
        caption.className = 'ap-sr-only';
        caption.textContent = '项目列表，包含项目开始时间、项目名称、投资与合同金额、合同与结款状态、已结与未结账款、项目支出、发票情况、业主联系人及联系电话，并提供查看、编辑、投资估算与能耗测算入口';
        table.appendChild(caption);

        var thead = document.createElement('thead');
        var headRow = document.createElement('tr');
        for (var i = 0; i < header.columns.length; i += 1) {
            var th = document.createElement('th');
            th.setAttribute('scope', 'col');
            th.textContent = header.columns[i].label;
            if (header.columns[i].num) th.className = 'ap-num';
            headRow.appendChild(th);
        }
        thead.appendChild(headRow);
        table.appendChild(thead);

        var tbody = document.createElement('tbody');
        for (var j = 0; j < rows.length; j += 1) {
            tbody.appendChild(buildRow(rows[j], header.showSettled, header.showReceivable));
        }
        table.appendChild(tbody);
        wrapper.appendChild(table);
        return wrapper;
    }

    function renderRows(rows) {
        if (!els.tableArea) return;
        while (els.tableArea.firstChild) els.tableArea.removeChild(els.tableArea.firstChild);
        if (!rows || rows.length === 0) {
            els.tableArea.appendChild(buildEmptyState(state.filters));
            return;
        }
        els.tableArea.appendChild(buildTable(rows, state.filters));
    }

    function makePageButton(label, page, enabled) {
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'ap-page-btn';
        button.textContent = label;
        button.setAttribute('data-page', String(page));
        if (!enabled) {
            button.disabled = true;
            button.setAttribute('aria-disabled', 'true');
        }
        return button;
    }

    function renderPagination(pagination) {
        if (!els.pagination) return;
        while (els.pagination.firstChild) els.pagination.removeChild(els.pagination.firstChild);
        if (!pagination || pagination.total_pages <= 1) return;

        var footer = document.createElement('div');
        footer.className = 'ap-card__footer';
        var nav = document.createElement('nav');
        nav.className = 'ap-pagination';
        nav.setAttribute('aria-label', '项目列表分页');

        var prevButton = makePageButton('上一页', pagination.prev_num, pagination.has_prev);
        prevButton.addEventListener('click', function () {
            if (pagination.has_prev) doAdminSearch(pagination.prev_num, prevButton);
        });
        nav.appendChild(prevButton);

        var status = document.createElement('span');
        status.className = 'ap-page-status';
        status.appendChild(document.createTextNode('第 '));
        var current = document.createElement('strong');
        current.textContent = String(pagination.current_page);
        status.appendChild(current);
        status.appendChild(document.createTextNode(' / ' + pagination.total_pages + ' 页'));
        nav.appendChild(status);

        var total = document.createElement('span');
        total.className = 'ap-page-total';
        total.textContent = '共 ' + pagination.total + ' 条';
        nav.appendChild(total);

        var nextButton = makePageButton('下一页', pagination.next_num, pagination.has_next);
        nextButton.addEventListener('click', function () {
            if (pagination.has_next) doAdminSearch(pagination.next_num, nextButton);
        });
        nav.appendChild(nextButton);

        footer.appendChild(nav);
        els.pagination.appendChild(footer);
    }

    function buildHistoryUrl(page, filters) {
        var query = buildQuery(filters);
        var url = ADMIN_URL + (query ? '?' + query : '');
        if (page > 1) url += (query ? '&' : '?') + 'page=' + encodeURIComponent(String(page));
        return url;
    }

    function pushHistory(page, filters) {
        if (!window.history || typeof window.history.pushState !== 'function') return;
        try {
            window.history.pushState(
                { page: page, filters: normalizeFilters(filters) },
                '',
                buildHistoryUrl(page, filters)
            );
        } catch (error) {
            /* 浏览器限制历史记录写入时，查询结果仍正常展示 */
        }
    }

    function replaceInitialHistory() {
        if (!window.history || typeof window.history.replaceState !== 'function') return;
        try {
            window.history.replaceState(
                { page: state.page, filters: normalizeFilters(state.filters) },
                '',
                window.location.href
            );
        } catch (error) {
            /* 忽略：不影响页面功能 */
        }
    }

    function doAdminSearch(page, trigger, options) {
        var opts = options || {};
        var targetPage = normalizePage(page, 1);
        var filters = readFiltersFromForm();
        var requestId = state.requestId + 1;
        state.requestId = requestId;
        setBusy(true, trigger || null);

        var params = new window.URLSearchParams();
        params.set('context', 'admin');
        params.set('page', String(targetPage));
        params.set('per_page', String(PER_PAGE));
        for (var i = 0; i < API_KEYS.length; i += 1) {
            var key = API_KEYS[i];
            params.set(key, filters[key] || '');
        }
        var url = API_URL + '?' + params.toString();

        fetchProjects(url).then(function (data) {
            if (requestId !== state.requestId) return;
            if (!data || data.success !== true) {
                var message = data && data.message ? toText(data.message) : '';
                throw new Error(message || '查询失败');
            }
            var pagination = normalizePagination(data.pagination, targetPage);
            var rows = Array.isArray(data.rows) ? data.rows : [];
            state.filters = normalizeFilters(filters);
            state.page = pagination.current_page;
            renderRows(rows);
            renderPagination(pagination);
            if (els.statsBadge) els.statsBadge.textContent = '共 ' + pagination.total + ' 个项目';
            renderFilterInfo(state.filters, pagination.total);
            updateExportHref(state.filters);
            if (els.paymentGroup) els.paymentGroup.value = state.filters.payment_group;
            clearNotice();
            if (!opts.fromHistory) pushHistory(state.page, state.filters);
        }).catch(function (error) {
            if (requestId !== state.requestId) return;
            var status = error && error.status ? '（HTTP ' + error.status + '）' : '';
            var detail = error && error.status && error.message ? '：' + error.message : '';
            notifyError('加载项目列表失败' + status + detail + '，当前列表已保留，请稍后重试。');
        }).then(function () {
            if (requestId === state.requestId) setBusy(false, null);
        });
    }

    function readFiltersFromUrl() {
        var params = new window.URLSearchParams(window.location.search || '');
        var filters = emptyFilters();
        for (var i = 0; i < FILTER_KEYS.length; i += 1) {
            var value = params.get(FILTER_KEYS[i]);
            filters[FILTER_KEYS[i]] = value === null ? '' : value;
        }
        return filters;
    }

    function readPageFromUrl() {
        var params = new window.URLSearchParams(window.location.search || '');
        return normalizePage(params.get('page'), 1);
    }

    function handlePopState(event) {
        var snapshot = event && event.state;
        if (snapshot && snapshot.filters && typeof snapshot.filters === 'object') {
            var snapshotFilters = normalizeFilters(snapshot.filters);
            applyFiltersToForm(snapshotFilters);
            state.filters.payment_group = snapshotFilters.payment_group;
            doAdminSearch(normalizePage(snapshot.page, 1), null, { fromHistory: true });
            return;
        }
        var urlFilters = readFiltersFromUrl();
        applyFiltersToForm(urlFilters);
        state.filters.payment_group = urlFilters.payment_group;
        doAdminSearch(readPageFromUrl(), null, { fromHistory: true });
    }

    function readInitialData() {
        var dataEl = document.getElementById('adminProjectsData');
        if (!dataEl) return null;
        try {
            var data = JSON.parse(dataEl.textContent || '{}');
            return data && typeof data === 'object' ? data : null;
        } catch (error) {
            return null;
        }
    }

    function cacheElements() {
        els.root = document.getElementById(PAGE_ID);
        if (!els.root) return false;
        els.form = document.getElementById('adminFilterForm');
        els.keyword = document.getElementById('adminKeyword');
        els.startDate = document.getElementById('adminStartDate');
        els.endDate = document.getElementById('adminEndDate');
        els.contractStatus = document.getElementById('adminContractStatus');
        els.paymentStatus = document.getElementById('adminPaymentStatus');
        els.invoiceStatus = document.getElementById('adminInvoiceStatus');
        els.paymentGroup = document.getElementById('adminPaymentGroup');
        els.filterBtn = document.getElementById('adminFilterBtn');
        els.searchBtn = document.getElementById('adminSearchBtn');
        els.resetBtn = document.getElementById('adminResetBtn');
        els.exportBtn = document.getElementById('admExportBtn');
        els.statsBadge = document.getElementById('admStatsBadge');
        els.filterInfo = document.getElementById('admFilterInfo');
        els.filterChips = document.getElementById('admFilterChips');
        els.countText = document.getElementById('admCountText');
        els.tableArea = document.getElementById('admTableArea');
        els.pagination = document.getElementById('admPaginationContainer');
        els.notice = document.getElementById('adminProjectsNotice');
        return !!(els.form && els.tableArea);
    }

    function attachListeners() {
        if (els.form) {
            els.form.addEventListener('submit', function (event) {
                event.preventDefault();
                doAdminSearch(1, event.submitter || els.filterBtn);
            });
        }
        if (els.filterBtn) {
            els.filterBtn.addEventListener('click', function (event) {
                event.preventDefault();
                doAdminSearch(1, els.filterBtn);
            });
        }
        if (els.searchBtn) {
            els.searchBtn.addEventListener('click', function (event) {
                event.preventDefault();
                doAdminSearch(1, els.searchBtn);
            });
        }
        if (els.resetBtn) {
            els.resetBtn.addEventListener('click', function (event) {
                event.preventDefault();
                if (state.busy) return;
                resetFilters();
                doAdminSearch(1, null);
            });
        }
        window.addEventListener('popstate', handlePopState);
        window.addEventListener('pageshow', function (event) {
            if (event && event.persisted) {
                state.requestId += 1;
                setBusy(false, null);
            }
        });
    }

    function init() {
        if (!cacheElements()) return;
        var initial = readInitialData();
        if (initial) {
            state.filters = normalizeFilters(initial.filters);
            var initialPagination = normalizePagination(initial.pagination, 1);
            state.page = initialPagination.current_page;
            if (els.paymentGroup) els.paymentGroup.value = state.filters.payment_group;
            // 初始化只恢复分页按钮（真实 button + 监听），不重绘服务端已渲染的行
            renderPagination(initialPagination);
        } else {
            state.filters = readFiltersFromUrl();
            state.page = readPageFromUrl();
        }
        attachListeners();
        replaceInitialHistory();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})(window, document);
