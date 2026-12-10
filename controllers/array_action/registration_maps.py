import inspect

from controllers.array_action.settings import (
    METADATA_KEY,
    NVME_OVER_FC_CONNECTIVITY_TYPE,
)
from controllers.servers.settings import UNIQUE_KEY_KEY
from controllers.common.utils import default_callhome_metadata

DEFAULT_METADATA = default_callhome_metadata()


def _generate_plugin_type(unique_key, metadata=DEFAULT_METADATA):
    return {
        UNIQUE_KEY_KEY: unique_key,
        METADATA_KEY: metadata
    }


basic_plugin_type = _generate_plugin_type('basic')
replication_plugin_type = _generate_plugin_type('replication')
volume_group_plugin_type = _generate_plugin_type('volume_group')
snapshot_plugin_type = _generate_plugin_type('snapshot')
host_definition_plugin_type = _generate_plugin_type('host_definition')
ramen_plugin_type = _generate_plugin_type('ramen')


REGISTRATION_MAP = {
    'create_volume': basic_plugin_type,
    'delete_volume': basic_plugin_type,
    'map_volume': basic_plugin_type,
    'unmap_volume': basic_plugin_type,
    'create_replication': replication_plugin_type,
    'delete_replication': replication_plugin_type,
    'promote_replication_volume': replication_plugin_type,
    'demote_replication_volume': replication_plugin_type,
    'create_volume_group': volume_group_plugin_type,
    'delete_volume_group': volume_group_plugin_type,
    'add_volume_to_volume_group': volume_group_plugin_type,
    'remove_volume_from_volume_group': volume_group_plugin_type,
    'create_snapshot': snapshot_plugin_type,
    'delete_snapshot': snapshot_plugin_type,
    'create_host': host_definition_plugin_type,
    'delete_host': host_definition_plugin_type,
    'add_ports_to_host': host_definition_plugin_type,
    'remove_ports_from_host': host_definition_plugin_type,
    'get_replication_destination_info': ramen_plugin_type,
}

# Map driver-specific connectivity type aliases to canonical plugin unique keys
CONNECTIVITY_TYPE_ALIASES = {
    NVME_OVER_FC_CONNECTIVITY_TYPE: 'nvmefc',
}


def _extract_connectivity_type(mediator_method, mediator_class, *args, **kwargs):
    if 'connectivity_type' in kwargs:
        return kwargs['connectivity_type']
    if callable(mediator_method):
        try:
            sig = inspect.signature(mediator_method)
            bound = sig.bind_partial(mediator_class, *args, **kwargs)
            return bound.arguments.get('connectivity_type')
        except Exception:
            pass
    return None


def get_plugin_type(mediator_method, mediator_class=None, *args, **kwargs):
    method_name = mediator_method.__name__ if callable(mediator_method) else str(mediator_method)
    default_plugin = REGISTRATION_MAP.get(method_name, {})

    if default_plugin == host_definition_plugin_type:
        connectivity_type = _extract_connectivity_type(mediator_method, mediator_class, *args, **kwargs)
        if connectivity_type:
            unique_key = CONNECTIVITY_TYPE_ALIASES.get(connectivity_type, connectivity_type)
            return _generate_plugin_type(unique_key)

    return default_plugin
