/* ========================================
   F3c-4 回收站（/admin/projects/trash）页面交互脚本
   作用域：#adminTrashPage 内的 form[data-confirm]。
   约束：
   - 恢复（GET 表单）与彻底删除（POST 表单）均先经 window.UI.confirm；
   - 仅 confirmed === true 才原生提交；取消/Esc 不提交；
   - UI 未就绪时保守不提交，显示页内可读提示，不退回原生确认框；
   - 提交中标记并禁用按钮，防重复点击；动态文本只用 DOM API / textContent / value。
   ======================================== */
(function (window, document) {
    'use strict';

    function toText(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function submitFormNatively(form) {
        var nativeSubmit = window.HTMLFormElement
            && window.HTMLFormElement.prototype
            && window.HTMLFormElement.prototype.submit;
        if (typeof nativeSubmit === 'function') {
            nativeSubmit.call(form);
        } else {
            form.submit();
        }
    }

    function lockSubmitter(form, submitter) {
        var button = submitter && submitter.nodeType === 1
            ? submitter
            : form.querySelector('button[type="submit"]');
        if (!button) return;
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
    }

    function pageNotice(message) {
        var notice = document.getElementById('adminTrashNotice');
        if (!notice) return;
        notice.textContent = toText(message);
        notice.hidden = false;
        try {
            notice.focus();
        } catch (error) { /* 提示已写入可读区域 */ }
    }

    function readConfirmOptions(form) {
        var message = toText(form.getAttribute('data-confirm-text'));
        if (!message) {
            var fallback = toText(form.getAttribute('data-confirm'));
            if (fallback && fallback !== 'true') message = fallback;
        }
        return {
            title: toText(form.getAttribute('data-confirm-title')) || '请确认',
            message: message,
            confirmText: toText(form.getAttribute('data-confirm-label')) || '确认',
            cancelText: toText(form.getAttribute('data-confirm-cancel')) || '取消',
            danger: toText(form.getAttribute('data-confirm-danger')).toLowerCase() === 'true'
        };
    }

    function resetTransientState() {
        var forms = document.querySelectorAll('form[data-submitting="true"], form[data-confirm-pending="true"]');
        Array.prototype.forEach.call(forms, function (form) {
            form.removeAttribute('data-submitting');
            form.removeAttribute('data-confirm-pending');
            var buttons = form.querySelectorAll('button[aria-busy="true"]');
            Array.prototype.forEach.call(buttons, function (button) {
                button.disabled = false;
                button.removeAttribute('aria-busy');
            });
        });
    }

    function initConfirmForms() {
        var forms = document.querySelectorAll('#adminTrashPage form[data-confirm]');
        Array.prototype.forEach.call(forms, function (form) {
            form.addEventListener('submit', function (event) {
                event.preventDefault();

                if (form.getAttribute('data-submitting') === 'true'
                    || form.getAttribute('data-confirm-pending') === 'true') {
                    return;
                }

                if (!window.UI || typeof window.UI.confirm !== 'function') {
                    pageNotice('确认组件未能加载，操作未提交。请刷新页面后重试。');
                    return;
                }

                var submitter = event.submitter || form.querySelector('button[type="submit"]');
                form.setAttribute('data-confirm-pending', 'true');

                window.UI.confirm(readConfirmOptions(form)).then(function (confirmed) {
                    form.removeAttribute('data-confirm-pending');
                    if (confirmed !== true) return;
                    if (form.getAttribute('data-submitting') === 'true') return;
                    form.setAttribute('data-submitting', 'true');
                    lockSubmitter(form, submitter);
                    submitFormNatively(form);
                }).catch(function () {
                    form.removeAttribute('data-confirm-pending');
                    pageNotice('确认操作未完成，操作未提交。请稍后重试。');
                });
            });
        });
    }

    window.addEventListener('pageshow', resetTransientState);

    initConfirmForms();
})(window, document);
