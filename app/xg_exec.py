# -*- coding: utf-8 -*-
"""统一子进程入口（W9）。

背景
====
后台/脱离进程（DETACHED_PROCESS，无控制台）里直接 ``subprocess.run`` 时，
Windows 会给子进程一个无效的标准输入句柄；adb.exe 这类会检查 STDIN 的程序
就直接失败（前台跑同样的代码却正常）。另外从无控制台进程起 console 子进程
时，系统可能新开一个黑窗。

约定
====
* Windows：没显式给 stdin 时用 ``DEVNULL``；creationflags 一律补
  ``CREATE_NO_WINDOW``（已带 DETACHED_PROCESS/CREATE_NEW_PROCESS_GROUP 也兼容）。
* POSIX：完全保持调用方原样，不额外加参数（服务器行为不变）。
* 调用方显式传 ``stdin`` / ``creationflags`` 时尊重原值，只做“补默认”和按位
  或 ``CREATE_NO_WINDOW``，不覆盖。

所有 app 内的 ``subprocess.run`` / ``subprocess.Popen`` 都应走这里；测试
``w9_detached_probe.py`` 会静态扫描，防止以后又直接调 subprocess。
"""
from __future__ import annotations

import errno
import os
import subprocess
import time

CREATE_NO_WINDOW = 0x08000000


def windows_options(kwargs: dict) -> dict:
    """返回补好 Windows 安全默认值的 kwargs（就地修改并返回同一 dict）。"""
    if os.name != "nt":
        return kwargs
    # input= 会让 subprocess 自己建 PIPE；此时不能再传 stdin。
    if "input" not in kwargs:
        kwargs.setdefault("stdin", subprocess.DEVNULL)
    flags = int(kwargs.get("creationflags") or 0)
    kwargs["creationflags"] = flags | CREATE_NO_WINDOW
    return kwargs


def _capture_windows(argv, *, timeout, input=None, check=False, **kwargs):
    """Windows 3.12：用同一截止时间约束 stdin 写、双路读和进程等待。

    subprocess.run 超时后会 kill 再无期限 communicate；若孙进程继承了管道，
    就可能等不到 EOF。只在父进程这端设非阻塞，不建遗留的读取线程，
    也不把含登录信息的输入/输出转存到磁盘。
    """
    if kwargs.pop("stdout", None) is not None or kwargs.pop("stderr", None) is not None:
        raise ValueError("stdout and stderr arguments may not be used with capture_output")
    if input is not None:
        if kwargs.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used")
        kwargs["stdin"] = subprocess.PIPE

    deadline = time.monotonic() + timeout
    proc = popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    out, err = bytearray(), bytearray()
    readers = {proc.stdout: out, proc.stderr: err}
    try:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                os.set_blocking(pipe.fileno(), False)
        if input is not None and proc.text_mode:
            input = input.replace("\n", os.linesep).encode(proc.stdin.encoding, proc.stdin.errors)
        pending = memoryview(input) if input is not None else memoryview(b"")
        while readers or (proc.stdin and not proc.stdin.closed):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout, bytes(out), bytes(err))
            progress = False
            if proc.stdin and not proc.stdin.closed:
                if pending:
                    try:
                        n = os.write(proc.stdin.fileno(), pending[:65536])
                        pending = pending[n:]
                        progress = n > 0
                    except BlockingIOError:
                        pass
                    except OSError as exc:
                        # Windows 在对端提前退出时也可能报 EINVAL。
                        if not isinstance(exc, BrokenPipeError) and exc.errno != errno.EINVAL:
                            raise
                        pending = pending[:0]
                if not pending:
                    proc.stdin.close()
            for pipe, buf in list(readers.items()):
                try:
                    chunk = os.read(pipe.fileno(), 65536)
                except BlockingIOError:
                    continue
                if chunk:
                    buf.extend(chunk)
                else:
                    del readers[pipe]
                progress = True
            if not progress:
                time.sleep(min(0.005, remaining))
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise subprocess.TimeoutExpired(argv, timeout, bytes(out), bytes(err)) from None
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
        raise
    finally:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()

    def decode(buf):
        if not proc.text_mode:
            return bytes(buf)
        return buf.decode(proc.stdout.encoding, proc.stdout.errors).replace("\r\n", "\n").replace("\r", "\n")

    result = subprocess.CompletedProcess(argv, proc.returncode, decode(out), decode(err))
    if check:
        result.check_returncode()
    return result


def run(argv, **kwargs):
    if os.name == "nt" and kwargs.get("timeout") is not None and kwargs.pop("capture_output", False):
        return _capture_windows(argv, **kwargs)
    return subprocess.run(argv, **windows_options(kwargs))


def popen(argv, **kwargs):
    return subprocess.Popen(argv, **windows_options(kwargs))


def call(argv, **kwargs):
    return subprocess.call(argv, **windows_options(kwargs))


def check_output(argv, **kwargs):
    return subprocess.check_output(argv, **windows_options(kwargs))


def check_call(argv, **kwargs):
    return subprocess.check_call(argv, **windows_options(kwargs))
