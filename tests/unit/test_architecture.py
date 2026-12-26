from pathlib import Path
import shutil

import pytest

from tools.check_architecture import ROOT, check


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "harness").mkdir()
    shutil.copy(ROOT / "harness/architecture.yaml", tmp_path / "harness")
    for directory in ("app/storage", "app/plugins", "app/plugin_sdk",
                      "plugins/builtin/first", "plugins/builtin/second"):
        folder = tmp_path / directory
        folder.mkdir(parents=True)
        (folder / "__init__.py").touch()
        if directory.startswith("plugins/"):
            (folder / "plugin.yaml").touch()
    return tmp_path


@pytest.mark.parametrize(("source", "statement", "rule"), [
    ("app", "from plugins.builtin import first as f", "host-independent-of-plugins"),
    ("app/plugins", "from .. import core_host", "runtime-independent-of-host"),
    ("app/storage", "import os, app.core_host.chat as chat", "storage-independent-of-host"),
    ("app/plugin_sdk", "from app.storage import paths", "sdk-independent-of-host"),
    ("app", "from services import sakura", "local-independent-of-online"),
    ("plugins/builtin/first", "from app import plugin_sdk", "plugin-public-api-only"),
    ("plugins/builtin/first", "from ..second import api", "plugin-public-api-only"),
    ("plugins/builtin/first", "import second.api", "plugin-public-api-only"),
    ("plugins/builtin/first", "import sakura_plugin_sdk", "plugin-public-api-only"),
])
def test_forbidden_import(repo, source, statement, rule):
    path = f"{source}/example.py"
    (repo / path).write_text(f"def load():\n    {statement}\n", encoding="utf-8")
    count, errors = check(repo)
    assert count == 6
    assert len(errors) == 1
    assert errors[0].startswith(f"{path}:2 [{rule}]")


def test_public_sdk_local_imports_and_distinct_prefixes(repo):
    (repo / "plugins/builtin/first/plugin.py").write_text(
        "from sakura_http import proxy_for_url\nfrom . import helper\n"
        "import first.api, second_extra, application\n", encoding="utf-8"
    )
    (repo / "app/storage/log.py").write_text(
        "from app.core.runtime_log import log_event\n", encoding="utf-8"
    )
    assert check(repo) == (7, [])


def test_missing_source_is_not_a_pass(repo):
    (repo / "app/storage/__init__.py").unlink()
    with pytest.raises(ValueError, match="storage-independent-of-host"):
        check(repo)
