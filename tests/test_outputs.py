"""Exercise branch 1.7 output exports without running FreeSurfer or containers."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
EXPORTS = {
    'parc': 'aparc+aseg.mgz',
    'parc2009': 'aparc.a2009s+aseg.mgz',
    'parcDKT': 'aparc.DKTatlas+aseg.mgz',
}

MOCK_TOOL = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import shutil
import sys

program = Path(sys.argv[0]).name
args = sys.argv[1:]
if program == 'jq':
    value = json.loads(Path(args[-1]).read_text()).get(args[-2].lstrip('.'))
    print(value if isinstance(value, str) else json.dumps(value))
    sys.exit(0)

with open(os.environ['MOCK_CALLS'], 'a') as stream:
    stream.write(json.dumps({
        'program': program, 'args': args,
        'threads': os.environ.get('OMP_NUM_THREADS'),
        'subjects_dir': os.environ.get('SUBJECTS_DIR'),
    }) + '\n')

if program == 'recon-all':
    if os.environ.get('MOCK_RECON_EXIT'):
        sys.exit(int(os.environ['MOCK_RECON_EXIT']))
    mri = Path('output/mri')
    mri.mkdir(parents=True)
    for filename in ('aparc+aseg.mgz', 'aparc.a2009s+aseg.mgz', 'aparc.DKTatlas+aseg.mgz'):
        if filename == os.environ.get('MOCK_MISSING_MRI'):
            continue
        (mri / filename).write_text('reconstructed ' + filename)
    scripts = Path('output/scripts')
    scripts.mkdir()
    (scripts / 'recon-all.log').write_text('reconstruction completed')
elif program == 'mri_convert':
    source, destination = map(Path, args)
    if str(destination) == os.environ.get('MOCK_FAIL_EXPORT'):
        sys.exit(23)
    if not source.is_file():
        print('Missing conversion input: ' + str(source), file=sys.stderr)
        sys.exit(24)
    if not destination.parent.is_dir():
        print('Missing conversion output directory: ' + str(destination.parent), file=sys.stderr)
        sys.exit(25)
    shutil.copyfile(source, destination)
else:
    raise AssertionError('Unexpected mock program: ' + program)
'''


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='freesurfer-1.7-outputs-')
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name).resolve()
        self.tools = self.work / 'mock-bin'
        self.tools.mkdir()
        for program in ('jq', 'recon-all', 'mri_convert'):
            executable = self.tools / program
            executable.write_text(MOCK_TOOL)
            executable.chmod(0o755)
        for directory in EXPORTS:
            if (ROOT / directory).is_dir():
                shutil.copytree(ROOT / directory, self.work / directory)
        (self.work / 't1.nii.gz').write_text('input T1')
        self.calls_file = self.work / 'calls.jsonl'

    def run_script(self, config=None, t2_present=False, environment=None):
        settings = {
            't1': 't1.nii.gz', 't2': None, 'hippocampal': False,
            'hires': False, 'notalcheck': False,
        }
        settings.update(config or {})
        t2 = self.work / 't2.nii.gz'
        if t2_present:
            t2.write_text('input T2')
        elif t2.exists():
            t2.unlink()
        (self.work / 'config.json').write_text(json.dumps(settings))
        self.calls_file.write_text('')
        env = {
            **os.environ,
            'PATH': str(self.tools) + os.pathsep + os.environ.get('PATH', ''),
            'MOCK_CALLS': str(self.calls_file),
            **(environment or {}),
        }
        return subprocess.run(
            ['bash', str(ROOT / 'freesurfer.sh')], cwd=self.work, env=env,
            capture_output=True, text=True, timeout=20,
        )

    def calls(self):
        return [json.loads(line) for line in self.calls_file.read_text().splitlines()]

    def test_exports_each_advertised_parcellation_and_preserves_freesurfer_tree(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        conversions = [call['args'] for call in self.calls() if call['program'] == 'mri_convert']
        self.assertCountEqual(conversions, [
            ['output/mri/' + source, directory + '/parc.nii.gz']
            for directory, source in EXPORTS.items()
        ])
        for directory, source in EXPORTS.items():
            with self.subTest(output=directory):
                content = 'reconstructed ' + source
                self.assertEqual((self.work / directory / 'parc.nii.gz').read_text(), content)
                self.assertEqual((self.work / 'freesurfer/output/mri' / source).read_text(), content)
                self.assertTrue((self.work / directory / 'key.txt').read_text().strip())
                self.assertTrue(json.loads((self.work / directory / 'label.json').read_text()))
        self.assertEqual(
            (self.work / 'freesurfer/output/scripts/recon-all.log').read_text(),
            'reconstruction completed',
        )
        self.assertFalse((self.work / 'output').exists())

    def test_existing_reconstruction_options_are_preserved(self):
        cases = [
            (True, 't2.nii.gz', True, True, True),
            (True, 't2.nii.gz', False, False, False),
            (False, None, True, False, False),
            (False, 't2.nii.gz', True, False, False),
            (False, None, False, True, False),
            (False, None, False, False, True),
        ]
        for present, t2, hippocampal, hires, notalcheck in cases:
            with self.subTest(t2=t2, present=present, hippocampal=hippocampal, hires=hires, notalcheck=notalcheck):
                result = self.run_script({
                    't2': t2, 'hippocampal': hippocampal, 'hires': hires, 'notalcheck': notalcheck,
                }, t2_present=present)
                self.assertEqual(result.returncode, 0, result.stderr)
                recon = self.calls()[0]
                expected = ['-i', 't1.nii.gz', '-subject', 'output', '-all', '-parallel', '-openmp', '8']
                if present:
                    expected += ['-T2', t2, '-T2pial']
                if hippocampal:
                    expected += ['-hippocampal-subfields-T1T2', t2, 't1t2'] if present else [
                        '-hippocampal-subfields-T1'
                    ]
                if hires:
                    expected.append('-hires')
                if notalcheck:
                    expected.append('-notal-check')
                self.assertEqual(recon['program'], 'recon-all')
                self.assertEqual(recon['args'], expected)
                self.assertEqual(recon['threads'], '8')
                self.assertEqual(recon['subjects_dir'], str(self.work))

    def test_reconstruction_failure_stops_before_exports(self):
        result = self.run_script(environment={'MOCK_RECON_EXIT': '17'})
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertEqual([call['program'] for call in self.calls()], ['recon-all'])
        self.assertFalse((self.work / 'freesurfer').exists())

    def test_each_export_failure_fails_the_task_before_publishing_freesurfer(self):
        for directory in EXPORTS:
            with self.subTest(output=directory):
                destination = directory + '/parc.nii.gz'
                result = self.run_script(environment={'MOCK_FAIL_EXPORT': destination})
                self.assertEqual(result.returncode, 23, result.stderr)
                self.assertEqual(self.calls()[-1]['args'][1], destination)
                self.assertFalse((self.work / 'freesurfer').exists())
                self.assertTrue((self.work / 'output/mri').is_dir())

    def test_missing_dkt_source_is_not_reported_as_success(self):
        result = self.run_script(environment={'MOCK_MISSING_MRI': EXPORTS['parcDKT']})
        self.assertEqual(result.returncode, 24, result.stderr)
        self.assertIn('aparc.DKTatlas+aseg.mgz', result.stderr)
        self.assertFalse((self.work / 'freesurfer').exists())


if __name__ == '__main__':
    unittest.main()
