"""Advisory locks for concurrent CLI / scheduled writes.

用途：同一台机器上可能同时跑每日巡检、手工 CLI、间隔 tick。锁文件用 flock，
进程崩溃时内核自动释放，不会留下需要手工清理的死锁。

`blocking=False` 时抢不到锁立刻抛 TimeoutError —— 定时任务里用它实现
"上一次还没跑完就跳过这一轮"，而不是排队等 850 秒。
"""
import os
from contextlib import contextmanager


@contextmanager
def file_lock(path, blocking: bool = True):
    with open(path, "a+b") as handle:
        locked = False
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                try:
                    msvcrt.locking(handle.fileno(), mode, 1)
                    locked = True
                except OSError as exc:
                    raise TimeoutError(f"锁被占用：{path}") from exc
            else:
                import fcntl
                flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
                try:
                    fcntl.flock(handle, flags)
                    locked = True
                except BlockingIOError as exc:
                    raise TimeoutError(f"锁被占用：{path}") from exc
            yield
        finally:
            if locked:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_UN)
