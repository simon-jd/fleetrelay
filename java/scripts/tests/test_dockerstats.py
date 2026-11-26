import unittest

import scriptload  # noqa: F401  (puts java/scripts on sys.path)
import dockerstats


class SizeTest(unittest.TestCase):
    def test_binary_units_of_mem_usage(self):
        self.assertEqual(dockerstats.size_bytes('0B'), 0)
        self.assertEqual(dockerstats.size_bytes('512KiB'), 512 * 1024)
        self.assertEqual(dockerstats.size_bytes('12.5MiB'), 13107200)
        self.assertEqual(dockerstats.size_bytes('1.5GiB'), 1610612736)

    def test_decimal_units_of_net_and_block_io(self):
        self.assertEqual(dockerstats.size_bytes('100kB'), 100000)
        self.assertEqual(dockerstats.size_bytes('2.5MB'), 2500000)
        self.assertEqual(dockerstats.size_bytes('1GB'), 10 ** 9)

    def test_unreported_or_malformed_values_are_none(self):
        for text in ('--', '', None, 'MiB', '12', '12XB', '1.2.3MiB'):
            with self.subTest(text=text):
                self.assertIsNone(dockerstats.size_bytes(text))


class RowTest(unittest.TestCase):
    def test_released_cgroup_reports_zero_used(self):
        self.assertEqual(dockerstats.mem_used_bytes({'MemUsage': '0B / 0B'}), 0)

    def test_used_part_of_mem_usage(self):
        self.assertEqual(dockerstats.mem_used_bytes({'MemUsage': '180.5MiB / 256MiB'}), int(180.5 * 1048576))

    def test_dashes_and_missing_fields_are_unknown(self):
        row = {'MemUsage': '-- / --', 'CPUPerc': '--', 'PIDs': '--'}
        self.assertIsNone(dockerstats.mem_used_bytes(row))
        self.assertIsNone(dockerstats.cpu_percent(row))
        self.assertIsNone(dockerstats.pids(row))
        self.assertIsNone(dockerstats.mem_used_bytes({}))
        self.assertIsNone(dockerstats.cpu_percent({}))
        self.assertIsNone(dockerstats.pids({}))

    def test_cpu_and_pids(self):
        row = {'CPUPerc': '12.34%', 'PIDs': '31'}
        self.assertEqual(dockerstats.cpu_percent(row), 12.34)
        self.assertEqual(dockerstats.pids(row), 31)

    def test_parse_rows_skips_blank_truncated_and_non_object_lines(self):
        text = '{"Name":"a","CPUPerc":"1.00%"}\n\n{"Name":"b",\n[1,2]\n"text"\n{"Name":"c","CPUPerc":"--"}\n'
        self.assertEqual([r['Name'] for r in dockerstats.parse_rows(text)], ['a', 'c'])
        self.assertEqual(dockerstats.parse_rows(''), [])
        self.assertEqual(dockerstats.parse_rows(None), [])


if __name__ == '__main__':
    unittest.main()
