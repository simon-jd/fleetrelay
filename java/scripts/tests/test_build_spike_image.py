import os
import subprocess
import unittest

import scriptload

build = scriptload.script('build-spike-image')
ROOT = scriptload.REPO


class BuildSpikeImageTest(unittest.TestCase):
    def test_package_command_builds_the_spike_module(self):
        cmd = build.package_command(ROOT)
        self.assertTrue(cmd[0].endswith(os.path.join('java', 'scripts', 'mvn')))
        self.assertEqual(cmd[1:], ['-B', '-Pspike', '-pl', 'spike', '-am', 'package', '-DskipTests'])

    def test_image_command_uses_the_java_dockerfile(self):
        tag = 'fleetrelay-java-spike:wp1-accept'
        cmd = build.image_command(tag, ROOT)
        self.assertEqual(cmd[0], 'docker')
        self.assertEqual(cmd[cmd.index('-f') + 1], os.path.join(ROOT, 'deploy', 'docker', 'java-service.Dockerfile'))
        self.assertEqual(cmd[cmd.index('--build-arg') + 1], 'SERVICE=spike')
        self.assertIn('MAVEN_ARGS=-Pspike', cmd)
        self.assertEqual(cmd[cmd.index('-t') + 1], tag)
        self.assertEqual(cmd[-1], ROOT)

    def test_main_packages_before_it_builds(self):
        calls = []

        def runner(cmd):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        self.assertEqual(build.main(['fleetrelay-java-spike:wp1-accept'], runner=runner), 0)
        self.assertEqual([c[0] for c in calls][1], 'docker')
        self.assertTrue(calls[0][0].endswith(os.path.join('java', 'scripts', 'mvn')))

    def test_main_stops_when_packaging_fails(self):
        calls = []

        def runner(cmd):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 7)

        self.assertEqual(build.main(['fleetrelay-java-spike:wp1-accept'], runner=runner), 7)
        self.assertEqual(len(calls), 1)

    def test_usage(self):
        for argv in ([], [''], ['-h'], ['one', 'two']):
            with self.subTest(argv=argv):
                self.assertEqual(build.main(argv, runner=lambda cmd: self.fail(cmd)), 2)


if __name__ == '__main__':
    unittest.main()
