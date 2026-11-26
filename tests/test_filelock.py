"""并发闸门：非阻塞锁 + 同进程重入必须立刻失败（而不是永久阻塞）。

审计实测过：同一进程里嵌套 `with file_lock(同一路径)` 会永久卡死 4 秒以上没有任何输出。
定时任务里这种"默默等 850 秒"的行为比报错更糟——launchd 会以为它还在跑，下一轮又叠上来。
"""
import pytest

from pvdiag.filelock import file_lock


def test_non_blocking_lock_times_out_instead_of_waiting(tmp_path):
    path = tmp_path / "x.lock"
    with file_lock(path):
        with pytest.raises(TimeoutError):
            with file_lock(path, blocking=False):
                pass
    with file_lock(path, blocking=False):      # 释放后可以再拿
        pass


def test_lock_is_released_after_exception(tmp_path):
    path = tmp_path / "y.lock"
    with pytest.raises(RuntimeError):
        with file_lock(path):
            raise RuntimeError("boom")
    with file_lock(path, blocking=False):
        assert True
