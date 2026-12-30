from dataclasses import dataclass, field, InitVar
from typing import Optional

from controllers.array_action.array_action_types import ObjectIds, VolumeGroupIds


@dataclass
class ArrayConnectionInfo:
    array_addresses: list
    user: str = field(repr=False)
    password: str = field(repr=False)
    system_id: str = None
    partition_name: str = None
    partition_vg: str = None
    port_set: str = None


@dataclass
class CommonIdInfo:
    array_type: str
    internal_id: InitVar[str]


@dataclass
class ObjectIdInfo(CommonIdInfo):
    system_id: str
    uid: InitVar[str]
    ids: ObjectIds = field(init=False)

    def __post_init__(self, internal_id, uid):
        self.ids = ObjectIds(internal_id=internal_id, uid=uid)


@dataclass
class VolumeGroupIdInfo(CommonIdInfo):
    name: InitVar[str]
    ids: VolumeGroupIds = field(init=False)

    def __post_init__(self, internal_id, name):
        self.ids = VolumeGroupIds(internal_id=internal_id, name=name)


@dataclass
class ObjectParameters:
    pool: str
    space_efficiency: str
    prefix: str
    io_group: str
    volume_group: str
    virt_snap_func: bool
    retention_minutes: Optional[int] = None


@dataclass
class VolumeGroupParameters:
    prefix: str
