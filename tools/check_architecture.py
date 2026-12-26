"""Check static Python imports against the repository's architecture rules."""
from __future__ import annotations

import ast
from importlib.util import resolve_name
from pathlib import Path
import sys
import tokenize

import yaml


ROOT = Path(__file__).resolve().parents[1]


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


def matches(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def check(root: Path) -> tuple[int, list[str]]:
    config = yaml.safe_load((root / "harness/architecture.yaml").read_text(encoding="utf-8"))
    if config["version"] != 1 or not config["rules"]:
        raise ValueError("需要 version: 1 和非空 rules")
    plugin_root = Path(config["plugin_root"])
    namespace = ".".join(plugin_root.parts)
    plugins = {p.parent.name for p in (root / plugin_root).glob("*/plugin.yaml")}
    if not plugins:
        raise ValueError(f"{plugin_root} 下未找到插件清单")

    # Collect applicable rules first so overlapping roots are parsed only once.
    files = {}
    ids = set()
    for rule in config["rules"]:
        if rule["id"] in ids or not isinstance(rule["forbid"], list) or not rule["forbid"]:
            raise ValueError(f"规则重复或 forbid 无效：{rule['id']}")
        ids.add(rule["id"])
        for prefix in rule["forbid"]:
            if prefix != "$plugins" and not all(part.isidentifier() for part in prefix.split(".")):
                raise ValueError(f"无效模块名：{prefix}")
        paths = list((root / rule["source"]).rglob("*.py"))
        if not paths:
            raise ValueError(f"规则未匹配 Python 文件：{rule['id']}")
        for path in paths:
            files.setdefault(path.relative_to(root), []).append(rule)

    errors = []
    for path, rules in sorted(files.items()):
        owner = path.relative_to(plugin_root).parts[0] if path.is_relative_to(plugin_root) else None
        for line, name in imports(root / path, ".".join(path.parent.parts)):
            target = name.removeprefix(namespace + ".").split(".")[0]
            foreign = (matches(name, namespace) or target in plugins) and target != owner
            for rule in rules:
                if any(foreign if p == "$plugins" else matches(name, p) for p in rule["forbid"]):
                    errors.append(f"{path.as_posix()}:{line} [{rule['id']}] {name} — {rule['reason']}")
    return len(files), errors


def main() -> int:
    try:
        count, errors = check(ROOT)
    except (OSError, SyntaxError, ImportError, KeyError, ValueError, yaml.YAMLError) as exc:
        print(f"架构检查无法完成：{exc}", file=sys.stderr)
        return 2
    for error in errors:
        print(error)
    print(f"架构检查：{count} 个 Python 文件，{len(errors)} 处违规")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
