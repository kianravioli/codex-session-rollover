"""Preview by default. Copy reviewed files and add only the five rollover hooks."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
EVENTS = ('SessionStart', 'PreToolUse', 'PostToolUse', 'PreCompact', 'Stop')


def install(home, apply=False):
    target = home / 'skills/codex-session-rollover'
    path = home / 'hooks.json'
    original = path.read_bytes() if path.exists() else None
    config = json.loads(original) if original is not None else {}
    hooks = config.setdefault('hooks', {})
    command = shlex.join([sys.executable, str(target / 'rollover.py'), 'hook'])
    if target.exists() or 'rollover.py' in json.dumps(hooks):
        raise SystemExit('Existing rollover installation detected. Review it before making changes.')
    for event in EVENTS:
        hooks.setdefault(event, []).append({'hooks': [
            dict(type='command', command=command, timeout=25, statusMessage='Checking safe session rollover')]})
    print('Install into', target)
    print('Append to', path, 'for', ', '.join(EVENTS))
    print(command)
    if not apply:
        print('Preview only. Review the code before running with --apply.')
        return
    target.mkdir(parents=True, mode=0o700)
    for name in ('SKILL.md', 'rollover.py', 'desktop_chat.py'):
        shutil.copyfile(ROOT / name, target / name)
    if original is not None:
        backup = home / 'hooks.before-session-rollover.json'
        with backup.open('xb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(original)
        print('Backup:', backup)
    with tempfile.NamedTemporaryFile(dir=home, mode='w', delete=False) as tmp:
        json.dump(config, tmp, indent=2)
        tmp.write('\n')
    if (path.read_bytes() if path.exists() else None) != original:
        Path(tmp.name).unlink()
        raise SystemExit('Hooks changed during setup. No hooks were overwritten.')
    os.replace(tmp.name, path)
    print('Review and trust the five commands in /hooks before use.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    install(Path.home() / '.codex', args.apply)
