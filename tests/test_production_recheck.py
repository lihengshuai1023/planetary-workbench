"""An input status change cannot approve any new content or different plan."""
import copy
from pathlib import Path
import tempfile
import unittest

from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import digest
from planetary_workbench.production_inputs import check_source
from planetary_workbench import production_recheck as rc


class MetadataRecheckTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name).resolve() / "observation.cub"
        self.file.write_bytes(b"calibrated observation")
        after = attrs(self.file.stat())
        self.current = dict(images=[dict(id="a", attrs=after, path=str(self.file))],
                            environment=dict(prefix="/science"), revision=7)
        self.old = rc.with_times(self.current, {"a": after[-1] - 1})
        self.state = dict(hash=fingerprint(self.old), attempt=2,
                          input_hashes={"a": digest(self.file)})

    def test_pending_never_approves_readback_and_is_attempt_specific(self):
        times = rc.proposal(self.old, self.state, self.current)
        self.assertEqual(rc.changed(self.old, self.state), 1)
        pending = dict(times=times, attempt=2, plan=fingerprint(self.current))
        self.state["recheck_pending"] = pending
        with self.assertRaises(ValidationError):
            rc.pending(self.old, dict(self.state, attempt=3))
        current = rc.pending(self.old, self.state)
        self.assertEqual(current, self.current)
        with self.assertRaises(ValidationError):
            check_source(rc.verified(self.old, self.state)["images"][0])
        check = rc.receipt(current, self.state, "time")
        self.state.pop("recheck_pending")
        self.state["rechecked_inputs"] = check
        self.assertEqual(rc.verified(self.old, self.state), self.current)
        self.assertEqual(rc.changed(self.old, self.state), 0)
        self.assertEqual(fingerprint(self.old), self.state["hash"])
        for field, bad in (("frozen", "001"), ("plan", "002"), ("times", {"a": 0}),
                           ("hashes", {"a": "003"})):
            broken = dict(self.state, rechecked_inputs=dict(check, **{field:bad}))
            with self.subTest(field=field), self.assertRaises(ValidationError):
                rc.verified(self.old, broken)

    def test_only_ctime_is_eligible(self):
        changed = []
        for i in range(4):
            other = copy.deepcopy(self.current)
            other["images"][0]["attrs"][i] += 1
            changed.append(other)
        for change in (dict(path="another.cub"), dict(id="b"), dict(instrument="other")):
            changed.append(dict(self.current, images=[dict(self.current["images"][0], **change)]))
        changed.extend([self.old, dict(self.current, revision=8),
                        dict(self.current, environment={"prefix": "/other"}),
                        dict(self.current, images=[]), dict(self.current, extra=True)])
        for candidate in changed:
            with self.subTest(candidate=candidate), self.assertRaises(ConflictError):
                rc.proposal(self.old, self.state, candidate)
        for key in ("camera_solution", "control_network", "upstream"):
            frozen = dict(self.old, **{key: {}})
            with self.subTest(key=key), self.assertRaises(ConflictError):
                rc.proposal(frozen, dict(self.state, hash=fingerprint(frozen)), dict(self.current, **{key: {}}))
        for evidence in ({}, {"a":"abcdef"}, {"a":1}, {"a":None}):
            with self.subTest(evidence=evidence), self.assertRaises(ConflictError):
                rc.proposal(self.old, dict(self.state, input_hashes=evidence), self.current)

    def test_last_source_check_catches_swap_before_receipt(self):
        self.state["recheck_pending"] = dict(times=rc.proposal(self.old, self.state, self.current),
                                              attempt=2, plan=fingerprint(self.current))
        alias = self.file.with_suffix(".moved")
        self.file.rename(alias)
        self.file.symlink_to(alias)
        self.assertEqual(rc.changed(self.old, self.state), 0)
        with self.assertRaises(ValidationError):
            rc.receipt(self.current, self.state, "time")
