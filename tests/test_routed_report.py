import csv
import tempfile
import unittest
from pathlib import Path
from tools.routed_report import COLUMNS, audit_routes

class AuditLedgerTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)
        self.p = Path(self.d.name)/"gate.csv"; self.c = Path(self.d.name)/"listener.csv"
    @staticmethod
    def row(kind, status, seq=1, out=0, at=100):
        return [kind,at,1,1,7,seq,80,1,out,99,100,status,0,0]
    def write(self,p,records):
        with p.open("w",newline="") as f: w=csv.writer(f);w.writerow(COLUMNS);w.writerows(records)
    def run_report(self,terminal=1,use_at=110):
        self.write(self.p,[self.row("receive","accepted"),self.row("terminal","forwarded",terminal,1)])
        self.write(self.c,[self.row("delivery","delivered",out=1),self.row("use","accepted",out=1,at=use_at)])
        return audit_routes(self.p,{"one":self.c},{1:200})
    def test_balanced(self):
        self.assertEqual(self.run_report()["errors"],[])
    def test_balanced_counts_wrong_identity(self):
        r=self.run_report(terminal=2)
        self.assertTrue(r["errors"]);self.assertEqual(r["routes"]["1"]["unaccounted_outcomes"],2)
    def test_end_use_deadline_is_exclusive(self):
        self.assertIn("stale use",str(self.run_report(use_at=200000080)["errors"]))
