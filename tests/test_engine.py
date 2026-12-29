import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from claim_trail_engine.engine import replay, InvalidInput

FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "fictional-claims.json"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(FIXTURE.read_text())

    def run_prefix(self, n):
        self.doc["events"] = self.doc["events"][:n]
        return replay(self.doc)

    def test_full_fixture(self):
        result = replay(self.doc)
        self.assertEqual([a["status"] for a in result["audit"]],
                         ["accepted"] * 7 + ["replayed", "rejected", "accepted", "accepted"])
        self.assertEqual(result["claims"][0]["state"], "appeal_closed")
        self.assertTrue(result["claims"][0]["review_late"])

    def test_repeat_deterministic_no_mutation(self):
        old = copy.deepcopy(self.doc)
        self.assertEqual(replay(self.doc), replay(self.doc))
        self.assertEqual(self.doc, old)

    def test_review_due(self):
        self.assertEqual(self.run_prefix(1)["claims"][0]["review_due"], "2027-01-02T10:00:00Z")

    def test_review_inclusive_due(self):
        self.doc["events"] = self.doc["events"][:2] + [self.doc["events"][5]]
        self.doc["events"][2]["at"] = "2027-01-02T10:00:00Z"
        self.assertFalse(replay(self.doc)["claims"][0]["review_late"])

    def test_review_pending_overdue(self):
        self.assertTrue(self.run_prefix(3)["claims"][0]["review_overdue"])

    def test_review_pending_exact_boundary(self):
        self.doc["as_of"] = "2027-01-02T10:00:00Z"
        self.assertFalse(self.run_prefix(3)["claims"][0]["review_overdue"])

    def test_documents_do_not_reset_due(self):
        self.assertEqual(self.run_prefix(4)["claims"][0]["review_due"], "2027-01-02T10:00:00Z")

    def test_appeal_exact_deadline(self):
        self.assertEqual(self.run_prefix(7)["claims"][0]["state"], "appeal_queued")

    def test_appeal_one_second_late(self):
        self.doc["events"][6]["at"] = "2027-01-04T13:00:01Z"
        r = self.run_prefix(7)
        self.assertEqual(r["audit"][-1]["code"], "appeal_window_expired")
        self.assertEqual(r["claims"][0]["state"], "review_closed")

    def test_wrong_role(self):
        self.assertEqual(self.run_prefix(9)["audit"][-1]["code"], "role_denied")

    def test_wrong_reason(self):
        self.doc["events"][1]["reason"] = "schedule_change"
        self.assertEqual(self.run_prefix(2)["audit"][-1]["code"], "reason_mismatch")

    def test_invalid_transition(self):
        self.doc["events"] = self.doc["events"][1:2]
        r = replay(self.doc)
        self.assertEqual(r["audit"][0]["code"], "transition_denied")
        self.assertEqual(r["claims"], [])

    def test_conflicting_id(self):
        self.doc["events"][7]["reason"] = "received"
        self.assertEqual(self.run_prefix(8)["audit"][-1]["code"], "event_id_conflict")

    def test_exact_retry_after_later_event(self):
        self.doc["events"].append(copy.deepcopy(self.doc["events"][0]))
        a = replay(self.doc)["audit"][-1]
        self.assertEqual((a["status"], a["original_position"]), ("replayed", 0))

    def test_rejected_event_retry_terminal(self):
        event = copy.deepcopy(self.doc["events"][8])
        self.doc["events"].append(event)
        a = replay(self.doc)["audit"][-1]
        self.assertEqual((a["status"], a["original_status"]), ("replayed", "rejected"))

    def test_out_of_order(self):
        self.doc["events"][2]["at"] = "2027-01-01T10:59:59Z"
        self.assertEqual(self.run_prefix(3)["audit"][-1]["code"], "out_of_order")

    def test_rejected_event_advances_watermark(self):
        self.doc["events"][1]["role"] = "intake"
        self.doc["events"][2]["at"] = "2027-01-01T10:30:00Z"
        self.assertEqual(self.run_prefix(3)["audit"][-1]["code"], "out_of_order")

    def test_reassign(self):
        self.doc["events"][2].update(action="reassign", role="supervisor", reason="schedule_change")
        self.assertEqual(self.run_prefix(3)["claims"][0]["state"], "queued")

    def test_opaque_audit(self):
        out = json.dumps(replay(self.doc))
        self.assertNotIn("CASE-A", out)
        self.assertNotIn('"E7"', out)
        self.assertNotIn("documents_needed", out)

    def test_extra_fields_rejected(self):
        self.doc["events"][0]["note"] = "not allowed"
        with self.assertRaises(InvalidInput):
            replay(self.doc)

    def test_bad_role_shape(self):
        self.doc["events"][0]["role"] = []
        with self.assertRaises(InvalidInput):
            replay(self.doc)

    def test_bad_timestamp(self):
        self.doc["events"][0]["at"] = "2027-02-30T00:00:00Z"
        with self.assertRaises(InvalidInput):
            replay(self.doc)

    def test_future_event(self):
        self.doc["as_of"] = "2027-01-01T10:00:00Z"
        with self.assertRaises(InvalidInput):
            replay(self.doc)

    def test_bool_hours_rejected(self):
        self.doc["policy"]["review_hours"] = True
        with self.assertRaises(InvalidInput):
            replay(self.doc)

    def test_multiple_claims(self):
        new = copy.deepcopy(self.doc["events"][0])
        new.update(id="NEW", claim="OTHER", at="2027-01-05T10:00:00Z")
        self.doc["events"].append(new)
        result = replay(self.doc)
        self.assertEqual([c["state"] for c in result["claims"]], ["appeal_closed", "queued"])
        self.assertEqual(result["audit"][-1]["claim_slot"], 2)

    def test_empty_events(self):
        self.assertEqual(self.run_prefix(0)["claims"], [])

    def test_deadline_overflow(self):
        self.doc["events"] = self.doc["events"][:1]
        self.doc["events"][0]["at"] = self.doc["as_of"] = "9999-12-31T23:59:59Z"
        with self.assertRaises(InvalidInput):
            replay(self.doc)

    def test_cli_fixture(self):
        r = subprocess.run([sys.executable, "-m", "claim_trail_engine", "replay", str(FIXTURE)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout), replay(self.doc))

    def test_cli_duplicate_key_aborts_without_echo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "document.json"
            path.write_text('{"SECRET": 1, "SECRET": 2}')
            result = subprocess.run([sys.executable, "-m", "claim_trail_engine", "replay", str(path)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("SECRET", result.stderr)


if __name__ == "__main__":
    unittest.main()
