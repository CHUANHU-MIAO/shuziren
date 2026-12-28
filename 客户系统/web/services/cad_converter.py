"""DWG -> DXF 可选转换入口（仅标准库）。

本模块只在调用 ``convert_dwg_to_dxf`` 时访问文件系统与启动子进程，import 时不做任何 IO。
默认不依赖第三方 CAD 库；服务端安装下列任一转换工具后即可自动启用：

- LibreDWG 的 ``dwg2dxf``（在 PATH 中）
- ODA File Converter 的 ``ODAFileConverter``（在 PATH 中）
- 或通过环境变量 ``DWG_CONVERTER_CMD`` 指定可执行文件路径或命令模板

``DWG_CONVERTER_CMD`` 用法：
- 命令模板：必须同时包含 ``{input}`` 与 ``{output}`` 占位符，例如
  ``"C:\\Program Files\\ODA\\ODAFileConverter.exe" ...`` 或
  ``dwg2dxf -o "{output}" "{input}"``（按参数列表调用，不经过 shell）。
- 可执行文件路径：不含占位符。按可执行文件名自动选择参数：名字含
  ``ODAFileConverter`` 时使用 ODA 的目录式参数，否则按 ``dwg2dxf -o <output> <input>`` 调用。

安全约定：
- 始终使用参数列表调用子进程（``shell=False``），不拼接 shell 命令；模板来自服务端环境变量。
- 转换输出只允许写入本次调用创建的临时目录；成功后返回其中的 ``.dxf`` 路径，由调用方清理。
- 超时默认 120 秒，可用环境变量 ``DWG_CONVERTER_TIMEOUT``（秒）调整；异常统一转为
  ``DwgConversionError``，不输出图纸内容或环境变量值。
"""

import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path


TEMP_DIR_PREFIX = 'xmglxtv5-dwg-'
DEFAULT_TIMEOUT_SECONDS = 120.0
CONVERTER_ENV = 'DWG_CONVERTER_CMD'
TIMEOUT_ENV = 'DWG_CONVERTER_TIMEOUT'
_INPUT_PLACEHOLDER = '{input}'
_OUTPUT_PLACEHOLDER = '{output}'


class DwgConversionError(RuntimeError):
    """DWG 转换工具不可用、执行失败、超时或未产出有效的 DXF 文件。"""


def _strip_quotes(value):
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        return text[1:-1]
    return text


def _split_template(template):
    """拆分命令模板；Windows 下保留反斜杠路径并去掉包裹参数的外层引号。"""
    if os.name == 'nt':
        tokens = shlex.split(template, posix=False)
        return [_strip_quotes(token) for token in tokens]
    return shlex.split(template, posix=True)


def _resolve_executable(value):
    """返回可执行文件的绝对/可用路径；找不到时返回 None。"""
    text = _strip_quotes(value)
    if not text:
        return None
    path = Path(text)
    try:
        if path.is_file():
            return str(path)
    except OSError:
        return None
    return shutil.which(text)


def _discover_converter():
    for name in ('dwg2dxf', 'ODAFileConverter', 'ODAFileConverter.exe'):
        found = shutil.which(name)
        if found:
            return found
    return None


def _conversion_timeout():
    raw = os.environ.get(TIMEOUT_ENV, '').strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0
        if 0 < value <= 3600:
            return value
    return DEFAULT_TIMEOUT_SECONDS


def _is_oda(executable):
    return 'odafileconverter' in Path(str(executable)).name.lower()


def _build_template_command(template, input_path, output_path):
    if _INPUT_PLACEHOLDER not in template or _OUTPUT_PLACEHOLDER not in template:
        raise DwgConversionError(
            '%s 命令模板必须同时包含 {input} 与 {output} 占位符' % CONVERTER_ENV
        )
    tokens = _split_template(template)
    if not tokens:
        raise DwgConversionError('%s 为空或无法解析' % CONVERTER_ENV)
    command = [
        token.replace(_INPUT_PLACEHOLDER, str(input_path)).replace(
            _OUTPUT_PLACEHOLDER, str(output_path)
        )
        for token in tokens
    ]
    executable = _resolve_executable(command[0])
    if executable is None:
        raise DwgConversionError(
            '%s 指定的转换工具不存在或不可执行；请检查配置，或安装 dwg2dxf / ODAFileConverter' % CONVERTER_ENV
        )
    command[0] = executable
    return command


def _run_converter(command, cwd, timeout):
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise DwgConversionError('DWG 转换超时（超过 %g 秒）' % timeout) from error
    except FileNotFoundError as error:
        raise DwgConversionError('DWG 转换工具不存在或不可执行') from error
    except OSError as error:
        raise DwgConversionError('DWG 转换工具启动失败：%s' % error) from error
    if completed.returncode != 0:
        raise DwgConversionError(
            'DWG 转换工具执行失败（返回码 %s）' % completed.returncode
        )


def _validate_output(output_path, temp_dir):
    if output_path.is_symlink() or not output_path.is_file():
        raise DwgConversionError('DWG 转换工具未生成预期的 DXF 文件')
    try:
        output_path.resolve().relative_to(temp_dir.resolve())
    except ValueError as error:
        raise DwgConversionError('DWG 转换输出路径超出允许的临时目录') from error
    try:
        size = output_path.stat().st_size
    except OSError as error:
        raise DwgConversionError('DWG 转换结果无法读取：%s' % error) from error
    if size <= 0:
        raise DwgConversionError('DWG 转换生成的 DXF 文件为空')


def convert_dwg_to_dxf(dwg_path):
    """把 DWG 转换为临时目录中的 DXF，返回其 ``Path``。

    - 未配置 ``DWG_CONVERTER_CMD`` 且 PATH 中没有 ``dwg2dxf`` / ``ODAFileConverter`` 时返回 None。
    - 已找到/配置了工具但调用失败、超时或未产出有效 DXF 时抛出 ``DwgConversionError``。
    - 成功返回的 DXF 位于本次调用新建的临时目录（前缀 ``xmglxtv5-dwg-``），调用方负责清理。
    """
    source = Path(dwg_path)
    if not source.is_file():
        raise DwgConversionError('DWG 原文件不存在')
    if source.suffix.lower() != '.dwg':
        raise DwgConversionError('仅支持 .dwg 文件转换')

    configured = os.environ.get(CONVERTER_ENV, '').strip()
    template_mode = bool(configured) and (
        _INPUT_PLACEHOLDER in configured or _OUTPUT_PLACEHOLDER in configured
    )
    executable = None
    if not template_mode:
        if configured:
            executable = _resolve_executable(configured)
            if executable is None:
                raise DwgConversionError(
                    '%s 指定的转换工具不存在或不可执行；请检查配置，或先转换为 PDF / 图片 / DXF'
                    % CONVERTER_ENV
                )
        else:
            executable = _discover_converter()
            if executable is None:
                return None

    temp_dir = None
    try:
        temp_dir = Path(tempfile.mkdtemp(prefix=TEMP_DIR_PREFIX))
        timeout = _conversion_timeout()
        if template_mode:
            output_path = temp_dir / 'converted.dxf'
            command = _build_template_command(configured, source.resolve(), output_path)
        elif _is_oda(executable):
            # ODA File Converter 按目录转换：隔离单一输入文件，避免触碰同目录其他 DWG。
            input_dir = temp_dir / 'input'
            output_dir = temp_dir / 'output'
            input_dir.mkdir()
            output_dir.mkdir()
            shutil.copy2(source, input_dir / 'source.dwg')
            output_path = output_dir / 'source.dxf'
            command = [
                str(executable),
                str(input_dir),
                str(output_dir),
                'ACAD2018',
                'DXF',
                '0',
                '1',
                '*.dwg',
            ]
        else:
            output_path = temp_dir / 'converted.dxf'
            command = [str(executable), '-o', str(output_path), str(source.resolve())]
        _run_converter(command, temp_dir, timeout)
        _validate_output(output_path, temp_dir)
        return output_path
    except DwgConversionError:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise DwgConversionError('DWG 转换失败：%s' % error) from error
