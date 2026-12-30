from collections import defaultdict
from io import StringIO
from random import choice, randint
from datetime import datetime, timedelta, timezone
import time
from threading import Lock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import os
from packaging.version import Version
from pysvc import errors as svc_errors
from pysvc.unified.client import connect
from pysvc.unified.clispec import escape_shell_arg
from pysvc.unified.response import CLIFailureError, SVCResponse
from retry import retry

from controllers.servers.host_definer import settings
from controllers.common.config import config
import controllers.array_action.errors as array_errors
import controllers.array_action.settings as array_settings
from controllers.array_action.registration_cache import SVC_REGISTRATION_CACHE
from controllers.array_action import svc_messages
import controllers.servers.settings as controller_settings
from controllers.servers.csi.decorators import register_csi_plugin
from controllers.array_action.array_action_types import (Volume, Snapshot, Replication, Host,
                                                         VolumeGroup, ThinVolume, ReplicationInfo,
                                                         ReplicationStatus, VolumeGroupSnapshotInfo,
                                                         AnomalyDetectionSettings)
from controllers.array_action.array_mediator_abstract import ArrayMediatorAbstract
from controllers.array_action.utils import ClassProperty, convert_scsi_id_to_nguid, is_connectivity_type_nvme
from controllers.array_action.volume_group_interface import VolumeGroupInterface
from controllers.common import settings as common_settings
from controllers.common.csi_logger import get_stdout_logger
from controllers.servers.utils import (get_connectivity_type_ports,
                                       split_string,
                                       is_call_home_enabled,
                                       get_odf_call_home_version,
                                       get_volume_id)
from controllers.servers.settings import UNIQUE_KEY_KEY
from controllers.servers.errors import ValidationException
from controllers.servers import messages

array_connections_dict = {}
logger = get_stdout_logger()

# Final sync progress of Ramen EAR demote: (storage endpoint, volume group id) -> state.
# Module level so that all the pooled connections to a storage share it.
_ear_demote_states = {}
_ear_demote_states_lock = Lock()

OBJ_NOT_FOUND = 'CMMVC5753E'
SNAPSHOT_NOT_EXIST = 'CMMVC9755E'
NAME_NOT_EXIST_OR_MEET_RULES = 'CMMVC5754E'
NON_ASCII_CHARS = 'CMMVC6017E'
MAX_VOLUME_GROUP_SNAPSHOTS_TO_INSPECT = 50
INVALID_NAME = 'CMMVC6527E'
TOO_MANY_CHARS = 'CMMVC5738E'
VALUE_TOO_LONG = 'CMMVC5703E'
OBJECT_NOT_OF_TYPE_OF_HOST = 'CMMVC9699E'
ENTITY_DOES_NOT_EXIST = 'CMMVC5868E'
INVALID_FILTER_VALUE = 'CMMVC5741E'
SPECIFIED_OBJ_NOT_EXIST = 'CMMVC5804E'
LUN_ALREADY_IN_USE = 'CMMVC5879E'
VOL_ALREADY_UNMAPPED = 'CMMVC5842E'
OBJ_ALREADY_EXIST = 'CMMVC6035E'
FC_PORT_IS_NOT_VALID = 'CMMVC5867E'
ISCSI_PORT_IS_NOT_VALID = 'CMMVC6578E'
NVME_PORT_IS_ALREADY_ASSIGNED = 'CMMVC9328E'
FCMAP_ALREADY_EXIST = 'CMMVC6466E'
FCMAP_ALREADY_COPYING = 'CMMVC5907E'
FCMAP_ALREADY_IN_THE_STOPPED_STATE = 'CMMVC5912E'
VOL_NOT_FOUND = 'CMMVC8957E'
POOL_NOT_MATCH_VOL_SPACE_EFFICIENCY = 'CMMVC9292E'
NOT_CHILD_POOL = 'CMMVC9760E'
NOT_REDUCTION_POOL = 'CMMVC9301E'
NOT_ENOUGH_EXTENTS_IN_POOL_EXPAND = 'CMMVC5860E'
NOT_ENOUGH_EXTENTS_IN_POOL_CREATE = 'CMMVC8710E'
NOT_VALID_IO_GROUP = 'CMMVC5729E'
NOT_SUPPORTED_PARAMETER = 'CMMVC5709E'
CANNOT_CHANGE_HOST_PROTOCOL_BECAUSE_OF_MAPPED_PORTS = 'CMMVC9331E'
COMMAND_NOT_SUPPORTED = 'CMMVC7205E'
LUN_ID_IS_NOT_VALID = 'CMMVC5844E'
EAR_PROMOTE_REMOTE_NOT_READY = 'CMMVC1150E'
EAR_PROMOTE_REMOTE_INTERNAL_ERROR = 'CMMVC9913E'
EAR_PROMOTE_REMOTE_NOT_INDEPENDENT = "CMMVC9932E"
EAR_PROMOTE_DIVERGED_COPY_NOT_SYNCED = "CMMVC1149E"
REPLICATION_POLICY_NOT_IN_VG_PARTITION = "CMMVC1263E"
REPLICATION_POLICY_NOT_APPLICABLE_TO_PARTITION_VG = "CMMVC1290E"
EAR_PROMOTE_REMOTE_PARTNERSHIP_UNAVAILABLE = "CMMVC9901E"
EAR_PROMOTE_REMOTE_UNREACHABLE = "CMMVC9949E"

HOST_NQN = 'nqn'
HOST_PROTOCOL = 'protocol'
HOST_WWPN = 'WWPN'
HOST_ISCSI_NAME = 'iscsi_name'
HOST_PORTSET_ID = 'portset_id'
LIST_HOSTS_CMD_FORMAT = 'lshost {HOST_NAME};echo;'
HOSTS_LIST_ERR_MSG_MAX_LENGTH = 300

LUN_INTERVAL = 128

FCMAP_STATUS_DONE = 'idle_or_copied'

YES = 'yes'

ENDPOINT_TYPE_SOURCE = 'source'
ENDPOINT_TYPE_TARGET = 'target'

ENDPOINT_TYPE_MASTER = 'master'
ENDPOINT_TYPE_AUX = 'aux'


def is_warning_message(exception):
    """ Return True if the exception message is warning """
    info_seperated_by_quotation = str(exception).split('"')
    message = info_seperated_by_quotation[1]
    word_in_message = message.split()
    message_tag = word_in_message[0]
    if message_tag[-1] == 'W':
        return True
    return False


def _get_space_efficiency_kwargs(space_efficiency):
    if space_efficiency:
        space_efficiency = space_efficiency.lower()
        if space_efficiency == common_settings.SPACE_EFFICIENCY_THIN:
            return {'thin': True}
        if space_efficiency == common_settings.SPACE_EFFICIENCY_COMPRESSED:
            return {'compressed': True}
        if space_efficiency == common_settings.SPACE_EFFICIENCY_DEDUPLICATED_THIN:
            return {'deduplicated': True, 'thin': True}
        if space_efficiency in (common_settings.SPACE_EFFICIENCY_DEDUPLICATED,
                                common_settings.SPACE_EFFICIENCY_DEDUPLICATED_COMPRESSED):
            return {'deduplicated': True, 'compressed': True}
    return {}


def _is_space_efficiency_matches_source(parameter_space_efficiency, array_space_efficiency):
    return (not parameter_space_efficiency and array_space_efficiency == common_settings.SPACE_EFFICIENCY_THICK) or \
           (parameter_space_efficiency and parameter_space_efficiency == array_space_efficiency)


def build_create_volume_in_volume_group_kwargs(pool, io_group, source_id):
    cli_kwargs = {
        'type': 'clone',
        'fromsnapshotid': source_id,
        'pool': pool
    }
    if io_group:
        cli_kwargs['iogroup'] = io_group
    return cli_kwargs


def _add_port_to_command_kwargs(connectivity_type, port, cli_kwargs):
    if is_connectivity_type_nvme(connectivity_type):
        cli_kwargs['nqn'] = port
    elif connectivity_type == array_settings.FC_CONNECTIVITY_TYPE:
        cli_kwargs['fcwwpn'] = port
    elif connectivity_type == array_settings.ISCSI_CONNECTIVITY_TYPE:
        cli_kwargs['iscsiname'] = port
    else:
        raise array_errors.UnsupportedConnectivityTypeError(connectivity_type)
    return cli_kwargs


def build_create_host_kwargs(host_name, connectivity_type, port, io_group, partition_name, port_set):
    cli_kwargs = {'name': host_name}
    cli_kwargs = _add_port_to_command_kwargs(connectivity_type, port, cli_kwargs)
    if connectivity_type == array_settings.NVME_OVER_FC_CONNECTIVITY_TYPE:
        cli_kwargs['protocol'] = 'fcnvme'
    elif connectivity_type == array_settings.NVME_OVER_TCP_CONNECTIVITY_TYPE:
        cli_kwargs['protocol'] = 'tcpnvme'

    if io_group:
        cli_kwargs['iogrp'] = io_group
    else:
        if not partition_name:
            cli_kwargs['iogrp'] = common_settings.FULL_IO_GROUP

    if not port_set:
        port_set = os.getenv(settings.PORT_SET_ENV_VAR)
    if port_set:
        logger.info("host {} in partition {} is created with port set {}".format(host_name, partition_name, port_set))
        cli_kwargs['portset'] = port_set
    if partition_name:
        cli_kwargs['partition'] = partition_name
    return cli_kwargs


def build_host_port_command_kwargs(host_name, connectivity_type, port):
    cli_kwargs = {'host_name': host_name}
    return _add_port_to_command_kwargs(connectivity_type, port, cli_kwargs)


def build_kwargs_from_parameters(space_efficiency, pool_name, io_group,
                                 volume_group, volume_name, volume_size):
    cli_kwargs = {}
    cli_kwargs.update({
        'name': volume_name,
        'unit': 'b',
        'size': volume_size,
        'pool': pool_name
    })
    space_efficiency_kwargs = _get_space_efficiency_kwargs(space_efficiency)
    cli_kwargs.update(space_efficiency_kwargs)
    if io_group:
        cli_kwargs['iogrp'] = io_group
    if volume_group:
        cli_kwargs['volumegroup'] = volume_group
    return cli_kwargs


def build_create_replication_kwargs(master_cli_volume_id, aux_cli_volume_id, other_system_id, copy_type):
    cli_kwargs = {
        'master': master_cli_volume_id,
        'aux': aux_cli_volume_id,
        'cluster': other_system_id,
    }
    if copy_type == array_settings.REPLICATION_COPY_TYPE_ASYNC:
        cli_kwargs.update({'global': True})
    return cli_kwargs


def build_start_replication_kwargs(rcrelationship_id, primary_endpoint_type, force):
    cli_kwargs = {'object_id': rcrelationship_id}
    if primary_endpoint_type:
        cli_kwargs.update({'primary': primary_endpoint_type})
    if force:
        cli_kwargs.update({'force': True})
    return cli_kwargs


def build_stop_replication_kwargs(rcrelationship_id, add_access):
    cli_kwargs = {'object_id': rcrelationship_id}
    if add_access:
        cli_kwargs.update({'access': True})
    return cli_kwargs


def build_change_host_protocol_kwargs(host_name, protocol):
    return {
        'object_id': host_name,
        'protocol': protocol
    }


def build_register_plugin_kwargs(unique_key, metadata, version):
    cli_kwargs = {
        UNIQUE_KEY_KEY: unique_key,
        array_settings.VERSION_KEY: version
    }
    if metadata:
        cli_kwargs[array_settings.METADATA_KEY] = metadata
    return cli_kwargs


def _get_cli_volume_space_efficiency_aliases(cli_volume):
    logger.info("cli_volume {}".format(str(cli_volume)))
    space_efficiency_aliases = {common_settings.SPACE_EFFICIENCY_THICK, ''}
    if cli_volume.se_copy == YES:
        space_efficiency_aliases = {common_settings.SPACE_EFFICIENCY_THIN}
    if cli_volume.compressed_copy == YES:
        space_efficiency_aliases = {common_settings.SPACE_EFFICIENCY_COMPRESSED}
    if hasattr(cli_volume, "deduplicated_copy"):
        if cli_volume.deduplicated_copy == YES:
            if cli_volume.se_copy == YES:
                space_efficiency_aliases = {common_settings.SPACE_EFFICIENCY_DEDUPLICATED_THIN}
            else:
                space_efficiency_aliases = {common_settings.SPACE_EFFICIENCY_DEDUPLICATED_COMPRESSED,
                                            common_settings.SPACE_EFFICIENCY_DEDUPLICATED}
    return space_efficiency_aliases


def _get_ssh_port_from_environment():
    return int(os.environ.get('SVC_SSH_PORT', '22'))


# Optional SSH keepalive settings. Maps an environment variable to the matching pysvc connect() argument.
# The operator sets these variables only to valid values (a positive integer up to a maximum),
# so the values are not validated here. The unit is part of each name (_SECONDS, _MS),
# except for the probe count.
# pysvc defaults:
#   SVC_SSH_KEEPALIVE_INTERVAL_SECONDS - 15
#   SVC_TCP_KEEPIDLE_SECONDS           - 15
#   SVC_TCP_KEEPINTVL_SECONDS          - 5
#   SVC_TCP_KEEPCNT                    - number of probes, 3
#   SVC_TCP_USER_TIMEOUT_MS            - 30000
SSH_KEEPALIVE_ENV_VARS = {
    'SVC_SSH_KEEPALIVE_INTERVAL_SECONDS': 'keepalive_interval',
    'SVC_TCP_KEEPIDLE_SECONDS': 'tcp_keepidle',
    'SVC_TCP_KEEPINTVL_SECONDS': 'tcp_keepintvl',
    'SVC_TCP_KEEPCNT': 'tcp_keepcnt',
    'SVC_TCP_USER_TIMEOUT_MS': 'tcp_user_timeout',
}


def _get_ssh_keepalive_options_from_environment():
    """Return the keepalive options that are set in the environment.

    A missing or empty value is left out, so pysvc uses its default for it.
    """
    options = {}
    for env_var, option_name in SSH_KEEPALIVE_ENV_VARS.items():
        value = os.environ.get(env_var)
        if value:
            options[option_name] = int(value)
    return options


class SVCArrayMediator(ArrayMediatorAbstract, VolumeGroupInterface):
    ARRAY_ACTIONS = {}
    BLOCK_SIZE_IN_BYTES = 512
    MAX_LUN_NUMBER = 511
    MAX_LUN_NUMBER_INCREMENT = 512
    MIN_LUN_NUMBER = 0
    MIN_SUPPORTED_VERSION = '7.8'

    @ClassProperty
    def array_type(self):
        return common_settings.ARRAY_TYPE_SVC

    @ClassProperty
    def port(self):
        return _get_ssh_port_from_environment()

    @classmethod
    def is_custom_port(cls):
        return _get_ssh_port_from_environment() != 22

    @ClassProperty
    def max_object_name_length(self):
        return 63

    @ClassProperty
    def max_object_prefix_length(self):
        return 20

    @ClassProperty
    def max_connections(self):
        return 2

    @ClassProperty
    def minimal_volume_size_in_bytes(self):
        return 512  # 512 Bytes

    @ClassProperty
    def maximal_volume_size_in_bytes(self):
        return 256 * 1024 * 1024 * 1024 * 1024

    @ClassProperty
    def max_lun_retries(self):
        return 10

    @ClassProperty
    def default_object_prefix(self):
        return "CSI"

    def __init__(self, user, password, endpoint):
        super().__init__(user, password, endpoint)
        self.client = None
        # SVC only accept one IP address
        if len(endpoint) == 0 or len(endpoint) > 1:
            logger.error("SVC only support one cluster IP")
            raise array_errors.StorageManagementIPsNotSupportError(
                endpoint)
        self.endpoint = self.endpoint[0]
        self._cluster = None

        logger.debug("in init")
        self._connect()

    def _connect(self):
        logger.debug("Connecting to SVC {0}".format(self.endpoint))
        try:
            self.client = connect(self.endpoint, username=self.user,
                                  password=self.password, port=self.port,
                                  **_get_ssh_keepalive_options_from_environment())
            if Version(self._code_level) < Version(self.MIN_SUPPORTED_VERSION):
                raise array_errors.UnsupportedStorageVersionError(
                    self._code_level, self.MIN_SUPPORTED_VERSION
                )
        except (svc_errors.IncorrectCredentials,
                svc_errors.StorageArrayClientException):
            raise array_errors.CredentialsError(self.endpoint)

    def disconnect(self):
        if self.client:
            self.client.close()

    @property
    def _system_info(self):
        if self._cluster is None:
            try:
                for cluster in self.client.svcinfo.lssystem():
                    if cluster.location == 'local':
                        self._cluster = cluster
            except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
                logger.debug("Error running lssystem")
                raise ex
        return self._cluster

    @property
    def _code_level(self):
        return self._system_info.code_level.split(None, 1)[0]

    @property
    def identifier(self):
        return self._system_info.id_alias

    def is_active(self):
        return self.client.transport.transport.get_transport().is_active()

    def _get_partition_name_of_cli_volume(self, cli_volume):
        if not getattr(cli_volume, 'volume_group_name', None):
            return None
        cli_volume_group = self._lsvolumegroup(cli_volume.volume_group_name)
        if cli_volume_group is not None and hasattr(cli_volume_group, "partition_name") \
                and cli_volume_group.partition_name:
            return cli_volume_group.partition_name
        return None

    def _generate_volume_response(self, cli_volume, is_virt_snap_func=False):
        pool = self._get_volume_pool(cli_volume)
        source_id = None
        partition_name = self._get_partition_name_of_cli_volume(cli_volume)
        if partition_name:
            source_id = self._get_wwn_by_volume_name_if_exists(cli_volume.source_volume_name)
        elif not is_virt_snap_func:
            source_id = self._get_source_volume_wwn_if_exists(cli_volume)
        space_efficiency = _get_cli_volume_space_efficiency_aliases(cli_volume)
        return Volume(
            capacity_bytes=int(cli_volume.capacity),
            id=cli_volume.vdisk_UID,
            internal_id=cli_volume.id,
            name=cli_volume.name,
            array_address=self.endpoint,
            pool=pool,
            source_id=source_id,
            array_type=self.array_type,
            space_efficiency_aliases=space_efficiency,
            volume_group_id=cli_volume.volume_group_id,
            volume_group_name=cli_volume.volume_group_name,
            partition_name=partition_name
        )

    def _generate_snapshot_response_from_cli_volume(self, cli_volume, source_id, partition_name):
        return self._generate_snapshot_response(cli_volume.capacity, cli_volume.name, source_id, cli_volume.id,
                                                cli_volume.vdisk_UID,
                                                partition_name)

    def _generate_snapshot_response_from_cli_snapshot(self, cli_snapshot, source_cli_volume):
        # The snapshot name is used as the snapshot uid, so that a reused internal snapshot id can be detected
        return self._generate_snapshot_response(source_cli_volume.capacity, cli_snapshot.snapshot_name,
                                                source_cli_volume.vdisk_UID, cli_snapshot.snapshot_id,
                                                cli_snapshot.snapshot_name, None)

    def _generate_snapshot_response(self, capacity, name, source_id, internal_id, vdisk_uid='', partition_name=None):
        return Snapshot(
            capacity_bytes=int(capacity),
            name=name,
            source_id=source_id,
            internal_id=internal_id,
            id=vdisk_uid,
            array_address=self.endpoint,
            is_ready=True,
            array_type=self.array_type,
            partition_name=partition_name
        )

    def _generate_snapshot_response_with_verification(self, cli_object):
        partition_name = self._get_partition_name_of_cli_volume(cli_object)
        if partition_name:
            # Convert cli_volume from concise to full view for the source_ fields
            cli_vol = self._get_cli_volume(cli_object.name)
            if cli_vol is None:
                raise array_errors.ObjectNotFoundError(cli_object.id)
            cli_object = cli_vol
            source_id = self._get_wwn_by_volume_name_if_exists(cli_object.source_volume_name)
            return self._generate_snapshot_response_from_cli_volume(cli_object, source_id, partition_name)
        if not cli_object.FC_id:
            logger.error("FlashCopy Mapping not found for target volume: {}".format(cli_object.name))
            raise array_errors.ExpectedSnapshotButFoundVolumeError(cli_object.name, self.endpoint)
        fcmap = self._get_fcmap_as_target_if_exists(cli_object.name)
        if fcmap is None or fcmap.copy_rate != '0':
            raise array_errors.ExpectedSnapshotButFoundVolumeError(cli_object.name, self.endpoint)
        source_id = self._get_wwn_by_volume_name_if_exists(fcmap.source_vdisk_name)
        return self._generate_snapshot_response_from_cli_volume(cli_object, source_id, None)

    def _lsvdisk_single_element(self, **kwargs):
        lsvdisk_response = self._lsvdisk(**kwargs)
        if lsvdisk_response is None:
            return None
        return lsvdisk_response.as_single_element

    def _lsvdisk_list(self, **kwargs):
        lsvdisk_response = self._lsvdisk(**kwargs)
        if lsvdisk_response is None:
            return None
        return lsvdisk_response.as_list

    def _lsvdisk(self, **kwargs):
        kwargs['bytes'] = True
        try:
            return self.client.svcinfo.lsvdisk(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if (OBJ_NOT_FOUND in ex.my_message or
                    NAME_NOT_EXIST_OR_MEET_RULES in ex.my_message):
                logger.info("volume not found")
                return None
            if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, VALUE_TOO_LONG, INVALID_FILTER_VALUE)):
                raise array_errors.InvalidArgumentError(ex.my_message)
            raise ex

    def _lsvolumegroup(self, id_or_name, not_exist_err=False):
        try:
            return self.client.svcinfo.lsvolumegroup(object_id=id_or_name).as_single_element
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if (SPECIFIED_OBJ_NOT_EXIST in ex.my_message or
                    NAME_NOT_EXIST_OR_MEET_RULES in ex.my_message):
                logger.info("volume group {} was not found".format(id_or_name))
                if not_exist_err:
                    raise array_errors.ObjectNotFoundError(id_or_name)
                return None
            if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, VALUE_TOO_LONG)):
                raise array_errors.InvalidArgumentError(ex.my_message)
            raise ex

    def _format_cli_args(self, cli_kwargs):
        return ' '.join(f'-{k} {v}' for k, v in cli_kwargs.items())

    def _chvolumegroup(self, id_or_name, **cli_kwargs):
        try:
            self.client.svctask.chvolumegroup(object_id=id_or_name, **cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running chvolumegroup -object_id {} {}".format(id_or_name,
                                                                               self._format_cli_args(cli_kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning(
                    "exception encountered while changing volume group '{}': {}".format(cli_kwargs, ex.my_message))
            else:
                if OBJ_ALREADY_EXIST in ex.my_message:
                    raise array_errors.VolumeAlreadyExists(cli_kwargs, self.endpoint)
                raise ex

    def _lsvolumegroupreplication(self, id_or_name):
        try:
            return self.client.svcinfo.lsvolumegroupreplication(object_id=id_or_name).as_single_element
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if (SPECIFIED_OBJ_NOT_EXIST in ex.my_message or
                    NAME_NOT_EXIST_OR_MEET_RULES in ex.my_message):
                logger.info("volume group replication {} was not found".format(id_or_name))
                return None
            if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, VALUE_TOO_LONG)):
                raise array_errors.InvalidArgumentError(ex.my_message)
            raise ex

    def _chvolumegroupreplication(self, id_or_name, **cli_kwargs):
        try:
            self.client.svctask.chvolumegroupreplication(object_id=id_or_name, **cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running chvolumegroupreplication -object_id {} {}".
                         format(id_or_name, self._format_cli_args(cli_kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning(
                    "exception encountered while changing volume parameters '{}': {}".format(cli_kwargs, ex.my_message))
            else:
                if OBJ_ALREADY_EXIST in ex.my_message:
                    raise array_errors.VolumeAlreadyExists(cli_kwargs, self.endpoint)
                raise ex

    def _get_cli_volume(self, volume_name, not_exist_err=True):
        cli_volume = self._lsvdisk_single_element(object_id=volume_name)
        if not cli_volume and not_exist_err:
            raise array_errors.ObjectNotFoundError(volume_name)
        return cli_volume

    def _get_cli_volume_if_exists(self, volume_name):
        cli_volume = self._get_cli_volume(volume_name, not_exist_err=False)
        logger.debug("cli volume returned : {}".format(cli_volume))
        return cli_volume

    def _get_fcmap_as_target_if_exists(self, volume_name):
        fcmaps_as_target = self._get_fcmaps(volume_name, ENDPOINT_TYPE_TARGET)
        if len(fcmaps_as_target) != 1:
            return None
        return fcmaps_as_target[0]

    def _get_fcmaps_as_source_if_exist(self, volume_name):
        return self._get_fcmaps(volume_name, ENDPOINT_TYPE_SOURCE)

    def _get_source_volume_wwn_if_exists(self, target_cli_object):
        fcmap = self._get_fcmap_as_target_if_exists(target_cli_object.name)
        if not fcmap:
            return None
        if self._is_in_remote_copy_relationship(fcmap):
            return None
        source_volume_name = fcmap.source_vdisk_name
        return self._get_wwn_by_volume_name_if_exists(source_volume_name)

    def _get_volume_pools(self, cli_volume):
        pool = cli_volume.mdisk_grp_name
        if isinstance(pool, list):
            pool_names = pool[:]
            pool_names.remove('many')
            return pool_names
        return [pool]

    def _get_volume_pool(self, cli_volume):
        pools = self._get_volume_pools(cli_volume)
        return ':'.join(pools)

    def get_volume(self, name, pool, is_virt_snap_func):
        cli_volume = self._get_cli_volume(name)
        return self._generate_volume_response(cli_volume, is_virt_snap_func)

    def _is_chvolume_supported(self):
        return hasattr(self.client.svctask, "chvolume")

    def _get_object_fcmaps(self, object_name):
        all_fcmaps = []
        fcmap_as_target = self._get_fcmap_as_target_if_exists(object_name)
        if fcmap_as_target:
            all_fcmaps.append(fcmap_as_target)
        all_fcmaps.extend(self._get_fcmaps_as_source_if_exist(object_name))
        return all_fcmaps

    def expand_volume(self, volume_id, required_bytes, partition_name=None):
        logger.info("Expanding volume with id : {0} to {1} bytes".format(volume_id, required_bytes))
        cli_volume = self._get_cli_volume_by_wwn(volume_id, not_exist_err=True)
        volume_name = cli_volume.name
        current_size = int(cli_volume.capacity)
        final_size = self._convert_size_bytes(required_bytes)
        if final_size < current_size:
            raise array_errors.InvalidArgumentError("New volume size smaller than current")
        increase_in_bytes = final_size - current_size
        command = ""
        try:
            if self._is_chvolume_supported():
                command = "chvolume"
                self.client.svctask.chvolume(size=final_size, unit='b', vdisk_id=volume_name)
            else:
                fcmaps = self._get_object_fcmaps(volume_name)
                is_hyperswap = any(self._is_in_remote_copy_relationship(fcmap) for fcmap in fcmaps)
                if is_hyperswap:
                    command = "expandvolume"
                    self.client.svctask.expandvolume(object_id=volume_name, unit='b', size=increase_in_bytes)
                else:
                    command = "expandvdisksize"
                    self.client.svctask.expandvdisksize(vdisk_id=volume_name, unit='b', size=increase_in_bytes)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running {} -unit b -size {} -{} {}".format(
                command,
                final_size if command == "chvolume" else increase_in_bytes,
                "object_id" if command == "expandvolume" else "vdisk_id", volume_name))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during volume expansion of {}: {}".format(volume_name,
                                                                                                ex.my_message))
            else:
                logger.error("Failed to expand volume {}".format(volume_name))
                if OBJ_NOT_FOUND in ex.my_message or VOL_NOT_FOUND in ex.my_message:
                    raise array_errors.ObjectNotFoundError(volume_name)
                if NOT_ENOUGH_EXTENTS_IN_POOL_EXPAND in ex.my_message:
                    raise array_errors.NotEnoughSpaceInPool(id_or_name=cli_volume.mdisk_grp_name)
                raise ex

        logger.info(
            "Finished volume expansion with {0}. id : {1}. volume expanded to {2} bytes".format(
                command, volume_id, final_size))

    def _get_fcmaps(self, volume_name, endpoint_type):
        """
        Args:
            endpoint_type : 'source' or 'target'
        """
        filter_value = '{0}_vdisk_name={1}'.format(endpoint_type, volume_name)
        try:
            return self.client.svcinfo.lsfcmap(filtervalue=filter_value).as_list
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running lsfcmap -filtervalue {}".format(filter_value))
            raise ex

    def validate_supported_space_efficiency(self, space_efficiency):
        logger.debug("validate_supported_space_efficiency for "
                     "space efficiency : {0}".format(space_efficiency))
        if (space_efficiency and space_efficiency.lower() not in
                [common_settings.SPACE_EFFICIENCY_THIN, common_settings.SPACE_EFFICIENCY_THICK,
                 common_settings.SPACE_EFFICIENCY_COMPRESSED,
                 common_settings.SPACE_EFFICIENCY_DEDUPLICATED,
                 common_settings.SPACE_EFFICIENCY_DEDUPLICATED_THIN,
                 common_settings.SPACE_EFFICIENCY_DEDUPLICATED_COMPRESSED]):
            logger.error("space efficiency value is not "
                         "supported {0}".format(space_efficiency))
            raise array_errors.SpaceEfficiencyNotSupported(
                space_efficiency)

        logger.info("Finished validate_supported_space_efficiency")

    def _convert_size_bytes(self, size_in_bytes):
        # SVC volume size must be the multiple of 512 bytes
        ret = size_in_bytes % self.BLOCK_SIZE_IN_BYTES
        if ret > 0:
            return size_in_bytes - ret + 512
        return size_in_bytes

    def _get_wwn_by_volume_name_if_exists(self, volume_name):
        cli_volume = self._get_cli_volume_if_exists(volume_name)
        if not cli_volume:
            return None

        wwn = cli_volume.vdisk_UID
        logger.debug("found wwn : {0}".format(wwn))
        return wwn

    def _lsvdisk_by_uid(self, vdisk_uid):
        filter_value = 'vdisk_UID=' + vdisk_uid
        return self._lsvdisk_single_element(filtervalue=filter_value)

    def _get_cli_volume_by_wwn(self, volume_id, not_exist_err=False):
        cli_volume = self._lsvdisk_by_uid(volume_id)
        if not cli_volume:
            volume_nguid = convert_scsi_id_to_nguid(volume_id)
            cli_volume = self._lsvdisk_by_uid(volume_nguid)
        if not cli_volume and not_exist_err:
            raise array_errors.ObjectNotFoundError(volume_id)
        return cli_volume

    def _get_volume_name_by_wwn_if_exists(self, volume_id):
        cli_volume = self._get_cli_volume_by_wwn(volume_id)
        if not cli_volume:
            return None
        vol_name = cli_volume.name
        logger.debug("found volume name : {0}".format(vol_name))
        return vol_name

    def _get_volume_name_by_wwn(self, volume_id):
        vol_name = self._get_volume_name_by_wwn_if_exists(volume_id)
        if not vol_name:
            raise array_errors.ObjectNotFoundError(volume_id)
        return vol_name

    def _get_volume_internal_id_from_uid(self, uid):
        if not uid:
            raise array_errors.ObjectNotFoundError(uid)
        logger.info("internal_id not in volume handle, resolving using uid '{}'".format(uid))
        cli_volume = self._get_cli_volume_by_wwn(uid, not_exist_err=True)
        return cli_volume.id

    def _create_cli_volume(self, name, size_in_bytes, space_efficiency, pool, io_group, volume_group=None):
        logger.info("creating volume with name : {}. size : {} . in pool : {} with parameters : {}".format(
            name, size_in_bytes, pool, space_efficiency))
        try:
            size = self._convert_size_bytes(size_in_bytes)
            cli_kwargs = build_kwargs_from_parameters(space_efficiency, pool, io_group,
                                                      volume_group, name, size)
            self.client.svctask.mkvolume(**cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running mkvolume {}".format(self._format_cli_args(cli_kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during creation of volume {0}: {1}".format(name,
                                                                                                 ex.my_message))
            else:
                logger.error("Cannot create volume {0}, Reason is: {1}".format(name, ex))
                if OBJ_ALREADY_EXIST in ex.my_message:
                    raise array_errors.VolumeAlreadyExists(name, self.endpoint)
                if NAME_NOT_EXIST_OR_MEET_RULES in ex.my_message:
                    raise array_errors.InvalidArgumentError(ex.my_message)
                if POOL_NOT_MATCH_VOL_SPACE_EFFICIENCY in ex.my_message or NOT_REDUCTION_POOL in ex.my_message:
                    raise array_errors.PoolDoesNotMatchSpaceEfficiency(pool, space_efficiency, ex)
                if NOT_ENOUGH_EXTENTS_IN_POOL_CREATE in ex.my_message:
                    raise array_errors.NotEnoughSpaceInPool(id_or_name=pool)
                if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, INVALID_NAME, TOO_MANY_CHARS)):
                    raise array_errors.InvalidArgumentError(ex.my_message)
                raise ex
        logger.info("finished creating cli volume : {}".format(name))

    @retry(svc_errors.StorageArrayClientException, tries=5, delay=1)
    def _rollback_copy_to_target_volume(self, target_volume_name):
        self._delete_unstarted_fcmap_if_exists(target_volume_name)

    def _copy_to_target_volume(self, target_volume_name, source_volume_name):
        logger.debug("copying volume {0} data to volume {1}.".format(source_volume_name,
                                                                     target_volume_name))
        try:
            return self._create_and_start_fcmap(source_volume_name, target_volume_name, is_copy=True)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error("Failed to copy to '{0}': {1}".format(target_volume_name, ex))
            logger.info("rolling back copy to '{0}'".format(target_volume_name))
            self._rollback_copy_to_target_volume(target_volume_name)
            raise ex

    def copy_to_existing_volume(self, volume_id, source_id, source_capacity_in_bytes,
                                minimum_volume_size_in_bytes):
        source_name = self._get_volume_name_by_wwn(source_id)
        target_volume_name = self._get_volume_name_by_wwn(volume_id)
        self._copy_to_target_volume(target_volume_name, source_name)

    def _create_volume_group(self, name, partition_name):
        if partition_name:
            return self._mkvolumegroup(name=name, partition=partition_name)
        return self._mkvolumegroup(name=name)

    def _is_stretch_pool(self, pool):
        if ":" not in pool:
            return False
        first_pool, second_pool = pool.split(":", 1)
        return not self._is_child_pool(second_pool, first_pool)

    def _create_volume_in_volume_group(self, name, pool, io_group, source_id):
        cli_kwargs = build_create_volume_in_volume_group_kwargs(pool, io_group, source_id)
        self._mkvolumegroup(name, **cli_kwargs)

    def _fix_creation_side_effects(self, name, cli_volume_id, volume_group):
        self._change_volume_group(None, cli_volume_id, volume_group)
        self._rmvolumegroup(name)
        self._rename_volume(cli_volume_id, name)

    def _add_vdisk_copies(self, is_stretch, pool, vdisk_id):
        if not is_stretch:
            return
        pools = pool.split(":")
        for additional_pool in pools[1:]:
            logger.info("adding vdisk copy to pool: {}".format(additional_pool))
            self.client.svctask.addvdiskcopy(mdiskgrp=additional_pool, vdisk_id=vdisk_id)

    def _create_cli_volume_from_snapshot(self, name, pool, io_group, volume_group, source_id):
        logger.info("creating volume from snapshot. pool: {}".format(pool))
        is_stretch = self._is_stretch_pool(pool)
        vg_pool = pool.split(":")[0] if is_stretch else pool
        try:
            self._create_volume_in_volume_group(name, vg_pool, io_group, source_id)
        except array_errors.VolumeAlreadyExists:
            logger.warning("VG already existed: {}".format(name))
        cli_volume_id = self._get_cli_volume_id_from_volume_group("volume_group_name", name)
        try:
            # remove vg and leave volume, with name <name>
            self._fix_creation_side_effects(name, cli_volume_id, volume_group)
            self._add_vdisk_copies(is_stretch, pool, cli_volume_id)
        except (svc_errors.CommandExecutionError, CLIFailureError, array_errors.VolumeAlreadyExists) as ex:
            self._rollback_create_volume_from_snapshot(cli_volume_id, name)
            raise ex

    def _create_cli_volume_from_vg_snapshot(self, name, pool, io_group, volume_group, vg_snapshot_name,
                                            vol_name, vol_vg, space_efficiency, use_thin_clone):
        # This is a partition-only function
        logger.info("creating volume from vg snapshot")
        cli_kwargs = {
            'type': 'thinclone' if use_thin_clone else 'clone',
            'snapshot': vg_snapshot_name,
            'fromsourcegroup': vol_vg,  # vg where the original volume is in
            'pool': pool,
            'fromsourcevolume': vol_name,  # original volume that the snapshot was created from
            'volumegroup': volume_group  # vg where we want the new volume to be in
        }
        if io_group:
            cli_kwargs['iogrp'] = io_group
        if not use_thin_clone:
            space_efficiency_kwargs = _get_space_efficiency_kwargs(space_efficiency)
            cli_kwargs.update(space_efficiency_kwargs)
        try:
            self.client.svctask.mkvolume(name=name, **cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running mkvolume -name {} {}".format(name, self._format_cli_args(cli_kwargs)))
            raise ex

    def _create_cli_volume_from_volume(self, name, pool, io_group, volume_group, source_id):
        logger.info("creating volume from volume")
        cli_snapshot = self._add_snapshot(name, source_id, pool)
        try:
            self._create_cli_volume_from_snapshot(name, pool, io_group, volume_group, cli_snapshot.snapshot_id)
        finally:
            self._rmsnapshot(cli_snapshot.snapshot_id)

    def _partition_create_cli_volume_from_cli_vol(self, name, pool, io_group, volume_group, cli_volume,
                                                  space_efficiency, partition_name):
        if not cli_volume.volume_group_name:
            raise array_errors.InvalidArgumentError("volume group not specified")
        if self._verify_volume_group_of_partition_name(partition_name, cli_volume.volume_group_name) is False:
            raise array_errors.InvalidArgumentError("volume group not part of partition")
        use_thin_clone = False
        logger.info("get partition {}".format(str(partition_name)))
        filter_value = 'name={}'.format(partition_name)
        try:
            cli_partition = self.client.svcinfo.lspartition(filtervalue=filter_value).as_single_element
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running lspartition -filtervalue {}".format(filter_value))
            raise ex
        if not cli_partition:
            raise array_errors.InvalidArgumentError("partition not found")
        replication_policy_name = cli_partition.replication_policy_name
        logger.info("replication_policy {}".format(str(replication_policy_name)))
        if replication_policy_name:
            filter_value = 'name={}'.format(replication_policy_name)
            try:
                cli_replication_policy = self.client.svcinfo.lsreplicationpolicy(
                    filtervalue=filter_value).as_single_element
            except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
                logger.debug("Error running lsreplicationpolicy -filtervalue {}".format(filter_value))
                raise ex
            if not cli_replication_policy:
                raise array_errors.InvalidArgumentError("partition replication policy not found")
            logger.info("replication_topolgy {}".format(str(cli_replication_policy.topology)))
            if cli_replication_policy.topology == "2-site-ha":
                use_thin_clone = True
        cli_snapshot = self._add_vg_snapshot(name, cli_volume.volume_group_name)
        try:
            if not space_efficiency:
                space_efficiency_aliases = _get_cli_volume_space_efficiency_aliases(cli_volume)
                space_efficiency = space_efficiency_aliases.pop()
            self._create_cli_volume_from_vg_snapshot(name, pool, io_group, volume_group, cli_snapshot.snapshot_name,
                                                     cli_volume.name, cli_volume.volume_group_name,
                                                     space_efficiency, use_thin_clone)
        finally:
            try:
                logger.info("Remove temp snapshot")
                self.client.svctask.rmsnapshot(
                             snapshot=cli_snapshot.snapshot_name, volumegroup=cli_volume.volume_group_name)
            except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
                logger.debug("Error running rmsnapshot -snapshot {} -volumegroup {}".format(
                             cli_snapshot.snapshot_name, cli_volume.volume_group_name))
                raise ex
        logger.info("creating volume from snapshot - success")

    def _partition_create_cli_volume_from_volume(self, name, pool, io_group, volume_group, source_id, space_efficiency,
                                                 size_in_bytes, partition_name):
        # VG snapshot is more compatible than vol snapshot for certain partition types
        logger.info("creating volume from volume - partition")
        cli_volume = self._get_cli_volume_by_wwn(source_id)
        if cli_volume is None:
            raise array_errors.ObjectNotFoundError(source_id)
        # Convert cli_volume from concise to full view
        cli_volume = self._get_cli_volume(cli_volume.name)
        if cli_volume is None:
            raise array_errors.ObjectNotFoundError(source_id)
        if self._convert_size_bytes(size_in_bytes) != int(cli_volume.capacity):
            raise array_errors.InvalidArgumentError(
                "clone not created because the source and target volumes are different sizes {} {}".format(
                    size_in_bytes, cli_volume.capacity)
            )
        self._partition_create_cli_volume_from_cli_vol(name, pool, io_group, volume_group, cli_volume,
                                                       space_efficiency, partition_name)

    def _create_cli_volume_from_source(self, name, pool, io_group, volume_group, source_ids, source_type):
        if source_type == controller_settings.SNAPSHOT_TYPE_NAME:
            self._create_cli_volume_from_snapshot(name, pool, io_group, volume_group, source_ids.internal_id)
        else:
            self._create_cli_volume_from_volume(name, pool, io_group, volume_group, source_ids.internal_id)

    def _is_vdisk_support_addsnapshot(self, vdisk_uid):
        return self._is_addsnapshot_supported() and not self._is_vdisk_has_fcmaps(vdisk_uid)

    def _partition_create_volume(self, name, size_in_bytes, space_efficiency, pool, io_group, volume_group, source_ids,
                                 partition_name, partition_vg):
        if not volume_group:
            # When default VG is implemented in SVC use this (add "default" to the filter)
            # logger.info("get corresponding volume group for partition {}".format(partition_name))
            # volume_group = self._get_volume_group_from_partition_name(partition_name)
            volume_group = partition_vg
            logger.info("partition {} use default volume group {}".format(partition_name, volume_group))
        else:
            logger.info("partition {} use specfied volume group {}".format(partition_name, volume_group))
        if not volume_group:
            raise array_errors.InvalidArgumentError("volume group not specified")
        if self._verify_volume_group_of_partition_name(partition_name, volume_group) is False:
            raise array_errors.InvalidArgumentError("volume group not part of partition")
        if source_ids:
            self._partition_create_cli_volume_from_volume(name, pool, io_group, volume_group, source_ids.uid,
                                                          space_efficiency, size_in_bytes, partition_name)
        else:
            self._create_cli_volume(name, size_in_bytes, space_efficiency, pool, io_group, volume_group)
        cli_volume = self._get_cli_volume(name)
        return self._generate_volume_response(cli_volume)

    @register_csi_plugin()
    def create_volume(self, name, size_in_bytes, space_efficiency, pool, io_group, volume_group, source_ids,
                      source_type, is_virt_snap_func, partition_name=None, partition_vg=None):
        if partition_name:
            return self._partition_create_volume(name, size_in_bytes, space_efficiency, pool, io_group, volume_group,
                                                 source_ids, partition_name, partition_vg)
        if is_virt_snap_func and source_ids:
            if self._is_vdisk_support_addsnapshot(source_ids.uid):
                self._create_cli_volume_from_source(name, pool, io_group, volume_group, source_ids,
                                                    source_type)
            else:
                raise array_errors.VirtSnapshotFunctionNotSupportedMessage(name)
        else:
            # if there's source - the caller to this function copies with flash copy
            # TODO bug? Doesn't check source vol type if space_efficiency not specified
            self._create_cli_volume(name, size_in_bytes, space_efficiency, pool, io_group, volume_group)
        cli_volume = self._get_cli_volume(name)
        return self._generate_volume_response(cli_volume, is_virt_snap_func)

    def _rmvolume(self, volume_id_or_name, not_exist_err=True):
        logger.info("deleting volume with name : {0}".format(volume_id_or_name))
        try:
            self.client.svctask.rmvolume(vdisk_id=volume_id_or_name)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmvolume -vdisk_id {}".format(volume_id_or_name))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during deletion of volume {}: {}".format(volume_id_or_name,
                                                                                               ex.my_message))
            else:
                logger.error("Failed to delete volume {}".format(volume_id_or_name))
                if (OBJ_NOT_FOUND in ex.my_message or VOL_NOT_FOUND in ex.my_message) and not_exist_err:
                    raise array_errors.ObjectNotFoundError(volume_id_or_name)
                raise ex

    @register_csi_plugin()
    def delete_volume(self, volume_id, partition_name=None):
        logger.info("Deleting volume with id : {0}".format(volume_id))
        self._delete_volume(volume_id, is_partition=partition_name is not None)
        logger.info("Finished volume deletion. id : {0}".format(volume_id))

    def get_snapshot(self, volume_id, snapshot_name, pool, is_virt_snap_func):
        logger.debug("Get snapshot : {}".format(snapshot_name))
        if is_virt_snap_func:
            if self._is_addsnapshot_supported():
                cli_snapshot = self._get_cli_snapshot_by_name(snapshot_name)
                if not cli_snapshot:
                    return None
                source_cli_volume = self._get_cli_volume_by_wwn(volume_id)
                return self._generate_snapshot_response_from_cli_snapshot(cli_snapshot, source_cli_volume)
            raise array_errors.VirtSnapshotFunctionNotSupportedMessage(volume_id)
        target_cli_volume = self._get_cli_volume_if_exists(snapshot_name)
        if not target_cli_volume:
            return None
        return self._generate_snapshot_response_with_verification(target_cli_volume)

    # Also called with snapshot object
    def verify_volume_partition(self, volume, partition_name):
        if volume.partition_name != partition_name:
            raise ValidationException(messages.VOLUME_PARTITION_MISMATCH.format(
                volume.name, volume.partition_name, partition_name))

    def get_object_by_id(self, object_id, object_type, is_virt_snap_func=False):
        if is_virt_snap_func and object_type == controller_settings.SNAPSHOT_TYPE_NAME:
            cli_snapshot = self._get_cli_snapshot_by_id(object_id)
            if not cli_snapshot:
                return None
            source_cli_volume = self._get_cli_volume(cli_snapshot.volume_name)
            if not source_cli_volume:
                return None
            return self._generate_snapshot_response_from_cli_snapshot(cli_snapshot, source_cli_volume)
        if object_type == controller_settings.VOLUME_GROUP_TYPE_NAME:
            return self.get_volume_group(object_id)
        cli_volume = self._get_cli_volume_by_wwn(object_id)
        if not cli_volume:
            return None
        if object_type is controller_settings.SNAPSHOT_TYPE_NAME:
            return self._generate_snapshot_response_with_verification(cli_volume)
        # Convert cli_volume from concise to full view
        cli_volume = self._get_cli_volume(cli_volume.name)
        return self._generate_volume_response(cli_volume, is_virt_snap_func)

    def _create_similar_volume(self, source_cli_volume, target_volume_name, space_efficiency, pool):
        logger.info("creating target cli volume '{0}' from source volume '{1}'".format(target_volume_name,
                                                                                       source_cli_volume.name))
        if not space_efficiency:
            space_efficiency_aliases = _get_cli_volume_space_efficiency_aliases(source_cli_volume)
            space_efficiency = space_efficiency_aliases.pop()
        size_in_bytes = int(source_cli_volume.capacity)
        io_group = source_cli_volume.IO_group_name
        self._create_cli_volume(target_volume_name, size_in_bytes, space_efficiency, pool, io_group, None)

    def _create_fcmap(self, source_volume_name, target_volume_name, is_copy):
        logger.info("creating FlashCopy Mapping from '{0}' to '{1}'".format(source_volume_name, target_volume_name))
        mkfcmap_kwargs = {} if is_copy else {'copyrate': 0}
        try:
            self.client.svctask.mkfcmap(source=source_volume_name, target=target_volume_name, **mkfcmap_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running mkfcmap -source {} -target {} {}".format(
                source_volume_name, target_volume_name, mkfcmap_kwargs))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during FlashCopy Mapping creation"
                               " for source '{0}' and target '{1}': {2}".format(source_volume_name,
                                                                                target_volume_name,
                                                                                ex.my_message))
            else:
                if FCMAP_ALREADY_EXIST in ex.my_message:
                    logger.info("FlashCopy Mapping already exists"
                                " for source '{0}' and target '{1}'".format(source_volume_name,
                                                                            target_volume_name))
                else:
                    raise ex

    def _start_fcmap(self, fcmap_id):
        logger.info("starting FlashCopy Mapping '{0}'".format(fcmap_id))
        try:
            self.client.svctask.startfcmap(prep=True, object_id=fcmap_id)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running startfcmap -prep True -object_id {}".format(fcmap_id))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered while starting"
                               " FlashCopy Mapping '{}': {}".format(fcmap_id,
                                                                    ex.my_message))
            else:
                if FCMAP_ALREADY_COPYING in ex.my_message:
                    logger.info("FlashCopy Mapping '{0}' already copying".format(fcmap_id))
                else:
                    raise ex

    def _create_and_start_fcmap(self, source_volume_name, target_volume_name, is_copy):
        self._create_fcmap(source_volume_name, target_volume_name, is_copy)
        target_cli_volume = self._get_cli_volume(target_volume_name)
        self._start_fcmap(target_cli_volume.FC_id)
        return target_cli_volume

    def _delete_fcmap(self, fcmap_id, force):
        logger.info("deleting fcmap with id : {0}".format(fcmap_id))
        try:
            self.client.svctask.rmfcmap(object_id=fcmap_id, force=force)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmfcmap -object_id {} -force {}".format(fcmap_id, force))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during fcmap '{}' deletion: {}".format(fcmap_id,
                                                                                             ex.my_message))
            else:
                logger.error("Failed to delete fcmap '{0}': {1}".format(fcmap_id, ex))
                raise ex

    def _stop_fcmap(self, fcmap_id):
        logger.info("stopping fcmap with id : {0}".format(fcmap_id))
        try:
            self.client.svctask.stopfcmap(object_id=fcmap_id)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running stopfcmap -object_id {}".format(fcmap_id))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered while stopping fcmap '{}': {}".format(fcmap_id,
                                                                                            ex.my_message))
            else:
                if FCMAP_ALREADY_IN_THE_STOPPED_STATE in ex.my_message:
                    logger.info("fcmap '{0}' is already in the stopped state".format(fcmap_id))
                else:
                    logger.error("Failed to stop fcmap '{0}': {1}".format(fcmap_id, ex))
                    raise ex

    def _safe_stop_and_delete_fcmap(self, fcmap):
        if not self._is_in_remote_copy_relationship(fcmap):
            self._stop_fcmap(fcmap.id)
            self._delete_fcmap(fcmap.id, force=True)

    def _safe_delete_fcmaps(self, object_name, fcmaps):
        fcmaps_to_delete = []
        fcmaps_in_use = []

        for fcmap in fcmaps:
            if not self._is_in_remote_copy_relationship(fcmap):
                if fcmap.status != FCMAP_STATUS_DONE or fcmap.copy_rate == "0":
                    fcmaps_in_use.append(fcmap)
                else:
                    fcmaps_to_delete.append(fcmap)
        if fcmaps_in_use:
            raise array_errors.ObjectIsStillInUseError(id_or_name=object_name, used_by=fcmaps_in_use)
        for fcmap in fcmaps_to_delete:
            self._delete_fcmap(fcmap.id, force=False)

    def _is_in_remote_copy_relationship(self, fcmap):
        return fcmap.rc_controlled == YES

    def _delete_volume(self, volume_id, is_snapshot=False, is_partition=False):
        cli_volume = self._get_cli_volume_by_wwn(volume_id, not_exist_err=True)
        object_name = cli_volume.name
        if not is_partition:
            if is_snapshot and not cli_volume.FC_id:
                raise array_errors.ObjectNotFoundError(object_name)
            fcmap_as_target = self._get_fcmap_as_target_if_exists(object_name)
            if is_snapshot and not fcmap_as_target:
                raise array_errors.ObjectNotFoundError(object_name)
            fcmaps_as_source = self._get_fcmaps_as_source_if_exist(object_name)
            if fcmaps_as_source:
                self._safe_delete_fcmaps(object_name, fcmaps_as_source)
            if fcmap_as_target:
                self._safe_stop_and_delete_fcmap(fcmap_as_target)
        self._rmvolume(object_name)

    def _delete_unstarted_fcmap_if_exists(self, target_volume_name):
        target_cli_volume = self._get_cli_volume_if_exists(target_volume_name)
        if target_cli_volume and target_cli_volume.FC_id:
            self._delete_fcmap(target_cli_volume.FC_id, force=False)
        return target_cli_volume

    def _delete_target_volume_if_exists(self, target_cli_volume):
        if target_cli_volume:
            self._rmvolume(target_cli_volume.name, not_exist_err=False)

    @retry(svc_errors.StorageArrayClientException, tries=5, delay=1)
    def _rollback_create_snapshot(self, target_volume_name):
        target_cli_volume = self._delete_unstarted_fcmap_if_exists(target_volume_name)
        self._delete_target_volume_if_exists(target_cli_volume)

    def _create_snapshot(self, target_volume_name, source_cli_volume, space_efficiency, pool):
        try:
            self._create_similar_volume(source_cli_volume, target_volume_name, space_efficiency, pool)
            return self._create_and_start_fcmap(source_cli_volume.name, target_volume_name, is_copy=False)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error("Failed to create snapshot '{0}': {1}".format(target_volume_name, ex))
            logger.info("rolling back create snapshot '{0}'".format(target_volume_name))
            self._rollback_create_snapshot(target_volume_name)
            raise ex

    def _get_cli_pool(self, pool):
        filter_value = 'name={}'.format(pool)
        try:
            cli_pool = self.client.svcinfo.lsmdiskgrp(filtervalue=filter_value).as_single_element
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running lsmdiskgrp -filtervalue {}".format(filter_value))
            raise ex
        if cli_pool:
            return cli_pool
        raise array_errors.PoolDoesNotExist(pool, self.endpoint)

    def _is_child_pool(self, pool, parent_pool):
        cli_pool = self._get_cli_pool(pool)
        return getattr(cli_pool, 'parent_mdisk_grp_name', None) == parent_pool

    def _get_pool_site(self, pool):
        return self._get_cli_pool(pool).site_name

    def _is_cli_volume_in_site(self, cli_volume, site_name):
        volume_pools = self._get_volume_pools(cli_volume)
        for pool in volume_pools:
            volume_site_name = self._get_pool_site(pool)
            if volume_site_name == site_name:
                return True
        return False

    def _get_rcrelationships_as_master_in_cluster(self, volume_name):
        filter_value = 'master_vdisk_name={}:aux_cluster_id={}'.format(volume_name, self.identifier)
        return self._lsrcrelationship(filter_value).as_list

    def _get_cli_volume_in_pool_site(self, volume_name, pool_name):
        cli_volume = self._get_cli_volume(volume_name)
        if not pool_name or ':' in pool_name:
            return cli_volume
        pool_site_name = self._get_pool_site(pool_name)
        if self._is_cli_volume_in_site(cli_volume, pool_site_name):
            return cli_volume
        rcrelationships = self._get_rcrelationships_as_master_in_cluster(volume_name)
        for rcrelationship in rcrelationships:
            other_cli_volume = self._get_cli_volume(rcrelationship.aux_vdisk_name)
            if self._is_cli_volume_in_site(other_cli_volume, pool_site_name):
                return other_cli_volume
        raise RuntimeError('could not find a volume for {} in site {}'.format(volume_name, pool_site_name))

    @register_csi_plugin()
    def create_snapshot(self, volume_id, snapshot_name, space_efficiency, pool, is_virt_snap_func, partition_name=None,
                        retention_minutes=None):
        logger.info("creating snapshot '{0}' from volume '{1}'".format(snapshot_name, volume_id))
        if retention_minutes and not (is_virt_snap_func and not partition_name):
            raise array_errors.InvalidArgumentError(
                "retention_minutes is supported only with the Snapshot function (virt_snap_func: \"true\")")
        source_volume_name = self._get_volume_name_by_wwn(volume_id)
        source_cli_volume = self._get_cli_volume_in_pool_site(source_volume_name, pool)
        if not pool:
            pool = self._get_volume_pools(source_cli_volume)[0]
        if partition_name:
            logger.info("creating snapshot '{0}' from volume '{1}' - partition '{2}'".format(snapshot_name, volume_id,
                        partition_name))
            self._partition_create_cli_volume_from_cli_vol(snapshot_name, pool, source_cli_volume.IO_group_name,
                                                           source_cli_volume.volume_group_name,
                                                           source_cli_volume, space_efficiency, partition_name)
            target_cli_volume = self._get_cli_volume(snapshot_name)
            snapshot = self._generate_snapshot_response_from_cli_volume(target_cli_volume, source_cli_volume.vdisk_UID,
                                                                        partition_name)
        elif is_virt_snap_func:
            if self._is_vdisk_support_addsnapshot(volume_id):
                target_cli_snapshot = self._add_snapshot(snapshot_name, source_cli_volume.id, pool, retention_minutes)
                snapshot = self._generate_snapshot_response_from_cli_snapshot(target_cli_snapshot, source_cli_volume)
            else:
                raise array_errors.VirtSnapshotFunctionNotSupportedMessage(volume_id)
        else:
            target_cli_volume = self._create_snapshot(snapshot_name, source_cli_volume, space_efficiency, pool)
            snapshot = self._generate_snapshot_response_from_cli_volume(target_cli_volume, source_cli_volume.vdisk_UID,
                                                                        None)
        logger.info("finished creating snapshot '{0}' from volume '{1}'".format(snapshot_name, volume_id))
        return snapshot

    def _is_addsnapshot_supported(self):
        return hasattr(self.client.svctask, "addsnapshot")

    def _rmsnapshot(self, internal_snapshot_id):
        try:
            self.client.svctask.rmsnapshot(snapshotid=internal_snapshot_id)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmsnapshot -snapshotid {}".format(internal_snapshot_id))
            if SNAPSHOT_NOT_EXIST in ex.my_message:
                raise array_errors.ObjectNotFoundError(internal_snapshot_id)
            raise ex

    def _is_cli_snapshot_name_matching(self, internal_snapshot_id, snapshot_name):
        # The internal snapshot id may have been reused by a newer snapshot after the requested one was deleted
        cli_snapshot = self._get_cli_snapshot_by_id(internal_snapshot_id) if internal_snapshot_id else None
        if cli_snapshot and cli_snapshot.snapshot_name != snapshot_name:
            logger.warning("Snapshot with internal id {} is named {}, expected {}".format(
                internal_snapshot_id, cli_snapshot.snapshot_name, snapshot_name))
        return bool(cli_snapshot) and cli_snapshot.snapshot_name == snapshot_name

    @register_csi_plugin()
    def delete_snapshot(self, snapshot_id, internal_snapshot_id, partition_name=None):
        logger.info("Deleting snapshot with id : {0}".format(snapshot_id))
        if partition_name:
            cli_volume = self._get_cli_volume_by_wwn(snapshot_id, not_exist_err=True)
            vol_partition = self._get_partition_name_of_cli_volume(cli_volume)
            if vol_partition != partition_name:
                raise array_errors.InvalidArgumentError("volume group not part of partition")
            self._delete_volume(snapshot_id, is_partition=True)
        elif self._is_addsnapshot_supported() and (
                not snapshot_id or self._is_cli_snapshot_name_matching(internal_snapshot_id, snapshot_id)):
            self._rmsnapshot(internal_snapshot_id)
        else:
            self._delete_volume(snapshot_id, is_snapshot=True, is_partition=False)
        logger.info("Finished snapshot deletion. id : {0}".format(snapshot_id))

    def _get_host_ports(self, host, attribute_name):
        ports = host.get(attribute_name, [])
        return ports if isinstance(ports, list) else [ports]

    def _get_host_by_host_identifiers_slow(self, initiators):
        logger.debug("Scanning all hosts for initiators : {0}".format(initiators))
        detailed_hosts_list = self._get_detailed_hosts_list()
        nvme_host, fc_host, iscsi_host = None, None, None
        connectivity_types = set()
        for host in detailed_hosts_list:
            host_nqns = self._get_host_ports(host, HOST_NQN)
            host_protocol = self._get_host_ports(host, HOST_PROTOCOL)
            if initiators.is_array_nvme_nqn_match(host_nqns):
                nvme_host = host.name
                # Further check the host_protocol to know
                # which type of nvme host (fc, tcp, rdma etc.) it is.
                if 'tcpnvme' in host_protocol:
                    connectivity_types.add(array_settings.NVME_OVER_TCP_CONNECTIVITY_TYPE)
                elif 'fcnvme' in host_protocol:
                    connectivity_types.add(array_settings.NVME_OVER_FC_CONNECTIVITY_TYPE)

                logger.debug("found nvme nqn in list : {0} for host : "
                             "{1}".format(initiators.nvme_nqns, nvme_host))
            host_wwns = self._get_host_ports(host, HOST_WWPN)
            if initiators.is_array_wwns_match(host_wwns):
                fc_host = host.name
                connectivity_types.add(array_settings.FC_CONNECTIVITY_TYPE)
                logger.debug("found fc wwns in list : {0} for host : "
                             "{1}".format(initiators.fc_wwns, fc_host))
            host_iqns = self._get_host_ports(host, HOST_ISCSI_NAME)
            if initiators.is_array_iscsi_iqns_match(host_iqns):
                iscsi_host = host.name
                connectivity_types.add(array_settings.ISCSI_CONNECTIVITY_TYPE)
                logger.debug("found iscsi iqn in list : {0} for host : "
                             "{1}".format(initiators.iscsi_iqns, iscsi_host))
        if not connectivity_types:
            logger.debug("could not find host by using initiators: {0} ".format(initiators))
            raise array_errors.HostNotFoundError(initiators)
        host_name = self._get_host_name_if_equal(nvme_host, fc_host, iscsi_host)
        if not host_name:
            raise array_errors.MultipleHostsFoundError(initiators, fc_host)
        return host_name, list(connectivity_types)

    def _get_host_names_by_wwpn(self, host_wwpn):
        fabrics = self._lsfabric(wwpn=host_wwpn).as_list
        return set(fabric.name for fabric in fabrics if fabric.name)

    def _lsnvmefabric(self, host_nqn):
        try:
            return self.client.svcinfo.lsnvmefabric(remotenqn=host_nqn).as_list
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if COMMAND_NOT_SUPPORTED in ex.my_message:
                logger.warning("Failed to get nvme fabrics - command not supported")
                return None
            logger.error("Failed to get nvme fabrics. Reason "
                         "is: {0}".format(ex))
            raise ex

    def _is_lsnvmefabric_supported(self):
        return hasattr(self.client.svcinfo, "lsnvmefabric")

    def _get_host_names_by_nqn(self, nqn):
        if not self._is_lsnvmefabric_supported():
            return None

        nvme_fabrics = self._lsnvmefabric(nqn)
        if nvme_fabrics is None:
            return None

        return set(nvme_fabric.object_name for nvme_fabric in nvme_fabrics)

    def _lshostiplogin(self, iqn):
        try:
            return self.client.svcinfo.lshostiplogin(object_id=iqn).as_single_element
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if SPECIFIED_OBJ_NOT_EXIST in ex.my_message:
                return None
            logger.error("Failed to get iscsi host. Reason "
                         "is: {0}".format(ex))
            raise ex

    def _is_lshostiplogin_supported(self):
        return hasattr(self.client.svcinfo, "lshostiplogin")

    def _get_host_name_by_iqn(self, iqn):
        if self._is_lshostiplogin_supported():
            iscsi_login = self._lshostiplogin(iqn)
            if iscsi_login:
                return iscsi_login.host_name
        return None

    def _get_nvme_connectivity_type_by_host_protocol(self, host_names, default_connectivity_type):
        # The node annotation carries the same NQN under both nvmeofc and nvmetcp keys, so the transport
        # derived from the initiators is only a guess. The host protocol on the array is the source of truth.
        connectivity_types = set()
        for host_name in filter(None, host_names):
            connectivity_types.add(self.get_host_connectivity_type(host_name) or default_connectivity_type)
        return connectivity_types or {default_connectivity_type}

    def _get_host_names_and_connectivity_types(self, initiators):
        host_names = set()
        connectivity_types = set()
        for connectivity_type, initiator in initiators:
            if is_connectivity_type_nvme(connectivity_type):
                nvme_host_names = self._get_host_names_by_nqn(initiator)
                if nvme_host_names:
                    host_names.update(nvme_host_names)
                    connectivity_types.update(
                        self._get_nvme_connectivity_type_by_host_protocol(nvme_host_names, connectivity_type))
            elif connectivity_type == array_settings.FC_CONNECTIVITY_TYPE:
                fc_host_names = self._get_host_names_by_wwpn(initiator)
                if fc_host_names:
                    host_names.update(fc_host_names)
                    connectivity_types.add(array_settings.FC_CONNECTIVITY_TYPE)
            elif connectivity_type == array_settings.ISCSI_CONNECTIVITY_TYPE:
                iscsi_host_name = self._get_host_name_by_iqn(initiator)
                if iscsi_host_name:
                    host_names.add(iscsi_host_name)
                    connectivity_types.add(array_settings.ISCSI_CONNECTIVITY_TYPE)
        return host_names, connectivity_types

    def get_host_by_host_identifiers(self, initiators):
        logger.debug("Getting host name for initiators : {0}".format(initiators))
        host_names, connectivity_types = self._get_host_names_and_connectivity_types(initiators)
        host_names = set(filter(None, host_names))
        if len(host_names) > 1:
            raise array_errors.MultipleHostsFoundError(initiators, host_names)
        if len(host_names) == 1:
            return host_names.pop(), connectivity_types
        return self._get_host_by_host_identifiers_slow(initiators)

    def _get_detailed_hosts_list(self):
        logger.debug("Getting detailed hosts list on array {0}".format(self.endpoint))
        try:
            hosts_list = self.client.svcinfo.lshost()
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running lshost")
            raise ex
        hosts_list = list(hosts_list)
        if not hosts_list:
            return []

        # get all hosts details by sending a single batch of commands, in which each command is per host
        detailed_hosts_list_cmd = self._get_detailed_hosts_list_cmd(hosts_list)
        logger.debug("Sending detailed hosts list commands batch by host name for {} hosts ({} bytes)".format(
            len(hosts_list), len(detailed_hosts_list_cmd)))
        raw_response = self.client.send_raw_command(detailed_hosts_list_cmd)
        self._raise_on_detailed_hosts_list_errors(raw_response)
        detailed_hosts_list = SVCResponse(raw_response, {'delim': ' '}).as_list
        logger.debug("Got details of {} hosts out of {} hosts in detailed hosts list".format(
            len(detailed_hosts_list), len(hosts_list)))
        return detailed_hosts_list

    @staticmethod
    def _raise_on_detailed_hosts_list_errors(raw_response):
        # send_raw_command does not raise on CLI errors, a failed lshost in the batch is reported only in stderr
        _, stderr = raw_response
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors='replace')
        stderr = (stderr or '').strip()
        if stderr:
            raise CLIFailureError("Failed to get detailed hosts list: {}".format(
                stderr[:HOSTS_LIST_ERR_MSG_MAX_LENGTH]))

    def _get_detailed_hosts_list_cmd(self, host_list):
        writer = StringIO()
        for host in host_list:
            # by name: through a storage partition management IP, objects in a partition must be specified by name
            writer.write(LIST_HOSTS_CMD_FORMAT.format(HOST_NAME=escape_shell_arg(host.name)))
        return writer.getvalue()

    def _get_cli_host(self, id_or_name):
        try:
            cli_host = self.client.svcinfo.lshost(object_id=id_or_name).as_single_element
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running lshost {}".format(id_or_name))
            raise ex
        if not cli_host:
            raise array_errors.HostNotFoundError(id_or_name)
        return cli_host

    def get_host_by_name(self, host_name):
        cli_host = self._get_cli_host(host_name)
        nvme_nqns = self._get_host_ports(cli_host, HOST_NQN)
        fc_wwns = self._get_host_ports(cli_host, HOST_WWPN)
        iscsi_iqns = self._get_host_ports(cli_host, HOST_ISCSI_NAME)
        connectivity_types = []
        if nvme_nqns:
            # Further check the host_protocol to know
            # which type of nvme host (fc, tcp, rdma etc.) it is.
            host_protocol = self._get_host_ports(cli_host, HOST_PROTOCOL)
            if 'tcpnvme' in host_protocol:
                connectivity_types.append(array_settings.NVME_OVER_TCP_CONNECTIVITY_TYPE)
            elif 'fcnvme' in host_protocol:
                connectivity_types.append(array_settings.NVME_OVER_FC_CONNECTIVITY_TYPE)
        if fc_wwns:
            connectivity_types.append(array_settings.FC_CONNECTIVITY_TYPE)
        if iscsi_iqns:
            connectivity_types.append(array_settings.ISCSI_CONNECTIVITY_TYPE)
        return Host(name=cli_host.name, connectivity_types=connectivity_types, nvme_nqns=nvme_nqns,
                    fc_wwns=fc_wwns, iscsi_iqns=iscsi_iqns)

    def _lsvdiskhostmap(self, volume_name):
        try:
            return self.client.svcinfo.lsvdiskhostmap(vdisk_name=volume_name)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error(ex)
            raise array_errors.ObjectNotFoundError(volume_name)

    def get_volume_mappings(self, volume_id):
        logger.debug("Getting volume mappings for volume id : "
                     "{0}".format(volume_id))
        volume_name = self._get_volume_name_by_wwn(volume_id)
        logger.debug("volume name : {0}".format(volume_name))
        mapping_list = self._lsvdiskhostmap(volume_name)
        luns_by_host = {}
        for mapping in mapping_list:
            logger.debug("mapping for volume is :{0}".format(mapping))
            luns_by_host[mapping.get('host_name', '')] = mapping.get('SCSI_id', '')
        return luns_by_host

    def _get_used_lun_ids_from_host(self, host_name):
        logger.debug("getting used lun ids for host :{0}".format(host_name))
        luns_in_use = set()

        max_lun_number = 0

        try:
            for mapping in self.client.svcinfo.lshostvdiskmap(host=host_name):
                lun_number = mapping.get('SCSI_id', '')
                lun_number_int = int(lun_number)
                max_lun_number = max(max_lun_number, lun_number_int)
                luns_in_use.add(lun_number)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error(ex)
            raise array_errors.HostNotFoundError(host_name)
        logger.debug("The max lun number {0}, used lun ids for host :{1}".format(max_lun_number, luns_in_use))

        addition_luns_increments = 0
        if max_lun_number > self.MAX_LUN_NUMBER:
            addition_luns_increments = (
                    max_lun_number - self.MAX_LUN_NUMBER + self.MAX_LUN_NUMBER_INCREMENT - 1
                ) // self.MAX_LUN_NUMBER_INCREMENT

        return luns_in_use, (self.MAX_LUN_NUMBER + addition_luns_increments * self.MAX_LUN_NUMBER_INCREMENT)

    def _get_free_lun(self, host_name):
        logger.debug("getting random free lun id for "
                     "host :{0}".format(host_name))
        lun = None
        luns_in_use, max_lun_number = self._get_used_lun_ids_from_host(host_name)
        # Note that some hosts such as linux
        # do not support more than 255 or 511 mappings today irrespective of
        # our constraint).
        lun_range_gen = range(self.MIN_LUN_NUMBER, max_lun_number + 1)
        lun_range = [str(lun) for lun in lun_range_gen]
        free_luns = [lun for lun in lun_range if lun not in luns_in_use]
        free_luns_in_interval = free_luns[:LUN_INTERVAL]
        if free_luns:
            lun = choice(free_luns_in_interval)
        else:
            return str(randint(max_lun_number + 1, max_lun_number + self.MAX_LUN_NUMBER_INCREMENT))
        logger.debug("The chosen available lun is : {0}".format(lun))
        return lun

    def _raise_error_when_host_not_exist_or_not_meet_the_rules(self, host_name, error_message):
        if NAME_NOT_EXIST_OR_MEET_RULES in error_message:
            raise array_errors.HostNotFoundError(host_name)

    @register_csi_plugin()
    def map_volume(self, volume_id, host_name, connectivity_type):
        logger.debug("mapping volume : {0} to host : "
                     "{1}".format(volume_id, host_name))
        volume_name = self._get_volume_name_by_wwn(volume_id)
        cli_kwargs = {
            'host': host_name,
            'object_id': volume_name,
            'force': True
        }
        lun = ""
        try:
            if not is_connectivity_type_nvme(connectivity_type):
                lun = self._get_free_lun(host_name)
                cli_kwargs.update({'scsi': lun})
            self.client.svctask.mkvdiskhostmap(**cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running mkvdiskhostmap {}".format(self._format_cli_args(cli_kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during volume {0} mapping to host {1}: {2}".format(volume_name,
                                                                                                         host_name,
                                                                                                         ex.my_message))
            else:
                logger.error("Map volume {0} to host {1} failed. Reason "
                             "is: {2}".format(volume_name, host_name, ex))
                self._raise_error_when_host_not_exist_or_not_meet_the_rules(host_name, ex.my_message)
                if SPECIFIED_OBJ_NOT_EXIST in ex.my_message:
                    raise array_errors.ObjectNotFoundError(volume_name)
                if LUN_ALREADY_IN_USE in ex.my_message:
                    raise array_errors.LunAlreadyInUseError(lun,
                                                            host_name)
                if LUN_ID_IS_NOT_VALID in ex.my_message:
                    raise array_errors.NoAvailableLunError(host_name)
                raise array_errors.MappingError(volume_name, host_name, ex)

        return str(lun)

    @register_csi_plugin()
    def unmap_volume(self, volume_id, host_name):
        logger.debug("unmapping volume : {0} from host : "
                     "{1}".format(volume_id, host_name))
        volume_name = self._get_volume_name_by_wwn(volume_id)

        cli_kwargs = {
            'host': host_name,
            'vdisk_id': volume_name
        }

        try:
            self.client.svctask.rmvdiskhostmap(**cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmvdiskhostmap {}".format(self._format_cli_args(cli_kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during volume {0}"
                               " unmapping from host {1}: {2}".format(volume_name,
                                                                      host_name,
                                                                      ex.my_message))
            else:
                logger.error("unmapping volume {0} from host {1} failed. Reason "
                             "is: {2}".format(volume_name, host_name, ex))
                self._raise_error_when_host_not_exist_or_not_meet_the_rules(host_name, ex.my_message)
                if OBJ_NOT_FOUND in ex.my_message:
                    raise array_errors.ObjectNotFoundError(volume_name)
                if VOL_ALREADY_UNMAPPED in ex.my_message:
                    raise array_errors.VolumeAlreadyUnmappedError(volume_name)
                if SPECIFIED_OBJ_NOT_EXIST in ex.my_message:
                    # host isn't in the volume's mappings
                    raise array_errors.VolumeNotMappedToHostError(volume_name, host_name)
                raise array_errors.UnmappingError(volume_name,
                                                  host_name, ex)

    def _get_array_iqns_by_node_id(self):
        logger.debug("Getting array nodes id and iscsi name")
        try:
            nodes_list = self.client.svcinfo.lsnode()
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running lsnode")
            raise ex
        array_iqns_by_id = {node.id: node.iscsi_name for node in nodes_list
                            if node.status.lower() == "online"}
        logger.debug("Found iqns by node id: {}".format(array_iqns_by_id))
        return array_iqns_by_id

    def _list_ip_ports(self, portset_id):
        try:
            if portset_id:
                filter_value = 'portset_id={}'.format(portset_id)
                return self.client.svcinfo.lsip(filtervalue=filter_value)
            return self.client.svcinfo.lsportip(filtervalue='state=configured:failover=no')
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error("Get iscsi targets failed. Reason is: {}".format(ex))
            raise array_errors.NoIscsiTargetsFoundError(self.endpoint)

    @staticmethod
    def _create_ips_by_node_id_map(ports):
        ips_by_node_id = defaultdict(list)
        for port in ports:
            if port.get('IP_address'):
                ips_by_node_id[port.node_id].append(port.IP_address)
            if port.get('IP_address_6'):
                ipv6 = port.IP_address_6.join('[]')
                ips_by_node_id[port.node_id].append(ipv6)
        return dict(ips_by_node_id)

    @staticmethod
    def _unify_ips_by_iqn(iqns_by_node_id, ips_by_node_id):
        ips_by_iqn = defaultdict(list)
        for node_id, iqn in iqns_by_node_id.items():
            ips = ips_by_node_id.get(node_id, [])
            ips_by_iqn[iqn].extend(ips)
        return dict(ips_by_iqn)

    def _get_iscsi_targets_by_node_id(self, host_name):
        portset_id = self._get_host_portset_id(host_name)
        ports = self._list_ip_ports(portset_id)
        return self._create_ips_by_node_id_map(ports)

    def get_iscsi_targets_by_iqn(self, host_name):
        logger.debug("Getting iscsi targets by iqn")
        iqns_by_node_id = self._get_array_iqns_by_node_id()
        ips_by_node_id = self._get_iscsi_targets_by_node_id(host_name)
        ips_by_iqn = self._unify_ips_by_iqn(iqns_by_node_id, ips_by_node_id)

        if ips_by_iqn and any(ips_by_iqn.values()):
            logger.debug("Found iscsi target IPs by iqn: {}".format(ips_by_iqn))
            return ips_by_iqn
        raise array_errors.NoIscsiTargetsFoundError(self.endpoint)

    def _lsfabric(self, **kwargs):
        try:
            return self.client.svcinfo.lsfabric(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error("Failed to get fabrics for {0}. Reason "
                         "is: {1}".format(kwargs, ex))
            raise ex

    def _lstargetportfc(self, **kwargs):
        try:
            return self.client.svcinfo.lstargetportfc(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error("Failed to get target port fc for {0}. Reason "
                         "is: {1}".format(kwargs, ex))
            raise ex

    def _lsportset(self, **kwargs):
        try:
            return self.client.svcinfo.lsportset(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error("Failed to get portsets for {0}. Reason is: {1}".format(kwargs, ex))
            raise ex

    def _lsip(self, **kwargs):
        try:
            return self.client.svcinfo.lsip(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.error("Failed to get IP addresses for {0}. Reason is: {1}".format(kwargs, ex))
            raise ex

    def get_nvme_fc_target_ports(self):
        logger.debug("Getting the connected NVMe FC target ports from array.")
        nvme_ports = []
        filter_value = 'protocol=nvme:host_io_permitted=yes'
        target_ports = self._lstargetportfc(filtervalue=filter_value)
        for port in target_ports:
            wwpn = port.get('WWPN', '')
            wwnn = port.get('WWNN', '')
            if not wwpn or not wwnn:
                continue
            # Format required by nvme CLI --traddr flag: nn-<wwnn>:pn-<wwpn>
            nvme_ports.append("nn-{}:pn-{}".format(wwnn.lower(), wwpn.lower()))
        logger.debug("Getting NVMe FC target ports : {}".format(nvme_ports))
        if not nvme_ports:
            raise array_errors.NoNvmeFcTargetsFoundError(self.endpoint)
        return nvme_ports

    def get_nvme_tcp_target_ips(self):
        logger.debug("Getting NVMe-TCP target IPs from array.")

        # Get IPs only from portsets of host type and ethernet port_type
        # and put those array_initiators array that correspond to below command:

        # Run lsportset -filtervalue "type=host:port_type=ethernet" first
        filter_value = 'type=host:port_type=ethernet'
        ethernet_host_portsets = self._lsportset(filtervalue=filter_value)
        target_ips = []
        for portset in ethernet_host_portsets:
            portset_name = portset.get('name', '')
            if not portset_name:
                continue
            # Run, lsip -filtervalue 'portset_name=<portset_name>' and fetch IP_address field
            ip_ports = self._lsip(filtervalue='portset_name={}'.format(portset_name))
            for port in ip_ports:
                ip = port.get('IP_address', '')
                if ip:
                    target_ips.append(ip)
        logger.debug("Found NVMe-TCP target IPs: {}".format(target_ips))
        if not target_ips:
            raise array_errors.NoNvmeTcpTargetsFoundError(self.endpoint)
        return target_ips

    def get_array_fc_wwns(self, host_name):
        logger.debug("Getting the connected fc port wwn value from array "
                     "related to host : {}.".format(host_name))
        fc_port_wwns = []
        fc_wwns = self._lsfabric(host=host_name)
        for wwn in fc_wwns:
            state = wwn.get('state', '')
            if state in ('active', 'inactive'):
                fc_port_wwns.append(wwn.get('local_wwpn', ''))
        logger.debug("Getting fc wwns : {}".format(fc_port_wwns))
        if not fc_port_wwns:
            raise array_errors.NoFcTargetsFoundError(self.endpoint)
        return fc_port_wwns

    def _get_host_portset_id(self, host_name):
        cli_host = self._get_cli_host(host_name)
        return cli_host.get(HOST_PORTSET_ID)

    def _get_replication_endpoint_type(self, rcrelationship):
        if self.identifier == rcrelationship.master_cluster_id:
            return ENDPOINT_TYPE_MASTER
        return ENDPOINT_TYPE_AUX

    @staticmethod
    def _get_other_endpoint_type(endpoint_type):
        if endpoint_type == ENDPOINT_TYPE_MASTER:
            return ENDPOINT_TYPE_AUX
        return ENDPOINT_TYPE_MASTER

    def _get_replication_other_endpoint_type(self, rcrelationship):
        endpoint_type = self._get_replication_endpoint_type(rcrelationship)
        return self._get_other_endpoint_type(endpoint_type)

    @staticmethod
    def _is_replication_idle(rcrelationship):
        return rcrelationship.state == array_settings.RCRELATIONSHIP_STATE_IDLE

    @staticmethod
    def _is_replication_disconnected(rcrelationship):
        return 'disconnected' in rcrelationship.state

    @staticmethod
    def _is_replication_ready(rcrelationship):
        return rcrelationship.state == array_settings.RCRELATIONSHIP_STATE_READY

    def _is_replication_endpoint_primary(self, rcrelationship, endpoint_type=None):
        if not endpoint_type:
            endpoint_type = self._get_replication_endpoint_type(rcrelationship)
        if rcrelationship.primary:
            return rcrelationship.primary == endpoint_type
        return None

    @staticmethod
    def _get_replication_copy_type(rcrelationship):
        if rcrelationship.copy_type == 'global':
            return array_settings.REPLICATION_COPY_TYPE_ASYNC
        return array_settings.REPLICATION_COPY_TYPE_SYNC

    def _generate_replication_response(self, rcrelationship):
        copy_type = self._get_replication_copy_type(rcrelationship)
        is_ready = self._is_replication_ready(rcrelationship)
        is_primary = self._is_replication_endpoint_primary(rcrelationship)
        return Replication(name=rcrelationship.name,
                           copy_type=copy_type,
                           is_ready=is_ready,
                           replication_type=array_settings.REPLICATION_TYPE_MIRROR,
                           is_primary=is_primary)

    def _generate_ear_replication_response(
            self, volume_group_id, volume_group_name,
            replication_mode, replication_policy):
        copy_type = array_settings.REPLICATION_COPY_TYPE_ASYNC
        is_ready = True
        is_primary = (replication_mode == array_settings.ENDPOINT_TYPE_PRODUCTION)

        return Replication(name=replication_policy,
                           copy_type=copy_type,
                           is_ready=is_ready,
                           replication_type=array_settings.REPLICATION_TYPE_EAR,
                           is_primary=is_primary,
                           volume_group_id=volume_group_id,
                           volume_group_name=volume_group_name)

    def _lsrcrelationship(self, filter_value):
        try:
            return self.client.svcinfo.lsrcrelationship(filtervalue=filter_value)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running lsrcrelationship -filtervalue {}".format(filter_value))
            raise ex

    def _get_rcrelationship_by_name(self, replication_name, not_exist_error=True):
        filter_value = 'RC_rel_name={0}'.format(replication_name)
        rcrelationship = self._lsrcrelationship(filter_value).as_single_element
        if not rcrelationship and not_exist_error:
            raise array_errors.ObjectNotFoundError(replication_name)
        return rcrelationship

    def _get_rcrelationships(self, cli_volume_id, other_cli_volume_id, other_system_id, as_master):
        endpoint_type = ENDPOINT_TYPE_AUX
        other_endpoint_type = ENDPOINT_TYPE_MASTER
        if as_master:
            endpoint_type = ENDPOINT_TYPE_MASTER
            other_endpoint_type = ENDPOINT_TYPE_AUX
        filter_value = '{END}_vdisk_id={VDISK_ID}:' \
                       '{OTHER_END}_vdisk_id={OTHER_VDISK_ID}:' \
                       '{OTHER_END}_cluster_id={OTHER_CLUSTER_ID}'.format(END=endpoint_type, VDISK_ID=cli_volume_id,
                                                                          OTHER_END=other_endpoint_type,
                                                                          OTHER_VDISK_ID=other_cli_volume_id,
                                                                          OTHER_CLUSTER_ID=other_system_id)
        return self._lsrcrelationship(filter_value).as_list

    def _get_rcrelationship(self, cli_volume_id, other_cli_volume_id, other_system_id):
        rcrelationships = self._get_rcrelationships(cli_volume_id, other_cli_volume_id,
                                                    other_system_id, as_master=True)
        rcrelationships.extend(self._get_rcrelationships(cli_volume_id, other_cli_volume_id,
                                                         other_system_id, as_master=False))
        if len(rcrelationships) > 1:
            error_message = ('found {0} rcrelationships for volume id {1} '
                             'with volume id {2} of system {3}: {4}'.format(len(rcrelationships),
                                                                            cli_volume_id,
                                                                            other_cli_volume_id,
                                                                            other_system_id,
                                                                            rcrelationships))
            logger.error(error_message)
            raise RuntimeError(error_message)
        return rcrelationships[0] if rcrelationships else None

    def get_replication(self, replication_request):
        replication = None
        if replication_request.replication_type == array_settings.REPLICATION_TYPE_MIRROR:
            replication = self._get_replication(replication_request)
        elif replication_request.replication_type == array_settings.REPLICATION_TYPE_EAR:
            replication = self._get_ear_replication(replication_request)
        return replication

    def _get_replication(self, replication_request):
        rcrelationship = self._get_rcrelationship(replication_request.volume_internal_id,
                                                  replication_request.other_volume_internal_id,
                                                  replication_request.other_system_id)
        if not rcrelationship:
            return None
        logger.info("found rcrelationship: {}".format(rcrelationship))
        return self._generate_replication_response(rcrelationship)

    def _get_ear_replication(self, replication_request):
        if not self._is_earreplication_supported():
            logger.info("EAR replication is not supported on the existing storage")
            return None

        volume_group_id = replication_request.volume_internal_id
        replication_policy = self._get_replication_policy(volume_group_id)

        if replication_policy and replication_policy != replication_request.replication_policy:
            logger.info("replication policy mismatch, storage='{}' requested='{}', "
                        "returning None".format(replication_policy, replication_request.replication_policy))
            return None

        if not replication_policy:
            logger.info(
                "no replication policy assigned to volume group '{}', "
                "using policy from request '{}'".format(volume_group_id,
                                                        replication_request.replication_policy))
            replication_policy = replication_request.replication_policy

        replication_mode = self._get_replication_mode(volume_group_id)
        if not replication_mode:
            return None

        # Get volume group name from ID
        volume_group = self._lsvolumegroup(volume_group_id)
        volume_group_name = volume_group.name if volume_group else volume_group_id

        logger.info("found ear replication: {} in mode: {}".format(volume_group_id,
                                                                   replication_mode))
        return self._generate_ear_replication_response(volume_group_id, volume_group_name, replication_mode,
                                                       replication_request.replication_policy)

    def _get_replication_mode(self, volume_group_id):
        volume_group_replication = self._lsvolumegroupreplication(volume_group_id)
        if not volume_group_replication:
            return None

        # local_dr_replication_mode is available from SVC 9.1.3; older levels only have the location fields
        local_dr_replication_mode = getattr(volume_group_replication, 'local_dr_replication_mode', None)
        if local_dr_replication_mode:
            logger.debug("volume group '{}': replication mode '{}' from local_dr_replication_mode".format(
                volume_group_id, local_dr_replication_mode))
            return local_dr_replication_mode

        if hasattr(volume_group_replication, "local_partition_location") \
                and volume_group_replication.local_partition_location:
            local_partition_location = volume_group_replication.local_partition_location
            location_attr_name = f"{local_partition_location}_partition_replication_mode"
        else:
            replication_local_location = volume_group_replication.local_location
            location_attr_name = f"location{replication_local_location}_replication_mode"

        replication_mode = getattr(volume_group_replication, location_attr_name, None)
        logger.debug("volume group '{}': local_dr_replication_mode not available, replication mode '{}' from {}".format(
            volume_group_id, replication_mode, location_attr_name))
        return replication_mode

    @staticmethod
    def _getattr_as_str(obj, attr, default=array_settings.UNKNOWN):
        value = getattr(obj, attr, None)

        if value is None:
            return default

        value = str(value).strip()
        return value or default

    @staticmethod
    def _map_dr_link_status_to_proto_status(dr_link_status):
        if dr_link_status in array_settings.HEALTHY_DR_LINK_STATES:
            return ReplicationStatus.HEALTHY
        if dr_link_status in array_settings.DEGRADED_DR_LINK_STATES:
            return ReplicationStatus.DEGRADED
        if dr_link_status in array_settings.FAILED_DR_LINK_STATES:
            return ReplicationStatus.ERROR
        return ReplicationStatus.UNKNOWN

    def _get_recovery_location_index(self, vg_replication):
        partition_name = self._getattr_as_str(vg_replication, 'partition_name', '')
        local_location = self._getattr_as_str(vg_replication, 'local_location', '1')

        if partition_name:
            recovery_idx = '3' if local_location == '1' else '1'
            logger.info("Partition VG (partition_name='{}', local_location='{}') -> "
                        "DR location = '{}'".format(partition_name, local_location, recovery_idx))
        else:
            recovery_idx = '2' if local_location == '1' else '1'
            logger.info("Non-partition VG (local_location='{}') -> "
                        "DR location = '{}'".format(local_location, recovery_idx))

        return recovery_idx

    def _build_replication_status_message(self, vg_replication, recovery_loc_idx, dr_link_status):
        remote_name = self._getattr_as_str(vg_replication, 'location{}_system_name'.format(recovery_loc_idx))
        remote_status = self._getattr_as_str(vg_replication, 'location{}_status'.format(recovery_loc_idx))
        local_mode = self._getattr_as_str(vg_replication, 'local_dr_replication_mode')

        return svc_messages.REPLICATION_STATUS_MESSAGE.format(local_mode, dr_link_status, remote_name, remote_status)

    def _get_local_system_time_zone(self):
        # The CLI shows fixed_recovery_point in the time_zone of the system it runs on.
        # lssystem reports it as '<id> <name>', for example '522 UTC' or '200 Asia/Calcutta'.
        # Read it on every call, because a pooled connection can outlive a time_zone change.
        try:
            systems = self.client.svcinfo.lssystem()
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.warning("cannot get the storage time_zone: {}".format(ex))
            return None
        time_zone = ''
        for system in systems:
            if self._getattr_as_str(system, 'location', '') == 'local':
                time_zone = self._getattr_as_str(system, 'time_zone', '')
        time_zone_parts = time_zone.split(None, 1)
        if len(time_zone_parts) != 2:
            logger.warning("unexpected storage time_zone '{}'".format(time_zone))
            return None
        try:
            storage_time_zone = ZoneInfo(time_zone_parts[1])
            logger.debug("storage time_zone from lssystem: '{}', resolved to '{}'".format(
                time_zone, storage_time_zone))
            return storage_time_zone
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("cannot resolve storage time_zone '{}'".format(time_zone))
            return None

    def _get_last_sync_time(self, vg_replication, recovery_loc_idx):
        running_recovery_point = self._getattr_as_str(
            vg_replication, 'location{}_running_recovery_point'.format(recovery_loc_idx), '')
        if running_recovery_point:
            try:
                last_sync_time = datetime.now(timezone.utc) - timedelta(seconds=int(running_recovery_point))
                logger.debug("DR location {}: last_sync_time '{}' from running_recovery_point '{}' seconds".format(
                    recovery_loc_idx, last_sync_time, running_recovery_point))
                return last_sync_time
            except ValueError:
                logger.warning("cannot parse location{}_running_recovery_point '{}'".format(
                    recovery_loc_idx, running_recovery_point))
                return None

        fixed_recovery_point = self._getattr_as_str(
            vg_replication, 'location{}_fixed_recovery_point'.format(recovery_loc_idx), '')
        if fixed_recovery_point:
            try:
                fixed_recovery_point_time = datetime.strptime(fixed_recovery_point,
                                                              array_settings.FIXED_RECOVERY_POINT_TIME_FORMAT)
            except ValueError:
                logger.warning("cannot parse location{}_fixed_recovery_point '{}'".format(
                    recovery_loc_idx, fixed_recovery_point))
                return None
            storage_time_zone = self._get_local_system_time_zone()
            if storage_time_zone is None:
                logger.warning("DR location {}: cannot convert fixed_recovery_point '{}' to UTC without the storage "
                               "time_zone, leaving last_sync_time unset".format(recovery_loc_idx,
                                                                                fixed_recovery_point))
                return None
            storage_local_time = fixed_recovery_point_time.replace(tzinfo=storage_time_zone)
            last_sync_time = storage_local_time.astimezone(timezone.utc)
            logger.debug("DR location {}: fixed_recovery_point '{}' read in storage time_zone '{}' as '{}', "
                         "last_sync_time in UTC '{}'".format(
                             recovery_loc_idx, fixed_recovery_point, storage_time_zone, storage_local_time,
                             last_sync_time))
            return last_sync_time

        logger.info("No recovery point reported for DR location {}".format(recovery_loc_idx))
        return None

    def _build_replication_info(self, vg_replication):
        recovery_loc_idx = self._get_recovery_location_index(vg_replication)

        last_sync_time = self._get_last_sync_time(vg_replication, recovery_loc_idx)

        dr_link_status = self._getattr_as_str(vg_replication, 'dr_link_status', array_settings.UNKNOWN)
        proto_status = self._map_dr_link_status_to_proto_status(dr_link_status)
        dr_status_message = self._build_replication_status_message(vg_replication, recovery_loc_idx, dr_link_status)

        return ReplicationInfo(
            last_sync_time=last_sync_time,
            replication_status=proto_status,
            status_message=dr_status_message
        )

    @register_csi_plugin()
    def get_last_async_snapshot_info(self, volume_group_id):
        logger.info("get_last_async_snapshot_info: called for volume_group_id='{}'".format(volume_group_id))

        vg_replication = self._lsvolumegroupreplication(volume_group_id)
        if not vg_replication:
            logger.error(
                "No replication record found for "
                "volume_group_id='{}'".format(volume_group_id)
            )
            raise array_errors.ObjectNotFoundError(volume_group_id)

        return self._build_replication_info(vg_replication)

    def is_volume_in_replicated_volume_group(self, volume_id):
        if not self._is_earreplication_supported():
            return False
        cli_volume = self._get_cli_volume_by_wwn(volume_id, not_exist_err=False)
        if not cli_volume:
            return False
        # Objects are referenced by name: through a storage partition management IP,
        # objects in a partition must be specified by name (CMMVC7415E)
        logger.debug("getting full view of volume '{}' (id '{}') by name".format(cli_volume.name, cli_volume.id))
        cli_volume = self._get_cli_volume(cli_volume.name)
        volume_group_id = self._getattr_as_str(cli_volume, 'volume_group_id', '')
        if not volume_group_id:
            return False
        volume_group_name = self._getattr_as_str(cli_volume, 'volume_group_name', '') or volume_group_id
        logger.debug("volume '{}' is in volume group '{}' (id '{}'), getting its replication policy by name".format(
            cli_volume.name, volume_group_name, volume_group_id))
        replication_policy = self._get_replication_policy(volume_group_name)
        if not replication_policy:
            logger.info("volume '{}' is in volume group '{}' without a replication policy".format(
                cli_volume.name, volume_group_name))
            return False
        logger.info("volume '{}' is in volume group '{}' with replication policy '{}'".format(
            cli_volume.name, volume_group_name, replication_policy))
        return True

    def _is_remote_volume_uid_supported(self, raw_cli_volume):
        return hasattr(raw_cli_volume, 'remote_volume_uid')

    @register_csi_plugin()
    def get_replication_destination_info(self, object_id, object_uid):
        volume_internal_id = object_id if object_id else self._get_volume_internal_id_from_uid(object_uid)
        raw_cli_volume = self._get_cli_volume(volume_internal_id)

        if not self._is_remote_volume_uid_supported(raw_cli_volume):
            raise array_errors.ReplicationDestinationInfoNotSupportedError(raw_cli_volume.name)

        logger.info("volume '{}': retrieving destination info from remote_volume_uid field in lsvdisk".format(
            raw_cli_volume.name))
        return self._get_destination_volume_handle_from_replication_fields(raw_cli_volume)

    def _get_destination_volume_handle_from_replication_fields(self, raw_cli_volume):
        volume_group_id = self._getattr_as_str(raw_cli_volume, 'volume_group_id', '')
        if not volume_group_id:
            logger.info("volume '{}' is not part of a volume group, skipping replication fields lookup".format(
                raw_cli_volume.name))
            return None

        vg_replication = self._lsvolumegroupreplication(volume_group_id)
        if not vg_replication:
            logger.info("volume group '{}' has no replication policy, "
                        "skipping replication fields lookup".format(volume_group_id))
            return None

        recovery_idx = self._get_recovery_location_index(vg_replication)
        remote_internal_id = self._getattr_as_str(raw_cli_volume, 'location{}_volume_id'.format(recovery_idx), '')
        remote_uid = self._getattr_as_str(raw_cli_volume, 'remote_volume_uid', '')

        if not remote_internal_id or not remote_uid:
            logger.info("replication fields not yet available for volume '{}' "
                        "(location{}_volume_id='{}', remote_volume_uid='{}')".format(
                            raw_cli_volume.name, recovery_idx, remote_internal_id, remote_uid))
            return None

        dest_thin_volume = ThinVolume(
            capacity_bytes=int(raw_cli_volume.capacity),
            id=remote_uid,
            internal_id=remote_internal_id,
            name=raw_cli_volume.name,
            array_type=self.array_type
        )
        return get_volume_id(dest_thin_volume, None)

    def _get_replication_policy(self, volume_group_id):
        volume_group_replication = self._lsvolumegroupreplication(volume_group_id)
        if not volume_group_replication:
            return None
        return volume_group_replication.replication_policy_name

    def _is_earreplication_supported(self):
        return hasattr(self.client.svctask, "chvolumereplicationinternals")

    def _create_rcrelationship(self, master_cli_volume_id, aux_cli_volume_id, other_system_id, copy_type):
        logger.info("creating remote copy relationship for master volume id: {0} "
                    "and auxiliary volume id: {1} with system {2} using {3} copy type".format(master_cli_volume_id,
                                                                                              aux_cli_volume_id,
                                                                                              other_system_id,
                                                                                              copy_type))
        kwargs = build_create_replication_kwargs(master_cli_volume_id, aux_cli_volume_id, other_system_id, copy_type)
        try:
            svc_response = self.client.svctask.mkrcrelationship(**kwargs)
            return self._get_id_from_response(svc_response)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running mkrcrelationship {}".format(self._format_cli_args(kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during creation of rcrelationship for volume id {0} "
                               "with volume id {1} of system {2}: {3}".format(master_cli_volume_id,
                                                                              aux_cli_volume_id,
                                                                              other_system_id,
                                                                              ex))
            else:
                logger.error("failed to create rcrelationship for volume id {0} "
                             "with volume id {1} of system {2}: {3}".format(master_cli_volume_id,
                                                                            aux_cli_volume_id,
                                                                            other_system_id,
                                                                            ex))
                raise ex
        return None

    def _start_rcrelationship(self, rcrelationship_id, primary_endpoint_type=None, force=False):
        logger.info("starting remote copy relationship with id: {} primary: {} force: {}".format(rcrelationship_id,
                                                                                                 primary_endpoint_type,
                                                                                                 force))
        try:
            kwargs = build_start_replication_kwargs(rcrelationship_id, primary_endpoint_type, force)
            self.client.svctask.startrcrelationship(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running startrcrelationship {}".format(self._format_cli_args(kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered while starting rcrelationship '{}': {}".format(rcrelationship_id,
                                                                                                     ex.my_message))
            else:
                logger.warning("failed to start rcrelationship '{}': {}".format(rcrelationship_id, ex))

    @register_csi_plugin()
    def create_replication(self, replication_request):
        if replication_request.replication_type == array_settings.REPLICATION_TYPE_MIRROR:
            self._create_replication(replication_request)
        elif replication_request.replication_type == array_settings.REPLICATION_TYPE_EAR:
            self._create_ear_replication(replication_request)

    def _create_replication(self, replication_request):
        rc_id = self._create_rcrelationship(replication_request.volume_internal_id,
                                            replication_request.other_volume_internal_id,
                                            replication_request.other_system_id,
                                            replication_request.copy_type)
        self._start_rcrelationship(rc_id)

    def _create_ear_replication(self, replication_request):
        if not self._is_earreplication_supported():
            logger.info("EAR replication is not supported on the existing storage")
            return

        replication_policy = replication_request.replication_policy
        volume_group_id = replication_request.volume_internal_id

        self._clear_ear_demote_state(volume_group_id)
        self._change_volume_group_policy(volume_group_id)
        self._change_volume_group_policy(volume_group_id, replication_policy)

    def _stop_rcrelationship(self, rcrelationship_id, add_access_to_secondary=False):
        logger.info("stopping remote copy relationship with id: {}. access: {}".format(rcrelationship_id,
                                                                                       add_access_to_secondary))
        kwargs = build_stop_replication_kwargs(rcrelationship_id, add_access_to_secondary)
        try:
            self.client.svctask.stoprcrelationship(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running stoprcrelationship {}".format(self._format_cli_args(kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered while stopping"
                               " rcrelationship '{0}': {1}".format(rcrelationship_id,
                                                                   ex.my_message))
            else:
                logger.warning("failed to stop rcrelationship '{0}': {1}".format(rcrelationship_id, ex))

    def _delete_rcrelationship(self, rcrelationship_id):
        logger.info("deleting remote copy relationship with id: {0}".format(rcrelationship_id))
        try:
            self.client.svctask.rmrcrelationship(object_id=rcrelationship_id)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmrcrelationship -object_id {}".format(rcrelationship_id))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during rcrelationship"
                               " '{0}' deletion: {1}".format(rcrelationship_id,
                                                             ex.my_message))
            else:
                logger.warning("failed to delete rcrelationship '{0}': {1}".format(rcrelationship_id, ex))

    @register_csi_plugin()
    def delete_replication(self, replication, is_ramen_ear=False):
        if replication.replication_type == array_settings.REPLICATION_TYPE_MIRROR:
            self._delete_replication(replication.name)
        elif replication.replication_type == array_settings.REPLICATION_TYPE_EAR:
            self._delete_ear_replication(replication.volume_group_id, is_ramen_ear)

    def _delete_replication(self, replication_name):
        rcrelationship = self._get_rcrelationship_by_name(replication_name, not_exist_error=False)
        if not rcrelationship:
            logger.info("could not find replication with name {}".format(replication_name))
            return
        self._stop_rcrelationship(rcrelationship.id)
        self._delete_rcrelationship(rcrelationship.id)

    def _delete_ear_replication(self, volume_group_id, is_ramen_ear=False):
        if not self._is_earreplication_supported():
            logger.info("EAR replication is not supported on the existing storage")
            return

        self._clear_ear_demote_state(volume_group_id)
        if is_ramen_ear and self._get_replication_mode(volume_group_id) == array_settings.ENDPOINT_TYPE_RECOVERY:
            logger.info("volume group '{}' is in recovery mode, skipping policy removal".format(
                volume_group_id))
            return

        self._change_volume_group_policy(volume_group_id)

    def _promote_replication_endpoint(self, endpoint_type, replication_name):
        logger.info("making '{}' primary for remote copy relationship {}".format(endpoint_type, replication_name))
        try:
            self.client.svctask.switchrcrelationship(primary=endpoint_type, object_id=replication_name)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running switchrcrelationship -primary {} -object_id {}".format(
                endpoint_type, replication_name))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered while making '{}' primary"
                               " for rcrelationship {}: {}".format(endpoint_type,
                                                                   replication_name,
                                                                   ex.my_message))
            else:
                logger.error("failed to make '{}' primary for rcrelationship {}: {}".format(endpoint_type,
                                                                                            replication_name,
                                                                                            ex.my_message))
                raise
        logger.info("succeeded making '{}' primary for remote copy relationship {}".format(endpoint_type,
                                                                                           replication_name))

    def _ensure_endpoint_is_primary(self, rcrelationship, endpoint_type):
        if self._is_replication_endpoint_primary(rcrelationship, endpoint_type):
            logger.info("'{}' is already primary for rcrelationship {}. "
                        "skipping the switch".format(endpoint_type,
                                                     rcrelationship.name))
            return
        if self._is_replication_idle(rcrelationship):
            other_endpoint_type = self._get_other_endpoint_type(endpoint_type)
            self._start_rcrelationship(rcrelationship.id, primary_endpoint_type=other_endpoint_type, force=True)
        self._promote_replication_endpoint(endpoint_type, rcrelationship.name)

    @register_csi_plugin()
    def promote_replication_volume(self, replication, is_ramen_ear=False, force=False):
        if replication.replication_type == array_settings.REPLICATION_TYPE_MIRROR:
            self._promote_replication_volume(replication.name)
        elif replication.replication_type == array_settings.REPLICATION_TYPE_EAR:
            self._promote_ear_replication_volume(
                replication.volume_group_id,
                replication_policy=replication.name,
                is_ramen_ear=is_ramen_ear,
                force=force
            )

    def _promote_replication_volume(self, replication_name):
        rcrelationship = self._get_rcrelationship_by_name(replication_name)
        if self._is_replication_disconnected(rcrelationship):
            self._stop_rcrelationship(rcrelationship.id, add_access_to_secondary=True)
            return
        endpoint_type = self._get_replication_endpoint_type(rcrelationship)
        self._ensure_endpoint_is_primary(rcrelationship, endpoint_type)

    def _promote_ear_replication_volume(self, volume_group_id, replication_policy=None, is_ramen_ear=False,
                                        force=False):
        if not self._is_earreplication_supported():
            logger.info("EAR replication is not supported on the existing storage")
            return

        # Writes resume after promote, so a later demote needs a new final sync
        if self._clear_ear_demote_state(volume_group_id):
            logger.info("cleared demote state of volume group '{}' during promote".format(volume_group_id))

        if self._get_replication_mode(volume_group_id) == array_settings.ENDPOINT_TYPE_RECOVERY:
            logger.info("Changing the local volume group to be an independent copy")
            self._promote_ear_replication_to_independent(volume_group_id, is_ramen_ear)

        if self._get_replication_mode(volume_group_id) == array_settings.ENDPOINT_TYPE_INDEPENDENT:
            logger.info("Changing the local volume group to be a production copy")
            self._promote_ear_replication_to_production(volume_group_id, replication_policy=replication_policy,
                                                        is_ramen_ear=is_ramen_ear, force=force)
        else:
            logger.info("Can't be promoted because the local volume group is not an independent copy")

    def _promote_ear_replication_to_independent(self, volume_group_id, is_ramen_ear=False):
        try:
            self._chvolumegroupreplication(volume_group_id, mode=array_settings.ENDPOINT_TYPE_INDEPENDENT)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if is_ramen_ear and EAR_PROMOTE_DIVERGED_COPY_NOT_SYNCED in ex.my_message:
                logger.warning("volume group '{}' recovery copy is diverged and not yet synced, "
                               "retrying with accessdivergedcopy flag".format(volume_group_id))
                self._chvolumegroupreplication(volume_group_id, mode=array_settings.ENDPOINT_TYPE_INDEPENDENT,
                                               accessdivergedcopy=array_settings.ACCESSDIVERGEDCOPY)
            else:
                raise

    def _assign_requested_policy_to_partition_vg(self, volume_group_id, partition_name, replication_policy):
        # In a partition the replication policy is not assigned to the recovery VG automatically.
        # Assign only the policy named in the request (VolumeReplicationClass), never any other policy.
        logger.info("assigning requested replication policy '{}' to volume group '{}' in partition '{}'".format(
            replication_policy, volume_group_id, partition_name))
        try:
            self._change_volume_group_policy(volume_group_id, replication_policy)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if any(code in ex.my_message for code in (NAME_NOT_EXIST_OR_MEET_RULES,
                                                      REPLICATION_POLICY_NOT_IN_VG_PARTITION,
                                                      REPLICATION_POLICY_NOT_APPLICABLE_TO_PARTITION_VG)):
                raise array_errors.ReplicationPolicyNotAssignedError(volume_group_id, partition_name,
                                                                     replication_policy, ex.my_message)
            raise
        logger.debug("assigned replication policy '{}' to volume group '{}' in partition '{}'".format(
            replication_policy, volume_group_id, partition_name))

    def _promote_ear_replication_to_production(self, volume_group_id, replication_policy=None,
                                               is_ramen_ear=False, force=False):
        if replication_policy:
            vg_replication = self._lsvolumegroupreplication(volume_group_id)
            partition_name = getattr(vg_replication, 'partition_name', '') if vg_replication else ''
            current_policy = getattr(vg_replication, 'replication_policy_name', '') if vg_replication else ''
            logger.debug("volume group '{}': partition '{}', assigned replication policy '{}', "
                         "requested replication policy '{}'".format(volume_group_id, partition_name,
                                                                    current_policy, replication_policy))
            if partition_name and not current_policy:
                self._assign_requested_policy_to_partition_vg(volume_group_id, partition_name, replication_policy)

        try:
            self._chvolumegroupreplication(volume_group_id, mode=array_settings.ENDPOINT_TYPE_PRODUCTION)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            is_remote_storage_unreachable = any(
                code in ex.my_message
                for code in (
                    EAR_PROMOTE_REMOTE_PARTNERSHIP_UNAVAILABLE,
                    EAR_PROMOTE_REMOTE_UNREACHABLE,
                )
            )
            if is_ramen_ear and is_remote_storage_unreachable and force:
                # A force-promote is used to restart replication, which needs the DR storage, so it must not
                # succeed while the volume group stays independent
                logger.warning("DR storage is unreachable, force-promote of volume group '{}' cannot restart "
                               "replication, replication operator will retry: {}".format(volume_group_id,
                                                                                         ex.my_message))
                raise array_errors.ForcePromoteDrStorageUnreachableError(volume_group_id, ex.my_message)
            if is_ramen_ear and is_remote_storage_unreachable:
                logger.warning("DR storage is unreachable, accepting promote of volume group '{}' as an independent "
                               "copy so that failover succeeds even when the DR link is down: {}".format(
                                   volume_group_id, ex.my_message))
                return

            is_remote_storage_vg_mode_not_ready = any(
                code in ex.my_message
                for code in (
                    EAR_PROMOTE_REMOTE_NOT_READY,
                    EAR_PROMOTE_REMOTE_INTERNAL_ERROR,
                    EAR_PROMOTE_REMOTE_NOT_INDEPENDENT,
                )
            )
            if is_remote_storage_vg_mode_not_ready:
                logger.warning("remote storage's volume group mode not independent yet for volume group '{}', "
                               "replication operator will retry: {}".format(volume_group_id, ex.my_message))
                raise array_errors.SecondaryStorageTransitionToProductionNotReadyError(ex.my_message)
            logger.error("failed to promote volume group '{}' to production: {}".format(
                volume_group_id, ex.my_message))
            raise

    @register_csi_plugin()
    def demote_replication_volume(self, replication, is_ramen_ear=False):
        if replication.replication_type == array_settings.REPLICATION_TYPE_MIRROR:
            self._demote_replication_volume(replication.name)
        elif replication.replication_type == array_settings.REPLICATION_TYPE_EAR:
            self._demote_ear_replication_volume(replication.volume_group_id, replication.volume_group_name,
                                                is_ramen_ear)

    def _demote_replication_volume(self, replication_name):
        rcrelationship = self._get_rcrelationship_by_name(replication_name)
        endpoint_type_to_promote = self._get_replication_other_endpoint_type(rcrelationship)
        self._ensure_endpoint_is_primary(rcrelationship, endpoint_type_to_promote)

    def _ear_demote_state_key(self, volume_group_id):
        return self.endpoint, volume_group_id

    def _get_hosts_by_mapped_volume_in_volume_group(self, volume_group_name):
        filter_value = 'volume_group_name={}'.format(volume_group_name)
        cli_volumes = self._lsvdisk_list(filtervalue=filter_value)
        if not cli_volumes:
            return None
        volume_names_by_id = {cli_volume.id: cli_volume.name for cli_volume in cli_volumes}

        hosts_by_mapped_volume = {}
        for mapping in self.client.svcinfo.lshostvdiskmap():
            volume_name = volume_names_by_id.get(mapping.get('vdisk_id', ''))
            if volume_name:
                hosts_by_mapped_volume.setdefault(volume_name, []).append(mapping.get('name', ''))
        return hosts_by_mapped_volume

    def _clear_ear_demote_state(self, volume_group_id):
        with _ear_demote_states_lock:
            return _ear_demote_states.pop(self._ear_demote_state_key(volume_group_id), None)

    def _wait_until_ear_final_sync_can_cover_all_writes(self, volume_group_id, volume_group_name,
                                                        volume_group_replication, replication_mode):
        # Ramen promotes the peer once demote succeeds, so demote must not succeed before the final sync.
        # The final sync can run only from a production copy while replication runs, so wait otherwise.
        dr_link_status = getattr(volume_group_replication, 'dr_link_status', '')
        is_production = replication_mode == array_settings.ENDPOINT_TYPE_PRODUCTION
        if not is_production or dr_link_status not in array_settings.FINAL_SYNC_DR_LINK_STATES:
            self._clear_ear_demote_state(volume_group_id)
            message = "final sync of volume group {} to DR storage cannot complete, replication mode is '{}' " \
                      "and DR link status is '{}'".format(volume_group_name, replication_mode, dr_link_status)
            logger.warning("demote waits: {}".format(message))
            raise array_errors.OperationNotReadyError(message)

        # A final sync covers all writes only when no volume of the volume group is mapped to a host
        hosts_by_mapped_volume = self._get_hosts_by_mapped_volume_in_volume_group(volume_group_name)
        if hosts_by_mapped_volume is None or hosts_by_mapped_volume:
            self._clear_ear_demote_state(volume_group_id)
            if hosts_by_mapped_volume is None:
                reason = "its volumes cannot be listed"
            else:
                reason = "volumes are still mapped to hosts: {}".format(hosts_by_mapped_volume)
            message = "final sync of volume group {} waits, {}".format(volume_group_name, reason)
            logger.warning("demote waits: {}".format(message))
            raise array_errors.OperationNotReadyError(message)

    def _demote_ear_replication_volume(self, volume_group_id, volume_group_name, is_ramen_ear=False):
        if not self._is_earreplication_supported():
            logger.info("EAR replication is not supported on the existing storage")
            return

        if not is_ramen_ear:
            logger.info("skipping demote for volume group '{}': not required for non-Ramen EAR".format(
                volume_group_name))
            return

        # Validate volume group exists
        volume_group_replication = self._lsvolumegroupreplication(volume_group_name)
        if not volume_group_replication:
            logger.error("Volume group replication not found for {}".format(volume_group_name))
            raise array_errors.ObjectNotFoundError(volume_group_name)

        replication_mode = self._get_replication_mode(volume_group_name)
        if replication_mode == array_settings.ENDPOINT_TYPE_RECOVERY:
            self._clear_ear_demote_state(volume_group_id)
            logger.info("volume group {} is a recovery copy, its DR storage is already the production copy, "
                        "no final sync needed, demote successful".format(volume_group_name))
            return

        self._wait_until_ear_final_sync_can_cover_all_writes(volume_group_id, volume_group_name,
                                                             volume_group_replication, replication_mode)

        # The final sync stays valid until the next promote, so repeated demotes reuse it
        state_key = self._ear_demote_state_key(volume_group_id)
        with _ear_demote_states_lock:
            demote_state = _ear_demote_states.get(state_key)
            is_first_attempt = demote_state is None
            if is_first_attempt:
                demote_state = {'start_time': time.time(), 'is_checkpoint_created': False, 'is_achieved': False}
                _ear_demote_states[state_key] = demote_state
            is_checkpoint_created = demote_state['is_checkpoint_created']
            is_achieved = demote_state['is_achieved']

        if is_achieved:
            logger.info("Checkpoint already achieved for volume group {}, demote successful".format(
                volume_group_name))
            return

        if is_first_attempt:
            logger.info("First demote attempt for volume group {}, creating checkpoint".format(volume_group_name))
            try:
                self._chvolumegroupreplication(volume_group_name, checkpoint=array_settings.CHECKPOINT)
            except Exception:
                self._clear_ear_demote_state(volume_group_id)
                raise
            with _ear_demote_states_lock:
                demote_state['is_checkpoint_created'] = True
        elif not is_checkpoint_created:
            # checkpoint_achieved may still refer to an older checkpoint until the new one is created
            message = "checkpoint of volume group {} is being created".format(volume_group_name)
            logger.info("demote waits: {}".format(message))
            raise array_errors.OperationNotReadyError(message)
        else:
            elapsed_time = time.time() - demote_state['start_time']
            logger.info("Retry demote for volume group {}, checking checkpoint status "
                        "(elapsed time: {:.1f}s)".format(volume_group_name, elapsed_time))

        # Re-fetch after checkpoint creation (or on retry) to get current state
        volume_group_replication = self._lsvolumegroupreplication(volume_group_name)
        checkpoint_achieved = getattr(volume_group_replication, 'checkpoint_achieved', 'no')

        if checkpoint_achieved == 'yes':
            with _ear_demote_states_lock:
                demote_state['is_achieved'] = True
            logger.info("Checkpoint achieved for volume group {}, demote successful".format(volume_group_name))
            return
        # Checkpoint not ready - raise error to trigger retry with UNAVAILABLE status
        logger.info("Checkpoint not yet achieved for volume group {}, will retry".format(volume_group_name))
        raise array_errors.OperationNotReadyError(
            "Checkpoint not yet achieved for volume group {}".format(volume_group_name))

    def _get_host_name_if_equal(self, nvme_host, fc_host, iscsi_host):
        unique_names = {nvme_host, iscsi_host, fc_host}
        unique_names.discard(None)
        if len(unique_names) == 1:
            return unique_names.pop()
        return None

    def _addsnapshotcommon(self, name, **kwargs):
        kwargs['name'] = name
        try:
            return self.client.svctask.addsnapshot(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running addsnapshot {}".format(self._format_cli_args(kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered while creating snapshot '{}': {}".format(name,
                                                                                               ex.my_message))
            else:
                logger.error("cannot create snapshot {0}, Reason is: {1}".format(name, ex))
                if OBJ_ALREADY_EXIST in ex.my_message:
                    raise array_errors.SnapshotAlreadyExists(name, self.endpoint)
                if NAME_NOT_EXIST_OR_MEET_RULES in ex.my_message or NOT_CHILD_POOL in ex.my_message:
                    raise array_errors.PoolDoesNotExist(kwargs.get('pool'), self.endpoint)
                if NOT_ENOUGH_EXTENTS_IN_POOL_CREATE in ex.my_message:
                    raise array_errors.NotEnoughSpaceInPool(id_or_name=kwargs.get('pool'))
                if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, INVALID_NAME, TOO_MANY_CHARS)):
                    raise array_errors.InvalidArgumentError(ex.my_message)
                raise ex
            return None

    def _addsnapshot(self, name, source_volume_id, pool, retention_minutes=None):
        kwargs = {
            'volumes': source_volume_id,
            'pool': pool
        }
        if retention_minutes:
            kwargs['retentionminutes'] = retention_minutes
        return self._addsnapshotcommon(name, **kwargs)

    def _addvgsnapshot(self, name, volume_group):
        kwargs = {
            'volumegroup': volume_group,
            'retentionminutes': 5
        }
        return self._addsnapshotcommon(name, **kwargs)

    def _get_id_from_response(self, response):
        message = str(response.response[0])
        id_start, id_end = message.find('[') + 1, message.find(']')
        raw_id = message[id_start:id_end]
        return int(raw_id)

    def _lsvolumesnapshot(self, **kwargs):
        try:
            return self.client.svcinfo.lsvolumesnapshot(**kwargs).as_single_element
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if OBJ_NOT_FOUND in ex.my_message or NAME_NOT_EXIST_OR_MEET_RULES in ex.my_message:
                logger.info("snapshot not found for args: {}".format(kwargs))
            elif any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, VALUE_TOO_LONG)):
                raise array_errors.InvalidArgumentError(ex.my_message)
            else:
                raise ex
        return None

    def _get_cli_snapshot_by_id(self, snapshot_id):
        return self._lsvolumesnapshot(object_id=snapshot_id)

    def _get_cli_snapshot_by_name(self, snapshot_name):
        filter_value = 'snapshot_name={}'.format(snapshot_name)
        return self._lsvolumesnapshot(filtervalue=filter_value)

    def _add_snapshot(self, snapshot_name, source_id, pool, retention_minutes=None):
        svc_response = self._addsnapshot(snapshot_name, source_id, pool, retention_minutes)
        snapshot_id = self._get_id_from_response(svc_response)
        cli_snapshot = self._get_cli_snapshot_by_id(snapshot_id)
        if cli_snapshot is None:
            raise array_errors.ObjectNotFoundError(snapshot_id)
        return cli_snapshot

    def _add_vg_snapshot(self, snapshot_name, volume_group):  # This is a partition-only function
        self._addvgsnapshot(snapshot_name, volume_group)
        cli_snapshot = self._get_cli_snapshot_by_name(snapshot_name)
        if cli_snapshot is None:
            raise array_errors.ObjectNotFoundError(snapshot_name)
        return cli_snapshot

    def _mkvolumegroup(self, name, **cli_kwargs):
        pool = cli_kwargs['pool'] if 'pool' in cli_kwargs else None
        try:
            svc_response = self.client.svctask.mkvolumegroup(name=name, **cli_kwargs)
            return self._get_id_from_response(svc_response)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running mkvolumegroup -name {} {}".format(name, self._format_cli_args(cli_kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning(
                    "exception encountered during creation of volume group and volume {0}: {1}".format(name,
                                                                                                       ex.my_message))
            else:
                logger.error("Cannot create volume {0}, Reason is: {1}".format(name, ex.my_message))
                if OBJ_ALREADY_EXIST in ex.my_message:
                    raise array_errors.VolumeAlreadyExists(name, self.endpoint)
                if NOT_ENOUGH_EXTENTS_IN_POOL_CREATE in ex.my_message:
                    raise array_errors.NotEnoughSpaceInPool(id_or_name=pool)
                if any(msg_id in ex.my_message for msg_id in (NAME_NOT_EXIST_OR_MEET_RULES, NON_ASCII_CHARS,
                                                              INVALID_NAME, TOO_MANY_CHARS)):
                    raise array_errors.InvalidArgumentError(ex.my_message)
                raise ex
        return None

    def _get_cli_volume_id_from_volume_group(self, filter, filter_parameter):
        filter_value = '{}={}'.format(filter, filter_parameter)
        cli_volume = self._lsvdisk_single_element(filtervalue=filter_value)
        return cli_volume.id

    def _rollback_create_volume_from_snapshot(self, cli_volume_id, volume_group_name):
        self._rmvolume(cli_volume_id)
        self._rmvolumegroup(volume_group_name)

    def _change_volume_group(self, partition_name, cli_volume_id, volume_group=None):
        # cli_volume_id is name except when coming _fix_creation_side_effects
        cli_kwargs = {}
        if volume_group:
            cli_kwargs['volumegroup'] = volume_group
        else:
            cli_kwargs['novolumegroup'] = True
        self._chvdisk(partition_name, cli_volume_id, **cli_kwargs)

    def _change_volume_group_policy(self, id_or_name, replication_policy=None):
        cli_kwargs = {}
        if replication_policy:
            cli_kwargs['replicationpolicy'] = replication_policy
        else:
            cli_kwargs['noreplicationpolicy'] = True
        self._chvolumegroup(id_or_name, **cli_kwargs)

    def _rename_volume(self, cli_volume_id, name):
        self._chvdisk(None, cli_volume_id, name=name)

    def _chvdisk(self, partition_name, cli_volume_id, **kwargs):
        # cli_volume_id is name except when coming _fix_creation_side_effects
        try:
            if partition_name:
                self.client.svctask.chvolume(vdisk_id=cli_volume_id, **kwargs)
            else:
                self.client.svctask.chvdisk(vdisk_id=cli_volume_id, **kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running {} -vdisk_id {} {}".format(
                "chvolume" if partition_name else "chvdisk", cli_volume_id, self._format_cli_args(kwargs)))
            if is_warning_message(ex.my_message):
                logger.warning(
                    "exception encountered while changing volume parameters '{}': {}".format(kwargs, ex.my_message))
            else:
                if OBJ_ALREADY_EXIST in ex.my_message:
                    raise array_errors.VolumeAlreadyExists(kwargs, self.endpoint)
                raise ex

    def _rmvolumegroup(self, id_or_name, not_exist_error=False):
        logger.info("deleting volume group : {0}".format(id_or_name))
        try:
            self.client.svctask.rmvolumegroup(object_id=id_or_name)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmvolumegroup -object_id {}".format(id_or_name))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during deletion of volume group {}: {}".format(id_or_name,
                                                                                                     ex.my_message))
            else:
                logger.error("Failed to delete volume group {}".format(id_or_name))
                if OBJ_NOT_FOUND in ex.my_message or VOL_NOT_FOUND in ex.my_message:
                    logger.warning(array_errors.ObjectNotFoundError(id_or_name))
                    if not not_exist_error:
                        return
                raise ex

    def _is_vdisk_has_fcmaps(self, vdisk_uid):
        if not vdisk_uid:
            return False
        cli_volume = self._get_cli_volume_by_wwn(vdisk_uid, not_exist_err=False)
        if self._is_earreplication_supported():
            return cli_volume and cli_volume.replication_mode and cli_volume.fc_map_count != \
                common_settings.EAR_VOLUME_FC_MAP_COUNT
        return cli_volume and cli_volume.FC_id

    def _raise_invalid_io_group(self, io_group, error_message):
        if NOT_VALID_IO_GROUP in error_message:
            raise array_errors.IoGroupIsInValid(io_group)

    def _is_port_invalid(self, message_from_storage):
        return FC_PORT_IS_NOT_VALID in message_from_storage or \
            ISCSI_PORT_IS_NOT_VALID in message_from_storage or \
            NVME_PORT_IS_ALREADY_ASSIGNED in message_from_storage

    def _mkhost(self, host_name, connectivity_type, port, io_group, partition_name, port_set):
        cli_kwargs = build_create_host_kwargs(host_name, connectivity_type, port, io_group, partition_name, port_set)
        try:
            self.client.svctask.mkhost(**cli_kwargs)
            return 200
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running mkhost {}".format(self._format_cli_args(cli_kwargs)))
            self._raise_invalid_io_group(io_group, ex.my_message)
            if OBJ_ALREADY_EXIST in ex.my_message:
                raise array_errors.HostAlreadyExists(host_name, self.endpoint)
            if self._is_port_invalid(ex.my_message):
                logger.warning("exception {}".format(ex.my_message))
                return 400
            if any(msg_id in ex.my_message for msg_id in (OBJECT_NOT_OF_TYPE_OF_HOST, VALUE_TOO_LONG,
                                                          ENTITY_DOES_NOT_EXIST)):
                logger.warning("exception encountered during host {} creation : {}, might be related to bad \
                               portset".format(host_name, ex.my_message))
                return 400
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during host {} creation : {}".format(host_name, ex.my_message))
            logger.warning("exception {}".format(ex.my_message))
            raise ex

    @register_csi_plugin()
    def create_host(self, host_name, initiators, connectivity_type, io_group, partition_name=None, port_set=None):
        ports = get_connectivity_type_ports(initiators, connectivity_type)
        if partition_name:
            if io_group:
                raise array_errors.UnSupportedParameterThroughPartition("iogrp")
            good_ports = []
            for port in ports:
                status_code = self._mkhost(host_name, connectivity_type, port, io_group, partition_name, port_set)
                if status_code == 200:
                    logger.info("Partition host {} port {} is verified".format(host_name, port))
                    good_ports.append(port)
                    self._rmhost(host_name)
                else:
                    logger.info("Partition host {} port {} is not verified".format(host_name, port))
            if not good_ports:
                raise array_errors.NoPortIsValid(host_name)
            delim = ":" if connectivity_type == array_settings.FC_CONNECTIVITY_TYPE else ","
            ports = [delim.join(good_ports)]
        for port in ports:
            status_code = self._mkhost(host_name, connectivity_type, port, io_group, partition_name, port_set)
            if status_code == 200:
                if io_group:
                    logger.info(svc_messages.CREATE_HOST_WITH_IO_GROUP.format(host_name, port, io_group))
                else:
                    logger.info(svc_messages.CREATE_HOST_WITHOUT_IO_GROUP.format(host_name, port))
                return
        raise array_errors.NoPortIsValid(host_name)

    def _rmhost(self, host_name):
        try:
            self.client.svctask.rmhost(object_id=host_name)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmhost -object_id {}".format(host_name))
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during host {} deletion : {}".format(host_name, ex.my_message))
                return
            raise ex

    @register_csi_plugin()
    def delete_host(self, host_name):
        logger.info(svc_messages.DELETE_HOST.format(host_name))
        self._rmhost(host_name)

    def _raise_error_when_no_ports_added(self, host_name):
        cli_host = self._get_cli_host(host_name)
        if int(cli_host.port_count) == 0:
            self.delete_host(host_name)
            raise array_errors.NoPortIsValid(host_name)

    def _addhostport(self, host_name, connectivity_type, port):
        cli_kwargs = build_host_port_command_kwargs(host_name, connectivity_type, port)
        try:
            self.client.svctask.addhostport(**cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running addhostport {}".format(self._format_cli_args(cli_kwargs)))
            if not self._is_port_invalid(ex.my_message):
                if is_warning_message(ex.my_message):
                    logger.warning("exception encountered during adding port {} to host {} : {}".format(
                        port, host_name, ex.my_message))
                raise ex

    @register_csi_plugin()
    def add_ports_to_host(self, host_name, initiators, connectivity_type):
        ports = get_connectivity_type_ports(initiators, connectivity_type)
        for port in ports:
            logger.info(svc_messages.ADD_PORT_TO_HOST.format(port, host_name))
            self._addhostport(host_name, connectivity_type, port)
        self._raise_error_when_no_ports_added(host_name)

    def _rmhostport(self, host_name, connectivity_type, port):
        cli_kwargs = build_host_port_command_kwargs(host_name, connectivity_type, port)
        try:
            self.client.svctask.rmhostport(**cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmhostport {}".format(self._format_cli_args(cli_kwargs)))
            if not self._is_port_invalid(ex.my_message):
                if is_warning_message(ex.my_message):
                    logger.warning("exception encountered during removing port {} from host {} : {}".format(
                        port, host_name, ex.my_message))
                raise ex

    @register_csi_plugin()
    def remove_ports_from_host(self, host_name, ports, connectivity_type):
        for port in ports:
            logger.info(svc_messages.REMOVE_HOST_PORT.format(port, host_name))
            self._rmhostport(host_name, connectivity_type, port)

    def get_host_connectivity_ports(self, host_name, connectivity_type):
        cli_host = self._get_cli_host(host_name)
        ports = None
        if is_connectivity_type_nvme(connectivity_type):
            ports = self._get_host_ports(cli_host, HOST_NQN)
        elif connectivity_type == array_settings.FC_CONNECTIVITY_TYPE:
            ports = self._get_host_ports(cli_host, HOST_WWPN)
        elif connectivity_type == array_settings.ISCSI_CONNECTIVITY_TYPE:
            ports = self._get_host_ports(cli_host, HOST_ISCSI_NAME)
        if ports:
            logger.info(svc_messages.HOST_PORT_BY_CONNECTIVITY_TYPE.format(host_name, connectivity_type, ports))
            return ports
        raise array_errors.UnsupportedConnectivityTypeError(connectivity_type)

    def get_host_connectivity_type(self, host_name):
        connectivity_type = None
        cli_host = self._get_cli_host(host_name)
        nvme_nqns = self._get_host_ports(cli_host, HOST_NQN)
        if nvme_nqns:
            host_protocol = self._get_host_ports(cli_host, HOST_PROTOCOL)
            if 'tcpnvme' in host_protocol:
                connectivity_type = array_settings.NVME_OVER_TCP_CONNECTIVITY_TYPE
            elif 'fcnvme' in host_protocol:
                connectivity_type = array_settings.NVME_OVER_FC_CONNECTIVITY_TYPE
        elif hasattr(cli_host, HOST_WWPN):
            connectivity_type = array_settings.FC_CONNECTIVITY_TYPE
        elif hasattr(cli_host, HOST_ISCSI_NAME):
            connectivity_type = array_settings.ISCSI_CONNECTIVITY_TYPE
        logger.info(svc_messages.HOST_CONNECTIVITY_TYPE.format(host_name, connectivity_type))
        return connectivity_type

    def _raise_io_group_error(self, host_name, io_group, error_message):
        self._raise_error_when_host_not_exist_or_not_meet_the_rules(host_name, error_message)
        self._raise_invalid_io_group(io_group, error_message)

    def _addhostiogrp(self, host_name, io_group):
        cli_kwargs = {'iogrp': io_group}
        try:
            self.client.svctask.addhostiogrp(object_id=host_name, **cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running addhostiogrp -object_id {} {}".format(host_name,
                                                                              self._format_cli_args(cli_kwargs)))
            self._raise_io_group_error(host_name, io_group, ex.my_message)
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during adding io_group {}, to host {} : {}".format(
                    io_group, host_name, ex.my_message))
            else:
                raise ex

    def add_io_group_to_host(self, host_name, io_group):
        if not io_group:
            return
        logger.info(svc_messages.ADD_HOST_IO_GROUP.format(io_group, host_name))
        self._addhostiogrp(host_name, io_group)

    def _rmhostiogrp(self, host_name, io_group):
        cli_kwargs = {'iogrp': io_group}
        try:
            self.client.svctask.rmhostiogrp(object_id=host_name, **cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running rmhostiogrp -object_id {} {}".format(host_name,
                                                                             self._format_cli_args(cli_kwargs)))
            self._raise_io_group_error(host_name, io_group, ex.my_message)
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during removing io_group {}, from host {} : {}".format(
                    io_group, host_name, ex.my_message))
            else:
                raise ex

    def remove_io_group_from_host(self, host_name, io_group):
        if not io_group:
            return
        logger.info(svc_messages.REMOVE_HOST_IO_GROUP.format(io_group, host_name))
        self._rmhostiogrp(host_name, io_group)

    def _lshostiogrp(self, host_name):
        try:
            return self.client.svcinfo.lshostiogrp(object_id=host_name).as_single_element
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            self._raise_error_when_host_not_exist_or_not_meet_the_rules(host_name, ex.my_message)
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during getting io_group, from host {} : {}".format(
                    host_name, ex.my_message))
                return None
            raise ex

    def get_host_io_group(self, host_name):
        logger.info(svc_messages.GET_HOST_IO_GROUP.format(host_name))
        io_group = self._lshostiogrp(host_name)
        io_group.id = split_string(io_group.id)
        io_group.name = split_string(io_group.name)
        logger.info(svc_messages.HOST_IO_GROUP_IDS.format(host_name, io_group.id))
        return io_group

    def verify_host_partition(self, host_name, new_partition_name):
        cli_host = self._get_cli_host(host_name)
        if cli_host is None:
            return False
        current_partition = None
        if hasattr(cli_host, "partition_name") and cli_host.partition_name:
            current_partition = cli_host.partition_name
        return current_partition == new_partition_name

    def _raise_error_when_host_not_found(self, host_name, error_message):
        if OBJ_NOT_FOUND in error_message:
            raise array_errors.HostNotFoundError(host_name)

    def _raise_unsupported_parameter_error(self, error_message, parameter):
        if NOT_SUPPORTED_PARAMETER in error_message:
            raise array_errors.UnSupportedParameter(parameter)

    def _raise_error_when_cannot_change_host_protocol_because_of_mapped_ports(self, error_message, host_name):
        if CANNOT_CHANGE_HOST_PROTOCOL_BECAUSE_OF_MAPPED_PORTS in error_message:
            raise array_errors.CannotChangeHostProtocolBecauseOfMappedPorts(host_name)

    def _chhost(self, host_name, protocol):
        cli_kwargs = build_change_host_protocol_kwargs(host_name, protocol)
        try:
            self.client.svctask.chhost(**cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running chhost {}".format(self._format_cli_args(cli_kwargs)))
            self._raise_error_when_host_not_found(host_name, ex.my_message)
            self._raise_unsupported_parameter_error(ex.my_message, 'protocol')
            self._raise_error_when_cannot_change_host_protocol_because_of_mapped_ports(ex.my_message, host_name)
            if is_warning_message(ex.my_message):
                logger.warning("exception encountered during getting io_group, from host {} : {}".format(
                    host_name, ex.my_message))
            raise ex

    def change_host_protocol(self, host_name, protocol):
        self._chhost(host_name, protocol)
        logger.info(svc_messages.CHANGE_HOST_PROTOCOL.format(host_name, protocol))

    def _generate_thin_volume_response(self, cli_volume):
        return ThinVolume(
            capacity_bytes=int(cli_volume.capacity),
            id=cli_volume.vdisk_UID,
            internal_id=cli_volume.id,
            name=cli_volume.name,
            array_type=self.array_type
        )

    def _get_cli_volumes_from_volume_group(self, volume_group_name):
        filter_value = 'volume_group_name={}'.format(volume_group_name)
        cli_volumes = self._lsvdisk_list(filtervalue=filter_value)
        return [self._generate_thin_volume_response(cli_volume) for cli_volume in cli_volumes]

    def _get_volume_group_from_partition_name(self, partition_name):
        filter_value = 'partition_name={}:partition_default=yes'.format(partition_name)
        try:
            vol_groups = self.client.svcinfo.lsvolumegroup(filtervalue=filter_value).as_single_element
            if vol_groups is None or not vol_groups.name:
                return None
            return vol_groups.name
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, VALUE_TOO_LONG)):
                raise array_errors.InvalidArgumentError(ex.my_message)
            raise ex

    def _verify_volume_group_of_partition_name(self, partition_name, volume_group):
        filter_value = 'partition_name={}:name={}'.format(partition_name, volume_group)
        try:
            vol_groups = self.client.svcinfo.lsvolumegroup(filtervalue=filter_value).as_single_element
            if vol_groups is None or not vol_groups.name:
                return False
            return vol_groups.partition_name == partition_name
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, VALUE_TOO_LONG)):
                raise array_errors.InvalidArgumentError(ex.my_message)
            raise ex

    def _get_partition_name_of_volume_group(self, cli_volume_group):
        if not hasattr(cli_volume_group, "partition_name") or not cli_volume_group.partition_name:
            return None
        return cli_volume_group.partition_name

    def _generate_volume_group_response(self, cli_volume_group):
        volumes = []
        if int(cli_volume_group.volume_count) > 0:
            volumes = self._get_cli_volumes_from_volume_group(cli_volume_group.name)
        return VolumeGroup(name=cli_volume_group.name,
                           array_type=self.array_type,
                           id=cli_volume_group.uid if hasattr(cli_volume_group, "uid") else cli_volume_group.id,
                           internal_id=cli_volume_group.id,
                           volumes=volumes,
                           partition_name=self._get_partition_name_of_volume_group(cli_volume_group),
                           anomaly_sequence_number=getattr(cli_volume_group, "anomaly_sequence_number", None) or None)

    @register_csi_plugin()
    def create_volume_group(self, name, partition_name):
        self._create_volume_group(name, partition_name)
        cli_volume_group = self._lsvolumegroup(name)
        return self._generate_volume_group_response(cli_volume_group)

    def get_volume_group(self, volume_group_id):
        cli_volume_group = self._lsvolumegroup(volume_group_id)
        if cli_volume_group is None:
            raise array_errors.ObjectNotFoundError(volume_group_id)
        return self._generate_volume_group_response(cli_volume_group)

    # ---- Ransomware Threat Detection (RTD), implemented by the storage system ----------------------------------
    # The storage system detects the attack, extends the retention of the last good ("golden") volume group
    # snapshot and can trigger a snapshot by itself. The driver only reads that state and configures the settings.

    def is_anomaly_detection_supported(self):
        return hasattr(self.client.svcinfo, "lsanomalydetection") \
               and hasattr(self.client.svcinfo, "lsvolumegroupsnapshot")

    def get_anomaly_detection_settings(self):
        if not self.is_anomaly_detection_supported():
            return None
        cli_settings = self.client.svcinfo.lsanomalydetection().as_single_element
        if cli_settings is None:
            return None
        return AnomalyDetectionSettings(
            anomaly_snapshot=getattr(cli_settings, "anomaly_snapshot", "off") == "on",
            anomaly_snapshot_retention_days=int(getattr(cli_settings, "anomaly_snapshot_retention_days", 0) or 0),
            latest_snapshot_extension_days=int(getattr(cli_settings, "latest_snapshot_extension_days", 0) or 0))

    def change_anomaly_detection(self, anomaly_snapshot=None, anomaly_snapshot_retention_days=None,
                                 latest_snapshot_extension_days=None):
        cli_kwargs = {}
        if anomaly_snapshot is not None:
            cli_kwargs["anomalysnapshot"] = "on" if anomaly_snapshot else "off"
        if anomaly_snapshot_retention_days is not None:
            cli_kwargs["anomalysnapshotretentiondays"] = anomaly_snapshot_retention_days
        if latest_snapshot_extension_days is not None:
            cli_kwargs["latestsnapshotextensiondays"] = latest_snapshot_extension_days
        if not cli_kwargs:
            return
        try:
            self.client.svctask.chanomalydetection(**cli_kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            logger.debug("Error running chanomalydetection {}".format(self._format_cli_args(cli_kwargs)))
            if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, VALUE_TOO_LONG)):
                raise array_errors.InvalidArgumentError(ex.my_message)
            raise ex

    def get_volume_group_snapshots(self, volume_group_name):
        """
        Returns the volume group snapshots with their anomaly_status, newest first. anomaly_status is only part of
        the detailed view of lsvolumegroupsnapshot, so each snapshot is read individually (bounded by
        MAX_VOLUME_GROUP_SNAPSHOTS_TO_INSPECT).
        """
        if not self.is_anomaly_detection_supported():
            return []
        try:
            response = self.client.svcinfo.lsvolumegroupsnapshot(
                filtervalue='volume_group_name={}'.format(volume_group_name))
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if any(msg_id in ex.my_message for msg_id in (OBJ_NOT_FOUND, NAME_NOT_EXIST_OR_MEET_RULES)):
                return []
            if any(msg_id in ex.my_message for msg_id in (NON_ASCII_CHARS, VALUE_TOO_LONG)):
                raise array_errors.InvalidArgumentError(ex.my_message)
            raise ex
        concise_snapshots = response.as_list if response is not None else []
        concise_snapshots = sorted(concise_snapshots, key=lambda snap: getattr(snap, "time", ""), reverse=True)
        snapshots = []
        for concise_snapshot in concise_snapshots[:MAX_VOLUME_GROUP_SNAPSHOTS_TO_INSPECT]:
            detailed = self.client.svcinfo.lsvolumegroupsnapshot(object_id=concise_snapshot.id).as_single_element
            if detailed is None:
                continue
            snapshots.append(VolumeGroupSnapshotInfo(
                name=detailed.name,
                id=detailed.id,
                anomaly_status=getattr(detailed, "anomaly_status", "") or "",
                creation_time=getattr(detailed, "time", "") or "",
                expiration_time=getattr(detailed, "expiration_time", "") or ""))
        return snapshots

    def get_volume_group_snapshot_members(self, volume_group_snapshot_name):
        """
        Returns (volume_uid, Snapshot) for every member snapshot of a volume group snapshot. Member snapshots carry
        the volume group snapshot's name as their snapshot_name (the same lookup _add_vg_snapshot relies on).
        """
        members = []
        for concise_snapshot in self._lsvolumesnapshot_list(
                filtervalue='snapshot_name={}'.format(volume_group_snapshot_name)):
            cli_snapshot = self._get_cli_snapshot_by_id(concise_snapshot.snapshot_id)
            if cli_snapshot is None:
                continue
            cli_volume = self._get_cli_volume(cli_snapshot.volume_name)
            members.append((cli_volume.vdisk_UID,
                            self._generate_snapshot_response_from_cli_snapshot(cli_snapshot, cli_volume)))
        return members

    def _lsvolumesnapshot_list(self, **kwargs):
        try:
            response = self.client.svcinfo.lsvolumesnapshot(**kwargs)
        except (svc_errors.CommandExecutionError, CLIFailureError) as ex:
            if any(msg_id in ex.my_message for msg_id in (OBJ_NOT_FOUND, NAME_NOT_EXIST_OR_MEET_RULES)):
                return []
            raise ex
        return response.as_list if response is not None else []

    def verify_volume_group_partition(self, volume_group, partition_name):
        if volume_group.partition_name != partition_name:
            raise ValidationException(messages.VOLUME_GROUP_PARTITION_MISMATCH.format(
                volume_group.name, volume_group.partition_name, partition_name))

    @register_csi_plugin()
    def delete_volume_group(self, volume_group_id):
        self._lsvolumegroup(volume_group_id, not_exist_err=True)
        self._rmvolumegroup(volume_group_id)

    @register_csi_plugin()
    def add_volume_to_volume_group(self, volume_group_id, volume_id, partition_name):
        volume_name = self._get_volume_name_by_wwn(volume_id)
        cli_volume = self._get_cli_volume(volume_name)
        if not partition_name and cli_volume.volume_group_name and cli_volume.volume_group_name != volume_group_id:
            raise array_errors.VolumeAlreadyInVolumeGroup(volume_id, cli_volume.volume_group_name)
        if partition_name:
            self._change_volume_group(partition_name, cli_volume.name, volume_group_id)
        else:
            # there is no real reason for this separation but fear we may break something
            self._change_volume_group(partition_name, cli_volume.id, volume_group_id)

    @register_csi_plugin()
    def remove_volume_from_volume_group(self, volume_id, partition_name, partition_vg):
        cli_volume = self._get_cli_volume_by_wwn(volume_id, not_exist_err=True)
        if partition_name:
            self._change_volume_group(partition_name, cli_volume.name, partition_vg)
        else:
            self._change_volume_group(partition_name, cli_volume.id, None)

    def register_plugin(self, unique_key,  metadata):
        if is_call_home_enabled() and self._is_registerplugin_supported() \
           and self._is_plugin_needs_to_be_registered(unique_key):
            self._register_plugin(unique_key, metadata)

    def _is_registerplugin_supported(self):
        return hasattr(self.client.svctask, "registerplugin")

    def _is_plugin_needs_to_be_registered(self, unique_key):
        current_time = datetime.now()
        endpoint_cache = SVC_REGISTRATION_CACHE.get(self.endpoint)
        if not endpoint_cache:
            return True
        last_registration_time = endpoint_cache.get(unique_key)
        if last_registration_time:
            time_difference = current_time - last_registration_time
            return time_difference >= timedelta(hours=array_settings.MINIMUM_HOURS_BETWEEN_REGISTRATIONS)
        return True

    def _register_plugin(self, unique_key, metadata):
        self._update_registration_cache(unique_key)
        self._register_csi_plugin(unique_key, metadata)
        self._register_odf_plugin_if_needed()

    def _update_registration_cache(self, unique_key):
        endpoint_cache = SVC_REGISTRATION_CACHE.get(self.endpoint)
        if not endpoint_cache:
            SVC_REGISTRATION_CACHE[self.endpoint] = {}
        SVC_REGISTRATION_CACHE[self.endpoint][unique_key] = datetime.now()

    def _registerplugin(self, plugin_name, unique_key, metadata, version):
        logger.info("Registering {} plugin, using {} unique key with [{}] metadata".format(
            plugin_name, unique_key, metadata))
        cli_kwargs = build_register_plugin_kwargs(unique_key, metadata, version)
        try:
            self.client.svctask.registerplugin(name='{}'.format(plugin_name), **cli_kwargs)
        except Exception as ex:
            logger.debug("Error running registerplugin -name {} {}".format(plugin_name,
                                                                           self._format_cli_args(cli_kwargs)))
            logger.error("exception encountered during"
                         "registering {} plugin using {} unique key with [{}] metadata: {}".format(
                             plugin_name, unique_key, metadata, ex))

    def _register_csi_plugin(self, unique_key, metadata):
        self._registerplugin(array_settings.REGISTRATION_PLUGIN, unique_key, metadata, config.identity.version)

    def _register_odf_plugin_if_needed(self):
        odf_version = get_odf_call_home_version()
        if odf_version:
            self._registerplugin(array_settings.ODF_REGISTRATION_PLUGIN, 'basic', '', odf_version)
