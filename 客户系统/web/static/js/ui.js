/* ========================================
   共享 UI 基础组件（UI-001）
   对外只暴露 window.UI：
     UI.toast(message, type = 'info', duration = 3500)
     UI.confirm(options) -> Promise<boolean>
     UI.busy(button, task) -> Promise<task 返回值>
     UI.safeHref(value) -> string
   约束：所有后端/用户文本只经 textContent / DOM API 写入，不拼 HTML。
   ======================================== */
(function (window, document) {
    'use strict';

    var TOAST_REGION_ID = 'ui-toast-region';
    var MAX_TOASTS = 3;
    var DEFAULT_TOAST_DURATION = 3500;
    var TOAST_LEAVE_MS = 160;

    // 合法提示类型及对应 Bootstrap Icons 图标（图标仅装饰，文字始终输出）
    var TOAST_TYPES = {
        success: 'bi-check-circle-fill',
        info: 'bi-info-circle-fill',
        warning: 'bi-exclamation-triangle-fill',
        error: 'bi-x-circle-fill'
    };

    var dialogSeq = 0;

    function toText(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function normalizeToastType(type) {
        if (typeof type === 'string') {
            var normalized = type.toLowerCase();
            if (Object.prototype.hasOwnProperty.call(TOAST_TYPES, normalized)) {
                return normalized;
            }
        }
        return 'info';
    }

    function prefersReducedMotion() {
        try {
            return typeof window.matchMedia === 'function'
                && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        } catch (e) {
            return false;
        }
    }

    function getToastRegion() {
        var region = document.getElementById(TOAST_REGION_ID);
        if (!region) {
            region = document.createElement('div');
            region.id = TOAST_REGION_ID;
            region.className = 'ui-toast-region';
            (document.body || document.documentElement).appendChild(region);
        }
        return region;
    }

    /**
     * 轻提示：纯 DOM + textContent 构建，固定右上角，最多同时显示 3 条。
     * success/info 使用 role=status + aria-live=polite；warning/error 使用 role=alert。
     * 错误/警告建议调用方显式传入更长时长（如 6000）。
     * @returns {HTMLElement} 新建的提示节点（便于测试或提前移除）
     */
    function toast(message, type = 'info', duration = DEFAULT_TOAST_DURATION) {
        var toastType = normalizeToastType(type);
        var isAlert = toastType === 'error' || toastType === 'warning';
        var region = getToastRegion();

        // 超出上限时先移除最早的一条
        while (region.children.length >= MAX_TOASTS) {
            region.removeChild(region.firstElementChild);
        }

        var el = document.createElement('div');
        el.className = 'ui-toast ui-toast--' + toastType;
        el.setAttribute('role', isAlert ? 'alert' : 'status');
        if (isAlert) {
            el.setAttribute('aria-live', 'assertive');
        } else {
            el.setAttribute('aria-live', 'polite');
        }
        el.setAttribute('aria-atomic', 'true');

        var icon = document.createElement('i');
        icon.className = 'bi ' + TOAST_TYPES[toastType] + ' ui-toast__icon';
        icon.setAttribute('aria-hidden', 'true');

        var text = document.createElement('span');
        text.className = 'ui-toast__message';
        text.textContent = toText(message);

        var closeBtn = document.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'ui-toast__close';
        closeBtn.setAttribute('aria-label', '关闭提示');
        var closeIcon = document.createElement('span');
        closeIcon.setAttribute('aria-hidden', 'true');
        closeIcon.textContent = '×';
        closeBtn.appendChild(closeIcon);

        el.appendChild(icon);
        el.appendChild(text);
        el.appendChild(closeBtn);

        var dismissed = false;
        var timer = null;

        function dismiss() {
            if (dismissed) return;
            dismissed = true;
            if (timer) {
                window.clearTimeout(timer);
                timer = null;
            }
            if (!el.parentNode) return;
            if (prefersReducedMotion()) {
                el.parentNode.removeChild(el);
                return;
            }
            el.classList.add('ui-toast--leaving');
            window.setTimeout(function () {
                if (el.parentNode) el.parentNode.removeChild(el);
            }, TOAST_LEAVE_MS);
        }

        closeBtn.addEventListener('click', dismiss);

        region.appendChild(el);

        var ms = (typeof duration === 'number' && isFinite(duration) && duration > 0)
            ? duration
            : DEFAULT_TOAST_DURATION;
        timer = window.setTimeout(dismiss, ms);

        return el;
    }

    /**
     * 仅允许站内相对路径（单个前导 /）或页内锚点（# 开头）。
     * 拒绝协议相对地址（//）、反斜杠、协议（javascript:/http: 等）及控制字符，
     * 防止链接被浏览器规范化后逃逸为外域地址。
     */
    function safeHref(value) {
        if (typeof value !== 'string') return '#';
        if (/[\u0000-\u001F\u007F]/.test(value)) return '#';
        if (value.indexOf('\\') !== -1) return '#';
        if (value.charAt(0) === '/' && value.charAt(1) !== '/') return value;
        if (value.charAt(0) === '#') return value;
        return '#';
    }

    function normalizeConfirmOptions(options) {
        var isString = typeof options === 'string';
        var opts = (!isString && options && typeof options === 'object') ? options : {};
        var title = isString ? '请确认' : (opts.title === undefined || opts.title === null ? '' : toText(opts.title));
        var message = isString ? options : toText(opts.message);
        var confirmText = toText(opts.confirmText);
        var cancelText = toText(opts.cancelText);
        return {
            title: title || '请确认',
            message: message,
            confirmText: confirmText || '确认',
            cancelText: cancelText || '取消',
            danger: opts.danger === true
        };
    }

    function supportsNativeDialog() {
        return typeof window.HTMLDialogElement !== 'undefined'
            && typeof window.HTMLDialogElement.prototype.showModal === 'function'
            && typeof window.HTMLDialogElement.prototype.close === 'function';
    }

    function fallbackConfirm(opts) {
        // 兜底：仅当浏览器不支持原生 <dialog>.showModal() 时才退回 window.confirm。
        var text = [opts.title, opts.message].filter(Boolean).join('\n\n');
        try {
            return Promise.resolve(Boolean(window.confirm(text)));
        } catch (e) {
            return Promise.resolve(false);
        }
    }

    /**
     * 页内确认框。options 可为字符串（正文）或
     * {title, message, confirmText='确认', cancelText='取消', danger=false}。
     * 使用原生 <dialog>.showModal()：确认 true；取消 / Esc / 点击背景 false（只 resolve 一次）。
     * 打开前记录触发元素，关闭后归还焦点；危险操作默认聚焦“取消”。
     */
    function confirmDialog(options) {
        var opts = normalizeConfirmOptions(options);
        if (!supportsNativeDialog()) {
            return fallbackConfirm(opts);
        }

        return new Promise(function (resolve) {
            var trigger = document.activeElement;
            var settled = false;
            var finalized = false;
            var result = false;

            dialogSeq += 1;
            var titleId = 'ui-dialog-title-' + dialogSeq;
            var descId = 'ui-dialog-desc-' + dialogSeq;

            var dialog = document.createElement('dialog');
            dialog.className = 'ui-dialog';
            dialog.setAttribute('role', 'dialog');
            dialog.setAttribute('aria-modal', 'true');
            dialog.setAttribute('tabindex', '-1');

            var panel = document.createElement('div');
            panel.className = 'ui-dialog__panel';

            var title = document.createElement('h2');
            title.className = 'ui-dialog__title';
            title.id = titleId;
            title.textContent = opts.title;
            dialog.setAttribute('aria-labelledby', titleId);
            panel.appendChild(title);

            if (opts.message !== '') {
                var message = document.createElement('p');
                message.className = 'ui-dialog__message';
                message.id = descId;
                message.textContent = opts.message;
                dialog.setAttribute('aria-describedby', descId);
                panel.appendChild(message);
            }

            var actions = document.createElement('div');
            actions.className = 'ui-dialog__actions';

            var cancelBtn = document.createElement('button');
            cancelBtn.type = 'button';
            cancelBtn.className = 'ui-btn ui-btn--secondary';
            cancelBtn.textContent = opts.cancelText;

            var confirmBtn = document.createElement('button');
            confirmBtn.type = 'button';
            confirmBtn.className = 'ui-btn ' + (opts.danger ? 'ui-btn--danger' : 'ui-btn--primary');
            confirmBtn.textContent = opts.confirmText;

            actions.appendChild(cancelBtn);
            actions.appendChild(confirmBtn);
            panel.appendChild(actions);
            dialog.appendChild(panel);

            function restoreFocus() {
                if (!trigger || trigger === document.body) return;
                if (trigger.nodeType !== 1 || typeof trigger.focus !== 'function') return;
                if (trigger.isConnected === false) return;
                try {
                    trigger.focus();
                } catch (e) { /* 触发元素已不可聚焦时忽略 */ }
            }

            // close 事件统一清理：移除节点、归还焦点、resolve 一次
            function finalize() {
                if (finalized) return;
                finalized = true;
                dialog.removeEventListener('close', finalize);
                if (dialog.parentNode) dialog.parentNode.removeChild(dialog);
                restoreFocus();
                resolve(result);
            }

            function settle(value) {
                if (settled) return;
                settled = true;
                result = Boolean(value);
                if (dialog.open) {
                    dialog.close(); // close 事件触发 finalize 统一清理
                } else {
                    finalize();
                }
            }

            dialog.addEventListener('close', finalize);
            dialog.addEventListener('cancel', function (event) {
                // Esc：阻止默认直接关闭，统一走 settle(false) 清理
                event.preventDefault();
                settle(false);
            });
            dialog.addEventListener('click', function (event) {
                // 点击 ::backdrop 时事件目标为 dialog 本身；面板内部点击不关闭
                if (event.target === dialog) settle(false);
            });
            cancelBtn.addEventListener('click', function () { settle(false); });
            confirmBtn.addEventListener('click', function () { settle(true); });

            (document.body || document.documentElement).appendChild(dialog);

            try {
                dialog.showModal();
            } catch (e) {
                // 环境异常无法打开模态框时兜底，保证调用方 Promise 不会悬挂
                dialog.removeEventListener('close', finalize);
                if (dialog.parentNode) dialog.parentNode.removeChild(dialog);
                restoreFocus();
                if (!finalized) {
                    finalized = true;
                    var ok = false;
                    try {
                        ok = Boolean(window.confirm([opts.title, opts.message].filter(Boolean).join('\n\n')));
                    } catch (err) {
                        ok = false;
                    }
                    resolve(ok);
                }
                return;
            }

            // 打开后焦点移入：危险操作默认聚焦“取消”，普通确认聚焦主按钮
            var initial = opts.danger ? cancelBtn : confirmBtn;
            try {
                initial.focus();
            } catch (e) {
                try { dialog.focus(); } catch (e2) { /* 忽略 */ }
            }
        });
    }

    /**
     * 异步按钮忙碌态：禁用按钮、aria-busy=true、内容替换为 spinner + “处理中…”，
     * 无论成功失败都在 finally 恢复原 HTML / disabled / aria-busy；异常继续抛出。
     * button 为 null（或非元素）时直接执行并返回 task 结果。
     */
    async function busy(button, task) {
        var isElement = !!button
            && button.nodeType === 1
            && typeof button.setAttribute === 'function'
            && typeof button.appendChild === 'function';
        if (!isElement) {
            return await task();
        }

        var originalHTML = button.innerHTML;
        var wasDisabled = button.disabled;
        var hadAriaBusy = button.hasAttribute('aria-busy');
        var previousAriaBusy = button.getAttribute('aria-busy');

        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        while (button.firstChild) {
            button.removeChild(button.firstChild);
        }

        var spinner = document.createElement('span');
        spinner.className = 'ui-spinner';
        spinner.setAttribute('aria-hidden', 'true');
        var label = document.createElement('span');
        label.className = 'ui-busy__label';
        label.textContent = '处理中…';

        button.appendChild(spinner);
        button.appendChild(label);

        try {
            return await task();
        } finally {
            button.innerHTML = originalHTML;
            button.disabled = wasDisabled;
            if (hadAriaBusy) {
                button.setAttribute('aria-busy', previousAriaBusy === null ? 'false' : previousAriaBusy);
            } else {
                button.removeAttribute('aria-busy');
            }
        }
    }

    window.UI = {
        toast: toast,
        confirm: confirmDialog,
        busy: busy,
        safeHref: safeHref
    };
})(window, document);
