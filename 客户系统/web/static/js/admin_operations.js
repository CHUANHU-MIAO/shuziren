/* ========================================
   F3c-2 运营管理（/admin/operations）页面交互脚本
   作用域：#operationsPage 与 #addExpenseModal / #addPettyCashModal。
   约束：
   - 图表数据全部来自 #opsData JSON（window.OPS_DATA），不在脚本里拼后端文本；
   - 动态文本只经 textContent / DOM API 写入，不拼接标记字符串；
   - 删除确认统一走 window.UI.confirm；UI 未就绪时保守不提交，不退回原生确认框；
   - 保留三张 ECharts 图表配置、图例/提示/格式化/点击跳转逻辑；
   - ECharts 未加载或数据解析失败只警告并显示静态兜底文案，不阻塞表单交互。
   ======================================== */
(function (window, document) {
    'use strict';

    var COLORS = {
        fg: '#0F172A',
        muted: '#475569',
        border: '#E4E7EB',
        primary: '#1E3A5F',
        secondary: '#2563EB',
        success: '#059669',
        successStrong: '#047857',
        danger: '#DC2626',
        dangerStrong: '#B91C1C',
        warning: '#B45309',
        gold: '#D97706'
    };

    var CHART_IDS = ['revenueChart', 'expenseChart', 'profitChart'];
    var CHART_FONT = '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif';
    var charts = [];

    function toText(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function toNumber(value) {
        var number = Number(value);
        return isFinite(number) ? number : 0;
    }

    function pad2(value) {
        return value < 10 ? '0' + value : String(value);
    }

    function todayISO() {
        var now = new Date();
        return now.getFullYear() + '-' + pad2(now.getMonth() + 1) + '-' + pad2(now.getDate());
    }

    /* ---------- 图表数据 ---------- */

    function readOpsData() {
        var node = document.getElementById('opsData');
        if (!node) {
            console.warn('[ops] 未找到 #opsData 数据块，跳过图表初始化');
            return null;
        }
        try {
            var parsed = JSON.parse(toText(node.textContent));
            if (!parsed || typeof parsed !== 'object') {
                throw new Error('invalid ops data');
            }
            window.OPS_DATA = parsed;
            return parsed;
        } catch (error) {
            console.warn('[ops] #opsData 解析失败，跳过图表初始化', error);
            return null;
        }
    }

    function setChartFallback(chartId, show) {
        var dom = document.getElementById(chartId);
        var fallbacks = document.querySelectorAll('[data-chart-fallback]');
        for (var i = 0; i < fallbacks.length; i++) {
            if (fallbacks[i].getAttribute('data-chart-fallback') === chartId) {
                fallbacks[i].hidden = !show;
            }
        }
        if (dom) {
            dom.hidden = Boolean(show);
        }
    }

    function showAllChartFallbacks() {
        for (var i = 0; i < CHART_IDS.length; i++) {
            setChartFallback(CHART_IDS[i], true);
        }
    }

    function isContainerReady(dom) {
        if (!dom || dom.hidden) return false;
        if (typeof dom.getClientRects === 'function' && dom.getClientRects().length === 0) {
            return false;
        }
        return true;
    }

    function initChart(echarts, chartId) {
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
                console.warn('[ops] 图表尺寸调整失败', error);
            }
        }
    }

    /* ---------- 总收入构成 ---------- */

    function buildRevenueOption(data) {
        var revenue = (data && data.revenue) || {};
        var received = toNumber(revenue.received);
        var receivable = toNumber(revenue.receivable);
        var total = toNumber(revenue.total);
        return {
            tooltip: {
                trigger: 'item',
                backgroundColor: 'rgba(255,255,255,0.97)',
                borderColor: COLORS.border,
                borderWidth: 1,
                padding: [8, 12],
                textStyle: { color: COLORS.fg, fontSize: 13 },
                formatter: '{b}: ¥{c}万 ({d}%)'
            },
            legend: {
                bottom: 0,
                left: 'center',
                textStyle: { color: COLORS.muted, fontSize: 12 },
                itemWidth: 12,
                itemHeight: 12,
                data: ['已收账款', '应收账款']
            },
            series: [{
                type: 'pie',
                radius: ['45%', '70%'],
                center: ['50%', '45%'],
                avoidLabelOverlap: false,
                label: {
                    show: true,
                    formatter: '¥{c}万',
                    fontSize: 11,
                    color: COLORS.muted
                },
                labelLine: {
                    length: 10,
                    length2: 8,
                    lineStyle: { color: '#CBD5E1' }
                },
                emphasis: {
                    label: { show: true, fontSize: 13, fontWeight: 'bold' }
                },
                data: [
                    { value: received, name: '已收账款', itemStyle: { color: COLORS.success } },
                    { value: receivable, name: '应收账款', itemStyle: { color: COLORS.gold } }
                ]
            }],
            graphic: [{
                type: 'text',
                left: 'center',
                top: '38%',
                style: {
                    text: '¥' + total.toFixed(2) + '万',
                    textAlign: 'center',
                    fill: COLORS.fg,
                    font: 'bold 18px ' + CHART_FONT
                }
            }]
        };
    }

    function safeInternalPath(value) {
        if (typeof value !== 'string') return '';
        if (/[\u0000-\u001F\u007F]/.test(value)) return '';
        if (value.indexOf('\\') !== -1) return '';
        if (value.charAt(0) === '/' && value.charAt(1) !== '/') return value;
        return '';
    }

    function bindRevenueNavigation(chart, data) {
        var links = (data && data.links) || {};
        chart.on('click', function (params) {
            if (!params) return;
            var target = '';
            if (params.name === '已收账款') {
                target = safeInternalPath(links.received || '/admin/projects?payment_group=received');
            } else if (params.name === '应收账款') {
                target = safeInternalPath(links.receivable || '/admin/projects?payment_group=receivable');
            }
            if (target) {
                window.location.href = target;
            }
        });
    }

    /* ---------- 总支出构成 ---------- */

    function buildExpenseOption(data) {
        var expense = (data && data.expense) || {};
        var project = toNumber(expense.project);
        var operating = toNumber(expense.operating);
        var total = toNumber(expense.total);
        return {
            tooltip: {
                trigger: 'item',
                backgroundColor: 'rgba(255,255,255,0.97)',
                borderColor: COLORS.border,
                borderWidth: 1,
                padding: [8, 12],
                textStyle: { color: COLORS.fg, fontSize: 13 },
                formatter: '{b}: ¥{c}万 ({d}%)'
            },
            legend: {
                bottom: 0,
                left: 'center',
                textStyle: { color: COLORS.muted, fontSize: 12 },
                itemWidth: 12,
                itemHeight: 12,
                data: ['项目支出', '运营支出']
            },
            series: [{
                type: 'pie',
                radius: ['45%', '70%'],
                center: ['50%', '45%'],
                avoidLabelOverlap: false,
                label: {
                    show: true,
                    formatter: '¥{c}万',
                    fontSize: 11,
                    color: COLORS.muted
                },
                labelLine: {
                    length: 10,
                    length2: 8,
                    lineStyle: { color: '#CBD5E1' }
                },
                emphasis: {
                    label: { show: true, fontSize: 13, fontWeight: 'bold' }
                },
                data: [
                    { value: project, name: '项目支出', itemStyle: { color: COLORS.secondary } },
                    { value: operating, name: '运营支出', itemStyle: { color: COLORS.warning } }
                ]
            }],
            graphic: [{
                type: 'text',
                left: 'center',
                top: '38%',
                style: {
                    text: '¥' + total.toFixed(2) + '万',
                    textAlign: 'center',
                    fill: COLORS.fg,
                    font: 'bold 18px ' + CHART_FONT
                }
            }]
        };
    }

    /* ---------- 近6个月经营状况 ---------- */

    function buildProfitTooltip() {
        return function (params) {
            var list = Array.isArray(params) ? params : [params];
            var wrap = document.createElement('div');
            wrap.className = 'ops-tt';
            if (!list.length) return wrap;

            var first = list[0] || {};
            var title = document.createElement('div');
            title.className = 'ops-tt__title';
            title.textContent = toText(first.axisValue);
            wrap.appendChild(title);

            var seriesColors = {
                '已收账款': COLORS.success,
                '总支出': COLORS.danger,
                '经营利润': COLORS.primary
            };

            for (var i = 0; i < list.length; i++) {
                var item = list[i] || {};
                var value = toNumber(item.value);
                var row = document.createElement('div');
                row.className = 'ops-tt__row';

                var name = document.createElement('span');
                name.className = 'ops-tt__name';
                var dot = document.createElement('span');
                dot.className = 'ops-tt__dot';
                dot.setAttribute('aria-hidden', 'true');
                var dotColor = seriesColors[item.seriesName] || COLORS.muted;
                if (item.seriesName === '经营利润' && value < 0) {
                    dotColor = COLORS.dangerStrong;
                }
                dot.style.background = dotColor;
                name.appendChild(dot);
                name.appendChild(document.createTextNode(toText(item.seriesName)));

                var amount = document.createElement('strong');
                amount.className = 'ops-tt__value';
                amount.textContent = (value >= 0 ? '+' : '') + '¥' + value.toFixed(2) + '万';

                row.appendChild(name);
                row.appendChild(amount);
                wrap.appendChild(row);
            }
            return wrap;
        };
    }

    function buildProfitOption(data) {
        var profit = (data && data.profit) || {};
        var labels = Array.isArray(profit.labels) ? profit.labels : [];
        var revenues = Array.isArray(profit.revenues) ? profit.revenues : [];
        var expenses = Array.isArray(profit.expenses) ? profit.expenses : [];
        var profits = Array.isArray(profit.profits) ? profit.profits : [];

        function barData(values, color, negativeColor) {
            var result = [];
            for (var i = 0; i < values.length; i++) {
                var value = toNumber(values[i]);
                var itemColor = (negativeColor && value < 0) ? negativeColor : color;
                result.push({
                    value: value,
                    itemStyle: { color: itemColor, borderRadius: [3, 3, 0, 0] }
                });
            }
            return result;
        }

        function barLabel(color, negativeColor, formatter) {
            var label = {
                show: true,
                position: 'top',
                formatter: formatter,
                fontSize: 10,
                color: color
            };
            if (negativeColor) {
                label.color = function (p) {
                    return toNumber(p && p.value) < 0 ? negativeColor : color;
                };
            }
            return label;
        }

        return {
            color: [COLORS.success, COLORS.danger, COLORS.primary],
            tooltip: {
                trigger: 'axis',
                backgroundColor: 'rgba(255,255,255,0.97)',
                borderColor: COLORS.border,
                borderWidth: 1,
                padding: 10,
                textStyle: { color: COLORS.fg, fontSize: 13 },
                axisPointer: {
                    type: 'shadow',
                    label: {
                        backgroundColor: COLORS.primary,
                        color: '#FFFFFF',
                        fontSize: 10,
                        padding: [3, 8]
                    }
                },
                formatter: buildProfitTooltip()
            },
            legend: {
                data: ['已收账款', '总支出', '经营利润'],
                top: 0,
                left: 'center',
                textStyle: { color: COLORS.muted, fontSize: 12 },
                itemWidth: 14,
                itemHeight: 10
            },
            xAxis: {
                type: 'category',
                data: labels,
                axisLabel: { color: COLORS.muted, fontSize: 11 },
                axisLine: { lineStyle: { color: COLORS.border } },
                axisTick: { alignWithLabel: true }
            },
            yAxis: {
                type: 'value',
                name: '金额 (万元)',
                nameTextStyle: { color: COLORS.muted, fontSize: 11 },
                axisLabel: {
                    color: COLORS.muted,
                    formatter: function (value) {
                        return '¥' + toNumber(value).toFixed(0) + '万';
                    }
                },
                splitLine: { show: false }
            },
            grid: { left: '12%', right: '5%', bottom: '18%', top: '18%', containLabel: true },
            series: [
                {
                    name: '已收账款',
                    type: 'bar',
                    barWidth: '28%',
                    barGap: '0%',
                    barCategoryGap: '70%',
                    data: barData(revenues, COLORS.success, null),
                    label: barLabel(COLORS.success, null, function (p) {
                        return '¥' + toNumber(p && p.value).toFixed(1) + '万';
                    })
                },
                {
                    name: '总支出',
                    type: 'bar',
                    barWidth: '28%',
                    barGap: '0%',
                    barCategoryGap: '70%',
                    data: barData(expenses, COLORS.danger, null),
                    label: barLabel(COLORS.danger, null, function (p) {
                        return '¥' + toNumber(p && p.value).toFixed(1) + '万';
                    })
                },
                {
                    name: '经营利润',
                    type: 'bar',
                    barWidth: '28%',
                    barGap: '0%',
                    barCategoryGap: '70%',
                    data: barData(profits, COLORS.primary, COLORS.dangerStrong),
                    label: barLabel(COLORS.primary, COLORS.dangerStrong, function (p) {
                        var value = toNumber(p && p.value);
                        return (value >= 0 ? '+' : '') + '¥' + value.toFixed(1) + '万';
                    })
                }
            ]
        };
    }

    function initCharts() {
        var data = readOpsData();
        if (!data) {
            showAllChartFallbacks();
            return;
        }
        var echarts = window.echarts;
        if (!echarts || typeof echarts.init !== 'function') {
            console.warn('[ops] ECharts 未加载，跳过图表初始化');
            showAllChartFallbacks();
            return;
        }

        var revenueChart = initChart(echarts, 'revenueChart');
        if (revenueChart) {
            revenueChart.setOption(buildRevenueOption(data));
            bindRevenueNavigation(revenueChart, data);
        }
        var expenseChart = initChart(echarts, 'expenseChart');
        if (expenseChart) {
            expenseChart.setOption(buildExpenseOption(data));
        }
        var profitChart = initChart(echarts, 'profitChart');
        if (profitChart) {
            profitChart.setOption(buildProfitOption(data));
        }
        if (charts.length > 0) {
            window.addEventListener('resize', resizeCharts);
        }
    }

    /* ---------- 表单联动与弹窗默认值 ---------- */

    function setupExpenseTypeToggle() {
        var typeSelect = document.getElementById('expenseType');
        var group = document.getElementById('projectSelectGroup');
        if (!typeSelect || !group) return;
        var projectSelect = group.querySelector('select[name="project_id"]');

        function applyProjectRequirement() {
            var isProject = typeSelect.value === '项目支出';
            group.hidden = !isProject;
            if (projectSelect) {
                projectSelect.required = isProject;
                if (!isProject) {
                    projectSelect.value = '';
                }
            }
        }

        typeSelect.addEventListener('change', applyProjectRequirement);
        applyProjectRequirement();
    }

    function resetFormBusy(form) {
        if (!form) return;
        form.removeAttribute('data-submitting');
        var submitBtn = form.querySelector('button[type="submit"]');
        if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.removeAttribute('aria-busy');
        }
    }

    function setupModalDefaults() {
        var expenseModal = document.getElementById('addExpenseModal');
        if (expenseModal) {
            var expenseForm = expenseModal.querySelector('form');
            expenseModal.addEventListener('show.bs.modal', function () {
                if (!expenseForm) return;
                expenseForm.reset();
                resetFormBusy(expenseForm);
                var typeSelect = document.getElementById('expenseType');
                var group = document.getElementById('projectSelectGroup');
                var projectSelect = document.getElementById('projectSelect');
                if (typeSelect) typeSelect.value = '';
                if (projectSelect) {
                    projectSelect.required = false;
                    projectSelect.value = '';
                }
                if (group) group.hidden = true;
                var useDate = document.getElementById('expenseUseDate');
                if (useDate) useDate.value = todayISO();
            });
        }

        var pettyModal = document.getElementById('addPettyCashModal');
        if (pettyModal) {
            var pettyForm = pettyModal.querySelector('form');
            pettyModal.addEventListener('show.bs.modal', function () {
                if (!pettyForm) return;
                pettyForm.reset();
                resetFormBusy(pettyForm);
                var receivedTime = document.getElementById('pettyReceivedTime');
                if (receivedTime) receivedTime.value = todayISO();
            });
        }
    }

    function setupSubmitGuards() {
        var forms = document.querySelectorAll('#addExpenseModal form, #addPettyCashModal form');
        for (var i = 0; i < forms.length; i++) {
            (function (form) {
                form.addEventListener('submit', function (event) {
                    if (form.getAttribute('data-submitting') === '1') {
                        event.preventDefault();
                        return;
                    }
                    form.setAttribute('data-submitting', '1');
                    var submitBtn = form.querySelector('button[type="submit"]');
                    if (submitBtn) {
                        submitBtn.disabled = true;
                        submitBtn.setAttribute('aria-busy', 'true');
                    }
                });
            })(forms[i]);
        }
    }

    /* ---------- 删除确认（沿用原 POST 删除表单） ---------- */

    function setupDeleteConfirm() {
        var forms = document.querySelectorAll('form.ops-delete-form');
        for (var i = 0; i < forms.length; i++) {
            (function (form) {
                form.addEventListener('submit', async function (event) {
                    event.preventDefault();
                    if (form.getAttribute('data-confirm-open') === '1') return;

                    var ui = window.UI;
                    if (!ui || typeof ui.confirm !== 'function') {
                        console.warn('[ops] 确认框组件未就绪，已取消本次删除提交');
                        return;
                    }

                    var submitBtn = form.querySelector('button[type="submit"]');
                    form.setAttribute('data-confirm-open', '1');
                    if (submitBtn) {
                        submitBtn.disabled = true;
                        submitBtn.setAttribute('aria-busy', 'true');
                    }

                    function restore() {
                        form.removeAttribute('data-confirm-open');
                        if (submitBtn) {
                            submitBtn.disabled = false;
                            submitBtn.removeAttribute('aria-busy');
                            try {
                                submitBtn.focus();
                            } catch (error) { /* 忽略焦点恢复异常 */ }
                        }
                    }

                    try {
                        var confirmed = await ui.confirm({
                            title: form.getAttribute('data-confirm-title') || '删除支出记录？',
                            message: form.getAttribute('data-confirm') || '确定删除这条支出记录吗？删除后不可恢复。',
                            confirmText: form.getAttribute('data-confirm-ok') || '删除',
                            cancelText: form.getAttribute('data-confirm-cancel') || '取消',
                            danger: true
                        });
                        if (confirmed === true) {
                            // 原生提交绕过本监听，保留原 POST action 与 CSRF/权限校验链路
                            HTMLFormElement.prototype.submit.call(form);
                            return;
                        }
                        restore();
                    } catch (error) {
                        restore();
                        if (typeof ui.toast === 'function') {
                            ui.toast('删除确认暂不可用，请稍后重试。', 'error', 6000);
                        }
                    }
                });
            })(forms[i]);
        }
    }

    function resetInteractiveStateOnRestore() {
        var forms = document.querySelectorAll('#addExpenseModal form, #addPettyCashModal form, form.ops-delete-form');
        for (var i = 0; i < forms.length; i++) {
            forms[i].removeAttribute('data-confirm-open');
            resetFormBusy(forms[i]);
        }
    }

    function init() {
        if (!document.getElementById('operationsPage')) return;

        setupExpenseTypeToggle();
        setupModalDefaults();
        setupSubmitGuards();
        setupDeleteConfirm();
        initCharts();
        window.addEventListener('pageshow', resetInteractiveStateOnRestore);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})(window, document);
