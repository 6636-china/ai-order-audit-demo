"""rdterm 桥接：上传任务包、在 GB10 执行、拉回结果。

依赖工作区中已验证的 rdterm_send.py / rdterm_pull.py，仅使用 --new --no-keep 独立会话。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path
from contextlib import suppress

from remote_job import parse_json_response


def load_bridge(config_path: Path) -> dict:
    config = json.loads(config_path.read_text(encoding='utf-8'))
    return config.get('bridge') or {}


def session_module(workspace: Path):
    sys.path.insert(0, str(workspace))
    from rdterm_send import RdtermSession  # noqa: WPS433
    return RdtermSession


RELAY_CLOSED = 'rdterm: The relay connection closed.'


class TerminalOpenLost(RuntimeError):
    """中继在终端就绪及发送命令之前断开。"""


def run_remote(bridge: dict, command: str, tag: str, timeout: float, *, before_send=None, after_send=None) -> str:
    """执行命令并返回退出码。tag 只用于拼接标记，标记不会原样出现在命令行里。"""
    workspace = Path(bridge['workspace'])
    RdtermSession = session_module(workspace)
    script = str(Path(bridge.get('rdterm_script') or
                      Path.home() / 'AppData/Local/rdterm/rdterm_startup.mjs'))
    session = RdtermSession(bridge.get('node_exe') or 'node', script, str(bridge['device']),
                            ['--new', '--no-keep'])
    try:
        try:
            session.wait_for_prefix(('Opening the terminal', ':~$', '$ ', '# '), timeout=30)
            session.send_line("LC_ALL=C printf '__RDY_%s__\\n' OK")
            session.wait_for_prefix(('__RDY_OK__',), timeout=30)
        except RuntimeError as exc:
            if str(exc).strip().endswith(RELAY_CLOSED):
                raise TerminalOpenLost() from exc
            raise
        wrapped = f"{command}; printf '__{tag}_%s__ %s\\n' DONE \"$?\""
        if before_send is not None:
            before_send()  # 下一次写入可能已送达；缺少完成回执时保守挂起。
        session.send_line(f'LC_ALL=C bash -c {shlex.quote(wrapped)}')
        if after_send is not None:
            after_send()  # Only a local pipe write, never proof of remote acceptance.
        line = session.wait_for_prefix((f'__{tag}_DONE__ ',), timeout=timeout)
        return line.split(f'__{tag}_DONE__ ', 1)[1].strip()
    finally:
        session.close()


def relay_closed_before_upload(state: Path, bundle: Path, remote_zip: str) -> bool:
    """rdterm \u4ec5\u5728\u5c1a\u672a\u6253\u5f00\u7ec8\u7aef\u65f6\u8fd4\u56de\u6b64\u63d0\u793a\uff1b\u5df2\u6253\u5f00\u540e\u6389\u7ebf\u662f Connection lost\u3002"""
    try:
        info = json.loads(state.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return (isinstance(info, dict) and info.get('status') == 'failed'
            and info.get('source') == str(bundle.resolve()) and info.get('remote_dest') == remote_zip
            and info.get('written_bytes') == 0 and info.get('next_chunk_index') == 0
            and str(info.get('error', '')).strip().endswith(RELAY_CLOSED))


def dispatch_trace(state, bundle, remote_zip, device):
    # Diagnostics only, never used by recovery. Keep zero-byte failure folders untouched.
    try:
        info = json.loads(state.read_text(encoding='utf-8'))
        if not (isinstance(info, dict) and info.get('status') == 'completed'
                and info.get('source') == str(bundle.resolve()) and info.get('remote_dest') == remote_zip
                and str(info.get('device')) == str(device)
                and info.get('written_bytes') == info.get('total_size') == bundle.stat().st_size):
            return None
        digest = hashlib.sha256()
        with bundle.open('rb') as src:
            for chunk in iter(lambda: src.read(65536), b''):
                digest.update(chunk)
        if info.get('source_sha256') != digest.hexdigest():
            return None
        return (state.parent / 'dispatch_trace.jsonl').open('x', encoding='ascii')
    except (OSError, ValueError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--bundle', required=True)
    parser.add_argument('--result', required=True)
    parser.add_argument('--config', required=True)
    parser.add_argument('--job-dir', required=True)
    args = parser.parse_args()

    bridge = load_bridge(Path(args.config))
    workspace = Path(bridge['workspace'])
    bundle = Path(args.bundle)
    result = Path(args.result)
    job_dir = Path(args.job_dir)
    remote_root = f"{bridge['remote_dir'].rstrip('/')}/{job_dir.name}"
    remote_zip = f'{remote_root}/bundle.zip'
    remote_result = f'{remote_root}/work/result.json'
    timeout = float(bridge.get('timeout_seconds', 900))

    send = workspace / 'rdterm_send.py'
    pull = workspace / 'rdterm_pull.py'
    base = ['--device', str(bridge['device']), '--node-exe', bridge.get('node_exe') or 'node']

    phase = job_dir / 'bridge.state'
    state = job_dir / 'send_state.json'

    def dispatched():
        return phase.exists() or result.exists() or (job_dir / 'result.received').exists()

    if dispatched() or state.exists():  # 每次启动使用全新的任务目录，不重放已有任务。
        return 2

    retried = False

    def before_dispatch(fn, *args, **kwargs):
        # 建目录、上传、提交前握手共用一次机会。命令已发或状态不明时不再尝试。
        nonlocal retried
        if dispatched():
            raise RuntimeError('任务已有提交标记')
        try:
            return fn(*args, **kwargs)
        except (TerminalOpenLost, subprocess.CalledProcessError) as exc:
            if retried or dispatched():
                raise
            if isinstance(exc, subprocess.CalledProcessError):
                if fn is not subprocess.run or exc.returncode != 1 or not relay_closed_before_upload(state, bundle, remote_zip):
                    raise
            retried = True
            print('[bridge] 提交前中继未打开，2 秒后重连一次')
            time.sleep(2)
            if dispatched():
                raise
        return fn(*args, **kwargs)

    print('[bridge] 创建远端目录')
    code = before_dispatch(run_remote, bridge, f'mkdir -p {shlex.quote(remote_root)}', 'MKDIR', 60)
    if code != '0':
        print(f'创建远端目录失败: {code}', file=sys.stderr)
        return 2

    print(f'[bridge] 上传任务包 {bundle.stat().st_size} 字节')
    upload = [sys.executable, str(send), str(bundle), remote_zip, '--overwrite',
              '--state-file', str(state), *base]
    try:
        sender = before_dispatch(subprocess.run, upload, check=True, timeout=900)
    except subprocess.TimeoutExpired:
        out = dispatch_trace(state, bundle, remote_zip, bridge['device'])
        if out:
            with suppress(OSError), out:
                out.write(json.dumps({'event':'upload_confirmed_sender_timeout','at_ms':int(time.time()*1000)})+'\n')
        raise

    out = dispatch_trace(state, bundle, remote_zip, bridge['device'])
    def note(event, **facts):
        if out:
            with suppress(OSError):
                out.write(json.dumps({'event':event,'at_ms':int(time.time()*1000),**facts})+'\n')
                out.flush()
    def mark_dispatch():
        phase.write_text('dispatch_unknown', encoding='ascii')
        note('local_dispatch_marker')
    note('upload_confirmed', sender_exit=sender.returncode)

    print('[bridge] 远端执行审核')
    command = (f"cd {shlex.quote(remote_root)} && rm -rf work && mkdir -p work && "
               f"python3 -m zipfile -e {shlex.quote(remote_zip)} work && "
               f"cd work && python3 remote_job.py > run.log 2>&1")
    try:
        code = before_dispatch(run_remote, bridge, command, 'JOB', timeout,
                               before_send=mark_dispatch, after_send=lambda: note('local_write_returned'))
    except TimeoutError:
        note('local_wait_timeout')
        raise
    except (RuntimeError, OSError):
        note('local_bridge_error')
        raise
    finally:
        if out:
            with suppress(OSError):
                out.close()
    if code == '0':
        phase.write_text('return_pending', encoding='ascii')

    # 只有 JOB 已确认成功才允许为同一 task_id 多拉一次。绝不重跑上传或模型。
    staged = job_dir / 'result.received'
    for _ in range(2 if code == '0' else 1):
        try:
            subprocess.run([sys.executable, str(pull), remote_result, str(staged), '--overwrite', *base],
                           check=True, timeout=600)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            continue
        try:
            payload = json.loads(staged.read_text(encoding='utf-8'))
            expected = 'success' if code == '0' else 'failed'
            if payload['task_id'] != job_dir.name or payload['status'] != expected:
                return 3
            if expected == 'success' and parse_json_response(payload['raw']) != payload['result']:
                return 3
        except (KeyError, TypeError, ValueError, OSError, AttributeError):
            return 3
        staged.replace(result)
        break
    else:
        return 3

    if not bridge.get('keep_remote'):
        try:
            run_remote(bridge, f'rm -rf {shlex.quote(remote_root)}', 'CLEAN', 60)
        except Exception:
            pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
