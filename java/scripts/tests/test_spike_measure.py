import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest

import scriptload

spike = scriptload.script('spike-measure')
NAME = spike.NAME
LIVE_ROW = {'Name': NAME, 'CPUPerc': '95.00%', 'MemUsage': '180MiB / 256MiB', 'PIDs': '41'}
# What docker stats prints for a container whose JVM just exited: released cgroup, unknown CPU and PIDs.
DEAD_ROW = {'Name': NAME, 'CPUPerc': '--', 'MemUsage': '0B / 0B', 'PIDs': '--'}
OOM_STATE = {'Status': 'exited', 'Running': False, 'OOMKilled': True, 'ExitCode': 137, 'Error': '',
             'FinishedAt': '2026-11-25T10:00:00Z', 'Pid': 0}


def done(stdout='', returncode=0, stderr=''):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class FakeDocker:
    """subprocess.run stand-in for spike.Docker, scripted as one frj-spike container."""

    def __init__(self, die_after_samples=None, run_fails=False, ports=None, stats_rc=0):
        self.calls = []
        self.exists = False
        self.running = False
        self.samples = 0
        self.die_after_samples = die_after_samples
        self.run_fails = run_fails
        self.stats_rc = stats_rc
        self.ports = {'8081/tcp': '127.0.0.1:32768', '9090/tcp': '127.0.0.1:32769'} if ports is None else ports

    def __call__(self, cmd, capture_output, text):
        assert cmd[0] == 'docker' and capture_output and text
        args = tuple(cmd[1:])
        self.calls.append(args)
        if args[0] == 'image':
            return done('sha256:feed')
        if args[0] == 'rm':
            self.exists = self.running = False
            return done(NAME)
        if args[0] == 'run':
            if self.run_fails:
                return done('', 125, 'docker: Error response from daemon: port is already allocated.')
            self.exists = self.running = True
            return done('c0ffee')
        if not self.exists:
            return done('', 1, f'Error: No such container: {NAME}')
        if args[0] == 'port':
            return done(self.ports.get(args[2], ''))
        if args[0] == 'logs':
            return done('INFO 1 --- [main] d.f.spike.SpikeApplication : Started SpikeApplication in 1.2 seconds')
        if args[0] == 'stats':
            self.samples += 1
            if self.stats_rc != 0:
                return done('', self.stats_rc, 'Error response from daemon: stats failed')
            if self.die_after_samples is not None and self.samples > self.die_after_samples:
                self.running = False
            return done(json.dumps(LIVE_ROW if self.running else DEAD_ROW) + '\n')
        if args[0] == 'inspect' and args[2] == '{{.State.Running}}':
            return done('true' if self.running else 'false')
        if args[0] == 'inspect' and args[2] == '{{json .State}}':
            live = {'Status': 'running', 'Running': True, 'OOMKilled': False, 'ExitCode': 0, 'Error': '',
                    'FinishedAt': '0001-01-01T00:00:00Z'}
            return done(json.dumps(live if self.running else OOM_STATE))
        raise AssertionError(f'unexpected docker call {args}')


class FakeTime:
    def __init__(self):
        self.now = 1000.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeClient:
    """Popen stand-in: exits with exit_code once the fake clock reaches exit_at."""

    def __init__(self, time_source, exit_at, exit_code):
        self.time, self.exit_at, self.exit_code = time_source, exit_at, exit_code
        self.returncode = None
        self.terminated = False

    def poll(self):
        if self.returncode is None and self.time.now >= self.exit_at:
            self.returncode = self.exit_code
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


class Scenario:
    def __init__(self, docker=None, ready=True, host_state_rc=0, client_runs_s=40, client_rc=0, with_jar=True):
        self.tmp = tempfile.TemporaryDirectory()
        self.docker = docker or FakeDocker()
        self.time = FakeTime()
        self.ready = ready
        self.host_state_rc = host_state_rc
        self.client_runs_s = client_runs_s
        self.client_rc = client_rc
        self.client = None
        self.client_cmd = None
        self.jar = os.path.join(self.tmp.name, 'spike.jar')
        if with_jar:
            open(self.jar, 'w').close()

    def http_get(self, url, timeout):
        if not (self.docker.running and self.ready):
            raise ConnectionRefusedError(111, 'Connection refused')
        if url.endswith('/readyz'):
            return 200, 'ready'
        if url.endswith('/spike/stats'):
            return 200, json.dumps({'threads': 33})
        raise AssertionError(url)

    def host_state(self, label):
        return done(f'label: {label}\n', self.host_state_rc)

    def start_client(self, cmd, log_file):
        self.client_cmd = cmd
        log_file.write('summary streams=200 sent=1000 received=1000\n')
        self.client = FakeClient(self.time, self.time.now + self.client_runs_s, self.client_rc)
        return self.client

    def run(self, *argv):
        host = spike.Host(spike.Docker(self.docker), self.http_get, self.host_state, self.start_client,
                          sleep=self.time.sleep, clock=self.time.clock)
        with contextlib.redirect_stdout(io.StringIO()):
            return spike.main(list(argv or ['t1']), host=host, evidence_dir=self.tmp.name, jar=self.jar)

    def text(self, name, label='t1'):
        with open(os.path.join(self.tmp.name, label, name)) as f:
            return f.read()

    def assert_removed_last(self, test):
        test.assertEqual(self.docker.calls[-1], ('rm', '-f', NAME))
        test.assertFalse(self.docker.exists)


class SpikeMeasureTest(unittest.TestCase):
    def scenario(self, **kwargs):
        s = Scenario(**kwargs)
        self.addCleanup(s.tmp.cleanup)
        return s

    def test_happy_path_records_peak_state_and_removes_container(self):
        s = self.scenario()
        self.assertEqual(s.run(), 0)
        run_txt = s.text('run.txt')
        self.assertIn('peak_sampled_docker_mem_mib: 180.0', run_txt)
        self.assertIn('client_summary: summary streams=200', run_txt)
        self.assertIn('"Status": "running"', run_txt)
        self.assertIn('Started SpikeApplication', s.text('container.log'))
        self.assertIn('127.0.0.1:32769', s.client_cmd)
        self.assertEqual(s.client_cmd[s.client_cmd.index('-cp') + 1], s.jar)
        s.assert_removed_last(self)

    def test_container_dying_mid_load_is_recorded_not_a_crash(self):
        # idle sample and first load sample see the live container; then the JVM is OOM-killed under load.
        s = self.scenario(docker=FakeDocker(die_after_samples=2), client_runs_s=600)
        self.assertEqual(s.run(), 1)
        run_txt = s.text('run.txt')
        self.assertIn('container_stopped_during_load', run_txt)
        self.assertIn('"OOMKilled": true', run_txt)
        self.assertIn('"ExitCode": 137', run_txt)
        self.assertIn('docker mem=0B / 0B cpu=-- pids=--', run_txt)
        self.assertTrue(s.client.terminated)
        s.assert_removed_last(self)

    def test_host_state_failure_stops_before_starting_anything(self):
        s = self.scenario(host_state_rc=1)
        self.assertEqual(s.run(), 2)
        self.assertIn('ERROR: host-state failed (exit 1)', s.text('run.txt'))
        self.assertEqual(s.text('host-state.txt'), 'label: java-spike-t1\n')
        self.assertEqual(s.docker.calls, [])

    def test_missing_jar_stops_before_docker(self):
        s = self.scenario(with_jar=False)
        self.assertEqual(s.run(), 2)
        self.assertIn('spike.jar is missing', s.text('run.txt'))
        self.assertEqual(s.docker.calls, [])

    def test_never_ready_records_state_and_removes_container(self):
        s = self.scenario(ready=False)
        self.assertEqual(s.run(), 1)
        run_txt = s.text('run.txt')
        self.assertIn('NOT READY', run_txt)
        self.assertIn('state: {"Status": "running"', run_txt)
        self.assertIsNone(s.client)
        s.assert_removed_last(self)

    def test_failed_docker_stats_fails_the_measurement(self):
        s = self.scenario(docker=FakeDocker(stats_rc=1))
        self.assertEqual(s.run(), 2)
        run_txt = s.text('run.txt')
        self.assertIn('sample idle: docker stats exit 1: Error response from daemon: stats failed', run_txt)
        self.assertIn('ERROR: docker stats failed (exit 1)', run_txt)
        self.assertNotIn('docker mem=None', run_txt)
        s.assert_removed_last(self)

    def test_failed_docker_run_still_cleans_up(self):
        s = self.scenario(docker=FakeDocker(run_fails=True))
        self.assertEqual(s.run(), 2)
        run_txt = s.text('run.txt')
        self.assertIn('port is already allocated', run_txt)
        self.assertIn('state: unavailable: Error: No such container', run_txt)
        s.assert_removed_last(self)

    def test_missing_published_port_is_a_clear_error(self):
        s = self.scenario(docker=FakeDocker(ports={'8081/tcp': '127.0.0.1:32768'}))
        self.assertEqual(s.run(), 2)
        self.assertIn('docker port frj-spike 9090/tcp printed no host port', s.text('run.txt'))
        s.assert_removed_last(self)

    def test_interrupt_during_load_still_stops_client_and_container(self):
        s = self.scenario(client_runs_s=600)
        original_sleep = s.time.sleep

        def sleep(seconds):
            if s.client is not None and s.time.now > s.client.exit_at - 500:
                raise KeyboardInterrupt
            original_sleep(seconds)

        s.time.sleep = sleep
        with self.assertRaises(KeyboardInterrupt):
            s.run()
        self.assertTrue(s.client.terminated)
        s.assert_removed_last(self)

    def test_jvm_options_replace_the_image_default(self):
        s = self.scenario()
        self.assertEqual(s.run('t1', '-XX:+UseG1GC'), 0)
        run_cmd = next(c for c in s.docker.calls if c[0] == 'run')
        self.assertIn('JAVA_TOOL_OPTIONS=-XX:+UseG1GC', run_cmd)
        self.assertEqual(run_cmd[-1], spike.DEFAULT_IMAGE)
        for flag in ('--read-only', '127.0.0.1::8081', '127.0.0.1::9090'):
            self.assertIn(flag, run_cmd)


class ParseArgsTest(unittest.TestCase):
    def test_positional_compatibility(self):
        args = spike.parse_args(['b-ram75', '-XX:MaxRAMPercentage=75 -XX:+ExitOnOutOfMemoryError', '100', '60'])
        self.assertEqual((args.label, args.java_tool_options, args.streams, args.duration_s),
                         ('b-ram75', '-XX:MaxRAMPercentage=75 -XX:+ExitOnOutOfMemoryError', 100, 60))
        self.assertEqual(args.image, spike.DEFAULT_IMAGE)

    def test_single_jvm_flag_and_image_option(self):
        args = spike.parse_args(['--image', 'fleetrelay-java-spike:wp1', 'g1', '-XX:+UseG1GC'])
        self.assertEqual((args.image, args.label, args.java_tool_options, args.streams),
                         ('fleetrelay-java-spike:wp1', 'g1', '-XX:+UseG1GC', 200))

    def test_defaults_and_invalid_values(self):
        args = spike.parse_args(['c-tuned'])
        self.assertEqual((args.java_tool_options, args.streams, args.duration_s), ('', 200, 180))
        for argv in (['../x'], ['ok', '', '0'], ['ok', '', '10', 'abc']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                spike.parse_args(argv)


if __name__ == '__main__':
    unittest.main()
