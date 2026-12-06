"""Offline evaluation preparation. Does not run or grade model responses."""

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent


def slug(heading):
    text = re.sub(r'[*`\[\]]', '', heading.strip().lower())
    return re.sub(r'[^\w\- ]', '', text).replace(' ', '-')


def anchors(path):
    return {slug(m) for m in re.findall(r'^#{1,6} (.+)$', path.read_text(encoding='utf-8'), re.M)}


def read_json(name):
    return json.loads((ROOT / 'evals' / name).read_text(encoding='utf-8'))


def check():
    errors = []
    entry = (ROOT / 'SKILL.md').read_text(encoding='utf-8').replace('\r\n', '\n')
    # This package intentionally uses two plain scalar metadata fields.
    # This is a package check, not a general YAML or skill-format validator.
    block = re.match(r'\A---\n(.*?)\n---\n', entry, re.S)
    meta = dict(re.findall(r'^(\w+): (.+)$', block[1], re.M)) if block else {}
    name, desc = meta.get('name', ''), meta.get('description', '')
    if not re.fullmatch(r'[a-z0-9-]{1,64}', name) or not desc or len(desc) > 1024:
        errors.append('Expected a valid name and a description of at most 1024 characters')
    links = 0
    for path in sorted(p for p in ROOT.rglob('*.md') if '.git' not in p.relative_to(ROOT).parts):
        content = path.read_text(encoding='utf-8')
        if '\ufffd' in content:
            errors.append(f'{path.relative_to(ROOT)}: replacement character')
        if re.search(r'\[TODO:|<用途名>|<業務領域名>', content):
            errors.append(f'{path.relative_to(ROOT)}: unfinished scaffold')
        in_evals = 'evals' in path.relative_to(ROOT).parts
        for target in re.findall(r'\]\(([^)]+)\)', content):
            parsed = urlsplit(target)
            if parsed.scheme:
                continue
            links += 1
            resolved = (path.parent / unquote(parsed.path)).resolve() if parsed.path else path
            if not resolved.is_relative_to(ROOT) or not resolved.is_file():
                errors.append(f'{path.relative_to(ROOT)}: missing or external file {target}')
                continue
            if not in_evals and 'evals' in resolved.relative_to(ROOT).parts:
                errors.append(f'{path.relative_to(ROOT)}: skill file links into evals {target}')
            if parsed.fragment and resolved.suffix == '.md' and unquote(parsed.fragment) not in anchors(resolved):
                errors.append(f'{path.relative_to(ROOT)}: missing heading #{unquote(parsed.fragment)}')
    cases = read_json('inputs.json')
    criteria = read_json('criteria.json')
    ids = []
    allowed_caps = {'pptx_write', 'docx_write', 'pdf_export', 'text_extract',
                    'render_disabled', 'render', 'image_inspect'}
    if not isinstance(cases, list) or not isinstance(criteria, dict):
        raise ValueError('Expected case list and criteria mapping')
    for case in cases:
        cid = case.get('id', '')
        ids.append(cid)
        if not re.fullmatch(r'T[1-9]\d*', cid):
            errors.append(f'Invalid case ID: {cid}')
        if set(case) != {'id', 'title', 'suite', 'capabilities', 'turns'}:
            errors.append(f'{cid}: unexpected or missing input fields')
        if not isinstance(case.get('title'), str) or not case['title'].strip():
            errors.append(f'{cid}: title missing')
        if case.get('suite') not in {'regression', 'transfer'}:
            errors.append(f'{cid}: invalid suite')
        caps = case.get('capabilities', [])
        if not isinstance(caps, list) or any(c not in allowed_caps for c in caps):
            errors.append(f'{cid}: invalid capabilities')
        if 'render' in caps and 'render_disabled' in caps:
            errors.append(f'{cid}: contradictory capabilities')
        turns = case.get('turns', [])
        if not isinstance(turns, list) or not turns:
            errors.append(f'{cid}: no turns')
            continue
        for i, turn in enumerate(turns):
            if set(turn) != {'send', 'text'} or turn.get('send') != ('initial' if i == 0 else 'after_response'):
                errors.append(f'{cid}: invalid turn {i + 1}')
            if not isinstance(turn.get('text'), str) or not turn['text'].strip():
                errors.append(f'{cid}: empty turn {i + 1}')
        rule = criteria.get(cid, {})
        required = rule.get('required', [])
        if set(rule) != {'required'} or not isinstance(required, list) or not required:
            errors.append(f'{cid}: required criteria missing')
        elif any(not isinstance(item, str) or not item.strip() for item in required):
            errors.append(f'{cid}: invalid criterion')
    if len(ids) != len(set(ids)):
        errors.append('Duplicate case IDs')
    if set(ids) != set(criteria):
        errors.append('Inputs and criteria IDs differ')
    if errors:
        raise ValueError('\n'.join(errors))
    return {'status': 'pass', 'cases': len(ids), 'local_links': links,
            'scope': 'Package structure and evaluation data only; no behavioral or visual validation'}


def manifest():
    files = []
    for path in sorted(ROOT.rglob('*')):
        rel = path.relative_to(ROOT)
        if not path.is_file() or path.suffix not in {'.md', '.json', '.py'} or {'__pycache__', '.git'} & set(rel.parts):
            continue
        # Hash LF-normalized bytes so the same content matches across checkouts.
        data = path.read_bytes().replace(b'\r\n', b'\n')
        files.append({'path': path.relative_to(ROOT).as_posix(),
                      'sha256': hashlib.sha256(data).hexdigest(),
                      'bytes': len(data), 'characters': len(data.decode('utf-8')),
                      'role': 'evaluation' if 'evals' in path.relative_to(ROOT).parts else 'skill'})
    return files


def export(dest):
    dest = Path(dest).resolve()
    if dest.is_relative_to(ROOT) or (dest.exists() and any(dest.iterdir())):
        raise ValueError('Destination must be an empty directory outside the skill')
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / 'SKILL.md', dest / 'SKILL.md')
    shutil.copytree(ROOT / 'references', dest / 'references')
    return {'exported_to': str(dest), 'excluded': ['evals']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('check')
    sub.add_parser('manifest')
    packet = sub.add_parser('packet')
    packet.add_argument('case_id')
    packet.add_argument('--turn', type=int, default=1)
    exp = sub.add_parser('export', help='copy the skill without evals for a generation run')
    exp.add_argument('dest')
    args = parser.parse_args()
    if args.command == 'check':
        print(json.dumps(check(), ensure_ascii=False, indent=2))
    elif args.command == 'manifest':
        print(json.dumps(manifest(), ensure_ascii=False, indent=2))
    elif args.command == 'export':
        print(json.dumps(export(args.dest), ensure_ascii=False, indent=2))
    else:
        # Never load criteria into the packet-export path.
        found = next((c for c in read_json('inputs.json') if c['id'] == args.case_id.upper()), None)
        if found is None or not 1 <= args.turn <= len(found['turns']):
            parser.error('Unknown case or turn')
        print(found['turns'][args.turn - 1]['text'])


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
