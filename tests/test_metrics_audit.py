import unittest
from decimal import Decimal
from tools.metrics_audit import parse_prom,key
class MetricsAudit(unittest.TestCase):
    def test_labels_reordered_and_decimal_exact(self):
        m=parse_prom('# TYPE vlg_age histogram\nvlg_age_bucket{le="0.1",route="3"} 1\nvlg_age_sum{route="3"} 0.000000001\n')
        self.assertEqual(m[key('vlg_age_bucket',route=3,le='0.1')],1)
        self.assertEqual(m[key('vlg_age_sum',route=3)],Decimal('0.000000001'))
    def test_duplicate_or_invalid_samples_fail_closed(self):
        for text in ('vlg_x 2\nvlg_x 3','vlg_x{k="x",k="y"} 2','vlg_x 1 2','vlg_x -1','vlg_x NaN'):
            with self.subTest(text=text),self.assertRaises(ValueError):parse_prom(text)
