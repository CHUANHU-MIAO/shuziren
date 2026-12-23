# -*- coding: utf-8 -*-
"""离线 E2E 冒烟测试一键编排（dev-only，仅本地 127.0.0.1）。

流程：
    1. 检查 Node 与 playwright-core 是否可用（不自动联网安装）；
    2. 默认清空 `tests/e2e/.runtime`（隔离产物目录）；
    3. 运行 seed_demo.py 重建合成 SQLite 数据；
    4. 启动 serve_demo.py 本地服务并等待 127.0.0.1 就绪；
    5. 运行 run_smoke.cjs（系统 Edge/Chrome，离线路由阻断外部请求）；
    6. 无论通过/失败/异常，都在 finally 中终止本次服务子进程。

运行（在任意目录，推荐在 `客户系统/` 下）：
    python tests/e2e/run_e2e.py

退出码：0 全部通过；1 冒烟检查失败；2 环境/依赖/启动失败。
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

E2E_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = E2E_DIR / '.runtime'
DEFAULT_PORT = 8899
LOOPBACK_HOST = '127.0.0.1'
READY_TIMEOUT_SECONDS = 30.0


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def reset_runtime_dir() -> None:
    """仅清理 tests/e2e/.runtime（已解析并确认路径）。"""
    runtime = RUNTIME_DIR.resolve()
    if not _is_relative_to(runtime, E2E_DIR.resolve()) or runtime.name != '.runtime':
        raise SystemExit('拒绝清理非预期目录：%s' % runtime)
    if runtime.exists():
        shutil.rmtree(runtime)
    runtime.mkdir(parents=True, exist_ok=True)


def _read_env_port() -> int:
    raw = os.environ.get('E2E_PORT', str(DEFAULT_PORT)).strip()
    try:
        port = int(raw)
    except ValueError:
        raise SystemExit('E2E_PORT 必须是 1-65535 的整数。')
    if not 1 <= port <= 65535:
        raise SystemExit('E2E_PORT 必须是 1-65535 的整数。')
    return port


def _port_available(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((LOOPBACK_HOST, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _read_text(path: Path, limit: int = 4000) -> str:
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''
    return text[-limit:]


def _stop_process(proc) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    # 最后的兜底：只按本次子进程 PID 终止其进程树。
    if os.name == 'nt':
        try:
            subprocess.run(
                ['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        except Exception:
            pass


def _preflight_node(env):
    node = shutil.which('node')
    if not node:
        print(
            '未找到 node。请安装 Node.js 20+ 后重试（本脚本不会联网安装依赖）。',
            file=sys.stderr,
        )
        return None
    try:
        probe = subprocess.run(
            [node, '-e', "require.resolve('playwright-core')"],
            cwd=str(E2E_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
    except Exception as exc:
        print('检查 playwright-core 失败：%s' % exc, file=sys.stderr)
        return None
    if probe.returncode != 0:
        print(
            '未找到 playwright-core。请先在本目录安装 dev-only 依赖：\n'
            '    cd %s\n'
            '    npm install\n'
            '或复用已有的 playwright-core（设置 NODE_PATH 指向其 node_modules），无需下载浏览器。'
            % E2E_DIR,
            file=sys.stderr,
        )
        return None
    return node


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='离线 E2E 冒烟测试编排（仅 127.0.0.1 + 合成数据）')
    parser.add_argument('--reset', action='store_true', help='清空 tests/e2e/.runtime（默认行为）')
    parser.add_argument('--no-reset', action='store_true', help='保留 .runtime 中已有的日志/截图')
    args = parser.parse_args(argv)

    started = time.monotonic()
    port = _read_env_port()
    env = os.environ.copy()
    env['E2E_PORT'] = str(port)
    env.setdefault('E2E_DATA_DIR', str(RUNTIME_DIR / 'data'))
    env.setdefault('E2E_SHOTS_DIR', str(RUNTIME_DIR / 'shots'))
    env['E2E_BASE_URL'] = 'http://%s:%d' % (LOOPBACK_HOST, port)
    # 离线保护：避免意外走系统代理访问本机以外地址（仅影响本脚本拉起的进程）。
    for proxy_key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
        env.pop(proxy_key, None)

    node = _preflight_node(env)
    if not node:
        return 2

    if args.no_reset:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    else:
        reset_runtime_dir()

    seed_log_path = RUNTIME_DIR / 'seed.log'
    server_log_path = RUNTIME_DIR / 'server.log'
    smoke_log_path = RUNTIME_DIR / 'smoke.log'

    # 1) 合成种子
    print('[1/4] 生成隔离合成数据（%s）...' % env['E2E_DATA_DIR'])
    seed_cmd = [sys.executable, str(E2E_DIR / 'seed_demo.py')]
    try:
        with open(seed_log_path, 'w', encoding='utf-8') as seed_log:
            seed_proc = subprocess.run(
                seed_cmd,
                cwd=str(E2E_DIR),
                env=env,
                stdout=seed_log,
                stderr=subprocess.STDOUT,
                timeout=180,
            )
    except subprocess.TimeoutExpired:
        print('种子生成超时（见 %s）。' % seed_log_path, file=sys.stderr)
        return 2
    seed_output = _read_text(seed_log_path, 6000)
    if seed_output:
        print(seed_output.rstrip())
    if seed_proc.returncode != 0:
        print('合成种子生成失败（退出码 %d）。' % seed_proc.returncode, file=sys.stderr)
        return 2

    if not _port_available(port):
        print(
            '本地端口 %d 已被占用（仅尝试绑定 %s）。请设置 E2E_PORT 换一个空闲端口。'
            % (port, LOOPBACK_HOST),
            file=sys.stderr,
        )
        return 2

    # 2) 本地服务
    server_proc = None
    server_log = None
    try:
        print('[2/4] 启动本地合成服务 http://%s:%d ...' % (LOOPBACK_HOST, port))
        server_log = open(server_log_path, 'w', encoding='utf-8')
        server_proc = subprocess.Popen(
            [sys.executable, str(E2E_DIR / 'serve_demo.py')],
            cwd=str(E2E_DIR),
            env=env,
            stdout=server_log,
            stderr=subprocess.STDOUT,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        login_url = 'http://%s:%d/auth/login' % (LOOPBACK_HOST, port)
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        ready = False
        while time.monotonic() < deadline:
            if server_proc.poll() is not None:
                break
            try:
                with opener.open(login_url, timeout=1.5) as resp:
                    if 200 <= resp.status < 400:
                        ready = True
                        break
            except (urllib.error.URLError, OSError, TimeoutError):
                pass
            time.sleep(0.2)
        if not ready:
            print(
                '本地服务未在 %.0f 秒内就绪（进程退出码 %s）。服务日志末尾：\n%s'
                % (READY_TIMEOUT_SECONDS, server_proc.poll(), _read_text(server_log_path)),
                file=sys.stderr,
            )
            return 2
        print('      服务已就绪（仅绑定 %s:%d，日志：%s）。' % (LOOPBACK_HOST, port, server_log_path))

        # 3) 运行离线浏览器冒烟
        print('[3/4] 运行离线浏览器冒烟（系统 Edge/Chrome，阻断外网）...')
        smoke_rc = 1
        with open(smoke_log_path, 'w', encoding='utf-8') as smoke_log:
            smoke_proc = subprocess.Popen(
                [node, str(E2E_DIR / 'run_smoke.cjs')],
                cwd=str(E2E_DIR),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding='utf-8',
                errors='replace',
                bufsize=1,
            )
            assert smoke_proc.stdout is not None
            for line in smoke_proc.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                smoke_log.write(line)
            smoke_rc = smoke_proc.wait()
        print('[4/4] 冒烟完成，退出码 %d；日志：%s' % (smoke_rc, smoke_log_path))
        if smoke_rc != 0:
            print(
                '冒烟存在失败项，请查看上方 FAIL 明细、%s 与截图目录 %s。'
                % (smoke_log_path, RUNTIME_DIR / 'shots'),
                file=sys.stderr,
            )
        return smoke_rc
    finally:
        _stop_process(server_proc)
        if server_log is not None:
            try:
                server_log.close()
            except Exception:
                pass
        elapsed = time.monotonic() - started
        print('总耗时：%.2f 秒；运行产物目录：%s' % (elapsed, RUNTIME_DIR))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('已中断。', file=sys.stderr)
        sys.exit(130)
    except SystemExit:
        raise
    except Exception as exc:
        print('RUN_E2E_FAILED: %s: %s' % (type(exc).__name__, exc), file=sys.stderr)
        sys.exit(2)
