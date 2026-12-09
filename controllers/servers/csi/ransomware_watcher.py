"""
Publishes the storage system's Ransomware Threat Detection (RTD) state to Kubernetes.

The storage system detects the attack, extends the retention of the last good volume group snapshot and can trigger
a snapshot by itself. For every RansomwareProtection custom resource (owned by the IBM block CSI operator) this
watcher resolves the volume group of the protected PVC, reads the RTD state from the storage system with the array
secret named in the resource, and writes it back as annotations (settings.RTD_ANNOTATION_*), which the operator acts
on.

Optionally it applies the RTD settings of the resource (spec.arrayProtection) to the storage system. Those settings
are system wide (chanomalydetection), so they are applied only when explicitly set.
"""
import base64
import os
import threading

from kubernetes import client, config
from kubernetes.client.rest import ApiException

import controllers.servers.settings as servers_settings
import controllers.servers.utils as utils
from controllers.array_action.storage_agent import get_agent
from controllers.common.csi_logger import get_stdout_logger
from controllers.servers.csi.anomaly_detection import VolumeGroupAnomalyState, get_volume_group_anomaly_state

logger = get_stdout_logger()

NAMESPACE_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"


def build_annotations(volume_group_name, state):
    """Annotation values for a state. An empty value is None so that a merge patch removes the annotation."""
    values = {
        servers_settings.RTD_ANNOTATION_VOLUME_GROUP: volume_group_name,
        servers_settings.RTD_ANNOTATION_ANOMALY_SEQUENCE_NUMBER: state.anomaly_sequence_number,
        servers_settings.RTD_ANNOTATION_LAST_GOOD_SNAPSHOT: state.last_good_snapshot,
        servers_settings.RTD_ANNOTATION_LAST_GOOD_SNAPSHOT_HANDLE: state.last_good_snapshot_handle,
        servers_settings.RTD_ANNOTATION_ANOMALY_TRIGGERED_SNAPSHOT: state.anomaly_triggered_snapshot,
        servers_settings.RTD_ANNOTATION_MESSAGE: state.message,
    }
    return {key: (value or None) for key, value in values.items()}


def changed_annotations(current, desired):
    """Only the annotations that differ from the current ones, so that an unchanged state causes no update."""
    changes = {}
    for key, value in desired.items():
        if (current.get(key) or None) != value:
            changes[key] = value
    return changes


def _get_watch_namespace():
    namespace = os.getenv(servers_settings.RANSOMWARE_WATCHER_NAMESPACE_ENV)
    if namespace:
        return namespace
    try:
        with open(NAMESPACE_FILE, encoding="utf-8") as namespace_file:
            return namespace_file.read().strip()
    except OSError:
        return None


class RansomwareWatcher:
    def __init__(self, interval_seconds=None, namespace=None):
        self.interval_seconds = interval_seconds or int(
            os.getenv(servers_settings.RANSOMWARE_WATCHER_INTERVAL_ENV,
                      servers_settings.RANSOMWARE_WATCHER_DEFAULT_INTERVAL_SECONDS))
        self.namespace = namespace or _get_watch_namespace()
        self._stop = threading.Event()
        self._core_api = None
        self._custom_api = None

    def start(self):
        if not self.namespace:
            logger.info("ransomware watcher is disabled: could not determine the namespace to watch")
            return None
        thread = threading.Thread(target=self._run, name="ransomware-watcher", daemon=True)
        thread.start()
        return thread

    def stop(self):
        self._stop.set()

    def _run(self):
        logger.info("ransomware watcher started: namespace {}, interval {}s".format(
            self.namespace, self.interval_seconds))
        while not self._stop.is_set():
            try:
                self._sync_all()
            except Exception as ex:  # pylint: disable=broad-except
                logger.error("ransomware watcher iteration failed: {}".format(ex))
            self._stop.wait(self.interval_seconds)

    def _init_clients(self):
        if self._core_api is None:
            config.load_incluster_config()
            self._core_api = client.CoreV1Api()
            self._custom_api = client.CustomObjectsApi()

    def _sync_all(self):
        self._init_clients()
        try:
            protections = self._custom_api.list_namespaced_custom_object(
                servers_settings.RANSOMWARE_API_GROUP, servers_settings.RANSOMWARE_API_VERSION,
                self.namespace, servers_settings.RANSOMWARE_PLURAL)
        except ApiException as ex:
            if ex.status == 404:
                logger.debug("RansomwareProtection CRD is not installed")
                return
            raise
        for protection in protections.get("items", []):
            name = protection["metadata"]["name"]
            try:
                self._sync_one(protection)
            except Exception as ex:  # pylint: disable=broad-except
                logger.error("ransomware watcher failed for {}: {}".format(name, ex))

    def _get_secrets(self, secret_name, secret_namespace):
        secret = self._core_api.read_namespaced_secret(name=secret_name, namespace=secret_namespace)
        return {key: base64.b64decode(value).decode("utf-8") for key, value in (secret.data or {}).items()}

    def _get_volume_handle(self, namespace, pvc_name):
        pvc = self._core_api.read_namespaced_persistent_volume_claim(name=pvc_name, namespace=namespace)
        if not pvc.spec.volume_name:
            raise ValueError("PVC {}/{} is not bound".format(namespace, pvc_name))
        persistent_volume = self._core_api.read_persistent_volume(name=pvc.spec.volume_name)
        if not persistent_volume.spec.csi or not persistent_volume.spec.csi.volume_handle:
            raise ValueError("PV {} is not a CSI volume".format(pvc.spec.volume_name))
        return persistent_volume.spec.csi.volume_handle

    def _sync_one(self, protection):
        spec = protection.get("spec", {})
        metadata = protection["metadata"]
        secret_ref = spec.get("arraySecret", {})
        volume_handle = self._get_volume_handle(spec["targetNamespace"], spec["pvcName"])
        volume_id_info = utils.get_volume_id_info(volume_handle)
        secrets = self._get_secrets(secret_ref["name"], secret_ref["namespace"])
        connection_info = utils.get_array_connection_info_from_secrets(secrets, system_id=volume_id_info.system_id)

        with get_agent(connection_info, volume_id_info.array_type).get_mediator() as mediator:
            volume = mediator.get_object_by_id(volume_id_info.ids.uid, servers_settings.VOLUME_TYPE_NAME)
            volume_group_name = getattr(volume, "volume_group_name", None) if volume else None
            if not volume_group_name:
                state = _unprotected_state("the PVC's volume is not in a volume group, ransomware threat detection "
                                           "protects volume groups only")
            else:
                self._apply_array_settings(mediator, spec.get("arrayProtection"))
                state = get_volume_group_anomaly_state(mediator, volume_group_name, volume_id_info.ids.uid,
                                                       volume_id_info.system_id)
        self._publish(metadata, build_annotations(volume_group_name, state))

    @staticmethod
    def _apply_array_settings(mediator, array_protection):
        if not array_protection:
            return
        current = mediator.get_anomaly_detection_settings()
        if current is None:
            return
        wanted = {
            "anomaly_snapshot": array_protection.get("anomalySnapshot"),
            "anomaly_snapshot_retention_days": array_protection.get("anomalySnapshotRetentionDays"),
            "latest_snapshot_extension_days": array_protection.get("latestSnapshotExtensionDays"),
        }
        changes = {key: value for key, value in wanted.items()
                   if value is not None and getattr(current, key) != value}
        if changes:
            logger.info("changing ransomware threat detection settings of the storage system: {}".format(changes))
            mediator.change_anomaly_detection(**changes)

    def _publish(self, metadata, desired):
        changes = changed_annotations(metadata.get("annotations") or {}, desired)
        if not changes:
            return
        self._custom_api.patch_namespaced_custom_object(
            servers_settings.RANSOMWARE_API_GROUP, servers_settings.RANSOMWARE_API_VERSION,
            self.namespace, servers_settings.RANSOMWARE_PLURAL, metadata["name"],
            {"metadata": {"annotations": changes}})
        logger.info("published ransomware threat detection state for {}: {}".format(
            metadata["name"], sorted(changes)))


def _unprotected_state(message):
    return VolumeGroupAnomalyState(volume_group_name="", supported=True, message=message)
