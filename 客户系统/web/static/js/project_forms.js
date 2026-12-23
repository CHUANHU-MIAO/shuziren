/* ========================================
   F3c-5 项目新增 / 编辑表单交互（UI-001）
   作用域：form[data-project-form]（project_add.html / project_edit.html）。
   仅负责：开始日期默认值、条件字段显隐、提交前提示校验、防重复提交。
   动态文本统一通过 textContent 写入，不拼接标记字符串。
   ======================================== */
(function () {
    'use strict';

    var INVOICE_SHOW_VALUE = '部分开票';
    var PAYMENT_SHOW_VALUE = '部分结清';
    var SUBMITTING_TEXT = '保存中…';

    function toggleConditional(select, group, showValue) {
        if (!select || !group) return;
        group.hidden = select.value !== showValue;
    }

    function setError(input, error, message) {
        if (error) {
            error.textContent = message;
            error.hidden = false;
        }
        if (input) input.setAttribute('aria-invalid', 'true');
    }

    function clearError(input, error) {
        if (error) {
            error.textContent = '';
            error.hidden = true;
        }
        if (input) input.removeAttribute('aria-invalid');
    }

    function isNegative(input) {
        return !!(input && input.value && parseFloat(input.value) < 0);
    }

    function initForm(form) {
        var mode = form.getAttribute('data-mode');

        // 新增页：项目开始时间默认今天（沿用原逻辑的 ISO 日期）；编辑页保持既有值
        var startDate = form.querySelector('#start_date');
        if (mode === 'create' && startDate && !startDate.value) {
            var today = new Date();
            if (!isNaN(today.getTime())) startDate.value = today.toISOString().split('T')[0];
        }

        // 条件显示：开票情况为“部分开票” -> 已开票金额
        var invoiceSelect = form.querySelector('#invoice_status');
        var invoicedGroup = form.querySelector('#invoiced_amount_group');
        if (invoiceSelect) {
            invoiceSelect.addEventListener('change', function () {
                toggleConditional(invoiceSelect, invoicedGroup, INVOICE_SHOW_VALUE);
            });
        }
        toggleConditional(invoiceSelect, invoicedGroup, INVOICE_SHOW_VALUE);

        // 条件显示：结款情况为“部分结清” -> 已结清金额
        var paymentSelect = form.querySelector('#payment_status');
        var settledGroup = form.querySelector('#settled_amount_group');
        if (paymentSelect) {
            paymentSelect.addEventListener('change', function () {
                toggleConditional(paymentSelect, settledGroup, PAYMENT_SHOW_VALUE);
            });
        }
        toggleConditional(paymentSelect, settledGroup, PAYMENT_SHOW_VALUE);

        // 提交前提示校验（与原规则一致：名称去空白后不能为空；总投资、合同金额不能为负）
        var nameInput = form.querySelector('#name');
        var nameError = form.querySelector('#name_error');
        var totalInput = form.querySelector('#total_investment');
        var totalError = form.querySelector('#total_investment_error');
        var contractInput = form.querySelector('#contract_amount');
        var contractError = form.querySelector('#contract_amount_error');

        function validate() {
            var firstInvalid = null;

            if (nameInput) {
                if (!nameInput.value.trim()) {
                    setError(nameInput, nameError, '项目名称是必填项，请填写项目名称！');
                    firstInvalid = firstInvalid || nameInput;
                } else {
                    clearError(nameInput, nameError);
                }
            }

            if (totalInput) {
                if (isNegative(totalInput)) {
                    setError(totalInput, totalError, '投资金额不能为负数！');
                    firstInvalid = firstInvalid || totalInput;
                } else {
                    clearError(totalInput, totalError);
                }
            }

            if (contractInput) {
                if (isNegative(contractInput)) {
                    setError(contractInput, contractError, '合同金额不能为负数！');
                    firstInvalid = firstInvalid || contractInput;
                } else {
                    clearError(contractInput, contractError);
                }
            }

            return firstInvalid;
        }

        // 用户修改字段时清除该字段的错误提示
        function bindClear(input, error) {
            if (!input) return;
            input.addEventListener('input', function () {
                clearError(input, error);
            });
        }
        bindClear(nameInput, nameError);
        bindClear(totalInput, totalError);
        bindClear(contractInput, contractError);

        // 提交按钮与防重复提交
        var submitBtn = form.querySelector('[data-submit-button]');
        var submitLabel = submitBtn ? submitBtn.querySelector('[data-submit-label]') : null;
        var idleLabel = submitLabel ? submitLabel.textContent : '';
        var submitting = false;

        function setSubmitting(on) {
            if (submitBtn) {
                submitBtn.disabled = on;
                if (on) {
                    submitBtn.setAttribute('aria-busy', 'true');
                } else {
                    submitBtn.removeAttribute('aria-busy');
                }
            }
            if (submitLabel) {
                submitLabel.textContent = on ? SUBMITTING_TEXT : idleLabel;
            }
        }

        form.addEventListener('submit', function (event) {
            if (submitting) {
                event.preventDefault();
                return;
            }

            var firstInvalid = validate();
            if (firstInvalid) {
                event.preventDefault();
                if (typeof firstInvalid.focus === 'function') firstInvalid.focus();
                return;
            }

            // 校验通过：不阻止默认提交、不改动任何输入值，仅进入提交中状态
            submitting = true;
            setSubmitting(true);
        });

        // 浏览器后退 / 前进从缓存恢复页面时，恢复提交按钮可用状态
        window.addEventListener('pageshow', function () {
            submitting = false;
            setSubmitting(false);
        });
    }

    function init() {
        var forms = document.querySelectorAll('form[data-project-form]');
        for (var i = 0; i < forms.length; i += 1) {
            initForm(forms[i]);
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
