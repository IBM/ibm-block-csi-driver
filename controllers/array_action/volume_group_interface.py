from abc import ABC, abstractmethod


class VolumeGroupInterface(ABC):

    @abstractmethod
    def create_volume_group(self, name, partition_name):
        """
        This function should create a volume group in the storage system.

        Args:
            name      : name of the volume group to be created in the storage system
            partition_name  : partition volume group to be associated with

        Returns:
            VolumeGroup

        Raises:
            VolumeGroupAlreadyExists
            InvalidArgument
            PermissionDenied
        """
        raise NotImplementedError

    @abstractmethod
    def get_volume_group(self, volume_group_id):
        """
        This function return volume group info about the volume.

        Args:
            volume_group_id  : id of the volume group on storage system.

        Returns:
           VolumeGroup

        Raises:
            ObjectNotFound
            InvalidArgument
            PermissionDenied
        """
        raise NotImplementedError

    @abstractmethod
    def delete_volume_group(self, volume_group_id):
        """
        This function should delete a volume group in the storage system.

        Args:
            volume_group_id : id of the volume group to delete.

        Returns:
            None

        Raises:
            ObjectNotFound
            InvalidArgument
            PermissionDenied
            ObjectIsStillInUse
        """
        raise NotImplementedError

    def add_volume_to_volume_group(self, volume_group_id, volume_id, partition_name):
        """
        This function should add a volume to a volume group in the storage system.

        Args:
            volume_group_id  : id of the volume group on storage system.
            volume_id  : id of the volume on storage system.
            partition_name  :  partition name or empty/None if not in partition

        Returns:
            None

        Raises:
            ObjectNotFound
            InvalidArgument
            PermissionDenied
            ObjectIsStillInUse
        """
        raise NotImplementedError

    def remove_volume_from_volume_group(self, volume_id, partition_name, partition_vg):
        """
        This function should remove a volume from a volume group in the storage system.

        Args:
            volume_group_id  : id of the volume group on storage system.
            volume_id  : id of the volume on storage system.
            partition_name  :  partition name or empty/None if not in partition
            partition_vg  :   partition default vg (to move volume into)

        Returns:
            None

        Raises:
            ObjectNotFound
            InvalidArgument
            PermissionDenied
            ObjectIsStillInUse
        """
        raise NotImplementedError

    def get_anomaly_detection_settings(self):
        """
        Ransomware Threat Detection settings of the storage system, or None if not supported.

        Returns:
            AnomalyDetectionSettings
        """
        raise NotImplementedError

    def change_anomaly_detection(self, anomaly_snapshot=None, anomaly_snapshot_retention_days=None,
                                 latest_snapshot_extension_days=None):
        """
        Changes the Ransomware Threat Detection settings. Parameters that are None are left unchanged.

        Raises:
            InvalidArgument
            PermissionDenied
        """
        raise NotImplementedError

    def get_volume_group_snapshots(self, volume_group_name):
        """
        Volume group snapshots with their Ransomware Threat Detection anomaly_status, newest first.

        Returns:
            list of VolumeGroupSnapshotInfo
        """
        raise NotImplementedError

    def get_volume_group_snapshot_members(self, volume_group_snapshot_name):
        """
        The member snapshots of a volume group snapshot.

        Returns:
            list of (volume_uid, Snapshot)
        """
        raise NotImplementedError
