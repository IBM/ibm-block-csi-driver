
{{site.data.keyword.attribute-definition-list}}

# Creating a VolumeSnapshotClass

Create a VolumeSnapshotClass YAML file to enable creation and deletion of volume snapshots.

This section refers to both the IBM FlashCopy® function and Snapshot function in IBM Storage Virtualize® storage systems.{: note}

In order to enable creation and deletion of volume snapshots for your storage system, create a VolumeSnapshotClass YAML file, similar to the following `demo-volumesnapshotclass.yaml`.

When configuring the file, be sure to use the same array secret and array secret namespace as defined in [Creating a Secret](creating_secret.md).

-   The `snapshot_name_prefix` parameter is optional.

For IBM DS8000® family storage systems, the maximum prefix length is five characters. The maximum prefix length for other systems is 20 characters.{: requirement}

For IBM Storage Virtualize® family storage systems, the `CSI` prefix is added as default if not specified by the user.{: tip}

- In StorageClass, the `virt_snap_func` parameter is optional but necessary in IBM Storage Virtualize® storage systems if using the Snapshot function. To enable the Snapshot function, set the value to _"true"_. The default value is _"false"_. If the value is `"false"` the snapshot will use the FlashCopy function.

NOTE: In IBM Storage Virtualize® partition environments, the flag is ignored — a new method is used for taking snapshots.

- The `retention_minutes` parameter is optional. It is supported only in IBM Storage Virtualize® storage systems when the source volume's StorageClass sets `virt_snap_func: "true"`, and is not supported in partition environments. When set to a positive integer, the value is passed to the storage system as the `addsnapshot -retentionminutes` option when the snapshot is created. For the exact retention behavior, see the IBM Storage Virtualize documentation for your code level.

- To create a stretched snapshot on SAN Volume Controller storage systems, the optional parameter `pool` must be used. Put a colon (:) between the two pools within the `pool` value. For example:

  `pool: demo-pool1:demo-pool2`


For more information about stretched snapshot limitations and requirements, see [Limitations](../release_notes/limitations.md) and [Compatibility and requirements](../installation/install_compatibility_requirements.md).{: tip}


```
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshotClass
metadata:
  name: demo-volumesnapshotclass
driver: block.csi.ibm.com
deletionPolicy: Delete
parameters:
  pool: demo-pool                    # Optional. Use to create the snapshot on a different pool than the source.
  SpaceEfficiency: thin              # Optional. Use to create the snapshot with a different space efficiency than the source.
  snapshot_name_prefix: demo-prefix  # Optional.
  retention_minutes: "1440"          # Optional. Minutes the snapshot cannot be deleted on the storage system. Requires virt_snap_func "true".

  csi.storage.k8s.io/snapshotter-secret-name: demo-secret
  csi.storage.k8s.io/snapshotter-secret-namespace: default
```

After the YAML file is created, apply it by using the `kubectl apply -f` command.

```
kubectl apply -f <filename>.yaml
```
 The `volumesnapshotclass.snapshot.storage.k8s.io/<volumesnapshotclass-name> created` message is emitted.
