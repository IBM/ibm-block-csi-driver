from csi_general import identity_pb2 as pb2
from csi_general import identity_pb2_grpc as pb2_grpc

from controllers.common.config import config
from controllers.common.csi_logger import get_stdout_logger

logger = get_stdout_logger()


class AddonsIdentityServicer(pb2_grpc.IdentityServicer):
    """CSI-Addons Identity service. The csi-addons sidecar calls it on start and exits if it is missing."""

    def GetIdentity(self, _, __):
        # The name must be equal to the provisioner in the VolumeReplicationClass
        logger.info("csi-addons GetIdentity")
        return pb2.GetIdentityResponse(name=config.identity.name, vendor_version=config.identity.version)

    def GetCapabilities(self, _, __):
        logger.info("csi-addons GetCapabilities")
        service = pb2.Capability.Service
        volume_replication = pb2.Capability.VolumeReplication
        return pb2.GetCapabilitiesResponse(capabilities=[
            pb2.Capability(service=service(type=service.CONTROLLER_SERVICE)),
            pb2.Capability(volume_replication=volume_replication(type=volume_replication.VOLUME_REPLICATION)),
        ])

    def Probe(self, _, __):
        # no 'ready' value means ready
        return pb2.ProbeResponse()
