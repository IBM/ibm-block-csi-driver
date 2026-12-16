import json
import unittest

from csi_general import csi_pb2
from mock import patch, Mock, MagicMock
from munch import Munch

import controllers.servers.utils as utils
from controllers.array_action.settings import (NVME_OVER_FC_CONNECTIVITY_TYPE,
                                               NVME_OVER_TCP_CONNECTIVITY_TYPE,
                                               FC_CONNECTIVITY_TYPE,
                                               ISCSI_CONNECTIVITY_TYPE)
from controllers.common.node_info import NodeIdInfo
from controllers.common.settings import SPACE_EFFICIENCY_DEDUPLICATED_COMPRESSED, SPACE_EFFICIENCY_NONE, \
    SPACE_EFFICIENCY_DEDUPLICATED, SPACE_EFFICIENCY_THIN
from controllers.servers import settings as controller_config
from controllers.servers.csi.csi_controller_server import CSIControllerServicer
from controllers.servers.errors import ObjectIdError, ValidationException
from controllers.tests import utils as test_utils
from controllers.tests.common.test_settings import DUMMY_POOL1, SECRET_USERNAME_VALUE, SECRET_PASSWORD_VALUE, ARRAY
from controllers.tests.controller_server.csi_controller_server_test import ProtoBufMock
from controllers.tests.utils import get_fake_secret_config


class TestUtils(unittest.TestCase):

    def setUp(self):
        self.servicer = CSIControllerServicer()
        self.controller_config = Munch({"publish_context_lun_parameter": "lun",
                                        "publish_context_connectivity_parameter": "connectivity_type",
                                        "publish_context_separator": ",",
                                        "publish_context_array_iqn": "array_iqn",
                                        "publish_context_fc_initiators": "fc_wwns",
                                        "publish_context_nvme_initiators": "nvme_target_ports"})

    def _test_validation_exception(self, util_function, function_arg, str_in_msg="", raised_error=ValidationException):
        with self.assertRaises(raised_error) as context:
            util_function(function_arg)
        if str_in_msg:
            self.assertIn(str_in_msg, str(context.exception))

    def test_validate_node_id_success(self):
        node_id = "test-host"
        utils._validate_node_id(node_id)

    def _test_validate_secrets_validation_exception(self, secrets):
        self._test_validation_exception(utils.validate_secrets, secrets)

    def test_validate_secrets_success(self):
        secrets = {"username": SECRET_USERNAME_VALUE, "password": SECRET_PASSWORD_VALUE, "management_address": ARRAY}
        utils.validate_secrets(secrets)

    def test_validate_secrets_with_no_secret(self):
        self._test_validate_secrets_validation_exception(None)

    def test_validate_secrets_with_no_management_address(self):
        secrets = {"username": SECRET_USERNAME_VALUE, "password": SECRET_PASSWORD_VALUE}
        self._test_validate_secrets_validation_exception(secrets)

    def test_validate_secrets_with_no_password(self):
        secrets = {"username": SECRET_USERNAME_VALUE, "management_address": ARRAY}
        self._test_validate_secrets_validation_exception(secrets)

    def test_validate_secrets_with_no_username(self):
        secrets = {"password": SECRET_PASSWORD_VALUE, "management_address": ARRAY}
        self._test_validate_secrets_validation_exception(secrets)

    def test_validate_secrets_with_empty_dict(self):
        secrets = {}
        self._test_validate_secrets_validation_exception(secrets)

    def test_validate_secrets_with_config(self):
        secrets = get_fake_secret_config()
        utils.validate_secrets(secrets)

    def test_validate_secrets_with_config_invalid_secret(self):
        secrets = get_fake_secret_config(password=None)
        self._test_validate_secrets_validation_exception(secrets)

    def test_validate_secrets_with_config_no_topologies(self):
        secrets = get_fake_secret_config(supported_topologies=None)
        self._test_validate_secrets_validation_exception(secrets)
        secrets = get_fake_secret_config(supported_topologies=[])
        self._test_validate_secrets_validation_exception(secrets)
        secrets = get_fake_secret_config(supported_topologies=[{}])
        self._test_validate_secrets_validation_exception(secrets)

    def _test_validate_secrets_with_config_valid_system_id(self, system_id):
        secrets = get_fake_secret_config(system_id=system_id)
        utils.validate_secrets(secrets)

    def test_validate_secrets_with_config_valid_system_id(self):
        self._test_validate_secrets_with_config_valid_system_id("ui_.d")
        self._test_validate_secrets_with_config_valid_system_id("a" * controller_config.SECRET_SYSTEM_ID_MAX_LENGTH)

    def _test_validate_secrets_with_config_invalid_system_id(self, system_id):
        secrets = get_fake_secret_config(system_id=system_id)
        self._test_validate_secrets_validation_exception(secrets)

    def test_validate_secrets_with_config_invalid_parameters(self):
        system_ids = ["-u1", "u:1", "u1+", "u1*", "u-1(", "u/1", "u=1", " ", "",
                      "a" * (controller_config.SECRET_SYSTEM_ID_MAX_LENGTH + 1)]
        for system_id in system_ids:
            self._test_validate_secrets_with_config_invalid_system_id(system_id=system_id)

    def _test_get_array_connection_info_from_secrets(self, secrets, topologies=None, system_id=None):
        array_connection_info = utils.get_array_connection_info_from_secrets(
            secrets=secrets,
            topologies=topologies,
            system_id=system_id)
        self.assertEqual(SECRET_USERNAME_VALUE, array_connection_info.user)
        self.assertEqual(SECRET_PASSWORD_VALUE, array_connection_info.password)
        self.assertEqual(ARRAY, array_connection_info.array_addresses[0])
        if topologies or system_id:
            self.assertIsNotNone(array_connection_info.system_id)
        else:
            self.assertIsNone(array_connection_info.system_id)

    def test_get_array_connection_info_from_secrets(self):
        secrets = get_fake_secret_config()
        self._test_get_array_connection_info_from_secrets(secrets, system_id="u1")
        secrets = {"username": SECRET_USERNAME_VALUE, "password": SECRET_PASSWORD_VALUE, "management_address": ARRAY}
        self._test_get_array_connection_info_from_secrets(secrets)
        secrets = get_fake_secret_config(supported_topologies=[{"topology.block.csi.ibm.com/test1": "zone1"}])
        self._test_get_array_connection_info_from_secrets(secrets,
                                                          topologies={"topology.block.csi.ibm.com/test1": "zone1",
                                                                      "topology.block.csi.ibm.com/test2": "dev1"})

    def _test_get_pool_from_parameters(self, parameters, expected_pool=DUMMY_POOL1, system_id=None):
        volume_parameters = utils.get_volume_parameters(parameters, system_id)
        self.assertEqual(expected_pool, volume_parameters.pool)

    def test_get_pool_from_parameters(self):
        parameters = {controller_config.PARAMETERS_POOL: DUMMY_POOL1}
        self._test_get_pool_from_parameters(parameters)
        self._test_get_pool_from_parameters(parameters, system_id="u1")
        parameters = {controller_config.PARAMETERS_BY_SYSTEM: json.dumps(
            {"u1": {controller_config.PARAMETERS_POOL: DUMMY_POOL1},
             "u2": {controller_config.PARAMETERS_POOL: "other_pool"}})}
        self._test_get_pool_from_parameters(parameters, system_id="u1")
        self._test_get_pool_from_parameters(parameters, expected_pool="other_pool", system_id="u2")
        self._test_get_pool_from_parameters(parameters, expected_pool=None)

    def _test_validate_csi_volume_capabilities_validation_exception(self, capabilities):
        self._test_validation_exception(utils.validate_csi_volume_capabilities, capabilities)

    def test_validate_file_system_volume_capabilities(self):
        access_mode = csi_pb2.VolumeCapability.AccessMode

        cap = test_utils.get_mock_volume_capability()
        utils.validate_csi_volume_capabilities([cap])

        self._test_validate_csi_volume_capabilities_validation_exception([])

        cap.mount.fs_type = "ext4dummy"
        self._test_validate_csi_volume_capabilities_validation_exception([cap])

        cap.mount.fs_type = "ext4"
        cap.access_mode.mode = access_mode.SINGLE_NODE_READER_ONLY
        self._test_validate_csi_volume_capabilities_validation_exception([cap])

    def test_validate_create_volume_source_empty(self):
        request = Mock()
        source = ProtoBufMock(spec=[])
        request.volume_content_source = source
        utils.validate_create_volume_source(request)

    def test_validate_create_volume_source_snapshot(self):
        request = Mock()
        snapshot_source = ProtoBufMock(spec=["snapshot"])
        request.volume_content_source = snapshot_source
        snapshot_source.snapshot.snapshot_id = "A9000:snap_id"
        utils.validate_create_volume_source(request)

    def test_validate_create_volume_source_volume(self):
        request = Mock()
        volume_source = ProtoBufMock(spec=["volume"])
        request.volume_content_source = volume_source
        volume_source.volume.volume_id = "A9000:vol_id"
        utils.validate_create_volume_source(request)

    def test_validate_raw_block_volume_capabilities(self):
        caps = Mock()
        caps.block = Mock()
        access_mode = csi_pb2.VolumeCapability.AccessMode
        caps.access_mode.mode = access_mode.SINGLE_NODE_WRITER
        is_mount = False
        is_block = True
        caps.HasField.side_effect = [is_mount, is_block]

        utils.validate_csi_volume_capabilities([caps])

    def _test_validate_create_volume_request_validation_exception(self, request, msg):
        self._test_validation_exception(utils.validate_create_volume_request, request, str_in_msg=msg)

    @patch('controllers.servers.utils.validate_secrets')
    @patch('controllers.servers.utils.validate_csi_volume_capabilities')
    def test_validate_create_volume_request(self, validate_capabilities, validate_secrets):
        request = Mock()
        request.name = ""
        self._test_validate_create_volume_request_validation_exception(request, "name")

        request.name = "name"

        request.capacity_range.required_bytes = -1

        self._test_validate_create_volume_request_validation_exception(request, "size")

        request.capacity_range.required_bytes = 10
        validate_capabilities.side_effect = ValidationException("msg")

        self._test_validate_create_volume_request_validation_exception(request, "msg")

        validate_capabilities.side_effect = None

        validate_secrets.side_effect = ValidationException(" other msg")

        self._test_validate_create_volume_request_validation_exception(request, "other msg")

        validate_secrets.side_effect = None

        request.parameters = {"capabilities": ""}

        self._test_validate_create_volume_request_validation_exception(request, "parameter")

        request.parameters = {}

        self._test_validate_create_volume_request_validation_exception(request, "parameter")

        request.parameters = None

        self._test_validate_create_volume_request_validation_exception(request, "parameter")

        request.parameters = {controller_config.PARAMETERS_POOL: DUMMY_POOL1,
                              controller_config.PARAMETERS_SPACE_EFFICIENCY: "thin "}
        request.volume_content_source = None

        utils.validate_create_volume_request(request)

        request.parameters = {controller_config.PARAMETERS_POOL: DUMMY_POOL1}
        utils.validate_create_volume_request(request)

        request.capacity_range.required_bytes = 0
        utils.validate_create_volume_request(request)

    @patch('controllers.servers.utils.validate_secrets', Mock())
    def test_validate_delete_snapshot_request(self):
        request = Mock()
        request.snapshot_id = ""

        self._test_validation_exception(utils.validate_delete_snapshot_request, request)

    @patch("controllers.servers.utils.get_volume_id")
    def test_get_create_volume_response(self, get_volume_id):
        new_volume = Mock()
        new_volume.name = "name"
        new_volume.array_address = ["fqdn1", "fqdn2"]

        new_volume.pool = DUMMY_POOL1
        new_volume.array_type = "a9k"
        new_volume.capacity_bytes = 10
        new_volume.source_id = None

        get_volume_id.return_value = "a9k:name"
        response = utils.generate_csi_create_volume_response(new_volume)

        self.assertEqual(10, response.volume.capacity_bytes)

        get_volume_id.side_effect = [Exception("err")]

        with self.assertRaises(Exception):
            utils.generate_csi_create_volume_response(new_volume)

    @patch("controllers.servers.utils.get_volume_id")
    def test_get_create_volume_response_with_single_ip(self, get_volume_id):
        new_volume = Mock()
        new_volume.name = "name"
        new_volume.array_address = "9.1.1.1"

        new_volume.pool = DUMMY_POOL1
        new_volume.array_type = "svc"
        new_volume.capacity_bytes = 10
        new_volume.source_id = None

        get_volume_id.return_value = "svc:name"
        response = utils.generate_csi_create_volume_response(new_volume)

        self.assertEqual(10, response.volume.capacity_bytes)

    @patch("controllers.servers.utils.get_volume_id")
    def test_get_create_volume_response_with_multiple_ip(self, get_volume_id):
        new_volume = Mock()
        new_volume.name = "name"
        new_volume.array_address = ["9.1.1.1", "9.1.1.2"]

        new_volume.pool = DUMMY_POOL1
        new_volume.array_type = "svc"
        new_volume.capacity_bytes = 10
        new_volume.source_id = None

        get_volume_id.return_value = "svc:name"
        response = utils.generate_csi_create_volume_response(new_volume)

        self.assertEqual(10, response.volume.capacity_bytes)

    def _test_validate_publish_volume_request_validation_exception(self, request, msg):
        self._test_validation_exception(utils.validate_publish_volume_request, request, str_in_msg=msg)

    @patch('controllers.servers.utils.validate_secrets')
    @patch('controllers.servers.utils.validate_csi_volume_capability')
    @patch('controllers.servers.utils._validate_node_id')
    def test_validate_publish_volume_request(self, validate_node_id, validate_capabilities, validate_secrets):
        request = Mock()
        request.readonly = True

        self._test_validate_publish_volume_request_validation_exception(request, "readonly")

        request.readonly = False
        validate_capabilities.side_effect = [ValidationException("msg1")]

        self._test_validate_publish_volume_request_validation_exception(request, "msg1")

        validate_capabilities.side_effect = None
        validate_secrets.side_effect = [ValidationException("secrets")]

        self._test_validate_publish_volume_request_validation_exception(request, "secrets")

        validate_secrets.side_effect = None
        validate_node_id.side_effect = [ValidationException("node id")]

        self._test_validate_publish_volume_request_validation_exception(request, "node id")

        validate_node_id.side_effect = None

        utils.validate_publish_volume_request(request)

    def _test_validate_unpublish_volume_request_validation_exception(self, request, str_in_msg,
                                                                     raised_error=ValidationException):
        self._test_validation_exception(utils.validate_unpublish_volume_request, request, str_in_msg=str_in_msg,
                                        raised_error=raised_error)

    @patch('controllers.servers.utils._validate_node_id')
    @patch('controllers.servers.utils.validate_secrets')
    def test_validate_unpublish_volume_request(self, validate_secrets, validate_node_id):
        request = Mock()
        request.volume_id = "somebadvolumename"

        self._test_validate_unpublish_volume_request_validation_exception(request, "volume", raised_error=ObjectIdError)

        request.volume_id = "xiv:volume"

        validate_secrets.side_effect = [ValidationException("secret")]

        self._test_validate_unpublish_volume_request_validation_exception(request, "secret")

        validate_secrets.side_effect = None
        validate_node_id.side_effect = [ValidationException("node id")]

        self._test_validate_unpublish_volume_request_validation_exception(request, "node id")

        validate_node_id.side_effect = None

        utils.validate_unpublish_volume_request(request)

    def _test_get_volume_id_info(self, object_id, system_id=None, internal_id=None):
        system_id_field = ':{}'.format(system_id) if system_id else ''
        ids_field = '{};{}'.format(internal_id, object_id) if internal_id else object_id
        volume_id = '{}{}:{}'.format('xiv', system_id_field, ids_field)
        volume_id_info = utils.get_volume_id_info(volume_id)
        self.assertEqual("xiv", volume_id_info.array_type)
        self.assertEqual(system_id, volume_id_info.system_id)
        self.assertEqual(internal_id, volume_id_info.ids.internal_id)
        self.assertEqual(object_id, volume_id_info.ids.uid)

    def test_get_volume_id_info(self):
        self._test_get_volume_id_info(object_id="volume-id")

    def test_get_volume_id_info_with_system_id(self):
        self._test_get_volume_id_info(object_id="volume-id", system_id="system_id")

    def test_get_volume_id_info_with_internal_id(self):
        self._test_get_volume_id_info(object_id="volume-id", internal_id="0")

    def test_get_volume_id_info_with_internal_id_system_id(self):
        self._test_get_volume_id_info(object_id="volume-id", system_id="system_id", internal_id="0")

    def _test_get_volume_id_info_validation_exception(self, node_id, str_in_msg, raised_error):
        self._test_validation_exception(utils.get_volume_id_info, node_id, str_in_msg=str_in_msg,
                                        raised_error=raised_error)

    def test_get_volume_id_info_too_many_semicolons_fail(self):
        self._test_get_volume_id_info_validation_exception("xiv:0;volume;id;extra;more",
                                                           str_in_msg="Wrong volume id format",
                                                           raised_error=ObjectIdError)

    def test_get_volume_id_info_no_id_fail(self):
        self._test_get_volume_id_info_validation_exception("badvolumeformat", str_in_msg="Wrong volume id format",
                                                           raised_error=ObjectIdError)

    def _check_node_id_parameters(self, node_id_info):
        self.assertEqual("host-name", node_id_info.node_name)

    def test_get_node_id_info(self):
        host_name = "host-name"
        node_id_info = NodeIdInfo(host_name)
        self._check_node_id_parameters(node_id_info)

    def test_get_node_id_info_legacy_format(self):
        """Test NodeIdInfo with legacy format (node_name;nvme_nqn;fc_wwns;iscsi_iqn)"""
        legacy_node_id = (
            "host-name;nqn.2014-08.org.nvmexpress:uuid:b57708c7;"
            "10000000c9934d9f:10000000c9934d9h;iqn.1994-07.com.redhat:e123456789"
        )
        node_id_info = NodeIdInfo(legacy_node_id)
        self._check_node_id_parameters(node_id_info)

    def test_choose_connectivity_types(self):
        nvme_fc = NVME_OVER_FC_CONNECTIVITY_TYPE
        nvme_tcp = NVME_OVER_TCP_CONNECTIVITY_TYPE
        fc = FC_CONNECTIVITY_TYPE
        iscsi = ISCSI_CONNECTIVITY_TYPE
        expected_chosen_by_connectivities_found = {
            (nvme_fc, fc, iscsi): nvme_fc,
            (nvme_tcp, fc, iscsi): nvme_tcp,
            (fc, iscsi): fc,
            (nvme_fc,): nvme_fc,
            (nvme_tcp,): nvme_tcp,
            (fc,): fc,
            (iscsi,): iscsi
        }
        for connectivities_found, expected_chosen_connectivity in expected_chosen_by_connectivities_found.items():
            actual_chosen = utils.choose_connectivity_type(list(connectivities_found))
            self.assertEqual(expected_chosen_connectivity, actual_chosen)

    def _check_publish_volume_response_parameters(self, lun, connectivity_type, array_initiators):
        with patch("controllers.common.config.config.controller", new=self.controller_config):
            publish_volume_response = utils.generate_csi_publish_volume_response(lun, connectivity_type,
                                                                                 array_initiators)
            self.assertEqual(lun, publish_volume_response.publish_context["lun"])
            self.assertEqual(connectivity_type, publish_volume_response.publish_context["connectivity_type"])
            if connectivity_type in (NVME_OVER_FC_CONNECTIVITY_TYPE, NVME_OVER_TCP_CONNECTIVITY_TYPE):
                self.assertEqual(",".join(array_initiators),
                                 publish_volume_response.publish_context["nvme_target_ports"])
                self.assertIsNone(publish_volume_response.publish_context.get("fc_wwns"))
                self.assertIsNone(publish_volume_response.publish_context.get("array_iqn"))
            elif connectivity_type == FC_CONNECTIVITY_TYPE:
                self.assertEqual(",".join(array_initiators), publish_volume_response.publish_context["fc_wwns"])
                self.assertIsNone(publish_volume_response.publish_context.get("array_iqn"))
            elif connectivity_type == ISCSI_CONNECTIVITY_TYPE:
                self.assertEqual(publish_volume_response.publish_context["array_iqn"],
                                 ",".join(array_initiators.keys()))
                for iqn, ips in array_initiators.items():
                    self.assertEqual(publish_volume_response.publish_context[iqn], ",".join(ips))
                self.assertIsNone(publish_volume_response.publish_context.get("fc_wwns"))

    def test_generate_publish_volume_response_success(self):
        self._check_publish_volume_response_parameters("2", NVME_OVER_FC_CONNECTIVITY_TYPE,
                                                       ["nn-5005076810003f8c:pn-50050768101c3f8c",
                                                        "nn-5005076810003f64:pn-50050768101a3f64"])

        self._check_publish_volume_response_parameters("2", NVME_OVER_TCP_CONNECTIVITY_TYPE,
                                                       ["10.0.0.1", "10.0.0.2"])

        self._check_publish_volume_response_parameters("1", FC_CONNECTIVITY_TYPE, ["wwn1", "wwn2"])

        self._check_publish_volume_response_parameters("0", ISCSI_CONNECTIVITY_TYPE,
                                                       {"iqn": ["1.1.1.1", "2.2.2.2"], "iqn2": ["3.3.3.3", "::1"]})

    def _test_validate_parameters_match_volume(self, volume_field, volume_value, parameter_field, parameter_value):
        volume = test_utils.get_mock_mediator_response_volume(10, "vol", "wwn2", "a9k")
        setattr(volume, volume_field, volume_value)
        if parameter_field:
            parameters = {parameter_field: parameter_value}
        else:
            parameters = {}

        utils.validate_parameters_match_volume(parameters, volume)

    def test_validate_parameters_match_volume_se_fail(self):
        with self.assertRaises(ValidationException):
            self._test_validate_parameters_match_volume(volume_field="space_efficiency_aliases",
                                                        volume_value=SPACE_EFFICIENCY_NONE,
                                                        parameter_field=controller_config.PARAMETERS_SPACE_EFFICIENCY,
                                                        parameter_value="thin")

    def test_validate_parameters_match_volume_thin_se_success(self):
        self._test_validate_parameters_match_volume(volume_field="space_efficiency_aliases",
                                                    volume_value=SPACE_EFFICIENCY_THIN,
                                                    parameter_field=controller_config.PARAMETERS_SPACE_EFFICIENCY,
                                                    parameter_value="thin")

    def test_validate_parameters_match_volume_dedup_aliases_success(self):
        self._test_validate_parameters_match_volume(volume_field="space_efficiency_aliases",
                                                    volume_value=[
                                                        SPACE_EFFICIENCY_DEDUPLICATED_COMPRESSED,
                                                        SPACE_EFFICIENCY_DEDUPLICATED],
                                                    parameter_field=controller_config.PARAMETERS_SPACE_EFFICIENCY,
                                                    parameter_value="deduplicated")

    def test_validate_parameters_match_volume_default_se_success(self):
        self._test_validate_parameters_match_volume(volume_field="space_efficiency_aliases",
                                                    volume_value=SPACE_EFFICIENCY_NONE,
                                                    parameter_field=None, parameter_value=None)

    def test_validate_parameters_match_volume_pool_fail(self):
        with self.assertRaises(ValidationException):
            self._test_validate_parameters_match_volume(volume_field="pool", volume_value="test_pool",
                                                        parameter_field=controller_config.PARAMETERS_POOL,
                                                        parameter_value="fake_pool")

    def test_validate_parameters_match_volume_pool_success(self):
        self._test_validate_parameters_match_volume(volume_field="pool", volume_value="test_pool",
                                                    parameter_field=controller_config.PARAMETERS_POOL,
                                                    parameter_value="test_pool")

    def test_validate_parameters_match_volume_prefix_fail(self):
        with self.assertRaises(ValidationException):
            self._test_validate_parameters_match_volume(volume_field="name", volume_value="vol-with-no-prefix",
                                                        parameter_field=controller_config.PARAMETERS_VOLUME_NAME_PREFIX,
                                                        parameter_value="prefix")

    def test_get_snapshot_id_with_id_and_time(self):
        snapshot = Mock()
        snapshot.id = "snap_uid_123"
        snapshot.internal_id = "0"
        snapshot.name = "snap_name"
        snapshot.source_id = "src_vol_wwn"
        snapshot.snapshot_time = "241216084500"
        snapshot.array_type = "SVC"
        snap_id = utils.get_snapshot_id(snapshot, "sys1", "src_vol_id")
        self.assertEqual("SVC:sys1:0;snap_uid_123;src_vol_id;241216084500", snap_id)

    def test_get_snapshot_id_without_id_uses_name(self):
        snapshot = Mock()
        snapshot.id = ""
        snapshot.internal_id = "1"
        snapshot.name = "snap_name"
        snapshot.source_id = "src_vol_wwn"
        snapshot.snapshot_time = "241216084500"
        snapshot.array_type = "SVC"
        snap_id = utils.get_snapshot_id(snapshot, "sys1")
        self.assertEqual("SVC:sys1:1;snap_name;src_vol_wwn;241216084500", snap_id)

    def test_generate_csi_create_snapshot_response(self):
        snapshot = Mock()
        snapshot.id = "snap_name"
        snapshot.internal_id = "1"
        snapshot.name = "snap_name"
        snapshot.source_id = "src_vol_wwn"
        snapshot.snapshot_time = "241216084500"
        snapshot.array_type = "SVC"
        snapshot.capacity_bytes = 1024
        snapshot.is_ready = True
        response = utils.generate_csi_create_snapshot_response(snapshot, "sys1", "src_vol_id")
        self.assertEqual("SVC:sys1:1;snap_name;src_vol_id;241216084500", response.snapshot.snapshot_id)
        self.assertEqual(1024, response.snapshot.size_bytes)
        self.assertEqual("src_vol_id", response.snapshot.source_volume_id)
        self.assertTrue(response.snapshot.ready_to_use)

    def test_get_object_id_info_four_parts_snapshot_id(self):
        obj_id_info = utils.get_object_id_info("SVC:sys1:0;snap_name;src_vol_id;241216084500",
                                               controller_config.SNAPSHOT_TYPE_NAME)
        self.assertEqual("SVC", obj_id_info.array_type)
        self.assertEqual("sys1", obj_id_info.system_id)
        self.assertEqual("0", obj_id_info.ids.internal_id)
        self.assertEqual("snap_name", obj_id_info.ids.uid)

    def test_validate_parameters_match_volume_prefix_success(self):
        self._test_validate_parameters_match_volume(volume_field="name", volume_value="prefix_vol",
                                                    parameter_field=controller_config.PARAMETERS_VOLUME_NAME_PREFIX,
                                                    parameter_value="prefix")

    def test_is_call_home_enabled_true(self):
        self._test_is_call_home_enabled('true', True)

    def test_is_call_home_enabled_false(self):
        self._test_is_call_home_enabled('false', False)

    def _test_is_call_home_enabled(self, get_env_return_value, expected_result):
        mock_getenv = patch('{}.getenv'.format('controllers.servers.utils')).start()
        mock_getenv.return_value = get_env_return_value
        result = utils.is_call_home_enabled()
        self.assertEqual(result, expected_result)
        mock_getenv.assert_called_once_with(controller_config.ENABLE_CALL_HOME_ENV_VAR, 'true')

    def test_get_odf_call_home_version(self):
        self._test_get_odf_call_home_version('Hello', 'Hello')

    def _test_get_odf_call_home_version(self, get_env_return_value, expected_result):
        mock_getenv = patch('{}.getenv'.format('controllers.servers.utils')).start()
        mock_getenv.return_value = get_env_return_value
        result = utils.get_odf_call_home_version()
        self.assertEqual(result, expected_result)
        mock_getenv.assert_called_once_with(controller_config.ODF_VERSION_FOR_CALL_HOME_ENV_VAR, '')

    def test_are_initiators_equal_identical(self):
        """Test that identical initiator strings are equal"""
        initiator_str = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: ["10000000c9934d9f", "10000000c9934d9e"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e123456789"]
        })
        self.assertTrue(utils.are_initiators_equal(initiator_str, initiator_str))

    def test_are_initiators_equal_same_content_different_order(self):
        """Test that initiators with same content but different order are equal"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2", "wwn3"],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["wwn3", "wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_case_insensitive(self):
        """Test that initiator comparison is case-insensitive"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["WWN1", "WWN2"],
            ISCSI_CONNECTIVITY_TYPE: ["IQN.1994-07.COM.REDHAT:E123456789"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e123456789"]
        })
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_different_fc_wwns(self):
        """Test that different FC WWNs are not equal"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn3"],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_different_iscsi_iqns(self):
        """Test that different iSCSI IQNs are not equal"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e123456789"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e987654321"]
        })
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_different_nvme_nqns(self):
        """Test that different NVMe NQNs are not equal"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:67890"],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_empty_initiators(self):
        """Test that empty initiator strings are equal"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_one_empty_one_not(self):
        """Test that empty and non-empty initiators are not equal"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["wwn1"],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_invalid_json(self):
        """Test that invalid JSON returns False"""
        initiator_str1 = "invalid json"
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_mixed_connectivity_types(self):
        """Test comparison with multiple connectivity types"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e123456789"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: ["wwn2", "wwn1"],  # Different order
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e123456789"]
        })
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2))

    def test_are_initiators_equal_with_protocol_iscsi_match(self):
        """Test protocol-specific comparison for iSCSI - matching IQNs"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e123456789"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn2"],  # Different NQN
            FC_CONNECTIVITY_TYPE: ["wwn3", "wwn4"],  # Different WWNs
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e123456789"]  # Same IQN
        })
        # Should return True because iSCSI IQNs match
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, ISCSI_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_iscsi_no_match(self):
        """Test protocol-specific comparison for iSCSI - different IQNs"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e123456789"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],  # Same NQN
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],  # Same WWNs
            ISCSI_CONNECTIVITY_TYPE: ["iqn.1994-07.com.redhat:e987654321"]  # Different IQN
        })
        # Should return False because iSCSI IQNs don't match
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2, ISCSI_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_fc_match(self):
        """Test protocol-specific comparison for FC - matching WWNs"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn2"],  # Different NQN
            FC_CONNECTIVITY_TYPE: ["wwn2", "wwn1"],  # Same WWNs, different order
            ISCSI_CONNECTIVITY_TYPE: ["iqn2"]  # Different IQN
        })
        # Should return True because FC WWNs match
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, FC_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_fc_no_match(self):
        """Test protocol-specific comparison for FC - different WWNs"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],  # Same NQN
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn3"],  # Different WWNs
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]  # Same IQN
        })
        # Should return False because FC WWNs don't match
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2, FC_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_fcnvme_match(self):
        """Test protocol-specific comparison for NVMe - matching NQNs"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: ["wwn1"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],  # Same NQN
            FC_CONNECTIVITY_TYPE: ["wwn2"],  # Different WWN
            ISCSI_CONNECTIVITY_TYPE: ["iqn2"]  # Different IQN
        })
        # Should return True because NVMe NQNs match
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, NVME_OVER_FC_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_fcnvme_no_match(self):
        """Test protocol-specific comparison for NVMe - different NQNs"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: ["wwn1"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:67890"],  # Different NQN
            FC_CONNECTIVITY_TYPE: ["wwn1"],  # Same WWN
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]  # Same IQN
        })
        # Should return False because NVMe NQNs don't match
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2, NVME_OVER_FC_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_nvme_tcp_match(self):
        """Test protocol-specific comparison for NVMe-TCP - matching NQNs"""
        initiator_str1 = json.dumps({
            NVME_OVER_TCP_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: ["wwn1"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_TCP_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: ["wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn2"]
        })
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, NVME_OVER_TCP_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_nvme_tcp_no_match(self):
        """Test protocol-specific comparison for NVMe-TCP - different NQNs"""
        initiator_str1 = json.dumps({
            NVME_OVER_TCP_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:12345"],
            FC_CONNECTIVITY_TYPE: ["wwn1"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_TCP_CONNECTIVITY_TYPE: ["nqn.2014-08.org.nvmexpress:uuid:67890"],
            FC_CONNECTIVITY_TYPE: ["wwn1"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str2, NVME_OVER_TCP_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_none_checks_all(self):
        """Test that None protocol checks all connectivity types"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn2", "wwn1"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        # Should return True because all match
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, None))

        # Now test with one difference
        initiator_str3 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn2"]  # Different IQN
        })
        # Should return False because not all match
        self.assertFalse(utils.are_initiators_equal(initiator_str1, initiator_str3, None))

    def test_are_initiators_equal_with_protocol_empty_lists(self):
        """Test protocol-specific comparison with empty initiator lists"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: [],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        # Should return True for all protocols when both are empty
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, ISCSI_CONNECTIVITY_TYPE))
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, FC_CONNECTIVITY_TYPE))
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, NVME_OVER_FC_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_protocol_case_insensitive(self):
        """Test that protocol-specific comparison is case-insensitive"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["WWN1", "WWN2"],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: [],
            FC_CONNECTIVITY_TYPE: ["wwn1", "wwn2"],
            ISCSI_CONNECTIVITY_TYPE: []
        })
        # Should return True because comparison is case-insensitive
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, FC_CONNECTIVITY_TYPE))

    def test_are_initiators_equal_with_invalid_protocol(self):
        """Test with invalid/unknown protocol parameter"""
        initiator_str1 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn1"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        initiator_str2 = json.dumps({
            NVME_OVER_FC_CONNECTIVITY_TYPE: ["nqn1"],
            FC_CONNECTIVITY_TYPE: ["wwn1"],
            ISCSI_CONNECTIVITY_TYPE: ["iqn1"]
        })
        # With invalid protocol, should check all (default behavior)
        self.assertTrue(utils.are_initiators_equal(initiator_str1, initiator_str2, "invalid_protocol"))

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_success_true(self, mock_k8s_manager_class):
        """Test successful retrieval of virt_snap_func=true from StorageClass"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = "test-storage-class"
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        mock_sc = MagicMock()
        mock_sc.parameters = {"virt_snap_func": "true"}
        mock_k8s_manager.get_storage_class.return_value = mock_sc

        result = utils.get_virt_snap_func_from_storage_class("test-volume-id")

        self.assertTrue(result)
        mock_k8s_manager.get_persistent_volume_by_volume_handle.assert_called_once_with("test-volume-id")
        mock_k8s_manager.get_storage_class.assert_called_once_with("test-storage-class")

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_success_false(self, mock_k8s_manager_class):
        """Test successful retrieval of virt_snap_func=false from StorageClass"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = "test-storage-class"
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        mock_sc = MagicMock()
        mock_sc.parameters = {"virt_snap_func": "false"}
        mock_k8s_manager.get_storage_class.return_value = mock_sc

        result = utils.get_virt_snap_func_from_storage_class("test-volume-id")

        self.assertFalse(result)

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_not_set_defaults_to_false(self, mock_k8s_manager_class):
        """Test that missing virt_snap_func parameter defaults to False"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = "test-storage-class"
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        mock_sc = MagicMock()
        mock_sc.parameters = {"pool": "test-pool"}
        mock_k8s_manager.get_storage_class.return_value = mock_sc

        result = utils.get_virt_snap_func_from_storage_class("test-volume-id")

        self.assertFalse(result)

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_empty_parameters_defaults_to_false(self, mock_k8s_manager_class):
        """Test that empty parameters dict defaults to False"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = "test-storage-class"
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        mock_sc = MagicMock()
        mock_sc.parameters = {}
        mock_k8s_manager.get_storage_class.return_value = mock_sc

        result = utils.get_virt_snap_func_from_storage_class("test-volume-id")

        self.assertFalse(result)

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_none_parameters_defaults_to_false(self, mock_k8s_manager_class):
        """Test that None parameters defaults to False"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = "test-storage-class"
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        mock_sc = MagicMock()
        mock_sc.parameters = None
        mock_k8s_manager.get_storage_class.return_value = mock_sc

        result = utils.get_virt_snap_func_from_storage_class("test-volume-id")

        self.assertFalse(result)

    def _mock_k8s_manager_for_ramen_check(self, mock_k8s_manager_class, pv_annotations=None,
                                          storage_class_name="test-storage-class", sc_labels=None,
                                          pv_found=True, sc_found=True):
        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = None
        if pv_found:
            mock_pv = MagicMock()
            mock_pv.metadata.name = "test-pv"
            mock_pv.metadata.annotations = pv_annotations
            mock_pv.spec.storage_class_name = storage_class_name
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        mock_sc = None
        if sc_found:
            mock_sc = MagicMock()
            mock_sc.metadata.labels = sc_labels
        mock_k8s_manager.get_storage_class.return_value = mock_sc
        return mock_k8s_manager

    @patch('controllers.servers.utils.KubernetesManager')
    def test_is_ramen_protected_volume_true_when_pv_not_found(self, mock_k8s_manager_class):
        mock_k8s_manager = self._mock_k8s_manager_for_ramen_check(mock_k8s_manager_class, pv_found=False)

        self.assertTrue(utils.is_ramen_protected_volume("test-volume-id"))
        mock_k8s_manager.get_persistent_volume_by_volume_handle.assert_called_once_with("test-volume-id",
                                                                                        raise_on_error=True)
        mock_k8s_manager.get_storage_class.assert_not_called()

    @patch('controllers.servers.utils.KubernetesManager')
    def test_is_ramen_protected_volume_true_with_destination_volume_handle_annotation(self,
                                                                                      mock_k8s_manager_class):
        mock_k8s_manager = self._mock_k8s_manager_for_ramen_check(
            mock_k8s_manager_class,
            pv_annotations={"ramendr.openshift.io/destination-volume-handle": "SVC:1;destination-uid"})

        self.assertTrue(utils.is_ramen_protected_volume("test-volume-id"))
        mock_k8s_manager.get_storage_class.assert_not_called()

    @patch('controllers.servers.utils.KubernetesManager')
    def test_is_ramen_protected_volume_false_when_pv_has_no_storage_class(self, mock_k8s_manager_class):
        mock_k8s_manager = self._mock_k8s_manager_for_ramen_check(mock_k8s_manager_class, storage_class_name="")

        self.assertFalse(utils.is_ramen_protected_volume("test-volume-id"))
        mock_k8s_manager.get_storage_class.assert_not_called()

    @patch('controllers.servers.utils.KubernetesManager')
    def test_is_ramen_protected_volume_true_when_storage_class_not_found(self, mock_k8s_manager_class):
        self._mock_k8s_manager_for_ramen_check(mock_k8s_manager_class, sc_found=False)

        self.assertTrue(utils.is_ramen_protected_volume("test-volume-id"))

    @patch('controllers.servers.utils.KubernetesManager')
    def test_is_ramen_protected_volume_true_with_storage_id_label(self, mock_k8s_manager_class):
        mock_k8s_manager = self._mock_k8s_manager_for_ramen_check(
            mock_k8s_manager_class, sc_labels={"ramendr.openshift.io/storageid": "storage-id-1"})

        self.assertTrue(utils.is_ramen_protected_volume("test-volume-id"))
        mock_k8s_manager.get_storage_class.assert_called_once_with("test-storage-class")

    @patch('controllers.servers.utils.KubernetesManager')
    def test_is_ramen_protected_volume_false_without_annotation_and_label(self, mock_k8s_manager_class):
        self._mock_k8s_manager_for_ramen_check(mock_k8s_manager_class, pv_annotations={"other": "annotation"},
                                               sc_labels={"other": "label"})

        self.assertFalse(utils.is_ramen_protected_volume("test-volume-id"))

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_pv_not_found(self, mock_k8s_manager_class):
        """Test ValidationException when PersistentVolume is not found"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = None

        with self.assertRaises(ValidationException) as context:
            utils.get_virt_snap_func_from_storage_class("non-existent-volume-id")

        self.assertIn("non-existent-volume-id", str(context.exception))
        self.assertIn("Could not find a PersistentVolume", str(context.exception))

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_no_storage_class_name(self, mock_k8s_manager_class):
        """Test ValidationException when PV has no StorageClass reference"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = None
        mock_pv.metadata.name = "static-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        with self.assertRaises(ValidationException) as context:
            utils.get_virt_snap_func_from_storage_class("test-volume-id")

        self.assertIn("static-pv", str(context.exception))
        self.assertIn("no StorageClass reference", str(context.exception))

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_empty_storage_class_name(self, mock_k8s_manager_class):
        """Test ValidationException when PV has empty StorageClass name"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = ""
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        with self.assertRaises(ValidationException) as context:
            utils.get_virt_snap_func_from_storage_class("test-volume-id")

        self.assertIn("test-pv", str(context.exception))
        self.assertIn("no StorageClass reference", str(context.exception))

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_storage_class_not_found(self, mock_k8s_manager_class):
        """Test ValidationException when StorageClass no longer exists"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = "deleted-storage-class"
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        mock_k8s_manager.get_storage_class.return_value = None

        with self.assertRaises(ValidationException) as context:
            utils.get_virt_snap_func_from_storage_class("test-volume-id")

        self.assertIn("deleted-storage-class", str(context.exception))
        self.assertIn("no longer exists", str(context.exception))

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_case_insensitive_true(self, mock_k8s_manager_class):
        """Test that virt_snap_func value is case-insensitive for 'true'"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = "test-storage-class"
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        test_cases = ["TRUE", "True", "TrUe", "tRuE"]

        for true_value in test_cases:
            mock_sc = MagicMock()
            mock_sc.parameters = {"virt_snap_func": true_value}
            mock_k8s_manager.get_storage_class.return_value = mock_sc

            result = utils.get_virt_snap_func_from_storage_class("test-volume-id")
            self.assertTrue(result, f"Failed for value: {true_value}")

    @patch('controllers.servers.utils.KubernetesManager')
    def test_get_virt_snap_func_non_true_values_are_false(self, mock_k8s_manager_class):
        """Test that any non-'true' value results in False"""

        mock_k8s_manager = MagicMock()
        mock_k8s_manager_class.return_value = mock_k8s_manager

        mock_pv = MagicMock()
        mock_pv.spec.storage_class_name = "test-storage-class"
        mock_pv.metadata.name = "test-pv"
        mock_k8s_manager.get_persistent_volume_by_volume_handle.return_value = mock_pv

        test_cases = ["FALSE", "False", "0", "1", "yes", "no", "enabled", "disabled", ""]

        for false_value in test_cases:
            mock_sc = MagicMock()
            mock_sc.parameters = {"virt_snap_func": false_value}
            mock_k8s_manager.get_storage_class.return_value = mock_sc

            result = utils.get_virt_snap_func_from_storage_class("test-volume-id")
            self.assertFalse(result, f"Failed for value: {false_value}")
