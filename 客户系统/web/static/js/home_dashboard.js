/* ========================================
   F3c-3 经营总览（/home）页面交互脚本
   作用域：#homePage 内的三张 ECharts 图表、项目搜索、分页、导出与实时时间。
   约束：
   - 配置与统计数据全部来自 #homeData JSON（window.HOME_DATA）；
   - 动态文本只经 textContent / DOM API 写入，不拼接标记字符串；
   - 只调用既有接口：GET /api/projects/search（context=index, page, per_page, keyword）；
   - 依赖 base.html 已加载的 window.UI.toast，缺失时退回页内消息；
   - 初始列表由服务端渲染，脚本初始化时不主动覆盖。
   ======================================== */
(function (window, document) {
    'use strict';

    var SEARCH_URL = '/api/projects/search';
    var EXPORT_URL = '/export_projects';
    var DETAIL_BASE = '/project/detail/';
    var PER_PAGE = 20;
    var CHART_IDS = ['monthChart', 'areaChart', 'engChart'];
    var CHART_PALETTE = ['#2563EB', '#059669', '#D97706', '#DC2626', '#1E3A5F'];
    var COLORS = {
        primary: '#1E3A5F',
        secondary: '#2563EB',
        success: '#059669',
        successStrong: '#047857',
        gold: '#D97706',
        danger: '#DC2626',
        warning: '#B45309',
        fg: '#0F172A',
        muted: '#475569',
        border: '#E4E7EB',
        surface: '#FFFFFF',
        bg: '#F8FAFC'
    };
    var CHART_FONT = '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif';
    var charts = [];

    /* ---------- 通用 DOM 工具 ---------- */

    function toText(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function toNumber(value) {
        var number = Number(value);
        return isFinite(number) ? number : 0;
    }

    function toInt(value, fallback) {
        var number = parseInt(value, 10);
        return isFinite(number) ? number : fallback;
    }

    function normalizePage(value) {
        var number = parseInt(value, 10);
        return (isFinite(number) && number > 0) ? number : 1;
    }

    function normalizeKeyword(value) {
        return toText(value).trim();
    }

    function cellText(value, fallback) {
        if (value === null || value === undefined) return fallback;
        var text = String(value);
        return text === '' ? fallback : text;
    }

    function safeId(value) {
        var number = Number(value);
        return (isFinite(number) && number > 0 && Math.floor(number) === number) ? number : null;
    }

    function el(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function icon(name) {
        var node = document.createElement('i');
        node.className = 'bi ' + name;
        node.setAttribute('aria-hidden', 'true');
        return node;
    }

    function clear(node) {
        while (node.firstChild) node.removeChild(node.firstChild);
    }

    /* ---------- 首页数据 ---------- */

    function readHomeData() {
        var node = document.getElementById('homeData');
        if (!node) {
            console.warn('[home] 未找到 #homeData 数据块，跳过图表初始化');
            return null;
        }
        try {
            var parsed = JSON.parse(toText(node.textContent));
            if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
                throw new Error('invalid home data');
            }
            window.HOME_DATA = parsed;
            return parsed;
        } catch (error) {
            console.warn('[home] #homeData 解析失败，跳过图表初始化', error);
            return null;
        }
    }

    function prefersReducedMotion() {
        try {
            return typeof window.matchMedia === 'function'
                && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        } catch (error) {
            return false;
        }
    }

    function updateRecentMonthCount(data) {
        var node = document.getElementById('recent-month-count');
        if (!node || !data) return;
        var values = Array.isArray(data.month_data) ? data.month_data : [];
        if (!values.length) return;
        node.textContent = toText(toNumber(values[values.length - 1]));
    }

    /* ---------- 图表通用 ---------- */

    function setChartFallback(chartId, show, message) {
        var dom = document.getElementById(chartId);
        var fallbacks = document.querySelectorAll('[data-chart-fallback]');
        for (var i = 0; i < fallbacks.length; i++) {
            if (fallbacks[i].getAttribute('data-chart-fallback') === chartId) {
                fallbacks[i].hidden = !show;
                if (show && message) fallbacks[i].textContent = message;
            }
        }
        if (dom) dom.hidden = Boolean(show);
    }

    function showAllChartFallbacks(message) {
        for (var i = 0; i < CHART_IDS.length; i++) {
            setChartFallback(CHART_IDS[i], true, message);
        }
    }

    function isContainerReady(dom) {
        if (!dom || dom.hidden) return false;
        if (typeof dom.getClientRects === 'function' && dom.getClientRects().length === 0) {
            return false;
        }
        return true;
    }

    function disposeAndInit(echarts, chartId) {
        var dom = document.getElementById(chartId);
        if (!isContainerReady(dom)) return null;
        var existing = typeof echarts.getInstanceByDom === 'function'
            ? echarts.getInstanceByDom(dom) : null;
        if (existing && typeof existing.dispose === 'function') {
            existing.dispose();
        }
        var chart = echarts.init(dom);
        if (!chart) return null;
        charts.push({ dom: dom, chart: chart });
        return chart;
    }

    function resizeCharts() {
        for (var i = 0; i < charts.length; i++) {
            var item = charts[i];
            if (!item || !item.chart || !item.dom) continue;
            if (!isContainerReady(item.dom)) continue;
            try {
                item.chart.resize();
            } catch (error) {
                console.warn('[home] 图表尺寸调整失败', error);
            }
        }
    }

    function chartEntries(dict) {
        var entries = [];
        if (!dict || typeof dict !== 'object' || Array.isArray(dict)) return entries;
        var keys = Object.keys(dict);
        for (var i = 0; i < keys.length; i++) {
            entries.push({ name: toText(keys[i]), value: toNumber(dict[keys[i]]) });
        }
        return entries;
    }

    function sumEntries(entries) {
        var total = 0;
        for (var i = 0; i < entries.length; i++) total += toNumber(entries[i].value);
        return total;
    }

    function renderLegend(containerId, entries, emptyMessage) {
        var container = document.getElementById(containerId);
        if (!container) return;
        clear(container);
        if (!entries.length) {
            container.appendChild(el('p', 'hd-legend__empty', emptyMessage));
            return;
        }
        var total = sumEntries(entries);
        for (var i = 0; i < entries.length; i++) {
            var entry = entries[i];
            var item = el('span', 'hd-legend__item');
            var swatch = el('span', 'hd-legend__swatch hd-legend__swatch--' + (i % CHART_PALETTE.length));
            swatch.setAttribute('aria-hidden', 'true');
            item.appendChild(swatch);
            var percentage = total > 0 ? ((toNumber(entry.value) / total) * 100).toFixed(1) : '0.0';
            item.appendChild(el('span', 'hd-legend__text',
                toText(entry.name) + ' ' + toText(toNumber(entry.value)) + '个 (' + percentage + '%)'));
            container.appendChild(item);
        }
    }

    /* ---------- 提示框内容（DOM 构建） ---------- */

    function createTooltip() {
        return el('div', 'hd-chart-tooltip');
    }

    function buildMonthTooltip(params) {
        var wrap = createTooltip();
        var list = Array.isArray(params) ? params : [params];
        if (!list.length) return wrap;
        var first = list[0] || {};
        var titleText = first.axisValue !== undefined && first.axisValue !== null
            ? first.axisValue : first.name;
        wrap.appendChild(el('div', 'hd-chart-tooltip__title', toText(titleText)));
        var row = el('div', 'hd-chart-tooltip__row');
        row.appendChild(document.createTextNode('项目数量: '));
        row.appendChild(el('strong', '', toText(toNumber(first.value)) + ' 个'));
        wrap.appendChild(row);
        return wrap;
    }

    function buildPieTooltip(seriesName) {
        return function (params) {
            var wrap = createTooltip();
            var list = Array.isArray(params) ? params : [params];
            var item = list.length ? (list[0] || {}) : {};
            wrap.appendChild(el('div', 'hd-chart-tooltip__title', toText(item.seriesName || seriesName)));
            var row = el('div', 'hd-chart-tooltip__row');
            row.appendChild(document.createTextNode(cellText(item.name, '未知') + ': '));
            row.appendChild(el('strong', '', toText(toNumber(item.value)) + '个'));
            var percent = (item.percent !== undefined && item.percent !== null) ? toText(item.percent) : '0';
            row.appendChild(document.createTextNode(' (' + percent + '%)'));
            wrap.appendChild(row);
            return wrap;
        };
    }

    /* ---------- 三张 ECharts 图表（口径与旧页面一致） ---------- */

    function buildMonthOption(data, reducedMotion) {
        var labels = Array.isArray(data.month_labels) ? data.month_labels : [];
        var rawValues = Array.isArray(data.month_data) ? data.month_data : [];
        var values = [];
        for (var i = 0; i < rawValues.length; i++) values.push(toNumber(rawValues[i]));
        return {
            animation: !reducedMotion,
            color: [COLORS.success],
            tooltip: {
                trigger: 'axis',
                backgroundColor: 'rgba(255,255,255,0.97)',
                borderColor: COLORS.border,
                borderWidth: 1,
                padding: [8, 12],
                textStyle: { color: COLORS.fg, fontSize: 13 },
                axisPointer: {
                    type: 'shadow',
                    label: { backgroundColor: COLORS.primary, color: '#FFFFFF', fontSize: 11, padding: [3, 8] }
                },
                formatter: buildMonthTooltip
            },
            xAxis: {
                type: 'category',
                data: labels,
                axisLabel: { rotate: 45, fontSize: 11, interval: 0, color: COLORS.muted },
                axisLine: { lineStyle: { color: COLORS.border } },
                axisTick: { alignWithLabel: true }
            },
            yAxis: {
                type: 'value',
                min: 0,
                minInterval: 1,
                name: '项目数量',
                nameTextStyle: { fontSize: 12, color: COLORS.muted },
                axisLabel: { color: COLORS.muted, fontSize: 11 },
                splitLine: { lineStyle: { color: 'rgba(15,23,42,0.06)' } }
            },
            grid: { left: '4%', right: '3%', bottom: '4%', top: '16%', containLabel: true },
            series: [{
                name: '项目数量',
                type: 'bar',
                data: values,
                barMaxWidth: 30,
                itemStyle: { color: COLORS.success, borderRadius: [4, 4, 0, 0] },
                emphasis: {
                    itemStyle: {
                        color: COLORS.successStrong,
                        shadowBlur: 10,
                        shadowColor: 'rgba(5,150,105,0.25)'
                    }
                },
                label: { show: true, position: 'top', fontSize: 11, color: COLORS.muted }
            }],
            toolbox: {
                right: 4,
                top: 0,
                feature: { saveAsImage: { title: '保存图片', pixelRatio: 2 } },
                iconStyle: { borderColor: COLORS.muted }
            }
        };
    }

    function buildPieOption(seriesName, entries, reducedMotion) {
        var values = [];
        for (var i = 0; i < entries.length; i++) {
            values.push({ name: entries[i].name, value: toNumber(entries[i].value) });
        }
        var total = sumEntries(entries);
        return {
            animation: !reducedMotion,
            color: CHART_PALETTE.slice(),
            tooltip: {
                trigger: 'item',
                backgroundColor: 'rgba(255,255,255,0.97)',
                borderColor: COLORS.border,
                borderWidth: 1,
                padding: [8, 12],
                textStyle: { color: COLORS.fg, fontSize: 13 },
                formatter: buildPieTooltip(seriesName)
            },
            series: [{
                name: seriesName,
                type: 'pie',
                radius: ['46%', '72%'],
                center: ['50%', '50%'],
                avoidLabelOverlap: false,
                label: { show: false },
                labelLine: { show: false },
                emphasis: {
                    label: { show: true, fontSize: 14, fontWeight: 'bold', color: COLORS.fg },
                    scale: true,
                    scaleSize: 4
                },
                data: values
            }],
            graphic: [
                {
                    type: 'text',
                    left: 'center',
                    top: '42%',
                    silent: true,
                    style: {
                        text: toText(total),
                        textAlign: 'center',
                        fill: COLORS.fg,
                        font: '700 22px ' + CHART_FONT
                    }
                },
                {
                    type: 'text',
                    left: 'center',
                    top: '55%',
                    silent: true,
                    style: {
                        text: '个项目',
                        textAlign: 'center',
                        fill: COLORS.muted,
                        font: '12px ' + CHART_FONT
                    }
                }
            ]
        };
    }

    function initCharts(data) {
        if (!data) {
            console.warn('[home] 缺少首页数据，图表使用降级展示');
            showAllChartFallbacks('图表数据未能加载，请稍后刷新页面重试。');
            return;
        }

        var echarts = window.echarts;
        var hasEcharts = !!(echarts && typeof echarts.init === 'function');
        var reducedMotion = prefersReducedMotion();
        var areaEntries = chartEntries(data.area_dict);
        var engEntries = chartEntries(data.eng_dict);
        var labels = Array.isArray(data.month_labels) ? data.month_labels : [];
        var rawMonthData = Array.isArray(data.month_data) ? data.month_data : [];
        var monthHasData = labels.length > 0 && rawMonthData.length > 0;

        // 图例先按 HOME_DATA 重建，即使 ECharts 未加载也能看清数值与占比。
        renderLegend('areaLegend', areaEntries, '暂无地区分布数据');
        renderLegend('engLegend', engEntries, '暂无编制人分布数据');

        if (!hasEcharts) {
            console.warn('[home] ECharts 未加载，图表使用降级展示');
            showAllChartFallbacks('图表组件未能加载，请稍后刷新页面重试。');
            return;
        }

        if (!monthHasData) {
            console.warn('[home] 近12个月项目统计无数据，跳过图表初始化');
            setChartFallback('monthChart', true, '暂无近12个月项目数据。');
        } else {
            var monthChart = disposeAndInit(echarts, 'monthChart');
            if (monthChart) monthChart.setOption(buildMonthOption(data, reducedMotion));
            else console.warn('[home] #monthChart 容器不可见，跳过图表初始化');
        }

        if (!areaEntries.length) {
            console.warn('[home] 地区分布无数据，跳过图表初始化');
            setChartFallback('areaChart', true, '暂无地区分布数据。');
        } else {
            var areaChart = disposeAndInit(echarts, 'areaChart');
            if (areaChart) areaChart.setOption(buildPieOption('地区分布', areaEntries, reducedMotion));
            else console.warn('[home] #areaChart 容器不可见，跳过图表初始化');
        }

        if (!engEntries.length) {
            console.warn('[home] 编制人分布无数据，跳过图表初始化');
            setChartFallback('engChart', true, '暂无编制人分布数据。');
        } else {
            var engChart = disposeAndInit(echarts, 'engChart');
            if (engChart) engChart.setOption(buildPieOption('编制人分布', engEntries, reducedMotion));
            else console.warn('[home] #engChart 容器不可见，跳过图表初始化');
        }

        if (charts.length > 0) {
            window.addEventListener('resize', resizeCharts);
        }
    }

    /* ---------- 项目搜索与分页 ---------- */

    function buildPageUrl(keyword, page) {
        var query = [];
        if (keyword) query.push('keyword=' + encodeURIComponent(keyword));
        if (page > 1) query.push('page=' + page);
        return '/home' + (query.length ? '?' + query.join('&') : '');
    }

    function readUrlState() {
        var params = new URLSearchParams(window.location.search);
        var keyword = params.get('keyword');
        var page = params.get('page');
        return {
            keyword: keyword === null ? '' : keyword,
            page: normalizePage(page)
        };
    }

    function fetchJson(url) {
        return window.fetch(url, {
            method: 'GET',
            credentials: 'same-origin',
            headers: { 'Accept': 'application/json' }
        }).then(function (response) {
            return response.text().then(function (text) {
                var data = null;
                try {
                    data = text ? JSON.parse(text) : null;
                } catch (error) {
                    data = null;
                }
                if (!response.ok) {
                    var message = (data && data.message) ? data.message : ('请求失败（' + response.status + '）');
                    var failure = new Error(message);
                    failure.status = response.status;
                    throw failure;
                }
                return data;
            });
        });
    }

    function searchErrorMessage(error) {
        if (error && error.status === 403) {
            return '当前账号没有查看项目列表的权限，请联系管理员确认。';
        }
        if (error && error.message) {
            return '项目列表加载失败：' + error.message;
        }
        return '项目列表加载失败，请检查网络后重试。';
    }

    function findPageTrigger(node, boundary) {
        var current = node;
        while (current && current !== boundary) {
            if (current.nodeType === 1
                && (current.tagName === 'BUTTON' || current.tagName === 'A')
                && current.hasAttribute('data-page')) {
                return current;
            }
            current = current.parentNode;
        }
        return null;
    }

    function initSearch(data) {
        var root = document.getElementById('homePage');
        var form = document.getElementById('homeSearchForm');
        var input = document.getElementById('searchKeyword');
        var searchBtn = document.getElementById('searchBtn');
        var searchBtnLabel = document.getElementById('searchBtnLabel');
        var resetBtn = document.getElementById('resetBtn');
        var exportLink = document.getElementById('exportBtn');
        var tbody = document.getElementById('projectTbody');
        var pagination = document.getElementById('paginationContainer');
        var totalBadge = document.getElementById('totalBadge');
        var tableWrap = document.getElementById('homeTableWrap');
        var emptyNone = document.getElementById('homeEmptyNone');
        var emptySearch = document.getElementById('homeEmptySearch');
        var emptyKeyword = document.getElementById('emptySearchKeyword');
        var messageBox = document.getElementById('homeListMessage');

        if (!root || !form || !input || !searchBtn || !resetBtn || !tbody || !pagination || !tableWrap) {
            return;
        }

        var currentKeyword = normalizeKeyword(data ? data.keyword : input.value);
        var currentPage = normalizePage(data ? data.page : root.getAttribute('data-page'));
        var requestSeq = 0;

        function setSearchBusy(busy) {
            searchBtn.disabled = Boolean(busy);
            if (busy) searchBtn.setAttribute('aria-busy', 'true');
            else searchBtn.removeAttribute('aria-busy');
            if (searchBtnLabel) searchBtnLabel.textContent = busy ? '搜索中…' : '搜索';
        }

        function clearListMessage() {
            if (!messageBox) return;
            messageBox.hidden = true;
            messageBox.textContent = '';
        }

        function showListError(message) {
            if (messageBox) {
                messageBox.textContent = message;
                messageBox.hidden = false;
            }
            if (window.UI && typeof window.UI.toast === 'function') {
                window.UI.toast(message, 'error', 6000);
            }
        }

        function updateSummary(total, keyword) {
            if (totalBadge) totalBadge.textContent = '总数: ' + total;
            if (exportLink) exportLink.href = EXPORT_URL + '?keyword=' + encodeURIComponent(keyword);
        }

        function renderEmptyState(hasRows, keyword) {
            tableWrap.hidden = !hasRows;
            if (emptyNone) emptyNone.hidden = hasRows || keyword !== '';
            if (emptySearch) emptySearch.hidden = hasRows || keyword === '';
            if (emptyKeyword) emptyKeyword.textContent = keyword;
        }

        function renderRows(rows, keyword) {
            clear(tbody);
            var hasRows = rows.length > 0;
            renderEmptyState(hasRows, keyword);
            if (!hasRows) return;

            for (var i = 0; i < rows.length; i++) {
                var row = rows[i] || {};
                var tr = document.createElement('tr');

                var tdId = document.createElement('td');
                tdId.appendChild(el('span', 'hd-badge hd-badge--id', cellText(row.id, '-')));
                tr.appendChild(tdId);

                var tdName = document.createElement('td');
                var name = cellText(row.name, '-');
                var projectId = safeId(row.id);
                if (projectId !== null) {
                    var link = el('a', 'hd-project-link');
                    link.href = DETAIL_BASE + projectId;
                    link.title = '查看项目详情：' + name;
                    link.appendChild(icon('bi-eye'));
                    link.appendChild(el('span', 'hd-cell-clamp', name));
                    tdName.appendChild(link);
                } else {
                    tdName.appendChild(el('span', 'hd-cell-clamp', name));
                }
                tr.appendChild(tdName);

                var tdOwner = document.createElement('td');
                var owner = cellText(row.owner, '-');
                var ownerNode = el('span', 'hd-cell-clamp hd-cell-owner', owner);
                ownerNode.title = owner;
                tdOwner.appendChild(ownerNode);
                tr.appendChild(tdOwner);

                var tdTotal = document.createElement('td');
                tdTotal.className = 'hd-cell-num';
                tdTotal.appendChild(el('strong', '', cellText(row.total_investment, '-')));
                tr.appendChild(tdTotal);

                var tdContract = document.createElement('td');
                tdContract.className = 'hd-cell-num';
                tdContract.appendChild(el('strong', '', cellText(row.contract_amount, '-')));
                tr.appendChild(tdContract);

                var tdStatus = document.createElement('td');
                var status = toText(row.contract_status);
                if (status) {
                    var statusClass = 'hd-badge--neutral';
                    if (status === '已签订') statusClass = 'hd-badge--success';
                    else if (status === '未签订') statusClass = 'hd-badge--warning';
                    tdStatus.appendChild(el('span', 'hd-badge ' + statusClass, status));
                } else {
                    tdStatus.appendChild(el('span', 'hd-muted', '-'));
                }
                tr.appendChild(tdStatus);

                var tdEngineer = document.createElement('td');
                tdEngineer.textContent = cellText(row.engineer_name, '未知');
                tr.appendChild(tdEngineer);

                var tdDate = document.createElement('td');
                var startDate = toText(row.start_date);
                if (startDate) {
                    var timeNode = el('time', 'hd-date', startDate);
                    timeNode.setAttribute('datetime', startDate);
                    tdDate.appendChild(timeNode);
                } else {
                    tdDate.appendChild(el('span', 'hd-badge hd-badge--warning', '未设置'));
                }
                tr.appendChild(tdDate);

                tbody.appendChild(tr);
            }
        }

        function renderPagination(pg) {
            clear(pagination);
            if (!pg || typeof pg !== 'object') {
                pagination.hidden = true;
                return null;
            }
            var total = toInt(pg.total, 0);
            var totalPages = toInt(pg.total_pages, 0);
            var current = normalizePage(pg.current_page !== undefined ? pg.current_page : pg.page);
            if (total <= 0 || totalPages <= 1) {
                pagination.hidden = true;
                return null;
            }
            pagination.hidden = false;

            var nav = el('nav', 'hd-pagination');
            nav.setAttribute('aria-label', '项目列表分页');
            nav.appendChild(el('span', 'hd-pagination__info',
                '第 ' + current + ' / ' + totalPages + ' 页 · 共 ' + total + ' 个项目'));
            var controls = el('div', 'hd-pagination__controls');
            nav.appendChild(controls);

            var currentBtn = null;

            function makeButton(label, target, options) {
                var opts = options || {};
                var btn = el('button', 'hd-page-btn' + (opts.extraClass ? ' ' + opts.extraClass : ''), label);
                btn.type = 'button';
                if (opts.disabled) {
                    btn.disabled = true;
                    if (opts.title) btn.title = opts.title;
                    controls.appendChild(btn);
                    return btn;
                }
                btn.setAttribute('data-page', String(target));
                if (opts.title) btn.title = opts.title;
                if (opts.current) {
                    btn.setAttribute('aria-current', 'page');
                    currentBtn = btn;
                }
                controls.appendChild(btn);
                return btn;
            }

            var prevDisabled = !pg.has_prev;
            makeButton('上一页', pg.prev_num, {
                disabled: prevDisabled,
                title: prevDisabled ? '已是第一页' : ''
            });

            var pages = [];
            if (totalPages <= 10) {
                for (var p = 1; p <= totalPages; p++) pages.push(p);
            } else {
                var start = Math.max(1, current - 4);
                var end = Math.min(totalPages, current + 4);
                if (end - start < 8) {
                    if (start === 1) end = Math.min(totalPages, start + 8);
                    else start = Math.max(1, end - 8);
                }
                if (start > 1) {
                    pages.push(1);
                    if (start > 2) pages.push('...');
                }
                for (var i = start; i <= end; i++) pages.push(i);
                if (end < totalPages) {
                    if (end < totalPages - 1) pages.push('...');
                    pages.push(totalPages);
                }
            }

            for (var j = 0; j < pages.length; j++) {
                var item = pages[j];
                if (item === '...') {
                    var dots = el('span', 'hd-page-ellipsis', '…');
                    dots.setAttribute('aria-hidden', 'true');
                    controls.appendChild(dots);
                } else if (item === current) {
                    makeButton(String(item), item, {
                        current: true,
                        extraClass: 'is-current',
                        title: '当前页'
                    });
                } else {
                    makeButton(String(item), item, {});
                }
            }

            var nextDisabled = !pg.has_next;
            makeButton('下一页', pg.next_num, {
                disabled: nextDisabled,
                title: nextDisabled ? '已是最后一页' : ''
            });

            pagination.appendChild(nav);
            return currentBtn;
        }

        function doSearch(page, options) {
            var opts = options || {};
            var keyword = normalizeKeyword(opts.keyword !== undefined ? opts.keyword : input.value);
            var targetPage = normalizePage(page);
            var seq = ++requestSeq;
            clearListMessage();
            setSearchBusy(true);

            var params = new URLSearchParams();
            params.set('context', 'index');
            params.set('page', String(targetPage));
            params.set('per_page', String(PER_PAGE));
            params.set('keyword', keyword);

            return fetchJson(SEARCH_URL + '?' + params.toString())
                .then(function (result) {
                    if (seq !== requestSeq) return null;
                    if (!result || result.success !== true) {
                        throw new Error((result && result.message) ? result.message : '搜索未成功');
                    }
                    var rows = Array.isArray(result.rows) ? result.rows : [];
                    var pg = (result.pagination && typeof result.pagination === 'object') ? result.pagination : {};
                    var total = Number(pg.total);
                    if (!isFinite(total)) total = rows.length;
                    var totalPages = toInt(pg.total_pages, 0);
                    var current = normalizePage(pg.current_page !== undefined ? pg.current_page : pg.page);
                    if (rows.length === 0 && total > 0 && totalPages >= 1 && current > totalPages) {
                        return doSearch(totalPages, { push: opts.push, keyword: keyword });
                    }

                    currentKeyword = keyword;
                    currentPage = current;
                    renderRows(rows, keyword);
                    renderPagination(pg);
                    updateSummary(total, keyword);

                    if (opts.push === true) {
                        var url = buildPageUrl(keyword, current);
                        if (window.history && typeof window.history.pushState === 'function') {
                            window.history.pushState({ page: current, keyword: keyword }, '', url);
                        }
                    }

                    if (opts.focusPagination === true) {
                        var currentTrigger = pagination.querySelector('button[aria-current="page"]');
                        if (currentTrigger && typeof currentTrigger.focus === 'function') {
                            try { currentTrigger.focus(); } catch (error) { /* 忽略焦点异常 */ }
                        }
                    }
                    return result;
                })
                .catch(function (error) {
                    if (seq !== requestSeq) return;
                    // 失败时保留旧表格、旧分页与旧 URL，仅显示可恢复的错误说明。
                    showListError(searchErrorMessage(error));
                })
                .then(function (value) {
                    if (seq === requestSeq) setSearchBusy(false);
                    return value;
                });
        }

        function resetSearch() {
            input.value = '';
            try { input.focus(); } catch (error) { /* 忽略焦点异常 */ }
            doSearch(1, { push: true });
        }

        function submitSearch(event) {
            if (event) event.preventDefault();
            if (searchBtn.disabled) return;
            doSearch(1, { push: true });
        }

        form.addEventListener('submit', submitSearch);
        searchBtn.addEventListener('click', submitSearch);
        resetBtn.addEventListener('click', function (event) {
            if (event) event.preventDefault();
            resetSearch();
        });

        root.addEventListener('click', function (event) {
            var node = event.target;
            while (node && node !== root) {
                if (node.nodeType === 1 && node.hasAttribute('data-home-reset')) {
                    event.preventDefault();
                    resetSearch();
                    return;
                }
                node = node.parentNode;
            }
        });

        pagination.addEventListener('click', function (event) {
            var trigger = findPageTrigger(event.target, pagination);
            if (!trigger) return;
            var isLink = trigger.tagName === 'A';
            if (isLink) {
                if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            }
            if (trigger.disabled || trigger.getAttribute('aria-disabled') === 'true') {
                event.preventDefault();
                return;
            }
            var target = normalizePage(trigger.getAttribute('data-page'));
            if (target === currentPage) {
                if (isLink) event.preventDefault();
                return;
            }
            if (isLink) event.preventDefault();
            doSearch(target, { push: true, focusPagination: true });
        });

        window.addEventListener('popstate', function () {
            var state = readUrlState();
            input.value = state.keyword;
            doSearch(state.page, { push: false, keyword: state.keyword });
        });
    }

    /* ---------- 实时时间 ---------- */

    function updateCurrentTime() {
        var node = document.getElementById('current-time');
        if (!node) return;
        node.textContent = new Date().toLocaleTimeString();
    }

    /* ---------- 初始化 ---------- */

    function init() {
        if (!document.getElementById('homePage')) return;
        var data = readHomeData();
        updateRecentMonthCount(data);
        try {
            initCharts(data);
        } catch (error) {
            console.warn('[home] 图表初始化失败，继续加载列表交互', error);
            showAllChartFallbacks('图表组件未能加载，请稍后刷新页面重试。');
        }
        initSearch(data);
        updateCurrentTime();
        window.setInterval(updateCurrentTime, 1000);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})(window, document);
