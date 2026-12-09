import unittest
from unittest.mock import MagicMock

from munch import Munch

import controllers.servers.settings as servers_settings
from controllers.array_action.array_action_types import VolumeGroup, VolumeGroupSnapshotInfo, AnomalyDetectionSettings
from controllers.servers.csi.anomaly_detection import (get_volume_group_anomaly_state,
                                                       VolumeGroupAnomalyState,
                                                       ANOMALY_STATUS_RETENTION_EXTENDED,
                                                       ANOMALY_STATUS_ANOMALY_TRIGGERED)
from controllers.servers.csi.ransomware_watcher import (build_annotations, changed_annotations, RansomwareWatcher)


def _volume_group(anomaly_sequence_number=None):
    return VolumeGroup(name="vg0", id="1", internal_id="1", array_type="SVC",
                       anomaly_sequence_number=anomaly_sequence_number)


def _snapshot(name, status):
    return VolumeGroupSnapshotInfo(name=name, id=name, anomaly_status=status)


class TestVolumeGroupAnomalyState(unittest.TestCase):
    def setUp(self):
        self.mediator = MagicMock()
        self.mediator.is_anomaly_detection_supported.return_value = True
        self.mediator.get_volume_group.return_value = _volume_group()
        self.mediator.get_volume_group_snapshots.return_value = []

    def test_unsupported_system(self):
        self.mediator.is_anomaly_detection_supported.return_value = False
        state = get_volume_group_anomaly_state(self.mediator, "vg0")
        self.assertFalse(state.supported)
        self.mediator.get_volume_group.assert_not_called()

    def test_no_anomaly(self):
        self.mediator.get_volume_group_snapshots.return_value = [_snapshot("s2", ""), _snapshot("s1", "")]
        state = get_volume_group_anomaly_state(self.mediator, "vg0")
        self.assertEqual("", state.anomaly_sequence_number)
        self.assertEqual("", state.last_good_snapshot)
        self.assertEqual({}, state.to_volume_group_context())

    def test_anomaly_with_last_good_and_triggered_snapshot(self):
        self.mediator.get_volume_group.return_value = _volume_group("123")
        self.mediator.get_volume_group_snapshots.return_value = [
            _snapshot("s4", "anomalous"),
            _snapshot("s3", ANOMALY_STATUS_ANOMALY_TRIGGERED),
            _snapshot("s2", ANOMALY_STATUS_RETENTION_EXTENDED),
            _snapshot("s1", "")]
        state = get_volume_group_anomaly_state(self.mediator, "vg0")
        self.assertEqual("123", state.anomaly_sequence_number)
        self.assertEqual("s2", state.last_good_snapshot)
        self.assertEqual("s3", state.anomaly_triggered_snapshot)
        self.assertEqual({servers_settings.VOLUME_GROUP_CONTEXT_ANOMALY_SEQUENCE_NUMBER: "123",
                          servers_settings.VOLUME_GROUP_CONTEXT_LAST_GOOD_SNAPSHOT: "s2",
                          servers_settings.VOLUME_GROUP_CONTEXT_ANOMALY_TRIGGERED_SNAPSHOT: "s3"},
                         state.to_volume_group_context())

    def test_newest_last_good_snapshot_wins(self):
        self.mediator.get_volume_group_snapshots.return_value = [
            _snapshot("new", ANOMALY_STATUS_RETENTION_EXTENDED), _snapshot("old", ANOMALY_STATUS_RETENTION_EXTENDED)]
        self.assertEqual("new", get_volume_group_anomaly_state(self.mediator, "vg0").last_good_snapshot)

    def test_last_good_snapshot_handle_for_volume(self):
        snapshot = MagicMock(id="uid-snap", internal_id="7", array_type="SVC")
        self.mediator.get_volume_group_snapshots.return_value = [_snapshot("s2", ANOMALY_STATUS_RETENTION_EXTENDED)]
        self.mediator.get_volume_group_snapshot_members.return_value = [("other-uid", MagicMock()),
                                                                        ("vol-uid", snapshot)]
        state = get_volume_group_anomaly_state(self.mediator, "vg0", volume_uid="vol-uid", system_id="sys1")
        self.assertEqual("SVC:sys1:7;uid-snap", state.last_good_snapshot_handle)

    def test_volume_missing_from_last_good_snapshot(self):
        self.mediator.get_volume_group_snapshots.return_value = [_snapshot("s2", ANOMALY_STATUS_RETENTION_EXTENDED)]
        self.mediator.get_volume_group_snapshot_members.return_value = [("other-uid", MagicMock())]
        state = get_volume_group_anomaly_state(self.mediator, "vg0", volume_uid="vol-uid")
        self.assertEqual("", state.last_good_snapshot_handle)
        self.assertIn("s2", state.message)


class TestRansomwareWatcherAnnotations(unittest.TestCase):
    def test_build_annotations_empty_values_become_none(self):
        state = VolumeGroupAnomalyState(volume_group_name="vg0", last_good_snapshot="s2")
        annotations = build_annotations("vg0", state)
        self.assertEqual("vg0", annotations[servers_settings.RTD_ANNOTATION_VOLUME_GROUP])
        self.assertEqual("s2", annotations[servers_settings.RTD_ANNOTATION_LAST_GOOD_SNAPSHOT])
        self.assertIsNone(annotations[servers_settings.RTD_ANNOTATION_ANOMALY_SEQUENCE_NUMBER])

    def test_changed_annotations_only_returns_differences(self):
        desired = {"a": "1", "b": None, "c": "3"}
        current = {"a": "1", "b": "old"}
        self.assertEqual({"b": None, "c": "3"}, changed_annotations(current, desired))

    def test_changed_annotations_no_change(self):
        self.assertEqual({}, changed_annotations({"a": "1"}, {"a": "1", "b": None}))


class TestRansomwareWatcherArraySettings(unittest.TestCase):
    def setUp(self):
        self.mediator = MagicMock()
        self.mediator.get_anomaly_detection_settings.return_value = AnomalyDetectionSettings(
            anomaly_snapshot=True, anomaly_snapshot_retention_days=7, latest_snapshot_extension_days=7)

    def test_nothing_requested(self):
        RansomwareWatcher._apply_array_settings(self.mediator, None)
        self.mediator.change_anomaly_detection.assert_not_called()

    def test_only_differences_are_applied(self):
        RansomwareWatcher._apply_array_settings(
            self.mediator, {"anomalySnapshot": True, "anomalySnapshotRetentionDays": 14,
                            "latestSnapshotExtensionDays": 7})
        self.mediator.change_anomaly_detection.assert_called_once_with(anomaly_snapshot_retention_days=14)

    def test_unchanged_settings_do_not_call_the_array(self):
        RansomwareWatcher._apply_array_settings(self.mediator, {"anomalySnapshotRetentionDays": 7})
        self.mediator.change_anomaly_detection.assert_not_called()


class TestSvcAnomalyDetectionReads(unittest.TestCase):
    def setUp(self):
        from mock import patch
        from controllers.array_action.array_mediator_svc import SVCArrayMediator
        with patch("controllers.array_action.array_mediator_svc.SVCArrayMediator._connect"):
            self.svc = SVCArrayMediator("user", "password", ["1.2.3.4"])
        self.svc.client = MagicMock()

    def test_settings_parsing(self):
        self.svc.client.svcinfo.lsanomalydetection.return_value.as_single_element = Munch(
            anomaly_snapshot="on", anomaly_snapshot_retention_days="5", latest_snapshot_extension_days="10")
        settings = self.svc.get_anomaly_detection_settings()
        self.assertEqual(AnomalyDetectionSettings(True, 5, 10), settings)

    def test_change_anomaly_detection_arguments(self):
        self.svc.change_anomaly_detection(anomaly_snapshot=False, latest_snapshot_extension_days=0)
        self.svc.client.svctask.chanomalydetection.assert_called_once_with(anomalysnapshot="off",
                                                                           latestsnapshotextensiondays=0)

    def test_change_anomaly_detection_without_arguments_does_nothing(self):
        self.svc.change_anomaly_detection()
        self.svc.client.svctask.chanomalydetection.assert_not_called()

    def test_volume_group_snapshots_newest_first_with_status(self):
        concise = [Munch(id="1", time="250602202138"), Munch(id="2", time="250602202153")]
        self.svc.client.svcinfo.lsvolumegroupsnapshot.side_effect = [
            MagicMock(as_list=concise),
            MagicMock(as_single_element=Munch(id="2", name="snap2", time="250602202153", expiration_time="x",
                                              anomaly_status="anomaly_triggered")),
            MagicMock(as_single_element=Munch(id="1", name="snap1", time="250602202138", expiration_time="y",
                                              anomaly_status="retention_extended"))]
        snapshots = self.svc.get_volume_group_snapshots("vg0")
        self.assertEqual(["snap2", "snap1"], [snap.name for snap in snapshots])
        self.assertEqual(["anomaly_triggered", "retention_extended"], [snap.anomaly_status for snap in snapshots])

    def test_unsupported_system_has_no_snapshots(self):
        self.svc.client.svcinfo = Munch()
        self.assertFalse(self.svc.is_anomaly_detection_supported())
        self.assertEqual([], self.svc.get_volume_group_snapshots("vg0"))
        self.assertIsNone(self.svc.get_anomaly_detection_settings())

    def test_volume_group_exposes_anomaly_sequence_number(self):
        cli_volume_group = Munch(id="1", name="vg0", volume_count="0", anomaly_sequence_number="123")
        self.assertEqual("123", self.svc._generate_volume_group_response(cli_volume_group).anomaly_sequence_number)
        cli_volume_group = Munch(id="1", name="vg0", volume_count="0", anomaly_sequence_number="")
        self.assertIsNone(self.svc._generate_volume_group_response(cli_volume_group).anomaly_sequence_number)


if __name__ == '__main__':
    unittest.main()
