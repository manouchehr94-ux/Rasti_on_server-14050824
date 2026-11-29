"""Validate the fast CI lane's Markdown and scan the exact committed tree."""
from html import unescape
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import posixpath
import re
from urllib.parse import unquote, urlsplit

FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$")
SETEXT = re.compile(r"^ {0,3}(?:=+|-+)\s*$")
DESTINATION = r"<([^<>\n]+)>|([^\s<>()]+)"
INLINE_LINK = re.compile(r"(?<!\\)\[(?:[^\[\]\n]|\\.)*\]\(\s*(?:" + DESTINATION +
                         r")(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?\s*\)")
INLINE_START = re.compile(r"(?<!\\)\[(?:[^\[\]\n]|\\.)*\]\(")
DEFINITION = re.compile(r"^ {0,3}\[[^\]\n]+\]:\s*(?:" + DESTINATION +
                        r")(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?\s*$")
DEFINITION_START = re.compile(r"^ {0,3}\[[^\]\n]+\]:")
CODE_SPAN = re.compile(r"(`+)(?:(?!\1).)+\1")
HTML_LINK = re.compile(r"<[a-z][^>]*\b(?:href|src)\s*=", re.IGNORECASE)
HTML_DESTINATION = re.compile(r'''<[a-z][^>]*?\s(?:href|src)\s*=\s*(?:"([^"]+)"|'([^']+)')''', re.I)
HTML_ANCHOR = re.compile(r'''<a\b[^>]*?\s(?:id|name)\s*=\s*(?:"([^"]+)"|'([^']+)')''', re.I)
PERCENT = re.compile(r"%(?![\da-fA-F]{2})")
SECRET_LINK = re.compile(r"https://hc-ping\.com/[a-f0-9-]{32,}|https?://[^\s/:]+:[^\s/@]+@", re.I)
MAX_DOCUMENT_BYTES = 512_000


def text_lines(document):
    """Ignore literal examples in fenced code, while checking fence balance."""
    fence = None
    result = []
    for number, line in enumerate(document.splitlines(), 1):
        marker = FENCE.match(line)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        result.append((number, line))
    return result, fence is None


def links(lines, *, strict):
    for number, line in lines:
        line = CODE_SPAN.sub("", line)
        if definition := DEFINITION.match(line):
            yield number, definition[1] or definition[2]
            continue
        matches = list(INLINE_LINK.finditer(line))
        for match in matches:
            yield number, match[1] or match[2]
        if not strict:
            for match in HTML_DESTINATION.finditer(line):
                yield number, unescape(match[1] or match[2])
        if strict and (DEFINITION_START.match(line) or HTML_LINK.search(line) or
                       set(m.start() for m in INLINE_START.finditer(line)) != {m.start() for m in matches}):
            yield number, None


def local_target(source, value):
    if PERCENT.search(value):
        raise ValueError
    parsed = urlsplit(value)
    if parsed.scheme in {"http", "https", "mailto"} or value.startswith("//"):
        return None
    if parsed.scheme or parsed.netloc:
        raise ValueError
    path = unquote(parsed.path, errors="strict")
    fragment = unquote(parsed.fragment, errors="strict")
    if "\\" in path or any(ord(char) < 32 for char in path + fragment):
        raise ValueError
    if path.startswith("/"):
        path = path[1:]
    elif path:
        path = posixpath.join(posixpath.dirname(source), path)
    else:
        path = source
    path = posixpath.normpath(path)
    if path == ".." or path.startswith("../"):
        raise ValueError
    return path, fragment


def anchors(document):
    lines, _ = text_lines(document)
    result = set()
    counts = {}
    for i, (number, line) in enumerate(lines):
        for explicit in HTML_ANCHOR.finditer(CODE_SPAN.sub("", line)):
            result.add(unescape(explicit[1] or explicit[2]))
        if heading := HEADING.match(line):
            title = heading[1]
        elif i + 1 < len(lines) and lines[i + 1][0] == number + 1 and SETEXT.match(lines[i + 1][1]):
            title = line
        else:
            continue
        title = INLINE_LINK.sub(lambda match: match[0].split("](", 1)[0][1:], title.lower())
        title = re.sub(r"[^\w\s-]", "", title, flags=re.UNICODE).strip().replace(" ", "-")
        if title:
            count = counts.get(title, 0)
            result.add(title if count == 0 else f"{title}-{count}")
            counts[title] = count + 1
    return result


def tree_at(revision, git):
    tree = {".": b"040000"}
    for item in filter(None, git("ls-tree", "-r", "-t", "-z", revision).split(b"\0")):
        entry, path = item.split(b"\t", 1)
        tree[path.decode("utf-8", errors="replace")] = entry.split(b" ", 1)[0]
    return tree


def verify_markdown(base, revision, changes, git):
    tree = tree_at(revision, git)
    changed = {change.path for change in changes if change.status != "D"}
    deleted = {change.path for change in changes if change.status == "D"}
    modified = {change.path for change in changes if change.status == "M"}
    documents = {}
    problems = []

    def read_document(path, *, strict):
        if path not in documents:
            data = git("show", f"{revision}:{path}")
            if strict and len(data) > MAX_DOCUMENT_BYTES:
                raise ValueError
            text = data.decode("utf-8", errors="strict" if strict else "replace")
            if strict and (text.startswith("\ufeff") or any(ord(c) < 32 and c not in "\n\r\t" for c in text)):
                raise ValueError
            documents[path] = text
        return documents[path]

    # Strictly read every changed document, even when another file refers to
    # it first and would otherwise request a relaxed anchor check.
    for path in sorted(changed):
        try:
            read_document(path, strict=True)
        except ValueError:
            problems.append(f"{path}: invalid UTF-8, control character, or oversized Markdown")

    current_anchors = {path: anchors(document) for path, document in documents.items()}
    for path in sorted(changed):
        if path not in documents:
            continue
        lines, closed = text_lines(documents[path])
        if not current_anchors[path] or not closed:
            problems.append(f"{path}: missing heading or unclosed code fence")
        for number, destination in links(lines, strict=True):
            try:
                if destination is None:
                    raise ValueError
                if (target := local_target(path, destination)) is None:
                    continue
                target_path, fragment = target
                if tree.get(target_path) not in {b"100644", b"100755", b"040000"}:
                    raise ValueError
                if fragment and target_path.lower().endswith(".md"):
                    if target_path not in current_anchors:
                        current_anchors[target_path] = anchors(read_document(target_path, strict=target_path in changed))
                    if fragment not in current_anchors[target_path]:
                        raise ValueError
            except ValueError:
                problems.append(f"{path}:{number}: invalid or broken local Markdown link")

    removed_anchors = {}
    for path in sorted(modified & documents.keys()):
        previous = git("show", f"{base}:{path}").decode("utf-8", errors="replace")
        removed = anchors(previous) - current_anchors[path]
        if removed:
            removed_anchors[path] = removed

    if deleted or removed_anchors:
        # Existing broken links do not block an unrelated change. Check only
        # links to a file or heading anchor that existed in the base tree.
        for path, mode in tree.items():
            if path in changed or not path.lower().endswith(".md") or mode not in {b"100644", b"100755"}:
                continue
            lines, _ = text_lines(read_document(path, strict=False))
            for number, destination in links(lines, strict=False):
                try:
                    target = local_target(path, destination)
                except ValueError:
                    continue
                if target is None:
                    continue
                target_path, fragment = target
                # Avoid printing arbitrary source paths or fragments.
                if target_path in deleted:
                    problems.append(f"{target_path}: deleted documentation still has an inbound link (line {number})")
                elif fragment in removed_anchors.get(target_path, ()):
                    problems.append(f"{target_path}: removed anchor still has an inbound link (line {number})")
    return documents, problems


def check(base, revision, changes, git):
    documents, problems = verify_markdown(base, revision, changes, git)
    tool_dir = Path(__file__).parent
    spec = spec_from_file_location("trusted_secret_scan", tool_dir / "secret_scan.py")
    scanner = module_from_spec(spec)
    spec.loader.exec_module(scanner)
    allow = {
        line.strip() for line in (tool_dir / "secret_scan_allow.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    _, findings = scanner.scan_rev(".", revision)
    for path, line, rule in findings:
        if f"{path}:{rule}" not in allow:
            # A filename elsewhere in the tree may itself be sensitive.
            problems.append(f"committed tree: possible secret at line {line} ({rule})")
    for change in changes:
        if change.path not in documents:
            continue
        # The existing scanner treats .md like fixtures for generic rules.
        # Apply those rules as well to changed Markdown and to long lines.
        for number, line in enumerate(documents[change.path].splitlines(), 1):
            if (len(line) > 4000 or SECRET_LINK.search(line) or
                    scanner.scan_text("document_policy_input.txt", line)):
                problems.append(f"{change.path}:{number}: possible secret or oversized line")
    return problems
