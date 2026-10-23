"""Parse changed browser scripts without executing the game or its adapter."""
from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.units, self.current = [], None

    def handle_starttag(self, tag, attrs):
        if tag != 'script':
            return
        attrs = dict(attrs)
        kind = (attrs.get('type') or '').strip().lower()
        if 'src' not in attrs and kind in {'', 'module', 'text/javascript', 'application/javascript',
                                           'text/ecmascript', 'application/ecmascript'}:
            self.current = [kind == 'module', '']

    def handle_data(self, data):
        if self.current is not None:
            self.current[1] += data

    def handle_endtag(self, tag):
        if tag == 'script' and self.current is not None:
            self.units.append(tuple(self.current))
            self.current = None


def _units(path):
    text = path.read_text(encoding='utf-8-sig')
    if path.suffix.lower() != '.html':
        # .js can be imported as a module; its original browser binding is reviewed separately.
        return [(True, text)]
    parser = _Scripts()
    parser.feed(text)
    return parser.units


def _parse(node, unit):
    module, source = unit
    args = ['--check', '--input-type=module'] if module else ['-e',
        "const {Script}=require('node:vm');let s='';process.stdin.setEncoding('utf8');"
        "process.stdin.on('data',c=>s+=c);process.stdin.on('end',()=>{"
        "try{new Script(s);}catch(e){process.stderr.write(String(e));process.exitCode=1;}});"]
    result = subprocess.run([node, *args], input=source, text=True, capture_output=True, timeout=10)
    if not result.returncode:
        return None
    lines = result.stderr.splitlines()
    error = next((line for line in lines if line.startswith('SyntaxError:')), None)
    return '\n'.join(dict.fromkeys([lines[0], error])) if error else result.stderr[-2000:]


def check_inserted_javascript(original_root, game_root, paths):
    """Only attribute syntax failures newly introduced into previously parseable files."""
    node = shutil.which('node')
    if not node:
        return {'status': 'not_checked', 'reason': 'node unavailable', 'files': []}
    records = []
    for name in dict.fromkeys(paths):
        before, after = _units(Path(original_root) / name), _units(Path(game_root) / name)
        baseline_errors = [error for unit in before if (error := _parse(node, unit))]
        if baseline_errors:
            records.append({'path': name, 'status': 'original_not_parseable', 'errors': baseline_errors})
            continue  # Do not blame the adapter for pre-existing game/parser incompatibility.
        for index, unit in enumerate(after):
            if error := _parse(node, unit):
                raise ValueError(f'generated adapter JavaScript syntax error in {name}, script {index + 1}; '
                                 f'original parsed successfully: {error}')
        records.append({'path': name, 'status': 'parsed', 'script_count': len(after)})
    return {'status': 'checked', 'files': records}
