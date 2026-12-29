"""发票自动归集测试（v1.25）。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from ingest import collector


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "ingest" / "invoice_purchase.xml"


def test_settings_roundtrip(tmp_path):
    settings = collector.save_settings({
        "folder_path": str(tmp_path), "email_host": "imap.example.com",
        "email_user": "u", "email_password": "p", "auto_match": True,
    })
    assert settings["folder_path"] == str(tmp_path)
    loaded = collector.load_settings()
    assert loaded["email_host"] == "imap.example.com"
    if os.name != "nt":
        assert oct(collector.settings_path().stat().st_mode & 0o777) == "0o600"


def test_collect_folder_imports_and_dedupes(tmp_path):
    folder = tmp_path / "invoices"
    folder.mkdir()
    shutil.copy(FIXTURE, folder / "invoice_purchase.xml")
    result = collector.collect_folder(str(folder), auto_match=False)
    assert result["scanned"] == 1
    assert result["imported"] >= 1
    again = collector.collect_folder(str(folder), auto_match=False)
    assert again["imported"] == 0
    assert again["skipped"] >= 1
    assert collector.recent_logs(5)


def test_collect_folder_invalid_path():
    with pytest.raises(ValueError):
        collector.collect_folder("/path/does/not/exist")


def test_email_requires_settings():
    with pytest.raises(ValueError):
        collector.test_email({"email_host": "", "email_user": "", "email_password": ""})


def test_settings_are_isolated_per_company(tmp_path, monkeypatch):
    """发票文件夹/邮箱设置按公司独立保存，切换 DATA_DIR 互不影响。"""
    import config

    company_a = tmp_path / "company_a"
    company_b = tmp_path / "company_b"
    company_a.mkdir()
    company_b.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", company_a)
    collector.save_settings({"folder_path": str(tmp_path / "folder_a"), "auto_match": False})
    assert (company_a / "invoice_collector.json").exists()
    assert collector.load_settings()["folder_path"] == str(tmp_path / "folder_a")

    monkeypatch.setattr(config, "DATA_DIR", company_b)
    assert collector.load_settings()["folder_path"] == ""  # 不继承 A 公司文件夹
    collector.save_settings({"folder_path": str(tmp_path / "folder_b")})

    monkeypatch.setattr(config, "DATA_DIR", company_a)
    assert collector.load_settings()["folder_path"] == str(tmp_path / "folder_a")
    monkeypatch.setattr(config, "DATA_DIR", company_b)
    assert collector.load_settings()["folder_path"] == str(tmp_path / "folder_b")


def test_legacy_global_settings_not_auto_applied(tmp_path, monkeypatch):
    """旧版全局 invoice_collector.json 只读提示，不自动套用到当前公司。"""
    import json
    import config

    legacy = collector.SETTINGS_PATH
    legacy.write_text(json.dumps({"folder_path": "/legacy/shared/folder"}), encoding="utf-8")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "fresh_company")
    assert collector.load_settings()["folder_path"] == ""
    assert collector.legacy_settings()["folder_path"] == "/legacy/shared/folder"
