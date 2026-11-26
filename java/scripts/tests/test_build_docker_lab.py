import contextlib
import io
import json
import pathlib
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import scriptload

lab = scriptload.repo_script('scripts/build-docker-lab.py')
ROOT = pathlib.Path(scriptload.REPO).resolve()
SERVICES = ['control-api', 'stream-gateway', 'dispatcher', 'device-sim']


class BuildDockerLabTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.out = self.tmp / 'out'
        self.baseline = self.tmp / 'baseline'
        (self.baseline / 'cmd' / 'dispatcher').mkdir(parents=True)
        (self.baseline / 'cmd' / 'dispatcher' / 'outbox.go').write_text('package main\n')

    def args(self, *argv, baseline=True):
        prefix = ['--baseline', str(self.baseline)] if baseline else []
        return lab.parse_args(prefix + ['--output', str(self.out)] + list(argv))

    def commands(self, args):
        return [lab.build_command(s, v, i, ROOT, self.baseline, self.out) for s, v, i in lab.plan(args)]

    def rejects(self, *argv, baseline=True):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.args(*argv, baseline=baseline)

    def test_default_go_set_builds_what_it_always_built(self):
        args = self.args()
        self.assertEqual(lab.plan(args), [('dispatcher', 'baseline', 'go')] + [(s, 'candidate', 'go') for s in SERVICES])
        expected = []
        for service, variant in [('dispatcher', 'baseline')] + [(s, 'candidate') for s in SERVICES]:
            context = self.baseline if variant == 'baseline' else ROOT
            image = f'fleetrelay-lab-{service}:{variant}'
            expected.append((['docker', 'build', '--progress=plain', '-f',
                              str(context / 'deploy/docker/go-service.Dockerfile'), '--build-arg',
                              'SERVICE=' + service, '-t', image, str(context)],
                             image, self.out / f'build-{service}-{variant}.log'))
        self.assertEqual(self.commands(args), expected)

    def test_java_set_builds_candidates_from_the_java_dockerfile(self):
        args = self.args('--image-set', 'java', baseline=False)
        self.assertEqual(lab.plan(args), [(s, 'candidate', 'java') for s in SERVICES])
        for (cmd, image, log), service in zip(self.commands(args), SERVICES):
            self.assertEqual(image, f'fleetrelay-java-{service}:candidate')
            self.assertEqual(cmd[cmd.index('-f') + 1], str(ROOT / 'deploy/docker/java-service.Dockerfile'))
            self.assertEqual(cmd[cmd.index('--build-arg') + 1], 'SERVICE=' + service)
            self.assertEqual(cmd[-1], str(ROOT))
            self.assertEqual(log, self.out / f'build-java-{service}-candidate.log')

    def test_per_service_override(self):
        args = self.args('--service', 'stream-gateway=java')
        self.assertEqual(args.sets, {'control-api': 'go', 'stream-gateway': 'java', 'dispatcher': 'go',
                                     'device-sim': 'go'})
        images = [image for _, image, _ in self.commands(args)]
        self.assertIn('fleetrelay-java-stream-gateway:candidate', images)
        self.assertIn('fleetrelay-lab-dispatcher:baseline', images)

    def test_java_dispatcher_needs_no_baseline(self):
        args = self.args('--service', 'dispatcher=java', baseline=False)
        self.assertNotIn(('dispatcher', 'baseline', 'go'), lab.plan(args))

    def test_only_builds_the_one_candidate_and_rejects_a_baseline(self):
        args = self.args('--only', 'dispatcher', baseline=False)
        self.assertEqual(lab.plan(args), [('dispatcher', 'candidate', 'go')])
        args = self.args('--only', 'stream-gateway', '--image-set', 'java', baseline=False)
        self.assertEqual(lab.plan(args), [('stream-gateway', 'candidate', 'java')])
        self.rejects('--only', 'control-api')

    def test_invalid_combinations_are_rejected(self):
        self.rejects(baseline=False)  # Go Dispatcher without its baseline
        self.rejects('--image-set', 'java')  # baseline given for a java Dispatcher
        self.rejects('--service', 'gateway-a=java')  # lab name, not a build service
        self.rejects('--service', 'dispatcher=kotlin')
        self.rejects('--image-set', 'rust', baseline=False)
        (self.baseline / 'cmd' / 'dispatcher' / 'outbox.go').unlink()
        self.rejects()

    def test_main_records_java_builds_in_image_builds_json(self):
        ran = []

        def run(cmd, stdout, stderr):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        def check_output(cmd):
            return json.dumps([{'Config': {'User': 'fleetrelay'}, 'RepoTags': [cmd[-1]]}])

        fake = types.SimpleNamespace(run=run, check_output=check_output, STDOUT=subprocess.STDOUT)
        with mock.patch.object(lab, 'subprocess', fake), contextlib.redirect_stdout(io.StringIO()):
            lab.main(['--output', str(self.out), '--image-set', 'java'])
        records = json.loads((self.out / 'image-builds.json').read_text())
        self.assertEqual([r['image'] for r in records], [f'fleetrelay-java-{s}:candidate' for s in SERVICES])
        self.assertEqual({r['exit_code'] for r in records}, {0})
        self.assertEqual(records[0]['inspect']['Config']['User'], 'fleetrelay')
        self.assertEqual(len(ran), 4)


if __name__ == '__main__':
    unittest.main()
