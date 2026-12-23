/* ========================================
   F3b 标准文件库 / 页面交互脚本
   作用域：#standardLibraryPage 内的客户端关键词筛选、删除确认与上传防重复提交。
   约束：
   - 动态/用户文本只经 textContent 写入，不拼接标记字符串；
   - 删除确认统一走 window.UI.confirm；UI 未就绪时保守不执行，不退回原生确认框；
   - 上传表单保持原生提交，只在 submit 时禁用按钮并标记 aria-busy。
   ======================================== */
(function (window, document) {
    'use strict';

    function toText(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function init() {
        var root = document.getElementById('standardLibraryPage');
        if (!root) return;

        var tbody = document.getElementById('standardFileBody');
        var searchInput = document.getElementById('searchInput');
        var countEl = document.getElementById('slResultCount');
        var searchEmpty = document.getElementById('slSearchEmpty');
        var table = tbody && typeof tbody.closest === 'function' ? tbody.closest('table') : null;

        var rows = [];
        var total = 0;
        if (tbody) {
            var nodeList = tbody.querySelectorAll('tr[data-file-id]');
            for (var i = 0; i < nodeList.length; i++) {
                rows.push({
                    row: nodeList[i],
                    text: toText(nodeList[i].textContent).toLocaleLowerCase()
                });
            }
            total = rows.length;
        }
        if (countEl) countEl.setAttribute('data-total', String(total));

        function updateCount(visible, query) {
            if (!countEl) return;
            if (query === '' || visible === total) {
                countEl.textContent = '共 ' + total + ' 份标准文件';
            } else {
                countEl.textContent = '显示 ' + visible + ' / ' + total + ' 份标准文件';
            }
        }

        function applySearch() {
            if (!tbody) return;
            var query = searchInput ? toText(searchInput.value).trim().toLocaleLowerCase() : '';
            var visible = 0;
            for (var i = 0; i < rows.length; i++) {
                var item = rows[i];
                var matches = query === '' || item.text.indexOf(query) !== -1;
                item.row.hidden = !matches;
                if (matches) visible += 1;
            }
            if (searchEmpty) {
                searchEmpty.hidden = !(total > 0 && visible === 0 && query !== '');
            }
            if (table) {
                table.classList.toggle('sl-table--empty', visible === 0);
            }
            updateCount(visible, query);
        }

        if (searchInput) {
            searchInput.addEventListener('input', applySearch);
            searchInput.addEventListener('keydown', function (event) {
                if (event.key === 'Enter') {
                    // 关键词只用于当前页客户端筛选，回车时避免整页刷新丢失关键词。
                    event.preventDefault();
                    applySearch();
                }
            });
        }
        // 浏览器“后退”恢复输入框内容时同步筛选结果，避免显示与关键词不一致。
        applySearch();

        /* ---------- 删除：统一页内确认，确认前绝不跳转 ---------- */

        if (tbody) {
            tbody.addEventListener('click', async function (event) {
                var target = event.target;
                var button = target && typeof target.closest === 'function'
                    ? target.closest('.js-delete') : null;
                if (!button || !tbody.contains(button)) return;
                if (button.disabled || button.getAttribute('data-sl-pending') === '1') return;

                var deleteUrl = button.getAttribute('data-delete-url') || '';
                var filename = button.getAttribute('data-filename') || '';
                var ui = window.UI;
                if (!ui || typeof ui.confirm !== 'function') {
                    // 共享确认框尚未就绪时保持保守：不执行删除，不退回原生确认框。
                    return;
                }
                if (!/^\/admin\/database\/delete\/\d+$/.test(deleteUrl)) {
                    if (typeof ui.toast === 'function') {
                        ui.toast('删除链接无效，请刷新页面后重试。', 'error', 6000);
                    }
                    return;
                }

                button.disabled = true;
                button.setAttribute('data-sl-pending', '1');
                button.setAttribute('aria-busy', 'true');
                try {
                    var confirmed = await window.UI.confirm({
                        title: '删除标准文件？',
                        message: '将删除「' + filename + '」，删除后不可恢复。',
                        confirmText: '删除',
                        cancelText: '取消',
                        danger: true
                    });
                    if (confirmed === true) {
                        window.location.assign(deleteUrl);
                        return;
                    }
                    // 取消或关闭：恢复按钮与焦点，不跳转、不修改任何数据。
                    button.disabled = false;
                    button.removeAttribute('data-sl-pending');
                    button.removeAttribute('aria-busy');
                    try { button.focus(); } catch (e) { /* 忽略焦点恢复异常 */ }
                } catch (err) {
                    button.disabled = false;
                    button.removeAttribute('data-sl-pending');
                    button.removeAttribute('aria-busy');
                    try { button.focus(); } catch (e) { /* 忽略焦点恢复异常 */ }
                    if (window.UI && typeof window.UI.toast === 'function') {
                        window.UI.toast('删除确认暂不可用，请稍后重试。', 'error', 6000);
                    }
                }
            });
        }

        /* ---------- 上传：原生提交，仅禁用按钮防重复 ---------- */

        var uploadForm = document.getElementById('libraryUploadForm');
        if (uploadForm) {
            uploadForm.addEventListener('submit', function () {
                var submitBtn = uploadForm.querySelector('button[type="submit"]');
                if (!submitBtn) return;
                if (submitBtn.disabled || submitBtn.getAttribute('aria-busy') === 'true') return;
                submitBtn.disabled = true;
                submitBtn.setAttribute('aria-busy', 'true');
                var label = submitBtn.querySelector('.sl-btn__text');
                if (label) {
                    label.textContent = '上传中…';
                } else {
                    submitBtn.textContent = '上传中…';
                }
            });
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})(window, document);
