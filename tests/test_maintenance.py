"""每日收尾：数据库快照 + 日志按大小轮转。

launchd 的 `>>` 重定向不会自己轮转，跑几个月 web.log/daily.log 会长到几百 MB。
"""
from types import SimpleNamespace

from pvdiag.cli import cmd_maintain
from pvdiag.storage import Store


def _args(cfg, **kw):
    base = dict(config=str(cfg), data_dir=None, verbose=False, workers=None, keep=2, log_mb=1)
    base.update(kw)
    return SimpleNamespace(**base)


def test_maintain_snapshots_db_and_rotates_big_logs(tmp_path):
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    (data / "logs" / "big.log").write_bytes(b"x" * 1_500_000)      # 1.5MB > 1MB 阈值
    (data / "logs" / "small.log").write_text("ok", encoding="utf-8")
    Store(data / "pvdiag.sqlite", data / "samples").close()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"data_dir: {data}\n", encoding="utf-8")

    cmd_maintain(_args(cfg))

    assert list((data / "backups").glob("db-*.sqlite")), "应生成数据库快照"
    rotated = list((data / "logs").glob("big.*.log"))
    assert rotated, "超过阈值的日志应被重命名轮转"
    assert (data / "logs" / "small.log").exists(), "小日志不动"


def test_maintain_keep_prunes_old_snapshots(tmp_path):
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    Store(data / "pvdiag.sqlite", data / "samples").close()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"data_dir: {data}\n", encoding="utf-8")
    for _ in range(4):
        cmd_maintain(_args(cfg, keep=2, log_mb=100))
    assert len(list((data / "backups").glob("db-*.sqlite"))) <= 2
