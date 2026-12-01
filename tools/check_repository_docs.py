"""Check tracked Markdown file links and JSON syntax offline (not evidence semantics)."""
import json
from pathlib import Path
import posixpath
import re
import subprocess
from urllib.parse import unquote, urlsplit


def reject_constant(value):
    raise ValueError('non-JSON numeric constant')


def destinations(text):
    """Repository convention: inline links and reference definitions, outside code."""
    fence = None
    for line in text.splitlines():
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})', line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif (token[0] == fence[0] and len(token) >= len(fence)
                  and not line[marker.end():].strip()):
                fence = None
            continue
        if fence is not None or line.startswith(('    ', '\t')):
            continue
        line = re.sub(r'(`+).*?\1', '', line)
        for match in re.finditer(r'\]\(\s*(<[^>]+>|[^\s)]+)', line):
            yield match[1].strip('<>')
        reference = re.match(r'^\s{0,3}\[[^]]+\]:\s*(<[^>]+>|\S+)', line)
        if reference:
            yield reference[1].strip('<>')


def check(root, tracked):
    errors = []
    tracked = set(tracked)
    for name in sorted(tracked):
        path = root / name
        if name.endswith('.json') and name.startswith('docs/validation/'):
            try:
                json.loads(path.read_text(encoding='utf-8-sig'), parse_constant=reject_constant)
            except (OSError, ValueError):
                errors.append(f'{name}: invalid JSON evidence')
        if not name.endswith('.md'):
            continue
        try:
            content = path.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError):
            errors.append(f'{name}: cannot read Markdown')
            continue
        for target in destinations(content):
            try:
                url = urlsplit(target)
            except ValueError:
                errors.append(f'{name}: malformed link: {target}')
                continue
            # Host-local paths and external URLs are historical references, not portable links.
            if url.scheme or url.netloc or target.startswith('/') or not url.path:
                continue
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(url.path)))
            if resolved == '..' or resolved.startswith('../'):
                errors.append(f'{name}: link leaves repository: {target}')
            elif resolved != '.' and resolved not in tracked and not any(p.startswith(resolved.rstrip('/') + '/') for p in tracked):
                errors.append(f'{name}: missing tracked target: {target}')
    return errors


def main():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(['git', 'ls-files', '-z'], cwd=root, capture_output=True,
                            check=True, timeout=30)
    errors = check(root, result.stdout.decode('utf-8').rstrip('\0').split('\0'))
    for error in errors:
        print(error)
    print(f'Repository docs: {len(errors)} errors; external URLs and anchors not checked')
    return bool(errors)


if __name__ == '__main__':
    raise SystemExit(main())
