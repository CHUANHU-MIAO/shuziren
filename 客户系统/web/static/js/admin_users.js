/* ========================================
   F3c-4 人员管理（/admin/users）页面交互脚本
   作用域：#adminUsersPage、#createUserForm、#editUserModal。
   约束：
   - 动态/用户文本只用 DOM API / textContent / value，不拼标记字符串；
   - 确认统一走 window.UI.confirm；UI 未就绪时保守不提交，不使用原生确认框；
   - 提交通过 HTMLFormElement.prototype.submit 原生提交，避免重复触发；
   - 保留旧行为：管理员/工程师可直接添加；角色为访客时显示项目关联并可搜索；
     编辑用户名不能为空、密码留空不改、编辑 action 为 /admin/user/edit/<id>。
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
        var notice = document.getElementById('adminUsersNotice');
        if (!notice) return;
        notice.textContent = toText(message);
        notice.hidden = false;
        try {
            notice.focus();
        } catch (error) { /* 提示已写入可读区域 */ }
    }

    function announceError(message) {
        if (window.UI && typeof window.UI.toast === 'function') {
            window.UI.toast(toText(message), 'error', 6000);
            return;
        }
        pageNotice(message);
    }

    function readConfirmOptions(element) {
        var message = toText(element.getAttribute('data-confirm-text'));
        if (!message) {
            var fallback = toText(element.getAttribute('data-confirm'));
            if (fallback && fallback !== 'true') message = fallback;
        }
        return {
            title: toText(element.getAttribute('data-confirm-title')) || '请确认',
            message: message,
            confirmText: toText(element.getAttribute('data-confirm-label')) || '确认',
            cancelText: toText(element.getAttribute('data-confirm-cancel')) || '取消',
            danger: toText(element.getAttribute('data-confirm-danger')).toLowerCase() === 'true'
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

    /* ---------- 确认表单：删除用户 ---------- */

    function initConfirmForms() {
        var forms = document.querySelectorAll('form[data-confirm]');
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

    /* ---------- 添加用户：校验、角色联动、项目搜索 ---------- */

    function setFieldError(input, errorEl, message) {
        if (!errorEl) return;
        if (message) {
            errorEl.textContent = toText(message);
            errorEl.hidden = false;
            if (input) input.setAttribute('aria-invalid', 'true');
        } else {
            errorEl.textContent = '';
            errorEl.hidden = true;
            if (input) input.removeAttribute('aria-invalid');
        }
    }

    function initCreateForm() {
        var form = document.getElementById('createUserForm');
        if (!form) return;

        var nameInput = document.getElementById('name');
        var passwordInput = document.getElementById('password');
        var nameError = document.getElementById('nameError');
        var passwordError = document.getElementById('passwordError');
        var roleSelect = document.getElementById('role');
        var visitorSection = document.getElementById('visitorProjectSection');
        var searchInput = document.getElementById('projectSearch');
        var searchStatus = document.getElementById('projectSearchStatus');
        var searchEmpty = document.getElementById('projectSearchEmpty');
        var projectItems = document.querySelectorAll('.project-item');

        if (nameInput && passwordInput && nameError && passwordError) {
            // 由脚本提供就近字段错误与可读提示，避免依赖浏览器语言相关的气泡。
            form.noValidate = true;

            form.addEventListener('submit', function (event) {
                event.preventDefault();
                if (form.getAttribute('data-submitting') === 'true') return;

                setFieldError(nameInput, nameError, '');
                setFieldError(passwordInput, passwordError, '');

                var firstInvalid = null;
                var firstMessage = '';
                var username = toText(nameInput.value).trim();
                if (!username) {
                    setFieldError(nameInput, nameError, '请输入用户名。');
                    firstInvalid = nameInput;
                    firstMessage = '请输入用户名。';
                }

                var password = toText(passwordInput.value);
                if (password.length < 6) {
                    setFieldError(passwordInput, passwordError, '密码至少需要 6 位。');
                    if (!firstInvalid) {
                        firstInvalid = passwordInput;
                        firstMessage = '密码至少需要 6 位。';
                    }
                }

                if (firstInvalid) {
                    try {
                        firstInvalid.focus();
                    } catch (error) { /* 忽略聚焦异常 */ }
                    announceError(firstMessage);
                    return;
                }

                form.setAttribute('data-submitting', 'true');
                lockSubmitter(form, event.submitter || document.getElementById('createUserSubmit'));
                submitFormNatively(form);
            });
        }

        function updateSearch() {
            var keyword = searchInput ? toText(searchInput.value).trim().toLowerCase() : '';
            var visibleCount = 0;

            Array.prototype.forEach.call(projectItems, function (item) {
                var name = toText(item.getAttribute('data-name')).toLowerCase();
                var owner = toText(item.getAttribute('data-owner')).toLowerCase();
                var location = toText(item.getAttribute('data-location')).toLowerCase();
                var matched = !keyword
                    || name.indexOf(keyword) !== -1
                    || owner.indexOf(keyword) !== -1
                    || location.indexOf(keyword) !== -1;
                item.hidden = !matched;
                if (matched) visibleCount += 1;
            });

            if (searchEmpty) {
                searchEmpty.hidden = !(keyword && projectItems.length > 0 && visibleCount === 0);
            }
            if (searchStatus) {
                searchStatus.textContent = keyword
                    ? '找到 ' + visibleCount + ' 个匹配项目（共 ' + projectItems.length + ' 个）'
                    : '共 ' + projectItems.length + ' 个可选项目';
            }
        }

        function updateVisitorSection() {
            if (!roleSelect || !visitorSection) return;
            visitorSection.hidden = roleSelect.value !== 'visitor';
            if (!visitorSection.hidden) updateSearch();
        }

        if (roleSelect) roleSelect.addEventListener('change', updateVisitorSection);
        if (searchInput) searchInput.addEventListener('input', updateSearch);
        updateVisitorSection();
        updateSearch();
    }

    /* ---------- 编辑用户模态框 ---------- */

    function initEditModal() {
        var modalEl = document.getElementById('editUserModal');
        var form = document.getElementById('editUserForm');
        var usernameInput = document.getElementById('editUsername');
        var passwordInput = document.getElementById('editPassword');
        var usernameError = document.getElementById('editUsernameError');
        var formError = document.getElementById('editFormError');
        var targetLabel = document.getElementById('editUserTarget');
        var triggers = document.querySelectorAll('.js-edit-user');

        if (!modalEl || !form || !usernameInput || !passwordInput || !usernameError) return;

        var modalInstance = null;

        function clearEditErrors() {
            setFieldError(usernameInput, usernameError, '');
            if (formError) {
                formError.textContent = '';
                formError.hidden = true;
            }
        }

        function showFormError(message) {
            if (!formError) {
                announceError(message);
                return;
            }
            formError.textContent = toText(message);
            formError.hidden = false;
            try {
                formError.focus();
            } catch (error) { /* 忽略聚焦异常 */ }
        }

        function validEditUrl(url) {
            return /^\/admin\/user\/edit\/\d+$/.test(url);
        }

        function getModal() {
            if (modalInstance) return modalInstance;
            if (!window.bootstrap || typeof window.bootstrap.Modal !== 'function') return null;
            modalInstance = new window.bootstrap.Modal(modalEl);
            return modalInstance;
        }

        function openFrom(trigger) {
            var userId = toText(trigger.getAttribute('data-user-id'));
            var username = toText(trigger.getAttribute('data-username'));
            var editUrl = toText(trigger.getAttribute('data-edit-url'));
            if (!validEditUrl(editUrl)) {
                if (/^\d+$/.test(userId)) {
                    editUrl = '/admin/user/edit/' + userId;
                } else {
                    announceError('无法打开编辑窗口：用户信息不完整，请刷新页面后重试。');
                    return;
                }
            }

            var modal = getModal();
            if (!modal) {
                announceError('编辑窗口组件未能加载，请刷新页面后重试。');
                return;
            }

            form.setAttribute('action', editUrl);
            form.removeAttribute('data-submitting');
            var submitButton = document.getElementById('editUserSubmit');
            if (submitButton) {
                submitButton.disabled = false;
                submitButton.removeAttribute('aria-busy');
            }
            usernameInput.value = username;
            passwordInput.value = '';
            if (targetLabel) targetLabel.textContent = username || '该用户';
            clearEditErrors();
            modal.show();
        }

        Array.prototype.forEach.call(triggers, function (trigger) {
            trigger.addEventListener('click', function () {
                openFrom(trigger);
            });
        });

        modalEl.addEventListener('shown.bs.modal', function () {
            try {
                usernameInput.focus();
                if (typeof usernameInput.select === 'function') usernameInput.select();
            } catch (error) { /* 忽略聚焦异常 */ }
        });

        modalEl.addEventListener('hidden.bs.modal', function () {
            passwordInput.value = '';
            clearEditErrors();
            form.removeAttribute('data-submitting');
            var submitButton = document.getElementById('editUserSubmit');
            if (submitButton) {
                submitButton.disabled = false;
                submitButton.removeAttribute('aria-busy');
            }
        });

        form.addEventListener('submit', function (event) {
            event.preventDefault();
            if (form.getAttribute('data-submitting') === 'true') return;

            clearEditErrors();
            var username = toText(usernameInput.value).trim();
            if (!username) {
                setFieldError(usernameInput, usernameError, '用户名不能为空。');
                try {
                    usernameInput.focus();
                } catch (error) { /* 忽略聚焦异常 */ }
                return;
            }

            var action = toText(form.getAttribute('action'));
            if (!validEditUrl(action)) {
                showFormError('保存地址无效，请关闭窗口后重新打开编辑。');
                return;
            }

            form.setAttribute('data-submitting', 'true');
            lockSubmitter(form, event.submitter || document.getElementById('editUserSubmit'));
            submitFormNatively(form);
        });
    }

    window.addEventListener('pageshow', resetTransientState);

    initConfirmForms();
    initCreateForm();
    initEditModal();
})(window, document);
