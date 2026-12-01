"""Isolated runner acceptance: successful command, changed inputs, output flood."""
import argparse
import json
from tools.orbita_runner import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    args = parser.parse_args()
    files, modes = {'source.txt': b'original'}, {'source.txt': '100644'}
    def execute(code):
        return run(files, modes, args.image, commands=(('.', ('python3', '-c', code)),))
    passed = execute("print('fixture passed')")
    assert passed['status'] == 'passed' and passed['tracked_inputs_unchanged']
    mutated = execute("from pathlib import Path; Path('source.txt').write_text('changed')")
    assert mutated['status'] == 'failed' and not mutated['tracked_inputs_unchanged']
    try:
        execute("import os; fd=os.open('/proc/1/fd/1',os.O_WRONLY); os.write(fd,b'x'*100000)")
    except ValueError as exc:
        assert str(exc) == 'runner timeout or output limit'
    else:
        raise RuntimeError('runner accepted unbounded output')
    report_code = ("from pathlib import Path; p=Path('target/surefire-reports'); p.mkdir(parents=True); "
                   "(p/'TEST-fixture.ArchitectureTest.xml').write_text('<testsuite tests=\"1\"/>')")
    missing = run({'backend/source.txt': b'original'}, {'backend/source.txt': '100644'}, args.image,
                  commands=(('backend', ('python3', '-c', report_code,
                             '-Dtest=ArchitectureTest,ArchitectureGuardTest')),))
    assert missing['status'] == 'failed'
    assert missing['stages'][0]['missing_classes'] == ['ArchitectureGuardTest']
    print(json.dumps(dict(status='passed', successful_command=True, mutation_rejected=True,
                          output_flood_rejected=True, missing_test_class_rejected=True,
                          image=args.image, network='none')))


if __name__ == '__main__':
    main()
