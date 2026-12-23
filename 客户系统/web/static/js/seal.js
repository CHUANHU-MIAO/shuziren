/* ========================================
   F3c-1 签章页 / seal 页面交互脚本
   作用域：#sealPage 内的文件选择与识别、封面信息核对、资质/印章选择、
   生成进度、结果下载链接与错误反馈。
   约束：
   - 后端 / 用户文本只经 textContent / value / DOM 属性写入，不拼接标记字符串；
   - 只调用既有接口：POST /seal/api/parse、POST /seal/api/generate；
   - 下载链接只接受 API 返回的站内相对路径（优先使用 window.UI.safeHref）；
   - 表单字段名与默认值保持不变：level=乙级、seal_type=公章。
   ======================================== */
(function (window, document) {
    'use strict';

    var ALLOWED_EXTENSIONS = ['.pdf', '.docx'];
    var MAX_FILE_BYTES = 200 * 1024 * 1024;
    var PROGRESS_TICK_MS = 250;
    var FINISH_DELAY_MS = 500;

    function toText(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function prefersReducedMotion() {
        try {
            return typeof window.matchMedia === 'function'
                && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        } catch (e) {
            return false;
        }
    }

    /* 仅允许 API 返回的站内单斜杠相对路径；优先使用共享 UI.safeHref */
    function safeDownloadHref(value) {
        if (typeof value !== 'string' || value === '') return '';
        if (value.charAt(0) !== '/' || value.charAt(1) === '/') return '';
        if (value.indexOf('\\') !== -1) return '';
        if (/[\u0000-\u001F\u007F]/.test(value)) return '';
        if (window.UI && typeof window.UI.safeHref === 'function') {
            var safe = window.UI.safeHref(value);
            return safe === '#' ? '' : safe;
        }
        return value;
    }

    function fileNameOf(file) {
        return toText(file && file.name);
    }

    function hasAllowedExtension(name) {
        var lower = toText(name).toLowerCase();
        for (var i = 0; i < ALLOWED_EXTENSIONS.length; i++) {
            var ext = ALLOWED_EXTENSIONS[i];
            if (lower.length > ext.length && lower.slice(-ext.length) === ext) return true;
        }
        return false;
    }

    function formatSize(bytes) {
        var n = Number(bytes);
        if (!isFinite(n) || n < 0) n = 0;
        if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
        if (n >= 1024) return Math.max(1, Math.round(n / 1024)) + ' KB';
        return Math.round(n) + ' B';
    }

    function init() {
        var root = document.getElementById('sealPage');
        if (!root) return;

        var apiParse = root.getAttribute('data-api-parse') || '/seal/api/parse';
        var apiGenerate = root.getAttribute('data-api-generate') || '/seal/api/generate';

        var drop = document.getElementById('drop');
        var fileInput = document.getElementById('file');
        var fileInfo = document.getElementById('fileInfo');
        var parseSpinner = document.getElementById('parseSpinner');
        var uploadStep = document.getElementById('uploadStep');
        var errBox = document.getElementById('errBox');
        var projectName = document.getElementById('projectName');
        var reportType = document.getElementById('reportType');
        var reviewer = document.getElementById('reviewer');
        var goBtn = document.getElementById('goBtn');
        var goIcon = document.getElementById('goIcon');
        var goLabel = document.getElementById('goLabel');
        var progressWrap = document.getElementById('progressWrap');
        var progressBar = document.getElementById('progressBar');
        var progressText = document.getElementById('progressText');
        var progressHint = document.getElementById('progressHint');
        var result = document.getElementById('result');
        var okLine = document.getElementById('okLine');
        var savedName = document.getElementById('savedName');
        var pdfLink = document.getElementById('pdfLink');
        var threeLink = document.getElementById('threeLink');

        function showErr(message, keepPosition) {
            var text = toText(message) || '操作失败，请稍后重试';
            if (!errBox) {
                if (fileInfo) fileInfo.textContent = text;
                return;
            }
            var wasHidden = errBox.hidden === true;
            errBox.textContent = text;
            errBox.hidden = false;
            if (wasHidden && !keepPosition) {
                try {
                    errBox.scrollIntoView({
                        behavior: prefersReducedMotion() ? 'auto' : 'smooth',
                        block: 'center'
                    });
                } catch (e) { /* 旧浏览器不支持选项对象时保持原位 */ }
            }
        }

        function hideErr() {
            if (!errBox) return;
            errBox.hidden = true;
            errBox.textContent = '';
        }

        if (!drop || !fileInput || !projectName || !reportType || !reviewer || !goBtn
                || !progressWrap || !progressBar || !progressText || !progressHint
                || !result || !pdfLink || !threeLink) {
            showErr('页面加载不完整，请按 Ctrl+Shift+R 强制刷新后重试');
            return;
        }

        /* ---------- 页面状态 ---------- */

        var state = {
            file: null,
            level: '乙级',
            sealType: '公章',
            generating: false,
            generated: false,
            progressValue: 0,
            progressTimer: null,
            finishTimer: null,
            parseController: null,
            generateController: null,
            parseSeq: 0,
            projectEdited: false,
            reportEdited: false
        };
        var pageUnloading = false;

        var lockable = [drop, fileInput, projectName, reportType, reviewer];

        var levelButtons = [];
        var sealButtons = [];

        function collectRadioButtons(attr, bucket) {
            var nodes = root.querySelectorAll('[' + attr + ']');
            for (var i = 0; i < nodes.length; i++) {
                if (nodes[i].getAttribute('role') !== 'radio') continue;
                bucket.push(nodes[i]);
                lockable.push(nodes[i]);
            }
        }
        collectRadioButtons('data-level', levelButtons);
        collectRadioButtons('data-seal', sealButtons);

        function initialChoice(buttons, attr, fallback) {
            for (var i = 0; i < buttons.length; i++) {
                if (buttons[i].getAttribute('aria-checked') === 'true') {
                    var value = buttons[i].getAttribute(attr);
                    if (value) return value;
                }
            }
            return fallback;
        }
        state.level = initialChoice(levelButtons, 'data-level', '乙级');
        state.sealType = initialChoice(sealButtons, 'data-seal', '公章');

        function applyChoice(buttons, attr, value) {
            for (var i = 0; i < buttons.length; i++) {
                var selected = buttons[i].getAttribute(attr) === value;
                if (selected) {
                    buttons[i].classList.add('active');
                } else {
                    buttons[i].classList.remove('active');
                }
                buttons[i].setAttribute('aria-checked', selected ? 'true' : 'false');
            }
        }

        function pickLevel(value) {
            if (state.generating || !value) return;
            state.level = value;
            applyChoice(levelButtons, 'data-level', value);
        }

        function pickSeal(value) {
            if (state.generating || !value) return;
            state.sealType = value;
            applyChoice(sealButtons, 'data-seal', value);
        }

        applyChoice(levelButtons, 'data-level', state.level);
        applyChoice(sealButtons, 'data-seal', state.sealType);

        function bindRadioGroup(buttons, attr, pick) {
            for (var i = 0; i < buttons.length; i++) {
                (function (button, index) {
                    button.addEventListener('click', function () {
                        pick(button.getAttribute(attr));
                    });
                    button.addEventListener('keydown', function (event) {
                        var key = event.key;
                        var next = -1;
                        if (key === 'ArrowRight' || key === 'ArrowDown') {
                            next = (index + 1) % buttons.length;
                        } else if (key === 'ArrowLeft' || key === 'ArrowUp') {
                            next = (index - 1 + buttons.length) % buttons.length;
                        } else if (key === 'Home') {
                            next = 0;
                        } else if (key === 'End') {
                            next = buttons.length - 1;
                        }
                        if (next < 0) return;
                        event.preventDefault();
                        var target = buttons[next];
                        pick(target.getAttribute(attr));
                        if (target && typeof target.focus === 'function') target.focus();
                    });
                })(buttons[i], i);
            }
        }
        bindRadioGroup(levelButtons, 'data-level', pickLevel);
        bindRadioGroup(sealButtons, 'data-seal', pickSeal);

        /* ---------- 上传区与封面识别 ---------- */

        function setParseBusy(busy) {
            var flag = busy ? 'true' : 'false';
            if (uploadStep) uploadStep.setAttribute('aria-busy', flag);
            drop.setAttribute('aria-busy', flag);
            if (parseSpinner) parseSpinner.hidden = !busy;
        }

        function setFileInfo(message, tone) {
            if (!fileInfo) return;
            fileInfo.textContent = toText(message);
            fileInfo.classList.remove('sealp-fileinfo--loading', 'sealp-fileinfo--success', 'sealp-fileinfo--danger');
            if (tone) fileInfo.classList.add('sealp-fileinfo--' + tone);
        }

        function describeSelectedFile() {
            if (!state.file) return '尚未选择文件';
            return '已选择：' + fileNameOf(state.file) + '（' + formatSize(state.file.size) + '）';
        }

        function cancelParse() {
            state.parseSeq += 1;
            if (state.parseController) {
                try { state.parseController.abort(); } catch (e) { /* 已结束的请求忽略 */ }
                state.parseController = null;
            }
        }

        function readJson(response) {
            var status = response && typeof response.status === 'number' ? response.status : 0;
            return response.json().then(function (data) {
                return { status: status, data: data };
            }, function () {
                return { status: status, data: null };
            });
        }

        function resetFileFields() {
            projectName.value = '';
            reportType.value = '';
            projectName.removeAttribute('aria-invalid');
            reportType.removeAttribute('aria-invalid');
            state.projectEdited = false;
            state.reportEdited = false;
        }

        function rejectFile(message) {
            cancelParse();
            state.file = null;
            try { fileInput.value = ''; } catch (e) { /* 文件域不可清空时忽略 */ }
            resetFileFields();
            setParseBusy(false);
            setFileInfo('尚未选择文件', '');
            drop.classList.remove('sealp-drop--dragover');
            showErr(message);
        }

        function handleFile(file) {
            if (state.generating || !file) return;
            var name = fileNameOf(file);
            if (!hasAllowedExtension(name)) {
                rejectFile('仅支持 .pdf 或 .docx 格式，请重新选择报告文件');
                try { drop.focus(); } catch (e) { /* 忽略 */ }
                return;
            }
            if (typeof file.size === 'number' && file.size > MAX_FILE_BYTES) {
                rejectFile('文件超过 200MB，请压缩后重试');
                try { drop.focus(); } catch (e) { /* 忽略 */ }
                return;
            }

            hideErr();
            cancelParse();
            state.file = file;
            resetFileFields();
            drop.classList.remove('sealp-drop--dragover');

            var sizeText = formatSize(file.size);
            var selectedText = '已选择：' + name + '（' + sizeText + '）';
            var seq = state.parseSeq;

            setFileInfo(selectedText + '，正在识别封面…', 'loading');
            setParseBusy(true);

            var form = new FormData();
            form.append('file', file);
            var controller = typeof window.AbortController === 'function' ? new window.AbortController() : null;
            state.parseController = controller;
            var options = { method: 'POST', body: form };
            if (controller) options.signal = controller.signal;

            fetch(apiParse, options)
                .then(readJson)
                .then(function (res) {
                    if (seq !== state.parseSeq) return;
                    state.parseController = null;
                    setParseBusy(false);

                    var data = res.data;
                    if (!data || typeof data !== 'object') {
                        setFileInfo(selectedText, '');
                        showErr('识别失败：服务返回异常（HTTP ' + res.status + '），请手动填写');
                        return;
                    }
                    if (!data.ok) {
                        setFileInfo(selectedText, '');
                        showErr('识别失败：' + toText(data.error || data.message || '未知错误') + '，请手动填写');
                        return;
                    }
                    if (data.project_name && !state.projectEdited) {
                        projectName.value = toText(data.project_name);
                    }
                    if (data.report_type && !state.reportEdited) {
                        reportType.value = toText(data.report_type);
                    }

                    var missing = [];
                    if (!projectName.value.trim()) missing.push('项目名称');
                    if (!reportType.value.trim()) missing.push('报告类型');
                    if (missing.length) {
                        setFileInfo(selectedText, '');
                        showErr('未能识别' + missing.join('、') + '，请手动填写');
                    } else {
                        setFileInfo(selectedText + '。识别完成：已填入项目名称与报告类型，如有偏差请手动修改', 'success');
                    }
                })
                .catch(function (err) {
                    if (seq !== state.parseSeq) return;
                    state.parseController = null;
                    setParseBusy(false);
                    if (err && err.name === 'AbortError') return;
                    setFileInfo(selectedText, '');
                    var reason = toText(err && err.message ? err.message : '网络异常');
                    showErr('识别请求失败：' + reason + '，请手动填写');
                });
        }

        function bindField(input, flag) {
            input.addEventListener('input', function () {
                state[flag] = true;
                input.removeAttribute('aria-invalid');
            });
        }
        bindField(projectName, 'projectEdited');
        bindField(reportType, 'reportEdited');

        drop.addEventListener('click', function () {
            if (state.generating || drop.disabled) return;
            fileInput.click();
        });

        function dragHasFiles(event) {
            var dt = event.dataTransfer;
            if (!dt) return false;
            var types = dt.types;
            if (!types) return true;
            for (var i = 0; i < types.length; i++) {
                if (types[i] === 'Files') return true;
            }
            return false;
        }

        drop.addEventListener('dragenter', function (event) {
            if (state.generating || !dragHasFiles(event)) return;
            event.preventDefault();
            drop.classList.add('sealp-drop--dragover');
        });
        drop.addEventListener('dragover', function (event) {
            if (!dragHasFiles(event)) return;
            event.preventDefault();
            if (state.generating) return;
            try { event.dataTransfer.dropEffect = 'copy'; } catch (e) { /* 忽略 */ }
            drop.classList.add('sealp-drop--dragover');
        });
        drop.addEventListener('dragleave', function (event) {
            var next = event.relatedTarget;
            if (next && typeof drop.contains === 'function' && drop.contains(next)) return;
            drop.classList.remove('sealp-drop--dragover');
        });
        drop.addEventListener('drop', function (event) {
            var dt = event.dataTransfer;
            if (!dt || !dt.files || !dt.files.length) return;
            event.preventDefault();
            drop.classList.remove('sealp-drop--dragover');
            if (state.generating) return;
            try { fileInput.files = dt.files; } catch (e) { /* 使用内存中的文件对象 */ }
            handleFile(dt.files[0]);
        });

        fileInput.addEventListener('change', function () {
            var file = fileInput.files && fileInput.files.length ? fileInput.files[0] : null;
            if (file) handleFile(file);
        });

        /* ---------- 生成按钮、进度条与清理 ---------- */

        function focusIfLost(target) {
            if (!target || typeof target.focus !== 'function') return;
            var active = document.activeElement;
            if (active && active !== document.body && active !== document.documentElement) return;
            try { target.focus({ preventScroll: true }); } catch (e) {
                try { target.focus(); } catch (e2) { /* 忽略 */ }
            }
        }

        function setControlsLocked(locked) {
            for (var i = 0; i < lockable.length; i++) {
                if (lockable[i]) lockable[i].disabled = !!locked;
            }
        }

        function setGoMode(mode) {
            var label = '生成盖章成稿';
            var icon = 'bi-patch-check';
            if (mode === 'busy') {
                label = '正在生成…';
                icon = 'bi-arrow-repeat';
            } else if (mode === 'again') {
                label = '重新生成';
                icon = 'bi-arrow-repeat';
            }
            goBtn.disabled = mode === 'busy';
            if (mode === 'busy') {
                goBtn.setAttribute('aria-busy', 'true');
            } else {
                goBtn.removeAttribute('aria-busy');
            }
            goBtn.setAttribute('data-mode', mode);
            if (goLabel) goLabel.textContent = label;
            if (goIcon) {
                goIcon.className = 'bi ' + icon + (mode === 'busy' ? ' sealp-spin' : '');
                goIcon.setAttribute('aria-hidden', 'true');
            }
        }

        function setProgress(value) {
            var numeric = Number(value);
            if (!isFinite(numeric)) numeric = 0;
            numeric = Math.max(0, Math.min(100, numeric));
            state.progressValue = numeric;
            var pct = Math.min(100, Math.round(numeric));
            progressBar.style.width = pct + '%';
            progressText.textContent = pct + '%';
            progressWrap.setAttribute('aria-valuenow', String(pct));

            var hint;
            if (pct >= 100) {
                hint = '生成完成';
            } else if (pct < 20) {
                hint = '正在识别封面与报告类型…';
            } else if (pct < 50) {
                hint = '正在生成封面页、署名页与资质页…';
            } else if (pct < 85) {
                hint = '正在盖章并合并 PDF…';
            } else {
                hint = '即将完成，正在整理文件…';
            }
            if (progressHint.textContent !== hint) progressHint.textContent = hint;
            progressWrap.setAttribute('aria-valuetext', pct + '%，' + hint);
        }

        function stopProgressTimer() {
            if (state.progressTimer) {
                window.clearTimeout(state.progressTimer);
                state.progressTimer = null;
            }
        }

        function clearFinishTimer() {
            if (state.finishTimer) {
                window.clearTimeout(state.finishTimer);
                state.finishTimer = null;
            }
        }

        function scheduleProgressTick() {
            stopProgressTimer();
            if (!state.generating || document.hidden) return;
            state.progressTimer = window.setTimeout(function () {
                state.progressTimer = null;
                if (!state.generating || document.hidden) return;
                var cap = state.progressValue < 95 ? 95 : 99;
                var remaining = cap - state.progressValue;
                var step = Math.max(0.3, remaining * 0.04);
                setProgress(Math.min(cap, state.progressValue + step));
                scheduleProgressTick();
            }, PROGRESS_TICK_MS);
        }

        function startProgress() {
            clearFinishTimer();
            stopProgressTimer();
            state.generating = true;
            setControlsLocked(true);
            setGoMode('busy');
            result.hidden = true;
            pdfLink.hidden = true;
            threeLink.hidden = true;
            pdfLink.href = '#';
            pdfLink.title = '';
            threeLink.href = '#';
            progressWrap.hidden = false;
            progressHint.hidden = false;
            setProgress(0);
            scheduleProgressTick();
        }

        function abortProgress() {
            state.generating = false;
            stopProgressTimer();
            clearFinishTimer();
            progressWrap.hidden = true;
            progressHint.hidden = true;
            setProgress(0);
            setControlsLocked(false);
            setGoMode(state.generated ? 'again' : 'idle');
        }

        function finishProgress() {
            stopProgressTimer();
            setProgress(100);
            clearFinishTimer();
            state.finishTimer = window.setTimeout(function () {
                state.finishTimer = null;
                if (!state.generating) return;
                state.generating = false;
                progressWrap.hidden = true;
                setControlsLocked(false);
                setGoMode('again');
                focusIfLost(goBtn);
            }, FINISH_DELAY_MS);
        }

        function handleGenerateResponse(res) {
            state.generateController = null;
            if (pageUnloading) return;
            var data = res.data;

            if (!data || typeof data !== 'object') {
                abortProgress();
                showErr('生成失败（HTTP ' + res.status + '）：服务返回异常，请稍后重试');
                focusIfLost(errBox);
                return;
            }
            if (!data.ok) {
                abortProgress();
                showErr(toText(data.error || data.message) || '生成失败');
                focusIfLost(errBox);
                return;
            }

            var pdfHref = safeDownloadHref(data.pdf_url);
            if (!pdfHref) {
                abortProgress();
                showErr('生成结果缺少有效的下载地址，请重新生成或联系管理员');
                focusIfLost(errBox);
                return;
            }

            var downloadName = toText(data.download_name) || '盖章成稿.pdf';
            if (okLine) {
                okLine.textContent = '生成成功：' + toText(data.project_name) + ' ' + toText(data.report_type)
                    + '（' + toText(data.seal_type) + '，' + toText(data.cert_no) + '）';
            }
            if (savedName) savedName.textContent = '文件名：' + downloadName;
            pdfLink.href = pdfHref;
            pdfLink.title = '将保存为 ' + downloadName;

            var threeHref = safeDownloadHref(data.three_url);
            if (threeHref) {
                threeLink.href = threeHref;
                threeLink.hidden = false;
            } else {
                threeLink.href = '#';
                threeLink.hidden = true;
            }

            state.generated = true;
            result.hidden = false;
            pdfLink.hidden = false;
            finishProgress();
        }

        function handleGenerateFailure(err) {
            state.generateController = null;
            if (pageUnloading) return;
            if (err && err.name === 'AbortError') return;
            abortProgress();
            var reason = toText(err && err.message ? err.message : '网络异常');
            showErr('生成失败：' + reason + '，请检查网络后重试');
            focusIfLost(errBox);
        }

        function generate() {
            if (state.generating) return;
            hideErr();

            var file = state.file;
            if (!file) {
                showErr('请先选择要盖章的报告文件（PDF 或 Word）');
                try { drop.focus(); } catch (e) { /* 忽略 */ }
                return;
            }
            if (!hasAllowedExtension(fileNameOf(file))) {
                state.file = null;
                showErr('仅支持 .pdf 或 .docx 格式，请重新选择报告文件');
                try { drop.focus(); } catch (e) { /* 忽略 */ }
                return;
            }

            var projectValue = toText(projectName.value).trim();
            var reportValue = toText(reportType.value).trim();
            var missing = [];
            if (!projectValue) missing.push(projectName);
            if (!reportValue) missing.push(reportType);
            if (missing.length) {
                showErr('请填写（或确认自动识别的）项目名称和报告类型', true);
                for (var m = 0; m < missing.length; m++) {
                    missing[m].setAttribute('aria-invalid', 'true');
                }
                try { missing[0].focus(); } catch (e) { /* 忽略 */ }
                return;
            }

            var form = new FormData();
            form.append('file', file);
            form.append('original_name', fileNameOf(file));
            form.append('project_name', projectValue);
            form.append('report_type', reportValue);
            form.append('reviewer', toText(reviewer.value));
            form.append('level', state.level);
            form.append('seal_type', state.sealType);

            startProgress();

            var controller = typeof window.AbortController === 'function' ? new window.AbortController() : null;
            state.generateController = controller;
            var options = { method: 'POST', body: form };
            if (controller) options.signal = controller.signal;

            try {
                fetch(apiGenerate, options)
                    .then(readJson)
                    .then(handleGenerateResponse)
                    .catch(handleGenerateFailure);
            } catch (err) {
                state.generateController = null;
                abortProgress();
                showErr('生成失败：' + toText(err && err.message ? err.message : '请求未能发出') + '，请稍后重试');
                focusIfLost(errBox);
            }
        }

        goBtn.addEventListener('click', generate);

        /* ---------- 页面隐藏 / 离开时清理计时器与在途请求 ---------- */

        function handleVisibilityChange() {
            if (document.hidden) {
                stopProgressTimer();
                return;
            }
            if (state.generating && !state.finishTimer) scheduleProgressTick();
        }

        document.addEventListener('visibilitychange', handleVisibilityChange);

        window.addEventListener('pagehide', function () {
            pageUnloading = true;
            stopProgressTimer();
            clearFinishTimer();
            cancelParse();
            if (state.generateController) {
                try { state.generateController.abort(); } catch (e) { /* 忽略 */ }
                state.generateController = null;
            }
        });

        window.addEventListener('pageshow', function (event) {
            if (!event.persisted) {
                pageUnloading = false;
                return;
            }
            pageUnloading = false;
            if (state.generating) {
                abortProgress();
                showErr('页面切换导致生成中断，请重新生成');
            }
            if (drop.getAttribute('aria-busy') === 'true') {
                setParseBusy(false);
                setFileInfo(describeSelectedFile(), '');
            }
        });

        setGoMode('idle');
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})(window, document);
