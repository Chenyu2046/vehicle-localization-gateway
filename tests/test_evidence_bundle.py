import json
import os
import tempfile
import unittest
from pathlib import Path
from tools.evidence_bundle import pack, verify


class BundleTest(unittest.TestCase):
    def test_multipart_round_trip_then_damage_leaves_no_partial_result(self):
        with tempfile.TemporaryDirectory() as t:
            t=Path(t);src=t/"source";src.mkdir();(src/"empty.csv").write_bytes(b"")
            (src/"pair-1").mkdir();(src/"pair-1"/"replay.vlg").write_bytes(os.urandom(9000))
            bundle=t/"archive";result=pack(src,bundle,"trial",1024)
            self.assertGreater(len(result["parts"]),8)
            idx=bundle/"trial.index.json";self.assertEqual(verify(idx,compare_source=src),2)
            self.assertEqual(verify(idx,t/"restored"),2)
            self.assertEqual((src/"pair-1"/"replay.vlg").read_bytes(),(t/"restored"/"pair-1"/"replay.vlg").read_bytes())
            with self.assertRaises(FileExistsError):verify(idx,t/"restored")
            part=bundle/result["parts"][-1]["name"];part.write_bytes(part.read_bytes()[:-3])
            with self.assertRaises((ValueError,EOFError,OSError)):verify(idx,t/"bad")
            self.assertFalse((t/"bad").exists())

    def test_source_drift_and_invalid_manifest_are_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            t=Path(t);src=t/"source";src.mkdir();(src/"events.csv").write_text("one")
            dest=t/"bundle";pack(src,dest,"capture");idx=dest/"capture.index.json"
            (src/"events.csv").write_text("two")
            with self.assertRaisesRegex(ValueError,"source differs"):verify(idx,compare_source=src)
            manifest=json.loads(idx.read_text());manifest["files"][0]["path"]="../elsewhere"
            idx.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError,"canonical"):verify(idx,t/"restored")
            self.assertFalse((t/"restored").exists())
