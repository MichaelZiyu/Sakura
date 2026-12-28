"""A containment forest of named nodes and a directed graph of allowed dependencies."""
from fnmatch import fnmatchcase
import posixpath
import re


def strings(items):
    return isinstance(items, list) and all(isinstance(x, str) and x for x in items)


def validate_nodes(nodes):
    if not isinstance(nodes, dict) or not nodes:
        raise ValueError("节点定义：nodes 必须是非空映射")
    names = set()
    for key, spec in nodes.items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*", key):
            raise ValueError(f"节点命名：无效标识 {key!r}")
        if (not isinstance(spec, dict) or "name" not in spec
                or spec.keys() - {"name", "files", "children"}
                or not (spec.keys() & {"files", "children"})):
            raise ValueError(f"节点定义：{key} 必须有 name，并声明 files、children 或两者")
        name = spec["name"]
        if (not isinstance(name, str) or not name.isprintable() or name != name.strip()
                or not any(c.isalpha() for c in name) or any(c in name for c in "/\\")
                or re.search(r"\.[a-z0-9]+$", name, re.I)
                or name.casefold() in {key.casefold(), "todo", "tbd", "待定", "未命名"}):
            raise ValueError(f"节点命名：{key} 需要有含义的职责名称，收到 {name!r}")
        if name.casefold() in names:
            raise ValueError(f"节点命名：重复名称 {name}")
        names.add(name.casefold())
        for field in ("files", "children"):
            if field in spec:
                members = spec[field]
                if not members or not strings(members) or len(members) != len(set(members)):
                    raise ValueError(f"节点定义：{key}.{field} 必须是非空且无重复的字符串列表")


def owner_sets(nodes):
    """Collect every file owner in each subtree, including its root if applicable."""
    parents = {}
    for key, spec in nodes.items():
        for child in spec.get("children", []):
            if child not in nodes:
                raise ValueError(f"节点定义：{key} 包含未知节点 {child}")
            if child in parents:
                raise ValueError(f"节点定义：{child} 同时属于 {parents[child]} 和 {key}")
            parents[child] = key

    scopes = {}
    visiting = set()

    def expand(key):
        if key in visiting:
            raise ValueError(f"节点定义：{key} 存在包含环")
        if key not in scopes:
            visiting.add(key)
            spec = nodes[key]
            owners = {key} if "files" in spec else set()
            for child in spec.get("children", []):
                owners.update(expand(child))
            scopes[key] = owners
            visiting.remove(key)
        return scopes[key]

    for key in nodes:
        expand(key)
    return scopes


def assign_files(nodes, sources):
    owners = {}
    for key, spec in nodes.items():
        for pattern in spec.get("files", []):
            if pattern.endswith("/"):
                matched = {p for p in sources if p.startswith(pattern)}
            elif "*" in pattern:
                folder, mask = posixpath.split(pattern)
                matched = {p for p in sources if posixpath.dirname(p) == folder
                           and fnmatchcase(posixpath.basename(p), mask)}
            else:
                matched = sources & {pattern}
            if not matched:
                raise ValueError(f"文件归属：{key} 未匹配源码 {pattern}")
            for path in sorted(matched):
                if path in owners:
                    raise ValueError(f"文件归属：{path} 重复归属 {owners[path]} 和 {key}")
                owners[path] = key
    missing = sources - owners.keys()
    if missing:
        raise ValueError("文件归属：未归属源码 " + ", ".join(sorted(missing)))
    return owners


def compile_edges(edges, scopes):
    """Expand only explicitly declared edges, never paths or containment itself."""
    if not isinstance(edges, dict):
        raise ValueError("节点依赖：edges 必须是映射")
    allowed = {key: set() for key, owners in scopes.items() if key in owners}
    for source, targets in edges.items():
        if source not in scopes or not strings(targets):
            raise ValueError(f"节点依赖：无效来源或目标列表 {source}")
        for target in targets:
            if target not in scopes:
                raise ValueError(f"节点依赖：{source} 引用未知节点 {target}")
            origins, destinations = scopes[source], scopes[target]
            if origins & destinations:
                # Within a subtree the ancestor denotes only its own files.
                # Expanding it fully would also grant access to siblings.
                if source != target and source in allowed and destinations < origins:
                    origins = {source}
                elif source != target and target in allowed and origins < destinations:
                    destinations = {target}
                else:
                    raise ValueError(f"节点依赖：边的两端不能重叠 {source} -> {target}")
            for owner in origins:
                if allowed[owner] & destinations:
                    raise ValueError(f"节点依赖：重复授权 {source} -> {target}")
                allowed[owner].update(destinations)
    return allowed


class ArchitectureGraph:
    def __init__(self, nodes, edges, sources):
        validate_nodes(nodes)
        self.nodes = nodes
        self.scopes = owner_sets(nodes)
        self.owners = assign_files(nodes, sources)
        self.allowed = compile_edges(edges, self.scopes)
        self.subgraphs = {}
        self.incoming = {}
        self.outgoing = {}

    def mount(self, key, child, options):
        """A subgraph may narrow an outer edge to specific internal owners."""
        self.subgraphs[key] = child
        for direction, table in (("incoming", self.incoming), ("outgoing", self.outgoing)):
            if direction not in options:
                continue
            rules = options[direction]
            neighbors = (self.allowed[key] if direction == "outgoing" else
                         {owner for owner, targets in self.allowed.items() if key in targets})
            if not isinstance(rules, dict) or rules.keys() != neighbors:
                raise ValueError(f"{direction} 必须逐项对应上层相邻节点 {sorted(neighbors)}")
            table[key] = {}
            for neighbor, names in rules.items():
                if not strings(names) or not names or not set(names) <= child.scopes.keys():
                    raise ValueError(f"{direction}.{neighbor} 必须列出有效的内部节点")
                # File owners name their own interface. A pure group names its subtree.
                table[key][neighbor] = set().union(*(
                    {name} if name in child.allowed else child.scopes[name] for name in names
                ))

    def owner_path(self, path):
        """Keep the outer node intact, e.g. pet/surface in the file resolver."""
        key = self.owners[path]
        child = self.subgraphs.get(key)
        return key if child is None else key + "/" + child.owner_path(path)

    def walk(self, scope=""):
        yield scope, self
        for key, child in self.subgraphs.items():
            yield from child.walk(f"{scope}/{key}" if scope else key)

    def describe(self, key):
        head, _, rest = key.partition("/")
        if rest:
            return self.subgraphs[head].describe(rest)
        return self.nodes[head]["name"]

    def permits(self, source, target):
        # At the first divergence check the outer edge and both endpoint restrictions.
        left, _, source_inner = source.partition("/")
        right, _, target_inner = target.partition("/")
        if left != right:
            if right not in self.allowed[left]:
                return False
            if left in self.outgoing and source_inner.partition("/")[0] not in self.outgoing[left][right]:
                return False
            if right in self.incoming and target_inner.partition("/")[0] not in self.incoming[right][left]:
                return False
            return True
        if source_inner and target_inner:
            return self.subgraphs[left].permits(source_inner, target_inner)
        return True
