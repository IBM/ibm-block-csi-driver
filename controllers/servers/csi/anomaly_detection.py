"""
Ransomware Threat Detection (RTD) is a storage system feature: the storage system detects an anomalous workload on a
volume group, extends the retention of the last good volume group snapshot (anomaly_status "retention_extended") and
can trigger a volume group snapshot by itself (anomaly_status "anomaly_triggered").

This module only reads that state so that it can be used from Kubernetes.
"""
from dataclasses import dataclass, field

import controllers.servers.settings as servers_settings
import controllers.servers.utils as utils
from controllers.array_action.utils import convert_scsi_id_to_nguid
from controllers.common.csi_logger import get_stdout_logger

logger = get_stdout_logger()

ANOMALY_STATUS_RETENTION_EXTENDED = "retention_extended"
ANOMALY_STATUS_ANOMALY_TRIGGERED = "anomaly_triggered"


@dataclass
class VolumeGroupAnomalyState:
    volume_group_name: str
    supported: bool = True
    anomaly_sequence_number: str = ""
    last_good_snapshot: str = ""
    # CSI snapshot handle of the last good snapshot of the requested volume, usable for a pre-provisioned
    # VolumeSnapshotContent
    last_good_snapshot_handle: str = ""
    anomaly_triggered_snapshot: str = ""
    message: str = ""
    snapshots: list = field(default_factory=list)

    def to_volume_group_context(self):
        context = {}
        if self.anomaly_sequence_number:
            context[servers_settings.VOLUME_GROUP_CONTEXT_ANOMALY_SEQUENCE_NUMBER] = self.anomaly_sequence_number
        if self.last_good_snapshot:
            context[servers_settings.VOLUME_GROUP_CONTEXT_LAST_GOOD_SNAPSHOT] = self.last_good_snapshot
        if self.anomaly_triggered_snapshot:
            context[servers_settings.VOLUME_GROUP_CONTEXT_ANOMALY_TRIGGERED_SNAPSHOT] = \
                self.anomaly_triggered_snapshot
        return context


def _is_same_volume(volume_id, other_volume_id):
    return volume_id == other_volume_id or convert_scsi_id_to_nguid(volume_id) == other_volume_id \
        or volume_id == convert_scsi_id_to_nguid(other_volume_id)


def _find_last_good_snapshot_handle(mediator, snapshot_name, volume_uid, system_id):
    for member_volume_uid, snapshot in mediator.get_volume_group_snapshot_members(snapshot_name):
        if _is_same_volume(volume_uid, member_volume_uid):
            return utils.get_snapshot_id(snapshot, system_id)
    return ""


def get_volume_group_anomaly_state(mediator, volume_group_name, volume_uid=None, system_id=None):
    """
    Reads the RTD state of a volume group from the storage system.

    volume_uid: when given, the handle of the last good snapshot of that volume is resolved as well.
    """
    if not hasattr(mediator, "is_anomaly_detection_supported") or not mediator.is_anomaly_detection_supported():
        return VolumeGroupAnomalyState(volume_group_name=volume_group_name, supported=False,
                                       message="the storage system does not support ransomware threat detection")

    volume_group = mediator.get_volume_group(volume_group_name)
    state = VolumeGroupAnomalyState(volume_group_name=volume_group_name,
                                    anomaly_sequence_number=str(volume_group.anomaly_sequence_number or ""))

    state.snapshots = mediator.get_volume_group_snapshots(volume_group_name)  # newest first
    for snapshot in state.snapshots:
        if snapshot.anomaly_status == ANOMALY_STATUS_RETENTION_EXTENDED and not state.last_good_snapshot:
            state.last_good_snapshot = snapshot.name
        elif snapshot.anomaly_status == ANOMALY_STATUS_ANOMALY_TRIGGERED and not state.anomaly_triggered_snapshot:
            state.anomaly_triggered_snapshot = snapshot.name

    if state.last_good_snapshot and volume_uid:
        state.last_good_snapshot_handle = _find_last_good_snapshot_handle(
            mediator, state.last_good_snapshot, volume_uid, system_id)
        if not state.last_good_snapshot_handle:
            state.message = "volume has no snapshot in the last good volume group snapshot {}".format(
                state.last_good_snapshot)
    return state
