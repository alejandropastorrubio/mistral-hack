import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from scripts import benchmark_speaker_identity as pilot


class PortraitPilotTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_reaction_shot_or_an_uncertain_window_abstains(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "reference.jpg").write_bytes(b"\xff\xd8fixture")
            case = {"portraits": {"4098": "reference.jpg"}, "start": 2, "end": 32, "video": "recording.mp4"}
            for final in ("off_camera", "different", "uncertain", "same_active_speaker"):
                with self.subTest(final=final), patch.object(pilot, "_frame", AsyncMock(return_value=b"frame")), \
                        patch.object(pilot, "compare_window", AsyncMock(side_effect=["same_active_speaker", final])):
                    self.assertEqual(await pilot.visual_result(case, 4098, root), final)
            self.assertEqual(await pilot.visual_result(case, 1, root), "missing_reference")

    def test_foreign_guest_counts_as_false_attribution_and_abstention_is_visible(self):
        cases = [{"expected_member_id": 1, "context": 1, "combined": 1},
                 {"expected_member_id": None, "context": 3, "combined": None}]
        self.assertEqual(pilot.metrics(cases, "context")["named_incorrectly"], 1)
        self.assertEqual(pilot.metrics(cases, "combined")["unidentified"], 1)
        self.assertEqual(pilot.metrics(cases, "combined")["coverage"], 0.5)
        self.assertIsNone(pilot.metrics([], "context")["precision"])
