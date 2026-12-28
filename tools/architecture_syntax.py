"""Extract literal source references from web and Rust syntax trees."""
from functools import cache
from html.parser import HTMLParser
import re
import tomllib

from tree_sitter import Language, Parser
import tree_sitter_javascript as js
import tree_sitter_typescript as ts
import tree_sitter_rust as rust


@cache
def parser(ext):
    grammar = {".ts": ts.language_typescript, ".tsx": ts.language_tsx,
               ".rs": rust.language}.get(ext, js.language)
    return Parser(Language(grammar()))


def nodes(source, ext):
    root = parser(ext).parse(source.encode()).root_node
    stack = [root]
    while stack:
        node = stack.pop()
        if node.is_error or node.is_missing:
            raise ValueError(f"{node.start_point.row + 1} 行语法错误 {node.type}")
        yield node
        stack.extend(reversed(node.named_children))


def value(node):
    return node.text.decode() if node else ""


def javascript(source, ext):
    for node in nodes(source, ext):
        if node.type in ("import_statement", "export_statement", "import_require_clause"):
            literal = node.child_by_field_name("source")
        elif node.type == "call_expression" and value(node.child_by_field_name("function")) in (
            "import", "require", "require.resolve"
        ):
            literal = node.child_by_field_name("arguments").named_child(0)
        else:
            continue
        if literal and literal.type in ("string", "template_string") and "${" not in value(literal):
            yield literal.start_point.row + 1, value(literal)[1:-1]


def css(source):
    for match in re.finditer(r"""/\*.*?\*/|@import\s*(?:url\(\s*)?['"]?([^'")\s;]+)""", source, re.S):
        if match[1]:
            yield source.count("\n", 0, match.start()) + 1, match[1]


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []
        self.inline = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            ref = attrs.get("src")
            if not ref and attrs.get("type", "") in ("", "module", "text/javascript", "application/javascript"):
                self.inline = "script"
        elif tag == "link" and attrs.get("rel") in ("stylesheet", "modulepreload"):
            ref = attrs.get("href")
        else:
            if tag == "style":
                self.inline = "style"
            return
        if ref:
            self.refs.append((self.getpos()[0], ref))

    def handle_data(self, data):
        if self.inline:
            refs = css(data) if self.inline == "style" else javascript(data, ".js")
            self.refs.extend((self.getpos()[0] + line - 1, ref) for line, ref in refs)

    def handle_endtag(self, tag):
        if tag == self.inline:
            self.inline = None


def web(source, ext):
    if ext == ".html":
        page = Page()
        page.feed(source)
        page.close()
        yield from page.refs
    elif ext == ".css":
        yield from css(source)
    elif ext == ".mdx":
        for match in re.finditer(r"^(?:import|export) .*?['\"]([^'\"]+)['\"];?\s*$", source, re.M):
            yield source.count("\n", 0, match.start()) + 1, match[1]
    else:
        yield from javascript(source, ext)


def cargo(source):
    def tables(data):
        for key, item in data.items():
            if not isinstance(item, dict):
                continue
            if key in ("dependencies", "build-dependencies", "dev-dependencies"):
                for alias, spec in item.items():
                    if isinstance(spec, dict) and "path" in spec:
                        yield alias.replace("-", "_"), spec["path"]
            else:
                yield from tables(item)
    yield from tables(tomllib.loads(source))


def use_paths(node, prefix=""):
    if node.type == "scoped_use_list":
        path = value(node.child_by_field_name("path"))
        yield from use_paths(node.child_by_field_name("list"), prefix + path + "::")
    elif node.type == "use_list":
        for child in node.named_children:
            yield from use_paths(child, prefix)
    elif node.type == "use_as_clause":
        yield from use_paths(node.child_by_field_name("path"), prefix)
    elif node.type not in ("line_comment", "block_comment"):
        yield node.start_point.row + 1, (prefix + value(node)).lstrip(":")


def rust_paths(source):
    # Keep all cfg branches, including attributes inside destructuring patterns.
    source = re.sub(r"(?m)^[ \t]*#\[cfg\(.*?\)\][ \t]*$", "", source)
    for node in nodes(source, ".rs"):
        if node.type == "use_declaration":
            yield from use_paths(node.child_by_field_name("argument"))
        elif node.type in ("scoped_identifier", "scoped_type_identifier"):
            if node.parent.type not in ("scoped_identifier", "scoped_type_identifier",
                                        "scoped_use_list", "use_declaration", "use_list",
                                        "use_as_clause", "use_wildcard"):
                yield node.start_point.row + 1, value(node).lstrip(":")
        elif node.type == "attribute" and value(node.named_child(0)) == "path":
            yield node.start_point.row + 1, value(node.child_by_field_name("value")).strip('"')
        elif node.type == "macro_invocation" and value(node.child_by_field_name("macro")) == "include":
            match = re.search(r'"([^"]+)"', value(node))
            if match:
                yield node.start_point.row + 1, match[1]


def scripts(source):
    """Literal script paths in launchers, including SCRIPT_DIR and batch %~dp0."""
    pattern = r"""(?:^|[\s"'(]|%~dp0|\$SCRIPT_DIR/)((?:[\w.-]+/)*[\w.-]+\.(?:py|bat|sh|command|ps1))\b"""
    for line, text in enumerate(source.splitlines(), 1):
        if text.lstrip().lower().startswith(("#", "rem ", "echo ", "write-host ", "::")):
            continue
        for match in re.finditer(pattern, text.replace("\\", "/"), re.I):
            yield line, match[1]
