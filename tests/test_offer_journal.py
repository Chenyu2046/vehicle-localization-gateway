import csv,tempfile,unittest
from pathlib import Path
from tools.routed_report import source_attempts

class SourceJournalTest(unittest.TestCase):
    def files(self,offers,confirmed):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);p=Path(t.name)
        for name,kind,ids in (("p.csv","send",confirmed),("offer.csv","offer",offers)):
            with (p/name).open("w",newline="") as f:
                w=csv.writer(f);w.writerow(("kind","at_ns","epoch","sequence","captured_ns","decision","stage" if kind=="offer" else "scenario"))
                for i in ids:w.writerow((kind,1000+i,8,i,50+i,"fresh","failover"))
        return p/"p.csv",p/"offer.csv"
    def test_confirmed_prefix_and_pending_tail_are_distinct(self):
        a,b=self.files([2,3],[2]);tail=[]
        self.assertEqual(list(source_attempts(a,b,True,tail)),[((8,2,52),True),((8,3,53),False)])
        self.assertEqual(tail,[(8,3,53)])
    def test_clean_exit_cannot_have_a_pending_tail(self):
        a,b=self.files([2,3],[2])
        with self.assertRaises(ValueError):list(source_attempts(a,b,False,[]))
    def test_even_kill_cannot_explain_two_unconfirmed_rows_or_a_hole(self):
        for offers,confirmed in (([1,2,3],[1]),([1,2,3],[1,3]),([2],[1,2])):
            a,b=self.files(offers,confirmed)
            with self.assertRaises(ValueError):list(source_attempts(a,b,True,[]))
