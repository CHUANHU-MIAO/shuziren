/* ========================================
   F3c-7 修改密码（/auth/change_password）页面交互脚本
   作用域：#changePasswordForm。
   约束：
   - 提交前校验“新密码至少 6 位”与“两次输入一致”，不通过时阻止提交并把错误写在字段旁；
   - 不再使用原生提示框；全部文案用 textContent 写入，错误区域为 role=alert；
   - 校验通过后禁用提交按钮并显示进度，防重复提交；保留原生 required/minlength 校验；
   - 不改变后端字段名、POST 地址、密码规则与重定向。
   ======================================== */
(function (window, document) {
    'use strict';

    var form = document.getElementById('changePasswordForm');
    if (!form) return;

    var newInput = document.getElementById('new_password');
    var confirmInput = document.getElementById('confirm_password');
    var submitBtn = document.getElementById('changePasswordSubmit');
    var newError = document.getElementById('newPasswordError');
    var confirmError = document.getElementById('confirmPasswordError');
    var MIN_LENGTH = 6;
    var submitting = false;

    function setFieldError(input, errorEl, message) {
        if (!errorEl) return;
        errorEl.textContent = message || '';
        errorEl.hidden = !message;
        if (input) {
            if (message) input.setAttribute('aria-invalid', 'true');
            else input.removeAttribute('aria-invalid');
        }
    }

    function clearErrors() {
        setFieldError(newInput, newError, '');
        setFieldError(confirmInput, confirmError, '');
    }

    function validate() {
        clearErrors();
        var newValue = newInput ? newInput.value : '';
        var confirmValue = confirmInput ? confirmInput.value : '';
        if (newValue.length < MIN_LENGTH) {
            setFieldError(newInput, newError, '新密码至少需要 6 位，请重新输入。');
            if (newInput) newInput.focus();
            return false;
        }
        if (newValue !== confirmValue) {
            setFieldError(confirmInput, confirmError, '两次输入的密码不一致，请重新输入。');
            if (confirmInput) confirmInput.focus();
            return false;
        }
        return true;
    }

    function setSubmitting(busy) {
        submitting = !!busy;
        if (!submitBtn) return;
        submitBtn.disabled = submitting;
        var label = submitBtn.querySelector('.cpw-btn__label');
        var spinner = submitBtn.querySelector('.cpw-spinner');
        if (label) label.textContent = submitting ? '正在提交…' : '确认修改密码';
        if (spinner) spinner.hidden = !submitting;
        if (submitting) submitBtn.setAttribute('aria-busy', 'true');
        else submitBtn.removeAttribute('aria-busy');
    }

    form.addEventListener('submit', function (event) {
        if (!validate()) {
            event.preventDefault();
            return;
        }
        if (submitting) {
            event.preventDefault();
            return;
        }
        setSubmitting(true);
    });

    if (newInput) {
        newInput.addEventListener('input', function () {
            setFieldError(newInput, newError, '');
        });
    }
    if (confirmInput) {
        confirmInput.addEventListener('input', function () {
            setFieldError(confirmInput, confirmError, '');
        });
    }

    window.addEventListener('pageshow', function () {
        setSubmitting(false);
    });
})(window, document);
