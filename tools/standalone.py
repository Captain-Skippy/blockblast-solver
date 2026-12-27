"""Package the site, solver and data in a single HTML file. No server needed."""
import argparse
import base64
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / 'docs'
# Do not bundle scratch exports or raw logs added to the data directory.
PUBLIC_DATA = ('game50.json', 'games.json', 'live.json', 'moments.json', 'pieces.json', 'replay.json')
WEIGHTS = ('friendly.f32.gz', 'hard.f32.gz')


def encode(path):
    return base64.b64encode(path.read_bytes()).decode('ascii')


def asset(match):
    path = SITE / match[1]
    mime = {'.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2'}
    return f'"data:{mime[path.suffix]};base64,{encode(path)}"'


def loader(paths):
    files = {'./' + p.relative_to(SITE).as_posix(): encode(p) for p in sorted(paths)}
    return 'const assets = ' + json.dumps(files) + ';' + """
function bytes(data) { return Uint8Array.from(atob(data), c => c.charCodeAt(0)); }
async function fetch(name) {
  if (!Object.hasOwn(assets, name)) throw new Error('Missing embedded file: ' + name);
  return new Response(bytes(assets[name]));
}
"""


def worker():
    wasm = SITE / 'wasm/blockblast.wasm'
    module = (SITE / 'wasm/blockblast.mjs').read_text()
    code = (SITE / 'solver-worker.js').read_text()
    return (loader(SITE / 'data' / f for f in ('pieces.json', *WEIGHTS))
            + module.replace('export default Module;', '').replace('import.meta.url', 'self.location.href') + '\n'
            + 'const createModule = () => Module({locateFile: name => name, '
            + f'wasmBinary: bytes("{encode(wasm)}")' + '});\n'
            + re.sub(r'^import .*?;$', '', code, flags=re.M))


def inline_module(match):
    names, file = match.groups()
    code = (SITE / file).read_text()
    code = re.sub('^export ', '', code, flags=re.M)
    return f'const {names} = (() => {{\n{code}\nreturn {names};\n}})();'


def build():
    page = (SITE / 'index.html').read_text()
    page = re.sub(r'  <meta property="og:image.*?\n', '', page)
    css = (SITE / 'styles.css').read_text()
    page = re.sub(r'<link rel="stylesheet" href="\./styles\.css(?:\?v=\d+)?">', lambda _: f'<style>{css}</style>', page)
    page = re.sub(r'"\./((?:media/|fonts/)?[\w.-]+\.(?:png|svg|woff2))"', asset, page)
    code = (SITE / 'app.js').read_text()
    code = re.sub(r"^import (\{.*?\}) from '\./([\w.-]+)';$", inline_module, code, flags=re.M)
    code = code.replace("new Worker('./solver-worker.js', { type: 'module' })",
                        "new Worker(URL.createObjectURL(new Blob([workerSource], "
                        "{type:'text/javascript'})))")
    script = (loader(SITE / 'data' / f for f in PUBLIC_DATA)
              + 'const workerSource = ' + json.dumps(worker()) + ';\n' + code)
    script = script.replace('</script', r'<\/script')
    page = re.sub(r'<script type="module" src="\./app\.js(?:\?v=\d+)?"></script>',
                  lambda _: f'<script type="module">{script}</script>', page)
    licenses = [ROOT / 'LICENSE', *sorted(SITE.glob('fonts/OFL-*.txt'))]
    notices = '\n'.join(html.escape(p.read_text()) for p in licenses)
    return page.replace('</body>', f'<template id="licenses">{notices}</template></body>')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.write_text(build(), encoding='utf-8')
