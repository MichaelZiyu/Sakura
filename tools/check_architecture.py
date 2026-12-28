"""Validate direct project dependencies against harness/architecture.yaml."""
from __future__ import annotations

import ast
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath
import posixpath
import subprocess
import sys
import tokenize

import yaml

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))
from tools import architecture_syntax as syntax
from tools.architecture_graph import ArchitectureGraph, strings


WEB = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts", ".html", ".css", ".mdx"}
SCRIPTS = {".ps1", ".bat", ".sh", ".command"}
SOURCE = WEB | SCRIPTS | {".py", ".rs"}


class RuleLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"白名单第 {node.start_mark.line + 1} 行起存在重复键")
        return mapping


def inventory(root):
    if (root / ".git").exists():
        data = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root
        )
        paths = (root / p for p in data.decode().split("\0") if p)
    else:
        paths = root.rglob("*")
    return {p.relative_to(root).as_posix() for p in paths
            if (p.suffix in SOURCE or p.name == "Cargo.toml"
                or (p.name == "plugin.yaml" and p.parent.parent == root / "plugins/builtin"))
            and p.is_file()}


def imports(path: Path, package: str):
    with tokenize.open(path) as stream:
        tree = ast.parse(stream.read(), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                yield alias.lineno, f"{base}.{alias.name}"


def local(path, ref):
    return posixpath.normpath(posixpath.join(posixpath.dirname(path), ref))


def load_graph(config, sources, path, ancestors=()):
    """An internal graph partitions exactly the directly owned files of its parent."""
    if not isinstance(config, dict):
        raise ValueError(f"{path} 需要架构图映射")
    if ancestors and config.keys() - {"nodes", "edges", "subgraphs"}:
        raise ValueError(f"{path} 子图只能包含 nodes、edges 和 subgraphs")
    graph = ArchitectureGraph(config.get("nodes"), config.get("edges"), sources)
    mounts = config.get("subgraphs", {})
    if not isinstance(mounts, dict):
        raise ValueError("subgraphs 必须是节点到子图路径的映射")
    for key, mount in mounts.items():
        options = mount if isinstance(mount, dict) else {"path": mount}
        if options.keys() - {"path", "incoming", "outgoing"}:
            raise ValueError(f"子图 {key} 包含未知挂载配置")
        ref = options.get("path")
        if key not in graph.allowed or not isinstance(ref, str) or not ref.strip():
            raise ValueError(f"子图挂载点必须拥有直属文件，且路径不能为空：{key}")
        child_path = (path.parent / ref).resolve()
        if child_path == path or child_path in ancestors:
            raise ValueError(f"子图循环引用：{child_path}")
        subset = {file for file, owner in graph.owners.items() if owner == key}
        try:
            child = yaml.load(child_path.read_text(encoding="utf-8"), Loader=RuleLoader)
            graph.mount(key, load_graph(child, subset, child_path, (*ancestors, path)), options)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ValueError(f"子图 {key} ({ref})：{exc}") from exc
    return graph


class Policy:
    """Resolve language-specific references to the graph's leaf nodes."""

    def __init__(self, config, files, root):
        if not isinstance(config, dict) or config.get("version") != 3:
            raise ValueError("架构图需要 version: 3")
        unknown = config.keys() - {"version", "nodes", "edges", "resolution", "subgraphs"}
        if unknown:
            raise ValueError(f"未知配置项 {unknown}")
        self.sources = {p for p in files if not p.endswith("/plugin.yaml")}
        self.graph = load_graph(config, self.sources, (root / "harness/architecture.yaml").resolve())
        self.owners = {path: self.graph.owner_path(path) for path in self.sources}
        resolution = config.get("resolution", {})
        if not isinstance(resolution, dict) or resolution.keys() - {
            "aliases", "web_bases", "web_roots", "short_modules", "package_entries"
        }:
            raise ValueError("无效引用解析配置")
        for key in ("aliases", "web_bases"):
            table = resolution.get(key, {})
            if not isinstance(table, dict) or not strings([*table, *table.values()]):
                raise ValueError(f"{key} 需要字符串映射")
        for key in ("web_roots", "short_modules", "package_entries"):
            if not strings(resolution.get(key, [])):
                raise ValueError(f"{key} 需要字符串列表")
        self.web_bases = resolution.get("web_bases", {})
        self.web_roots = resolution.get("web_roots", [])
        self.aliases = {}
        self.plugins = {}
        self.python = {}
        self.crates = {}
        self.rust_modules = {}
        self.roots = {p.split("/")[0] for p in self.sources if p.endswith(".py") and "/" in p}
        for path in sorted(files):
            folder, filename = posixpath.split(path)
            if path.endswith(".py"):
                name = path[:-3].removesuffix("/__init__").replace("/", ".")
                self.python[name] = path
                if folder in resolution.get("short_modules", []) and filename != "__init__.py":
                    self.aliases[filename[:-3]] = self.owners[path]
            elif filename == "Cargo.toml":
                self.crates[folder] = {}
            elif filename == "plugin.yaml":
                manifest = yaml.safe_load((root / path).read_text(encoding="utf-8"))
                if not isinstance(manifest, dict) or not isinstance(manifest.get("entry"), str):
                    raise ValueError(f"插件清单缺少入口 {path}")
                module = manifest["entry"].split(":")[0].replace(".", "/")
                base = posixpath.join(folder, module)
                entry = next((base + suffix for suffix in (".py", "/__init__.py")
                              if base + suffix in self.owners), None)
                if not entry:
                    raise ValueError(f"插件入口未归属节点 {path} {module}")
                self.plugins[posixpath.basename(folder)] = self.owners[entry]
            elif path.endswith(".rs") and "/src/" in path:
                crate, module = path.rsplit("/src/", 1)
                self.rust_modules[crate, module[:-3].removesuffix("/mod")] = path
        for alias, path in resolution.get("aliases", {}).items():
            self.aliases[alias] = self.owners[path]
        self.packages = {name: self.owners[self.python[name]]
                         for name in resolution.get("package_entries", [])}

    def python_target(self, path, name):
        head, _, rest = name.partition(".")
        if head in self.plugins:
            name = "plugins.builtin." + name
            head = "plugins"
        if head in self.aliases:
            return self.aliases[head]
        if path.startswith("services/sakura/") and (head != "app" or rest in ("", "app")):
            service = f"services/sakura/{head}.py"
            if service in self.owners:
                return self.owners[service]
        if head not in self.roots and head not in self.python:
            return None
        for package, entry in self.packages.items():
            if name.startswith(package + "."):
                return entry
        if name.startswith("plugins.builtin."):
            # A plugin may itself be split into several leaf nodes.
            plugin = name.split(".")[2]
            while name.startswith("plugins.builtin." + plugin + "."):
                if name in self.python:
                    return self.owners[self.python[name]]
                name = name.rpartition(".")[0]
            return self.plugins.get(plugin, "?")
        while name:
            if name in self.python:
                return self.owners[self.python[name]]
            name = name.rpartition(".")[0]
        return "?"

    def web_target(self, path, ref, ext):
        base = self.web_bases.get(posixpath.dirname(path))
        if base:
            path = posixpath.join(base, posixpath.basename(path))
        ref = ref.split("?")[0].split("#")[0]
        if not ref or ref.startswith(("//", "http:", "https:", "data:", "blob:")):
            return None
        if ref.startswith("/"):
            root = next((r for r in self.web_roots if path.startswith(r + "/")), "")
            target = posixpath.normpath(root + ref)
        elif ref.startswith(".") or ext in (".css", ".html"):
            target = local(path, ref)
        elif ref.split("/")[0] in self.plugins:
            return self.plugins[ref.split("/")[0]]
        elif ref.split("/")[0] in self.roots or ref in self.owners:
            target = ref
        else:
            return None
        if target in self.owners:
            return self.owners[target]
        for suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
            for base in (target, target + "/index"):
                if base + suffix in self.owners:
                    return self.owners[base + suffix]
        if PurePosixPath(target).suffix and PurePosixPath(target).suffix not in SOURCE:
            return None
        return "?"

    def rust_target(self, path, ref):
        if ref.endswith(".rs"):
            return self.owners.get(local(path, ref), "?")
        folder, _, module = path.partition("/src/")
        parts = ref.split("::")
        head = parts.pop(0)
        if head in self.crates.get(folder, {}):
            return self.crates[folder][head]
        if head in ("self", "super"):
            base = module[:-3].removesuffix("/mod").split("/")
            if module in ("lib.rs", "main.rs"):
                base = []
            parts.insert(0, head)
            while parts and parts[0] in ("super", "self"):
                if parts.pop(0) == "super" and base:
                    base.pop()
            parts = base + parts
        elif head != "crate":
            parts.insert(0, head)
        while parts:
            target = self.rust_modules.get((folder, "/".join(parts)))
            if target:
                return self.owners[target]
            parts.pop()
        return None

    def refs(self, root, path):
        ext = PurePosixPath(path).suffix
        if ext == ".py":
            package = posixpath.dirname(path).replace("/", ".")
            for line, name in imports(root / path, package):
                yield line, name, self.python_target(path, name)
            return
        source = (root / path).read_text(encoding="utf-8-sig")
        if ext == ".toml":
            for alias, ref in syntax.cargo(source):
                target = self.owners.get(local(path, ref + "/Cargo.toml"), "?")
                self.crates[posixpath.dirname(path)][alias] = target
                yield source.count("\n", 0, source.find(ref)) + 1, ref, target
        elif ext == ".rs":
            for line, ref in syntax.rust_paths(source):
                yield line, ref, self.rust_target(path, ref)
        elif ext in SCRIPTS:
            for line, ref in syntax.scripts(source):
                target = ref if ref in self.owners else local(path, ref)
                yield line, ref, self.owners.get(target, "?")
        else:
            for line, ref in syntax.web(source, ext):
                yield line, ref, self.web_target(path, ref, ext)


def load_policy(root: Path) -> Policy:
    config = yaml.load((root / "harness/architecture.yaml").read_text(encoding="utf-8"), Loader=RuleLoader)
    return Policy(config, inventory(root), root)


def violations(root: Path, policy: Policy) -> list[str]:
    errors = []
    for path in sorted(policy.sources, key=lambda p: (not p.endswith("Cargo.toml"), p)):
        owner = policy.owners[path]
        try:
            for line, ref, target in policy.refs(root, path):
                if target is not None and not policy.graph.permits(owner, target):
                    reason = ("无法解析项目内目标节点" if target == "?" else
                              f"{policy.graph.describe(owner)} 无权依赖 {policy.graph.describe(target)}")
                    errors.append(f"{path}:{line} [{owner} -> {target}] {ref} {reason}")
        except (ValueError, ImportError, SyntaxError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
    return errors


def check(root: Path) -> tuple[int, list[str]]:
    policy = load_policy(root)
    return len(policy.sources), violations(root, policy)


def main() -> int:
    try:
        policy = load_policy(ROOT)
        graph = policy.graph
        for scope, layer in graph.walk():
            print(f"[{scope or '项目'}] {len(layer.owners)} 个文件唯一归属，"
                  f"{len(layer.nodes)} 个节点，其中 {len(layer.allowed)} 个有直属文件，"
                  f"{sum(map(len, layer.allowed.values()))} 条允许的有向边")
        errors = violations(ROOT, policy)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError, subprocess.SubprocessError) as exc:
        print(f"架构检查无法完成：{exc}", file=sys.stderr)
        return 2
    for error in errors:
        print(error)
    print(f"节点依赖：{len(errors)} 处违规")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
