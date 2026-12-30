from dataclasses import dataclass, field
from enum import IntEnum
from typing import Optional
from datetime import datetime, timedelta

from csi_general import replication_pb2 as pb2
from controllers.common.node_info import Initiators


@dataclass
class ArrayObject:
    name: str
    id: str
    internal_id: str
    array_type: str


@dataclass
class ThinVolume(ArrayObject):
    capacity_bytes: int
    source_id: str = ""


@dataclass
class Volume(ArrayObject):
    capacity_bytes: int
    id: str
    internal_id: str
    name: str
    array_address: str
    source_id: str
    array_type: str
    pool: str
    space_efficiency_aliases: set = field(default_factory=set)
    volume_group_id: str = None
    volume_group_name: str = None
    partition_name: str = None


@dataclass
class VolumeGroup(ArrayObject):
    volumes: list = field(default_factory=list)
    partition_name: str = None
    # Ransomware Threat Detection: error sequence number of an unfixed anomaly event, if one exists
    anomaly_sequence_number: str = None


@dataclass
class VolumeGroupSnapshotInfo:
    """A volume group snapshot as seen by Ransomware Threat Detection."""
    name: str
    id: str
    # "", "retention_extended" (last good copy), "anomalous" or "anomaly_triggered"
    anomaly_status: str = ""
    creation_time: str = ""
    expiration_time: str = ""


@dataclass
class AnomalyDetectionSettings:
    anomaly_snapshot: bool
    anomaly_snapshot_retention_days: int
    latest_snapshot_extension_days: int


@dataclass
class Snapshot(Volume):
    pool: str = None
    is_ready: bool = False
    partition_name: str = None


@dataclass
class Replication:
    name: str
    copy_type: str
    is_ready: bool
    replication_type: str
    is_primary: bool
    volume_group_id: str = None
    volume_group_name: str = None


@dataclass
class ReplicationRequest:
    volume_internal_id: str
    other_volume_internal_id: str
    other_system_id: str
    copy_type: str
    replication_type: str
    replication_policy: str = None


@dataclass
class Host:
    name: str
    connectivity_types: list = field(repr=False)
    nvme_nqns: list = field(default_factory=list, repr=False)
    fc_wwns: list = field(default_factory=list, repr=False)
    iscsi_iqns: list = field(default_factory=list, repr=False)
    initiators: Initiators = field(init=False)

    def __post_init__(self):
        self.initiators = Initiators(nvme_nqns=self.nvme_nqns, fc_wwns=self.fc_wwns, iscsi_iqns=self.iscsi_iqns)


@dataclass
class ObjectIds:
    internal_id: str = ''
    uid: str = ''

    def __bool__(self):
        return bool(self.internal_id or self.uid)


@dataclass
class VolumeGroupIds:
    internal_id: str = ''
    name: str = ''

    def __bool__(self):
        return bool(self.internal_id or self.name)


class ReplicationStatus(IntEnum):
    UNKNOWN = pb2.GetVolumeReplicationInfoResponse.UNKNOWN
    HEALTHY = pb2.GetVolumeReplicationInfoResponse.HEALTHY
    DEGRADED = pb2.GetVolumeReplicationInfoResponse.DEGRADED
    ERROR = pb2.GetVolumeReplicationInfoResponse.ERROR


@dataclass
class ReplicationInfo:
    last_sync_time: Optional[datetime] = None
    last_sync_duration: Optional[timedelta] = None
    last_sync_bytes: Optional[int] = None
    replication_status: ReplicationStatus = ReplicationStatus.UNKNOWN
    status_message: Optional[str] = None
