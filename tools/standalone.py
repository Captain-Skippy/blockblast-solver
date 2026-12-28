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
    mime = {'.png': 'image/png', '.webp': 'image/webp', '.svg': 'image/svg+xml', '.woff2': 'font/woff2'}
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


def inline_assets(page):
    return re.sub(r'"\./((?:media/(?:days/)?|fonts/)?[\w.-]+\.(?:png|webp|svg|woff2))"', asset, page)


def evidence(css):
    """Keep the two apps' IDs, globals and event handlers in separate documents."""
    page = (SITE / 'check.html').read_text()
    for name, source in [('styles', css), ('check', (SITE / 'check.css').read_text())]:
        page = re.sub(r'<link rel="stylesheet" href="\./' + name + r'\.css[^"]*">',
                      lambda _: f'<style>{source}</style>', page)
    page = inline_assets(page)
    code = (SITE / 'check.js').read_text()
    data = encode(SITE / 'data/check.bin')
    page = page.replace('</body>', f'<script id="checkLog" type="application/octet-stream">{data}</script></body>')
    page = re.sub(r'href="\./check\.html"', 'target="_parent" href="#verify"', page)
    page = page.replace('href="./data/check.bin"', f'href="data:application/octet-stream;base64,{data}"')
    page = page.replace('href="./check.js"', 'download="check.js" href="data:text/javascript;base64,' +
                        encode(SITE / 'check.js') + '"')
    page = page.replace('href="./#', 'target="_parent" href="#')
    return re.sub(r'<script type="module" src="\./check\.js[^"]*"></script>',
                  lambda _: f'<script type="module">{code}</script>', page)


def journey(page, css):
    days = json.loads((SITE / 'data/days.json').read_text())
    images = {}
    for capture in days:
        day = capture['day']
        if not re.fullmatch(r'[0-9]{4}', day):
            raise ValueError('Invalid day')
        images[day] = 'data:image/png;base64,' + encode(SITE / f'media/days/{day}.png')
    archive = json.dumps(dict(images=images, days=days))
    page = page.replace('href="./check.html"', 'href="#verify"')
    embed = html.escape(evidence(css))
    frame = (f'<iframe id="verify" title="Check the moves" srcdoc="{embed}"></iframe>'
             '<style>#verify{display:none}#verify:target{position:fixed;inset:0;display:block;'
             'border:none;width:100%;height:100%;z-index:500}body:has(#verify:target){overflow:hidden}</style>')
    page = page.replace('<body>', '<body>' + frame)
    js = (SITE / 'journey.js').read_text()
    return re.sub(r'<script src="\./journey\.js[^"]*"></script>',
                  lambda _: f'<script>window.phoneArchive={archive};\n{js}</script>', page)


def build():
    page = (SITE / 'index.html').read_text()
    page = re.sub(r'<script id="publicRelay">.*?</script>', '', page, flags=re.S)
    page = re.sub(r'  <meta property="og:image.*?\n', '', page)
    css = (SITE / 'styles.css').read_text()
    page = re.sub(r'<link rel="stylesheet" href="\./styles\.css(?:\?v=\d+)?">', lambda _: f'<style>{css}</style>', page)
    page = journey(inline_assets(page), css)
    code = (SITE / 'app.js').read_text()
    code = re.sub(r"^import (\{.*?\}) from '\./([\w.-]+)(?:\?v=\d+)?';$", inline_module, code, flags=re.M)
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
