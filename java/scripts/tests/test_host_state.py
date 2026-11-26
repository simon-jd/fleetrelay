import contextlib
import io
import json
import random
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


if __name__ == '__main__':
    unittest.main()
