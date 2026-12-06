import contextlib
import io
import json
import pathlib
import random
import tempfile
import unittest
from unittest import mock

import scriptload

host_state = scriptload.script('host-state')


def row(name, cpu, mem='10MiB / 1GiB', pids='5'):
    return {'Name': name, 'CPUPerc': cpu, 'MemUsage': mem, 'PIDs': pids}


ROWS = [row('zeta-db', '--', '-- / --', '--'), row('frj-spike', '1.50%'), row('alpha-web', '2.50%'),
        row('fleetrelay-evidence-lab-gateway-a-1', '0.25%'), row('mid-cache', '1.00%')]


class ContainerReportTest(unittest.TestCase):
    def test_own_containers_first_then_neighbours_numbered_by_name(self):
        lines = host_state.container_report(ROWS)
        self.assertEqual([l.split()[0] for l in lines[:5]], [
            'fleetrelay-evidence-lab-gateway-a-1', 'frj-spike', 'neighbour-1', 'neighbour-2', 'neighbour-3'])
        self.assertIn('neighbour-1 cpu=2.50%', lines[2])
        self.assertIn('neighbour-2 cpu=1.00%', lines[3])
        self.assertIn('neighbour-3 cpu=-- mem=-- / -- pids=--', lines[4])

    def test_unknown_cpu_is_counted_not_summed(self):
        summary = host_state.container_report(ROWS)[-1]
        self.assertEqual(summary, 'neighbour_containers: 3 neighbour_cpu_percent_sum: 3.5 neighbour_cpu_unknown: 1')

    def test_numbering_does_not_depend_on_docker_output_order(self):
        shuffled = list(ROWS)
        random.Random(7).shuffle(shuffled)
        self.assertEqual(host_state.container_report(shuffled), host_state.container_report(ROWS))

    def test_neighbour_names_are_not_printed(self):
        text = '\n'.join(host_state.container_report(ROWS))
        for name in ('zeta-db', 'alpha-web', 'mid-cache'):
            self.assertNotIn(name, text)


class MainTest(unittest.TestCase):
    def run_main(self, stats_result):
        def fake_run(*cmd):
            return stats_result if cmd[:2] == ('docker', 'stats') else (True, 'fake')

        out = io.StringIO()
        with mock.patch.object(host_state, 'run', fake_run), mock.patch('sys.argv', ['host-state', 'label-x']), \
                contextlib.redirect_stdout(out):
            code = host_state.main()
        return code, out.getvalue()

    def test_docker_stats_failure_exits_1(self):
        code, out = self.run_main((False, 'failed (exit 1): Cannot connect to the Docker daemon'))
        self.assertEqual(code, 1)
        self.assertIn('Cannot connect to the Docker daemon', out)

    def test_dash_rows_are_reported_and_exit_0(self):
        code, out = self.run_main((True, '\n'.join(json.dumps(r) for r in ROWS)))
        self.assertEqual(code, 0)
        self.assertIn('label: label-x', out)
        self.assertIn('neighbour_cpu_unknown: 1', out)


class TopologyTest(unittest.TestCase):
    def _tree(self, governors, smt=None, turbo=None, boost=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        cpu = root / 'sys' / 'devices' / 'system' / 'cpu'
        for index, value in governors.items():
            directory = cpu / f'cpu{index}' / 'cpufreq'
            directory.mkdir(parents=True)
            (directory / 'scaling_governor').write_text(value + '\n')
        if smt is not None:
            smt_dir = cpu / 'smt'
            smt_dir.mkdir(parents=True)
            (smt_dir / 'control').write_text(smt[0] + '\n')
            (smt_dir / 'active').write_text(smt[1] + '\n')
        if turbo is not None:
            path = cpu / 'intel_pstate'
            path.mkdir(parents=True)
            (path / 'no_turbo').write_text(turbo + '\n')
        if boost is not None:
            path = cpu / 'cpufreq'
            path.mkdir(parents=True)
            (path / 'boost').write_text(boost + '\n')
        return root

    def test_topology_smt_governor_ranges_turbo_and_container_limits(self):
        # Fails when lscpu output, SMT, a governor range, no_turbo or a FleetRelay container limit is dropped.
        root = self._tree({0: 'powersave', 1: 'powersave', 2: 'performance'}, smt=('on', '1'), turbo='0')
        text = '\n'.join(host_state.machine_lines(
            str(root),
            lscpu_text='CPU NODE\n0 0\n1 0',
            names=['frj-app', 'neighbour-db'],
            inspect=lambda name: {
                'HostConfig': {'CpusetCpus': '0-1', 'NanoCpus': 1000000000, 'Memory': 268435456, 'PidsLimit': 128},
            },
        ))
        self.assertIn('cpu_topology:', text)
        self.assertIn('  CPU NODE', text)
        self.assertIn('  0 0', text)
        self.assertIn('smt: control=on active=1', text)
        self.assertIn('cpufreq_governor: 0-1=powersave 2=performance', text)
        self.assertIn('turbo: no_turbo=0', text)
        self.assertIn('container_limits: frj-app cpuset=0-1 nano_cpus=1000000000 memory=268435456 pids=128', text)
        self.assertNotIn('neighbour-db', text)

    def test_governor_ranges_do_not_cross_a_gap_and_missing_files_are_unavailable(self):
        # Fails when non-consecutive CPUs are merged, or when a missing turbo/smt file is invented.
        root = self._tree({0: 'powersave', 2: 'powersave'})
        text = '\n'.join(host_state.machine_lines(str(root), lscpu_text='CPU\n0', lscpu_error=None))
        self.assertIn('cpufreq_governor: 0=powersave 2=powersave', text)
        self.assertNotIn('0-2=powersave', text)
        self.assertIn('turbo: unavailable', text)
        self.assertIn('smt: control=unavailable active=unavailable', text)
        missing = self._tree({}, boost='1')
        boost = host_state.turbo_line(str(missing))
        self.assertEqual(boost, 'turbo: boost=1')
        self.assertIn('  unavailable: lscpu missing', '\n'.join(host_state.topology_lines('', 'lscpu missing')))

    def test_docker_stats_failure_still_appends_topology(self):
        # Fails when a docker stats failure returns before the topology lines.
        root = self._tree({0: 'powersave'}, smt=('off', '0'), turbo='1')

        def fake_run(*cmd):
            if cmd[:2] == ('docker', 'stats'):
                return False, 'failed (exit 1): Cannot connect to the Docker daemon'
            if cmd[:1] == ('lscpu',):
                return False, 'lscpu missing'
            return True, 'not-json'

        out = io.StringIO()
        with mock.patch.object(host_state, 'run', fake_run), mock.patch('sys.argv', ['host-state', 'label-x']), \
                contextlib.redirect_stdout(out):
            code = host_state.main(str(root))
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn('Cannot connect to the Docker daemon', text)
        self.assertGreater(text.index('cpu_topology:'), text.index('Cannot connect to the Docker daemon'))
        self.assertIn('  unavailable: lscpu missing', text)
        self.assertIn('smt: control=off active=0', text)
        self.assertIn('cpufreq_governor: 0=powersave', text)
        self.assertIn('turbo: no_turbo=1', text)


if __name__ == '__main__':
    unittest.main()
