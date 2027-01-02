"""Exercise real allowlists and extraction against isolated source snippets."""
from pathlib import Path

import pytest

from tools.architecture_graph import ArchitectureGraph
from tools.check_architecture import ROOT, check, load_policy


@pytest.fixture(scope="module")
def policy():
    return load_policy(ROOT)


def write(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(("source", "statement", "target"), [
    ("app/__init__.py", "from plugins.builtin import sakura_web as f", "sakura_web"),
    ("app/plugins/runtime_v4.py", "from .. import core_host", "host"),
    ("app/storage/paths.py", "import os, app.core_host.chat_host as chat", "host-chat"),
    ("app/plugin_sdk/sakura_http.py", "from app.storage import paths", "storage"),
    ("app/config/screen_settings_migration.py", "from app.core_host import screen_host", "host-media"),
    ("app/config/screen_settings_migration.py", "from plugins.builtin.sakura_screen_awareness import settings", "sakura_screen_awareness"),
    ("app/config/__init__.py", "from services import sakura", "?"),
    ("app/core_host/protocol.py", "from app.core_host import tools", "host-chat"),
    ("plugins/builtin/sakura_web/plugin.py", "from app import plugin_sdk", "sdk"),
    ("plugins/builtin/sakura_web/plugin.py", "import app.plugin_sdk.sakura_http", "sdk"),
    ("plugins/builtin/sakura_web/plugin.py", "from ..sakura_mcp import api", "sakura_mcp"),
    ("plugins/builtin/sakura_web/plugin.py", "import sakura_mcp.api", "sakura_mcp"),
    ("plugins/builtin/sakura_web/plugin.py", "import sakura_plugin_sdk", "runtime"),
    ("services/sakura/app.py", "import app.plugins", "runtime"),
    ("services/sakura/db.py", "from console_app import app", "console"),
    ("harness/runner.py", "from tools import check_architecture", "tools"),
    ("tools/check_architecture.py", "import tests.unit.test_architecture", "tests"),
])
def test_python_boundaries(policy, tmp_path, source, statement, target):
    write(tmp_path, source, f"def load():\n    {statement}\n")
    [(line, _, actual)] = [ref for ref in policy.refs(tmp_path, source) if ref[2] is not None]
    assert line == 2 and actual == target
    owner = policy.owners[source]
    assert not policy.graph.permits(owner, target)


@pytest.mark.parametrize(("source", "snippet", "target"), [
    ("desktop/frontend/core/icons.js", 'export {x} from "../settings/settings.js"', "settings"),
    ("desktop/frontend/core/icons.js", 'import(\n "../pet/../settings/settings.js?v=2")', "settings"),
    ("desktop/frontend/core/icons.js", 'require("../settings/settings.js")', "settings"),
    ("desktop/frontend/index.html", '<script src="./settings/settings.js"></script>', "settings"),
    ("desktop/frontend/styles.css", '@import url("./settings/styles.css");', "settings"),
    ("services/sakura/dashboard/src/Details.tsx",
     'import type { X } from "../../../../desktop/frontend/core/icons.js";', "ui-core"),
    ("infra/sakura-telemetry-edge/src/index.ts",
     'import "../../../services/sakura/dashboard/src/Details";', "dashboard"),
    ("desktop/src-tauri/src/capture.rs", "use crate::{audio::{play as p}};", "native-audio"),
    ("desktop/src-tauri/src/capture.rs", "fn f() { crate::audio::play(); }", "native-audio"),
    ("desktop/src-tauri/src/platform/contracts.rs", "use super::super::audio::play;", "native-audio"),
    ("desktop/src-tauri/src/capture.rs", '#[path = "audio.rs"] mod other;', "native-audio"),
    ("plugins/builtin/sakura_asr_hub/native/Cargo.toml",
     '[dependencies]\nshell = { path = "../../../../desktop/src-tauri" }', "cargo"),
    ("scripts/install.sh", 'python3 app/core_host/server.py', "host"),
])
def test_non_python_boundaries(policy, tmp_path, source, snippet, target):
    write(tmp_path, source, snippet)
    [(_, _, actual)] = policy.refs(tmp_path, source)
    assert actual == target
    owner = policy.owners[source]
    assert not policy.graph.permits(owner, target)


def test_valid_imports(policy, tmp_path):
    path = "plugins/builtin/sakura_web/plugin.py"
    write(tmp_path, path, "from sakura_http import proxy_for_url\nfrom . import web\n"
          "import sakura_web.api, sakura_mcp_extra, application\n")
    assert [target for _, _, target in policy.refs(tmp_path, path)] == [
        "public-sdk", "sakura_web", "sakura_web", None, None,
    ]
    assert policy.graph.allowed["sakura_web"] == {"public-sdk"}
    assert "core" in policy.graph.allowed["storage"]
    assert policy.graph.permits("host-plugins", "config")
    assert policy.graph.permits("config", "storage")
    assert policy.python_target("services/sakura/tests/test_control.py", "app.app") == "ingestion"
    assert policy.web_target("desktop/frontend/prototypes/studio-demo/snapshot/studio.js",
                             "./studio-model.js", ".js") == "studio"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    write(tmp_path, "harness/architecture.yaml", """
version: 3
edges:
  high: [low]
nodes:
  low: {name: 基础库, files: [low/]}
  high: {name: 业务层, files: [high/]}
""")
    write(tmp_path, "low/base.py", "import sys")
    write(tmp_path, "high/main.py", "from low import base")
    return tmp_path


def test_default_deny_reports_file_line_and_direction(repo):
    assert check(repo) == (2, [])
    write(repo, "low/base.py", "if False:\n    import high.main")
    write(repo, "low/a.js", '// import "../high/page.ts"\nexport * from "../high/page";')
    write(repo, "high/page.ts", 'const s = "import fake";')
    count, errors = check(repo)
    assert count == 4
    assert [e.split("]")[0] for e in errors] == [
        "low/a.js:2 [low -> high", "low/base.py:2 [low -> high",
    ]


def test_cargo_alias_and_qualified_call(repo):
    write(repo, "high/Cargo.toml", '[dependencies]\nmy-lib = {path = "../low"}')
    write(repo, "low/Cargo.toml", "")
    write(repo, "high/src/main.rs", "fn main() { my_lib::run(); }")
    assert check(repo) == (5, [])
    write(repo, "low/Cargo.toml", '[dependencies]\nother = {path = "../high"}')
    write(repo, "low/src/lib.rs", "pub use other::run;")
    _, errors = check(repo)
    assert len(errors) == 2 and all("[low -> high]" in e for e in errors)


def test_unassigned_source_fails(repo):
    write(repo, "new/module.ts", "")
    with pytest.raises(ValueError, match="new/module.ts"):
        check(repo)


def test_missing_source_fails(repo):
    (repo / "low/base.py").unlink()
    with pytest.raises(ValueError, match="low 未匹配"):
        check(repo)


@pytest.mark.parametrize(("extra", "reason"), [
    ("  low: {name: 基础库, files: [low/]}", "重复键"),
    ("  duplicate: {name: 冲突, files: [low/]}", "重复归属"),
    ("  invalid: {name: 空目录, files: [missing/]}", "未匹配"),
    ("  invalid: {name: 空节点}", "节点定义"),
    ("  invalid: {name: 无效子项, files: [new/], children: low}", "节点定义"),
    ("  invalid: {name: 无效路径, files: new/, children: [low]}", "节点定义"),
    ("  invalid: {name: 缺失, children: [typo]}", "未知节点"),
    ("  invalid: {name: 空集合, children: []}", "节点定义"),
    ("  invalid: {name: 回指, children: [invalid]}", "包含环"),
    ("  invalid: {name: 基础库, files: [new/]}", "重复名称"),
    ("  invalid: {name: '  ', files: [new/]}", "节点命名"),
    ("  invalid: {name: TODO, files: [new/]}", "节点命名"),
    ("  invalid: {name: 'low/base.py', files: [new/]}", "节点命名"),
    ("  invalid: {name: 'base.py', files: [new/]}", "节点命名"),
    ("  invalid.py: {name: 来源, files: [new/]}", "无效标识"),
])
def test_invalid_rules_fail(repo, extra, reason):
    write(repo, "new/index.ts", "")
    with (repo / "harness/architecture.yaml").open("a", encoding="utf-8") as stream:
        stream.write(extra)
    with pytest.raises(ValueError, match=reason):
        check(repo)


@pytest.fixture
def nodes():
    return {
        "shell": {"name": "宿主", "children": ["entry", "pages"]},
        "entry": {"name": "启动入口", "files": ["entry.py"]},
        "pages": {"name": "界面", "children": ["chat", "settings"]},
        "chat": {"name": "聊天", "files": ["chat.py"]},
        "settings": {"name": "设置", "files": ["settings.py"]},
        "base": {"name": "基础层", "children": ["log", "data"]},
        "log": {"name": "日志", "files": ["log.py"]},
        "data": {"name": "存储", "files": ["data.py"]},
        "other": {"name": "独立工具", "files": ["other.py"]},
    }


def graph_for(nodes, edges):
    return ArchitectureGraph(nodes, edges, {p for spec in nodes.values() for p in spec.get("files", [])})


def test_nested_edges_are_directed_without_sibling_or_transitive_access(nodes):
    graph = graph_for(nodes, {"shell": ["base"], "base": ["other"], "chat": ["settings"]})
    assert graph.allowed["chat"] == {"settings", "log", "data"}
    assert graph.allowed["entry"] == graph.allowed["settings"] == {"log", "data"}
    assert not graph.permits("settings", "chat")
    assert not graph.permits("data", "entry")
    assert not graph.permits("entry", "other")
    assert graph.permits("log", "log")


def test_dependency_cycles_require_explicit_edges(nodes):
    graph = graph_for(nodes, {"pages": ["base"], "base": ["pages"]})
    assert graph.permits("log", "chat") and graph.permits("chat", "log")
    assert not graph.permits("log", "entry")


@pytest.mark.parametrize(("edges", "reason"), [
    ({"entry.py": ["log"]}, "无效来源"),
    ({"entry": ["log.py"]}, "未知节点"),
    ({"shell": ["pages"]}, "重叠"),
    ({"pages": ["pages"]}, "重叠"),
    ({"shell": ["base"], "chat": ["log"]}, "重复授权"),
    ({"entry": "log"}, "无效来源"),
])
def test_edges_only_reference_distinct_nodes(nodes, edges, reason):
    with pytest.raises(ValueError, match=reason):
        graph_for(nodes, edges)


def test_containment_has_no_cycles_or_multiple_parents(nodes):
    nodes["base"]["children"].append("pages")
    with pytest.raises(ValueError, match="同时属于"):
        graph_for(nodes, {})
    nodes["base"]["children"].pop()
    nodes["pages"]["children"].append("shell")
    with pytest.raises(ValueError, match="包含环"):
        graph_for(nodes, {})


def test_project_graph_has_no_detached_owner_or_virtual_sdk(policy):
    graph = policy.graph
    assert graph.scopes["sakura"] == set(graph.owners.values()) == set(graph.allowed)
    assert graph.owners["app/plugin_sdk/sakura_http.py"] == "public-sdk"
    assert graph.owners["app/plugin_sdk/__init__.py"] == "sdk"
    assert not graph.permits("sakura_web", "sdk")


def test_unassigned_python_file_fails_even_without_imports(repo):
    write(repo, "new/standalone.py", "")
    with pytest.raises(ValueError, match="new/standalone.py"):
        check(repo)


def test_file_rename_preserves_node_edges(repo):
    before = load_policy(repo).graph
    (repo / "low/base.py").rename(repo / "low/renamed.py")
    write(repo, "high/main.py", "from low import renamed")
    after = load_policy(repo).graph
    assert after.owners["low/renamed.py"] == before.owners["low/base.py"]
    assert after.allowed == before.allowed
    assert check(repo) == (2, [])


def test_plugin_submodule_obeys_its_own_node(repo):
    folder = "plugins/builtin/sample"
    write(repo, f"{folder}/plugin.yaml", "entry: main:Plugin")
    write(repo, f"{folder}/main.py", "import sample.private")
    write(repo, f"{folder}/private.py", "")
    with (repo / "harness/architecture.yaml").open("a", encoding="utf-8") as stream:
        stream.write(f"  api: {{name: 插件入口, files: [{folder}/main.py]}}\n"
                     f"  internal: {{name: 私有实现, files: [{folder}/private.py]}}\n")
    _, errors = check(repo)
    assert len(errors) == 1 and "[api -> internal]" in errors[0]


@pytest.fixture
def nested(repo):
    with (repo / "harness/architecture.yaml").open("a", encoding="utf-8") as stream:
        stream.write("subgraphs: {high: graphs/high.yaml}\n")
    write(repo, "harness/graphs/high.yaml", """
nodes:
  entry: {name: 入口, files: [high/main.py]}
  logic: {name: 业务逻辑, files: [high/logic/]}
edges:
  entry: [logic]
subgraphs:
  logic: logic.yaml
""")
    write(repo, "harness/graphs/logic.yaml", """
nodes:
  entry: {name: 入口, files: [high/logic/api.py]}
  data: {name: 数据, files: [high/logic/data.py]}
edges:
  entry: [data]
""")
    write(repo, "high/main.py", "from high.logic import api")
    write(repo, "high/logic/api.py", "from . import data")
    write(repo, "high/logic/data.py", "from low import base")
    return repo


def test_first_diverging_scope_governs_each_dependency(nested):
    assert check(nested) == (4, [])
    write(nested, "low/base.py", "from high.logic import api")
    write(nested, "high/logic/data.py", "from . import api\nfrom high import main")
    _, errors = check(nested)
    assert [line.split("]")[0] for line in errors] == [
        "high/logic/data.py:1 [high/logic/data -> high/logic/entry",
        "high/logic/data.py:2 [high/logic/data -> high/entry",
        "low/base.py:1 [low -> high/logic/entry",
    ]


def test_nested_files_must_be_owned_at_every_level(nested):
    write(nested, "high/logic/new.py", "")
    with pytest.raises(ValueError, match="子图 high.*子图 logic.*未归属源码 high/logic/new.py"):
        check(nested)


@pytest.mark.parametrize(("old", "new", "reason"), [
    ("logic: logic.yaml", "logic: ../architecture.yaml", "循环引用"),
    ("logic: logic.yaml", "logic: absent.yaml", "absent.yaml"),
    ("logic: logic.yaml", "unknown: logic.yaml", "挂载点"),
    ("[high/main.py]", "[low/base.py]", "未匹配源码"),
    ("[logic]", "[low]", "未知节点"),
    ("name: 入口", "name: 业务逻辑", "重复名称"),
    ("[high/main.py]", "[high/]", "重复归属"),
])
def test_invalid_subgraph_is_not_skipped(nested, old, new, reason):
    path = nested / "harness/graphs/high.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=reason):
        check(nested)


def test_pet_internal_and_external_edges(policy):
    graph = policy.graph
    assert graph.allowed["pet"] == {"audio", "chat", "lifecycle", "ui-core"}
    assert graph.subgraphs["pet"].owners.keys() == {
        path for path, owner in graph.owners.items() if owner == "pet"
    }
    internal = graph.subgraphs["pet"].allowed
    assert internal["renderer"] == {"control"}
    assert internal["panel"] == {"layout"}
    assert internal["surface"] == {"appearance", "hit-test"}
    assert internal["layout"] == internal["control"] == internal["hit-test"] == set()
    assert graph.permits("desktop-entry", "pet/bootstrap")
    assert not graph.permits("desktop-entry", "pet/renderer")
    assert graph.permits("pet/character", "chat")
    assert not graph.permits("pet/renderer", "settings")
    assert not graph.permits("pet/layout", "pet/panel")
    assert not graph.permits("pet/appearance", "pet/renderer")


@pytest.mark.parametrize(("source", "ref", "target", "allowed"), [
    ("visual-surface", "./hit-regions.js", "pet/hit-test", True),
    ("hit-regions", "./visual-surface.js", "pet/surface", False),
    ("visual-control", "./renderer-host.js", "pet/renderer", False),
    ("layout", "./context_menu.js", "pet/menu", False),
    ("renderer-host", "../core/settle-on-abort.js", "ui-core", True),
    ("renderer-host", "../settings/settings.js", "settings", False),
    ("conversation", "./reply-playback.js", "pet/playback", True),
    ("reply-playback", "./conversation.js", "pet/conversation", False),
    ("reply-playback", "./portrait-runtime.js", "pet/portrait", True),
    ("portrait-runtime", "./reply-playback.js", "pet/playback", False),
    ("window-frame", "./pointer-events.js", "pet/pointer", False),
    ("pointer-events", "./window-frame.js", "pet/frame", True),
    ("character-state", "./character-session.js", "pet/character-session", False),
    ("panel-preview", "./appearance-events.js", "pet/appearance-events", False),
    ("voice-session", "../audio/tts-controller.js", "audio", True),
    ("reply-playback", "../audio/tts-controller.js", "audio", False),
    ("layout", "../chat/real-chat-client.js", "chat", False),
    ("conversation", "../app.js", "desktop-entry", False),
])
def test_pet_source_imports(policy, tmp_path, source, ref, target, allowed):
    path = f"desktop/frontend/pet/{source}.js"
    write(tmp_path, path, f'import "{ref}";')
    assert list(policy.refs(tmp_path, path)) == [(1, ref, target)]
    assert policy.graph.permits(policy.owners[path], target) is allowed


def test_mixed_node_expands_both_ends_of_external_edges(nodes):
    nodes["shell"]["files"] = ["shell.py"]
    nodes["pages"]["files"] = ["pages.py"]
    nodes["base"]["files"] = ["base.py"]
    graph = graph_for(nodes, {"shell": ["base"], "other": ["shell"]})
    assert graph.owners["shell.py"] == "shell"
    assert graph.allowed["other"] == {"shell", "entry", "pages", "chat", "settings"}
    for owner in graph.allowed["other"]:
        assert graph.allowed[owner] == {"base", "log", "data"}
    assert not graph.permits("pages", "chat")
    assert not graph.permits("chat", "pages")


def test_mixed_parent_edges_only_grant_the_specified_direction(nodes):
    nodes["shell"]["files"] = ["shell.py"]
    nodes["pages"]["files"] = ["pages.py"]
    graph = graph_for(nodes, {"shell": ["pages"], "entry": ["shell"], "chat": ["pages"]})
    assert graph.allowed["shell"] == {"pages", "chat", "settings"}
    assert graph.allowed["entry"] == {"shell"}
    assert graph.allowed["chat"] == {"pages"}
    assert not graph.allowed["settings"]
    assert not graph.allowed["pages"]


def test_mixed_nodes_still_reject_cycles_and_duplicate_ownership(nodes):
    nodes["shell"]["files"] = ["entry.py"]
    with pytest.raises(ValueError, match="重复归属"):
        graph_for(nodes, {})
    nodes["shell"]["files"] = ["shell.py"]
    nodes["pages"]["children"].append("shell")
    with pytest.raises(ValueError, match="包含环"):
        graph_for(nodes, {})


def test_mixed_node_with_subgraph_checks_direct_files_and_children_separately(nested):
    path = nested / "harness/architecture.yaml"
    text = path.read_text(encoding="utf-8").replace("files: [high/]", "files: [high/], children: [low]")
    path.write_text(text, encoding="utf-8")
    assert check(nested) == (4, [])
    write(nested, "low/base.py", "from high.logic import api")
    write(nested, "high/logic/data.py", "from high import main")
    _, errors = check(nested)
    assert len(errors) == 2
    assert "[high/logic/data -> high/entry]" in errors[0]
    assert "[low -> high/logic/entry]" in errors[1]


def test_only_designated_pet_interfaces_are_visible(policy):
    permits = policy.graph.permits
    assert permits("settings", "pet/appearance")
    assert permits("history", "pet/subtitles")
    assert permits("shell-ui", "pet/subtitle-style")
    for source in ("history", "settings", "shell-ui", "desktop-entry"):
        assert not permits(source, "pet/conversation")
        assert not permits(source, "pet/character-state")
    assert not permits("pet/control", "ui-core")


def test_pet_dependencies_do_not_form_cycles(policy):
    from graphlib import TopologicalSorter

    graph = policy.graph.subgraphs["pet"]
    assert set(TopologicalSorter(graph.allowed).static_order()) == graph.allowed.keys()


def test_boundary_cannot_silently_skip_a_parent_edge(nested):
    path = nested / "harness/architecture.yaml"
    text = path.read_text(encoding="utf-8").replace(
        "high: graphs/high.yaml", "high: {path: graphs/high.yaml, outgoing: {}}"
    )
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="outgoing.*low"):
        check(nested)
    path.write_text(text.replace("outgoing: {}", "outgoing: {low: [entry]}"), encoding="utf-8")
    _, errors = check(nested)
    assert len(errors) == 1 and "[high/logic/data -> low]" in errors[0]
    path.write_text(text.replace("outgoing: {}", "outgoing: {low: [unknown]}"), encoding="utf-8")
    with pytest.raises(ValueError, match="outgoing.low"):
        check(nested)
