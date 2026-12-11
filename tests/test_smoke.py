"""市场校验要求的冒烟测试：插件清单存在且 ID / 入口正确。

这是插件市场 verify 工作流会单独执行的最小测试（pytest 收集）。
"""

from pathlib import Path


def test_plugin_manifest_exists() -> None:
    root = Path(__file__).resolve().parents[1]
    manifest = root / "plugin.toml"
    assert manifest.is_file()
    text = manifest.read_text(encoding="utf-8")
    assert 'id = "neko_tft"' in text
    assert 'entry = "plugin.plugins.neko_tft:NekoTftPlugin"' in text


def test_package_exports_entry_class() -> None:
    import neko_tft

    assert hasattr(neko_tft, "NekoTftPlugin")
