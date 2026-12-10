"""Build GitHub Pages and a self-contained HTML download. No network or packages."""
import argparse
import base64
import hashlib
import html
import json
from pathlib import Path
import re
import shutil

ROOT = Path(__file__).resolve().parent
SCRIPTS = ('vendor/pdf-lib.min.js', 'paginate.js', 'app.js')
ASSETS = ('index.html', 'style.css', *SCRIPTS, 'vendor/LICENSE-pdf-lib.md', 'vendor/NOTICES.txt')


def digest(data):
    return hashlib.sha256(data).digest()


def policy_hash(text):
    return "'sha256-" + base64.b64encode(digest(text.encode())).decode() + "'"


def build(out):
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit('Choose an empty output directory.')
    scripts = []
    for name in ASSETS:
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, path)
    page = (out / 'index.html').read_text()
    hashes = []
    def inline_script(match):
        name = match[1].removeprefix('./')
        if name not in SCRIPTS:
            raise ValueError('Unexpected script: ' + name)
        source = (out / name).read_text()
        source = re.sub(r'^//# sourceMappingURL=.*$', '', source, flags=re.M)
        source = re.sub(r'</script', r'<\\/script', source, flags=re.I)
        hashes.append(policy_hash(source))
        scripts.append('<script>' + source + '</script>')
        return ''
    page = re.sub(r'<script\b[^>]*\bsrc="([^"]+)"[^>]*>\s*</script>', inline_script, page, flags=re.I)
    if len(hashes) != len(SCRIPTS):
        raise ValueError('Expected three inlined scripts')
    page = page.replace('</body>', '\n'.join(scripts) + '\n</body>')
    css = (out / 'style.css').read_text()
    page, count = re.subn(r'<link\b[^>]*href="(?:\./)?style\.css"[^>]*>', lambda _: '<style>' + css + '</style>', page)
    if count != 1:
        raise ValueError('Stylesheet not found')
    page = page.replace("script-src 'self'", 'script-src ' + ' '.join(hashes)).replace("style-src 'self'", 'style-src ' + policy_hash(css))
    page = re.sub(r'<a\b[^>]*href="(?:\./)?NotePress\.html"[^>]*>.*?</a>', 'Standalone copy', page, flags=re.S)
    for name, anchor in [('vendor/LICENSE-pdf-lib.md', 'pdf-lib-license'), ('vendor/NOTICES.txt', 'component-notices')]:
        page = page.replace('href="' + name + '"', 'href="#' + anchor + '"').replace('href="./' + name + '"', 'href="#' + anchor + '"')
        text = html.escape((out / name).read_text())
        page = page.replace('</body>', f'<details id="{anchor}"><summary>{anchor}</summary><pre>{text}</pre></details>\n</body>')
    (out / 'NotePress.html').write_text(page)
    (out / '.nojekyll').touch()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    build(parser.parse_args().directory)
