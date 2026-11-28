"""部署模板的自检：plist 里不能出现零宽字符之类的"看不见的坏字符"。

线上真实事故：daily plist 的 ProgramArguments 里混进一个 U+200B（零宽空格），
`bash -c 'cd ... && exec ./.venv/bin/pvdiag ...'` 变成"文件不存在"，每天 00:10 的巡检
直接失败，而 launchd 只把它写进日志、没人看。plutil -lint 是查不出来的。
"""
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
INVISIBLE = {"\u200b": "零宽空格 ZWSP", "\u200c": "零宽非连接符", "\u200d": "零宽连接符",
             "\ufeff": "BOM", "\u00a0": "不换行空格"}


@pytest.mark.parametrize("path", sorted(DEPLOY.glob("*.plist.template")), ids=lambda p: p.name)
def test_plist_templates_have_no_invisible_characters(path):
    text = path.read_text(encoding="utf-8")
    for ch, name in INVISIBLE.items():
        assert ch not in text, f"{path.name} 含 {name}（U+{ord(ch):04X}），会导致命令找不到文件"


def test_plist_command_points_at_venv_executable():
    text = (DEPLOY / "com.pvdiag.daily.plist.template").read_text(encoding="utf-8")
    assert "./.venv/bin/pvdiag" in text
    assert "source" not in text.split("<string>cd")[0]     # 不再依赖 source activate


def test_demo_sync_plist_template_is_safe():
    """公网快照同步的 launchd 模板：占位符齐全、无零宽字符、每 30 分钟一次。"""
    from pathlib import Path
    raw = Path("deploy/com.pvdiag.demo.plist.template").read_text(encoding="utf-8")
    assert "\u200b" not in raw
    assert "__ROOT__" in raw and "__TZ__" in raw and "__HOME__" in raw
    assert "<integer>1800</integer>" in raw
    assert "sync_demo.sh" in raw
