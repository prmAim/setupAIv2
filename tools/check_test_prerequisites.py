"""Fail early on host-suite prerequisites; no installs, network or credentials."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main():
    failures = []
    if sys.version_info < (3, 13):
        failures.append('Python 3.13+ required for the host suite')
    git = shutil.which('git')
    if not git:
        failures.append('Git required for repository fixture tests')
    else:
        try:
            subprocess.run([git, '--version'], check=True, capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            failures.append('Git found but cannot execute; check execution permissions')
    try:
        with tempfile.TemporaryDirectory(prefix='setupai-preflight-') as folder:
            path = Path(folder) / 'probe'
            path.write_text('probe', encoding='utf-8')
            subprocess.run([sys.executable, '-c', 'import sys; assert sys.version_info >= (3,13)'],
                           check=True, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        failures.append('Python subprocess or writable/cleanable TEMP unavailable; check execution permissions')
    for failure in failures:
        print(failure)
    print('Host prerequisites: ' + ('FAIL' if failures else 'PASS'))
    return bool(failures)


if __name__ == '__main__':
    raise SystemExit(main())
