{{site.data.keyword.attribute-definition-list}}

# Ramen

Ramen is an
[open-cluster-management (OCM)](https://open-cluster-management.io/docs/concepts/architecture/)
[placement](https://open-cluster-management.io/docs/concepts/content-placement/placement/)
extension that provides **Kubernetes-native Disaster Recovery** for
[workloads](https://kubernetes.io/docs/concepts/workloads/) and their persistent
data across a pair of OCM managed clusters. Ramen orchestrates workload
protection and placement on managed clusters through:

- **Relocate**: Planned migration to a peer cluster for maintenance,
  optimization, or failback

- **Failover**: Unplanned recovery to a peer cluster after cluster loss or
  failure

## Persistent Data Protection
Ramen supports several approaches for replicating persistent data across clusters, including **Storage Vendor Assisted Replication**, which is supported by the IBM Block CSI Driver.

### Storage Vendor Assisted Replication
Ramen uses storage plugins to orchestrate persistent data replication and recovery across clusters. For the **IBM Block CSI Driver**, Ramen uses the CSI [Storage Replication Specification](https://github.com/csi-addons/spec/tree/main/replication) and `VolumeReplication` [APIs](https://github.com/csiblock/volume-replication-operator/tree/main/api/v1alpha1) to orchestrate volume replication and recovery.

With the IBM Block CSI Driver, Ramen provides **Regional DR (Async)**: each
managed cluster uses its own storage system, and the data is replicated
asynchronously between the two storage systems.

## Workload Resource Protection
Ramen supports several approaches for protecting and replicating application resources across clusters. For more information, refer to the [Ramen Workload Resource Protection documentation](https://github.com/RamenDR/ramen/blob/main/README.md#workload-resource-protection).

## Requirements

- **OpenShift Container Platform (OCP):** Version **5.0**

- **IBM Block CSI Driver:** Version **1.15.0**

- **Data Foundation (DF):** Version **5.0.3**. It contains the Ramen operators for
  the hub cluster and the managed clusters.

- **IBM Storage Virtualize (SVC):** Version **9.2.0.0 or above**, which supports the
  `remote_volume_uid` field in `lsvdisk`

- **Multipath on the worker nodes:** On both managed clusters, configure multipath for the
  IBM storage system as described in
  [Settings for Linux hosts](https://www.ibm.com/docs/en/flashsystem-5x00/9.2.0?topic=system-requirements-attaching-systems-hosts-running-linux).
  Setting `no_path_retry` to `5` is **required**.

## Installation and Configuration

- **Ramen:** Install the Ramen operators from Data Foundation (DF). For configuration
  and usage instructions, refer to the Ramen
  [configuration guide](https://github.com/RamenDR/ramen/blob/main/docs/configure.md)
  and [usage guide](https://github.com/RamenDR/ramen/blob/main/docs/usage.md).

- **IBM Block CSI Driver:** For installation, configuration, and usage instructions,
  refer to the
  [IBM Block CSI Driver 1.15.0 documentation](https://www.ibm.com/docs/en/stg-block-csi-driver/1.15.0).

## How Ramen Replication Works with IBM Block CSI Driver
The IBM Block CSI Driver supports Ramen **Regional DR (Async)** using Enhanced
Asynchronous Replication (EAR), which replicates at the **Volume Group (VG) level**.
Replication is supported for a VG **inside a storage partition** and for a VG
**outside a storage partition**.

### Replication flow
To replicate a group of volumes together, Ramen uses the csi-addons
`VolumeGroupReplication` API, which is handled by the csi-addons controllers. The
IBM Block CSI Driver does not support `VolumeGroupReplication` and does not use
csi-addons. Instead, the CSI controller pod runs the IBM volume replication
operator as a sidecar, which handles `VolumeReplication`. Ramen therefore relies
on `VolumeReplication`:

1. Ramen creates a separate `VolumeReplication` for each PVC selected by the DRPC,
   so from Ramen's point of view, data is protected at the **volume (PVC) level**.
2. The volume replication operator sends each `VolumeReplication` request to the
   CSI Driver, which identifies the VG that the PVC belongs to.
3. The CSI Driver performs the DR operation, such as promote or demote, on the
   **entire VG** on the storage system:
   - **Promote** makes the VG the primary (production) copy on the storage system
     of that cluster. The VG on the other storage system becomes the secondary
     (recovery) copy.
   - **Demote** does not change the replication state of the VG. It waits until
     the data of the VG is synced to the other storage system.

**Note:** **Primary** and **secondary** in Ramen correspond to the **production** and
**recovery** states of the VG on the storage system, respectively. The VG can also be
in the **independent** state: host I/O to its volumes is active, but the data is not
replicated to the other storage system.

### PVC selection rule
A VG must be protected as a whole by a single DRPC:

- **Include all PVCs of the VG** in the same DRPC. Selecting only some PVCs of a VG
  is not supported.
- **Use the PVCs of the VG only in the application protected by that DRPC.** Do
  not use them in any other application.

It is the user's responsibility to ensure this.

**Why:** Failover and Relocate act on the **entire VG** on the storage system. A
PVC that is in the VG but not protected by the DRPC still moves with the VG, but
Ramen does not manage it:

- When the VG is promoted on the target cluster, the VG on the old primary cluster
  becomes the secondary copy, including the volume of that PVC, even if another
  application is still using it there.
- Ramen does not restore that PVC on the target cluster, so it is not available
  there.

## Replication Scope: VG Inside vs Outside a Storage Partition
Replication is supported for a VG **outside a storage partition** and a VG
**inside a storage partition**. The configuration differs as follows:

| | VG outside a partition | VG inside a partition |
|---|---|---|
| **Storage setup** | Partnership between the two storage systems. | A partition on each storage system, with a DR link configured between the two partitions. |
| **Replication policy** | Topology `2-site-async-dr`. Create it on the primary storage system; it is created automatically on the secondary. | Topology `async-dr`. Create it in the partition on **each** storage system, with the name set in the VolumeReplicationClass `replication_policy` parameter. On the secondary storage system, you must also assign it to the replicated VG (see [Before you start (VG inside a partition)](#before-you-start-vg-inside-a-partition)). |
| **Secret** | No `partition_name` field. | Must include the `partition_name` field, set to the partition of the VG. This applies to the Secret of the StorageClass and to the Secret of the VolumeReplicationClass. |

## Using Ramen with IBM Block CSI Driver
The following example protects the PVCs of a workload in the `<namespace>`
namespace across two managed clusters: `<managed-cluster-1>`, where the workload
runs first, and `<managed-cluster-2>`. Each managed cluster uses its own storage
system.

The workload in this example is deployed with an **ACM Subscription**, so its
Placement and DRPC on the hub are in a namespace with the same name,
`<namespace>`. For workloads deployed with **Argo CD ApplicationSet**, or for
**discovered applications**, see
[Application Deployment Types](https://github.com/RamenDR/ramen/blob/main/docs/usage.md#application-deployment-types)
in the Ramen documentation and the
[ocm-ramen-samples](https://github.com/RamenDR/ocm-ramen-samples) repository.

The VG used in this example is **outside a storage partition**. For a VG inside a
storage partition, apply the differences described in
[Replication Scope: VG Inside vs Outside a Storage Partition](#replication-scope-vg-inside-vs-outside-a-storage-partition).

The procedure follows the lifecycle of the workload:

1. **Enable DR protection:** deploy the workload and protect it.
2. **Failover or Relocate** the workload between the managed clusters.
3. **Disable DR protection** when the workload no longer needs to be protected.

---
### Step 1: Enable DR Protection
Complete the following in order. If the workload and its PVCs already exist, use
[Enable DR Protection for an Existing Workload](#enable-dr-protection-for-an-existing-workload)
instead.

| Step | Where | What |
|---|---|---|
| 1.1 | Storage systems | Set up replication, and create the replication policy and the VG. |
| 1.2 | Each managed cluster | Create the Secret, StorageClass, and VolumeReplicationClass. |
| 1.3 | Hub cluster | Create the DRClusters and the DRPolicy. |
| 1.4 | Hub and `<managed-cluster-1>` | Create the PVCs and deploy the workload with an ACM Subscription and a Placement. |
| 1.5 | Hub cluster | Hand the Placement over to Ramen, and create the DRPC to protect the workload. |
| 1.6 | Hub and managed clusters | Verify that the workload is protected. |

#### 1.1 Prepare the storage systems

1. **Set up replication between the two storage systems:**
   - **VG outside a partition:** Create a partnership between the two storage
     systems.
   - **VG inside a partition:** Create a partition on each storage system, and
     configure a DR link between the two partitions.

2. **Create the replication policy:**
   - **VG outside a partition:** On the storage system of `<managed-cluster-1>`,
     create a replication policy with topology `2-site-async-dr`. It is created
     automatically on the storage system of `<managed-cluster-2>`.
   - **VG inside a partition:** In the partition on **each** storage system, create
     a replication policy with topology `async-dr`, with the same name on both.

   Set the RPO alert of the policy to the recovery point objective (RPO) of the
   workload. You use the same value as the `schedulingInterval` in 1.2 and 1.3.

   You set the name of the policy in the VolumeReplicationClass
   `replication_policy` parameter in 1.2. The CSI Driver assigns the policy to the
   VG when Ramen enables replication.

3. **Create the VG** for the PVCs of the workload directly on the storage system of
   `<managed-cluster-1>`. For a VG inside a storage partition, create it in that
   partition. Do not create it on the storage system of `<managed-cluster-2>`: once
   the VG is replicated, the storage system creates the replicated VG there
   automatically.

   You set this VG name in the StorageClass `volume_group` parameter on **both**
   managed clusters in 1.2.

   **Do not use a `VolumeGroup` CR** to create this VG or to add volumes to it.
   Add volumes to the VG only through the StorageClass `volume_group` parameter
   or, for existing PVCs, directly on the storage system. The volume group
   operator keeps only the volumes of the PVCs that match the CR in the VG, and
   removes the others, so they are no longer replicated. It also adds a finalizer
   to the matching PVCs, which blocks their deletion during Failover and
   Relocate. If the PVCs of the workload were already added to a VG with a
   `VolumeGroup` CR, remove the CR from Kubernetes first (see
   [Task 1: Remove the VolumeGroup CR from Kubernetes](#task-1-remove-the-volumegroup-cr-from-kubernetes)).

#### 1.2 Configure the managed clusters
On **each** managed cluster, create a Secret, a StorageClass, and a
VolumeReplicationClass. They must meet the following rules:

- **Secret:** Holds the connection details of the storage system of that managed
  cluster. For a VG inside a partition, it must include the `partition_name` field.
- **Volume group:** Set the VG name from 1.1 in the StorageClass `volume_group`
  parameter. Every new PVC created from this StorageClass is created inside the VG,
  so do not use this StorageClass for any other workload (see
  [PVC selection rule](#pvc-selection-rule)).
- **Scheduling interval:** Set the VolumeReplicationClass `schedulingInterval` to
  the RPO alert of the replication policy from 1.1. The DRPolicy
  `schedulingInterval` (1.3) must be the same value, written the same way (for
  example, `5m` on both, not `5m` on one and `300s` on the other), because Ramen
  compares the two values as text. Write it as a whole number followed by one
  unit: `m` for minutes, `h` for hours, or `d` for days (for example, `5m`, `1h`,
  or `1d`). This is the only format that the DRPolicy accepts, so values such as
  `300s` or `1h30m` cannot be used.
- **Reclaim policy:** Use `reclaimPolicy: Retain`. During Failover and Relocate,
  the PVCs on the old primary cluster are deleted. With `Retain`, their PVs stay
  there in the `Released` state, and their volumes stay on the storage system in
  the replicated VG. When the workload moves back to that cluster, Ramen reuses
  these `Released` PVs, so no cleanup is needed.

**Ramen labels:** Ramen uses the following labels to pair the StorageClass and
VolumeReplicationClass of one managed cluster with those of the other.

| Label | Set on | Value |
|---|---|---|
| `ramendr.openshift.io/storageid` | StorageClass and VolumeReplicationClass. **Required.** | Identifies the storage system of the managed cluster. Use the same value on the StorageClass and the VolumeReplicationClass of a cluster, and a **different** value on each cluster. |
| `ramendr.openshift.io/replicationid` | StorageClass and VolumeReplicationClass. **Required.** | Use the **same** value on both clusters. |
| `ramendr.openshift.io/replication-class` | VolumeReplicationClass. Only if the DRPolicy sets `replicationClassSelector`. | Must match the DRPolicy `replicationClassSelector`. Any key and value can be used. |

The following examples show these objects for each managed cluster. Apply them on
`<managed-cluster-1>` first, then on `<managed-cluster-2>` with the changes listed
for it.

**Managed Cluster 1**

Apply the following Secret, StorageClass, and VolumeReplicationClass on
`<managed-cluster-1>`. They point to the storage system of `<managed-cluster-1>`.
For a VG inside a partition, uncomment `partition_name` in the Secret.

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: <secret-name>
  namespace: <namespace>
type: Opaque
stringData:
  management_address: <storage-system-1-management-address>
  username: <username>
  password: <password>
  # partition_name: <partition-name>  # In case of a VG inside a partition
---
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: <storage-class-name>
  labels:
    ramendr.openshift.io/replicationid: <replication-id>
    ramendr.openshift.io/storageid: <storage-id-1>
provisioner: block.csi.ibm.com
reclaimPolicy: Retain
allowVolumeExpansion: true
parameters:
  csi.storage.k8s.io/controller-publish-secret-name: <secret-name>
  csi.storage.k8s.io/controller-publish-secret-namespace: <namespace>
  csi.storage.k8s.io/provisioner-secret-name: <secret-name>
  csi.storage.k8s.io/provisioner-secret-namespace: <namespace>
  csi.storage.k8s.io/fstype: <fstype>
  pool: <pool-name>
  volume_group: <volume-group-name>
  volume_name_prefix: <volume-name-prefix>
---
apiVersion: replication.storage.openshift.io/v1alpha1
kind: VolumeReplicationClass
metadata:
  name: <volume-replication-class-name>
  labels:
    ramendr.openshift.io/replication-class: <replication-class>
    ramendr.openshift.io/replicationid: <replication-id>
    ramendr.openshift.io/storageid: <storage-id-1>
spec:
  provisioner: block.csi.ibm.com
  parameters:
    replication.storage.openshift.io/replication-secret-name: <secret-name>
    replication.storage.openshift.io/replication-secret-namespace: <namespace>
    replication_policy: <replication-policy-name>
    schedulingInterval: <scheduling-interval>
```

**Managed Cluster 2**

On `<managed-cluster-2>`, apply the same objects as on `<managed-cluster-1>`, with
the same StorageClass name, and with these differences:

- **Secret:** `management_address` is `<storage-system-2-management-address>`. For
  a VG inside a partition, `partition_name` is the partition on the storage system
  of `<managed-cluster-2>`.
- **StorageClass and VolumeReplicationClass:** `ramendr.openshift.io/storageid` is
  `<storage-id-2>`.
- **StorageClass:** `volume_group` is the same VG name as on `<managed-cluster-1>`.
  Do not create the VG on the storage system of `<managed-cluster-2>` (see 1.1).

#### 1.3 Create the DRClusters and the DRPolicy
On the hub cluster, create a DRCluster for each managed cluster, and then the
DRPolicy for the two managed clusters.

**DRCluster:** Each managed cluster requires a DRCluster with the **same name** as
its ManagedCluster. Its `s3ProfileName` refers to an S3 profile in the Ramen hub
configuration, where Ramen stores the metadata of the protected workloads of that
cluster. For the S3 profiles and DRCluster options, see
[Create DRCluster Resources](https://github.com/RamenDR/ramen/blob/main/docs/configure.md#create-drcluster-resources)
in the Ramen documentation.

```yaml
apiVersion: ramendr.openshift.io/v1alpha1
kind: DRCluster
metadata:
  name: <managed-cluster-1>
spec:
  s3ProfileName: <s3-profile-1>
---
apiVersion: ramendr.openshift.io/v1alpha1
kind: DRCluster
metadata:
  name: <managed-cluster-2>
spec:
  s3ProfileName: <s3-profile-2>
```

**DRPolicy:** Its `drClusters` lists the two DRClusters, its
`replicationClassSelector` matches the `replication-class` label on the
VolumeReplicationClass, and its `schedulingInterval` matches the
VolumeReplicationClass `schedulingInterval`. For more information, see
[Create a DRPolicy Using the DRClusters](https://github.com/RamenDR/ramen/blob/main/docs/configure.md#create-a-drpolicy-using-the-drclusters).

```yaml
apiVersion: ramendr.openshift.io/v1alpha1
kind: DRPolicy
metadata:
  name: <drpolicy-name>
spec:
  drClusters:
  - <managed-cluster-1>
  - <managed-cluster-2>
  replicationClassSelector:
    matchLabels:
      ramendr.openshift.io/replication-class: <replication-class>
  schedulingInterval: <scheduling-interval>
```

#### 1.4 Deploy the workload with a Placement
Every DRPC references an OCM Placement on the hub. Ramen uses this Placement to
choose the cluster where the workload runs, during deployment, Failover, and
Relocate. In this example, the ACM Subscription of the workload deploys it to the
cluster that the Placement selects.

**ManagedClusterSetBinding:** A Placement selects only managed clusters from a
ManagedClusterSet that is bound to the namespace of the Placement. If `<namespace>`
on the hub has no such binding, create a ManagedClusterSetBinding there for the
ManagedClusterSet that contains both managed clusters. Its name must be the name
of the ManagedClusterSet:

```yaml
apiVersion: cluster.open-cluster-management.io/v1beta2
kind: ManagedClusterSetBinding
metadata:
  name: <cluster-set>
  namespace: <namespace>
spec:
  clusterSet: <cluster-set>
```

**Placement:** The Placement selects exactly one cluster, `<managed-cluster-1>`:

```yaml
apiVersion: cluster.open-cluster-management.io/v1beta1
kind: Placement
metadata:
  name: <placement-name>
  namespace: <namespace>
spec:
  clusterSets:
  - <cluster-set>
  numberOfClusters: 1
  predicates:
  - requiredClusterSelector:
      labelSelector:
        matchLabels:
          name: <managed-cluster-1>
```

For a complete ACM Subscription sample, including the Placement and the
ManagedClusterSetBinding, see the
[subscription samples](https://github.com/RamenDR/ocm-ramen-samples/tree/main/subscription)
in ocm-ramen-samples.

**PVCs:** The PVCs of the workload must use the StorageClass from 1.2 and carry a
common label, such as `appname`, that the DRPC selects in 1.5. Include **all
PVCs** of the VG (see [PVC selection rule](#pvc-selection-rule)). For example:

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: <pvc-name>
  namespace: <namespace>
  labels:
    appname: <app-name>
spec:
  accessModes:
  - ReadWriteOnce
  storageClassName: <storage-class-name>
  resources:
    requests:
      storage: <size>
```

Create the ACM Subscription of the workload, with the Placement, on the hub. It
deploys the workload with its PVCs to `<managed-cluster-1>`.

#### 1.5 Create the DRPC
On the hub cluster, complete the following:

1. **Hand the Placement over to Ramen.** Add the following annotation to the
   Placement, so that OCM no longer schedules it and Ramen decides where the
   workload runs. Ramen does not protect the workload while the Placement does
   not have this annotation.

```bash
oc annotate placement <placement-name> -n <namespace> \
  cluster.open-cluster-management.io/experimental-scheduling-disable=true
```

2. **Create the DRPC** in the same namespace as the Placement. It references the
   DRPolicy from 1.3 and the Placement from 1.4, sets `preferredCluster` to
   `<managed-cluster-1>`, and its `pvcSelector` matches the `appname` label on the
   PVCs. It must select every PVC of the VG.

```yaml
apiVersion: ramendr.openshift.io/v1alpha1
kind: DRPlacementControl
metadata:
  name: <drpc-name>
  namespace: <namespace>
spec:
  drPolicyRef:
    name: <drpolicy-name>
  placementRef:
    kind: Placement
    name: <placement-name>
  preferredCluster: <managed-cluster-1>
  pvcSelector:
    matchLabels:
      appname: <app-name>
```

#### 1.6 Verify DR protection
Check each of the following, in order. Checks marked **(optional)** run on the
storage system and need access to it. Skip them if you do not have that access.

**a) DRPolicy peer classes (hub)**

Check that `status.async.peerClasses` is populated with the cluster IDs,
`replicationID`, `storageClassName`, and `storageID`. This confirms that Ramen has
discovered and paired the StorageClasses and VolumeReplicationClasses of both
managed clusters.

```bash
oc get drpolicy <drpolicy-name> -o jsonpath='{.status.async.peerClasses}'
```

**b) DRPC status (hub)**

Check that the DRPC phase is `Deployed` and the progression is `Completed`.

```bash
oc get drpc <drpc-name> -n <namespace> -o wide
```

**c) VolumeReplicationGroup (managed clusters)**

Check that Ramen has created a VRG on both managed clusters, with state
**Primary** on `<managed-cluster-1>` and **Secondary** on `<managed-cluster-2>`.

```bash
oc get vrg -n <namespace>
```

**d) VolumeReplication (primary managed cluster)**

Check that the workload is running on `<managed-cluster-1>`, and that a
`VolumeReplication` exists for each protected PVC and is in the **Primary** state.

```bash
oc get pod,pvc,volumereplication -n <namespace>
```

**e) Replication policy on the storage VG (optional)**

On the primary storage system, check that the replication policy is assigned to
the VG that the PVCs belong to.

---

### Enable DR Protection for an Existing Workload
Use this procedure instead of Step 1 when the workload and its PVCs are already
running on `<managed-cluster-1>`. Ramen can protect the PVCs only when their
volumes are in the VG. The tasks below reuse parts of Step 1; each task names
the Step 1 section to follow.

Complete the following tasks in order.

| Task | Where | What |
|---|---|---|
| 1 | `<managed-cluster-1>` | Only if a `VolumeGroup` CR selects the PVCs: remove the CR from Kubernetes. The VG and its volumes stay on the storage system. |
| 2 | Storage systems | Set up replication and the replication policy, and put the volumes of the PVCs in the VG. |
| 3 | Each managed cluster | Create the Secret, StorageClass, and VolumeReplicationClass, and change the PVs to `Retain`. |
| 4 | Hub cluster | Create the DRClusters and the DRPolicy. |
| 5 | `<managed-cluster-1>` | Label the PVCs. |
| 6 | Hub cluster | Create the DRPC. |
| 7 | Hub and managed clusters | Verify that the workload is protected. |

#### Task 1: Remove the VolumeGroup CR from Kubernetes
Check whether a `VolumeGroup` CR selects any PVC of the workload. Such a PVC has
the `volumegroup.storage.ibm.io/pvc-protection` finalizer:

```bash
oc get pvc -n <namespace> -o custom-columns=NAME:.metadata.name,FINALIZERS:.metadata.finalizers
```

- **No PVC has this finalizer:** Skip Task 1 and continue with Task 2.
- **A PVC has this finalizer:** Complete Task 1. Ramen cannot protect PVCs that a
  `VolumeGroup` CR selects: the volume group operator keeps only the volumes of
  these PVCs in the VG of the CR, and its finalizer blocks their deletion during
  Failover and Relocate (see [1.1 Prepare the storage systems](#11-prepare-the-storage-systems)).

**Note:** Task 1 removes the `VolumeGroup` and `VolumeGroupContent` objects and
the finalizer from **Kubernetes only**. It does **not** remove the VG or its
volumes from the storage system, and it does not move any volume. The volumes
stay in the VG, and this VG becomes the VG that Ramen protects. The steps are
the same for a VG outside and inside a storage partition.

**Important:** Complete the steps in order. Do not delete the `VolumeGroup` CR
before step 2 of this task.

1. Get the following details of the `VolumeGroup` CR that selects the PVCs:
   its label selector, its `VolumeGroupContent`, and the name of its VG on the
   storage system. The VG name is the part of `volumeGroupHandle` after `;`:

```bash
oc get volumegroup -n <namespace>
oc get volumegroup <volume-group-cr-name> -n <namespace> -o jsonpath='{.spec.source.selector}{"\n"}'
oc get volumegroup <volume-group-cr-name> -n <namespace> -o jsonpath='{.spec.source.volumeGroupContentName}{"\n"}'
oc get volumegroupcontent <volume-group-content-name> -n <namespace> -o jsonpath='{.spec.source.volumeGroupHandle}{"\n"}'
```

2. Set the deletion policy of the `VolumeGroupContent` to `Retain`, so that the
   VG is kept on the storage system:

```bash
oc patch volumegroupcontent <volume-group-content-name> -n <namespace> --type merge \
  -p '{"spec":{"volumeGroupDeletionPolicy":"Retain"}}'
oc get volumegroupcontent <volume-group-content-name> -n <namespace> -o jsonpath='{.spec.volumeGroupDeletionPolicy}{"\n"}'
```

   The second command prints `Retain`.

3. Delete the `VolumeGroup` CR, and then its `VolumeGroupContent`:

```bash
oc delete volumegroup <volume-group-cr-name> -n <namespace>
oc delete volumegroupcontent <volume-group-content-name> -n <namespace>
```

   The PVCs are not deleted.

4. From each PVC of the workload, remove the following:
   - **The finalizer `volumegroup.storage.ibm.io/pvc-protection`.** Remove only
     this finalizer, and keep the other finalizers of the PVC. Once the
     `VolumeGroup` CR is deleted, no controller removes this finalizer.
   - **The label that the `VolumeGroup` CR used to select the PVCs.** This is
     the label in the selector that you got in step 1. For example, if the
     selector is `{"matchLabels":{"vg-name":"db"}}`, remove the `vg-name` label
     from each PVC. Otherwise, a new `VolumeGroup` CR with the same selector
     would select the PVCs again.

5. Check that no PVC has the finalizer, and that the VG on the storage system
   still contains the volumes of all the PVCs of the workload, and no other
   volumes (see [PVC selection rule](#pvc-selection-rule)):

```bash
oc get pvc -n <namespace> -o custom-columns=NAME:.metadata.name,STATUS:.status.phase,FINALIZERS:.metadata.finalizers
lsvdisk -filtervalue volume_group_name=<volume-group-name>
```

   The `spec.csi.volumeHandle` of each PV of the workload ends with
   `<volume-id>;<volume-uid>`. Match `<volume-id>` with `id`, or `<volume-uid>` with
   `vdisk_UID`.

In the following tasks, `<volume-group-name>` is this VG.

#### Task 2: Prepare the storage systems
Section [1.1 Prepare the storage systems](#11-prepare-the-storage-systems)
has three items: (1) set up replication between the storage systems, (2) create
the replication policy, and (3) create the VG.

- **If you completed Task 1:** Complete items 1 and 2 of 1.1 only. Do not create
  a VG (item 3) and do not add volumes: the VG from Task 1 already contains the
  volumes of the PVCs. Continue with Task 3.
- **If you skipped Task 1:** Complete items 1, 2, and 3 of 1.1. Then, on the
  storage system of `<managed-cluster-1>`, add the volume of each PVC to the VG.
  For a VG inside a storage partition, add them in that partition:

  1. Get the volume ID of the PVC. The PV `spec.csi.volumeHandle` ends with
     `<volume-id>;<volume-uid>`:

     ```bash
     oc get pv <pv-name> -o jsonpath='{.spec.csi.volumeHandle}{"\n"}'
     ```

  2. Add the volume to the VG:

     ```bash
     chvdisk -volumegroup <volume-group-name> <volume-id>
     ```

  Add all the volumes before you create the DRPC in Task 6, while the VG does
  not yet have a replication policy.

#### Task 3: Configure the managed clusters
Follow [1.2 Configure the managed clusters](#12-configure-the-managed-clusters),
with the following differences on `<managed-cluster-1>`:

- **StorageClass:** Delete the StorageClass that the PVCs use, and create it
  again with the **same name** and the same settings, adding the
  `volume_group: <volume-group-name>` parameter and the Ramen labels from 1.2.
  It must be re-created because the parameters of a StorageClass cannot be
  changed. The existing PVCs and PVs are not affected, and the PVCs keep
  referring to the StorageClass by name.

  The `volume_group` parameter is used **only when a new PVC is created** from
  this StorageClass: the CSI Driver creates the volume of the new PVC in the VG.
  It has no effect on the existing PVCs, whose volumes are already in the VG
  (Task 1 or Task 2). Give each new PVC the label from Task 5 too, so that the
  DRPC protects it (see [PVC selection rule](#pvc-selection-rule)).

- **PVs:** The existing PVs keep the reclaim policy that they were created with.
  If it is `Delete`, change it to `Retain` (see **Reclaim policy** in 1.2):

```bash
oc patch pv <pv-name> -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
```

#### Task 4: Create the DRClusters and the DRPolicy
Follow [1.3 Create the DRClusters and the DRPolicy](#13-create-the-drclusters-and-the-drpolicy).

#### Task 5: Label the PVCs
Add a common label to **all PVCs** of the VG (see
[PVC selection rule](#pvc-selection-rule)). The DRPC selects the PVCs by this
label:

```bash
oc label pvc <pvc-name> -n <namespace> appname=<app-name>
```

#### Task 6: Create the DRPC
Create the DRPC according to how the workload was deployed:

- **Deployed with an ACM Subscription:** Follow [1.5 Create the DRPC](#15-create-the-drpc). The DRPC
  references the existing Placement of the workload.
- **Deployed with an Argo CD ApplicationSet:** Create the DRPC for its Placement.
  See
  [GitOps Applications](https://github.com/RamenDR/ramen/blob/main/docs/usage.md#gitops-applications-recommended)
  in the Ramen documentation.
- **Deployed with `kubectl`, `oc`, Helm, an operator, or any other method without
  ACM or Argo CD:** Protect the workload as a discovered application. See
  [Discovered Applications](https://github.com/RamenDR/ramen/blob/main/docs/usage.md#discovered-applications)
  in the Ramen documentation.

In each case, set the DRPC `pvcSelector` to the label that you added to the PVCs
in Task 5 (for example, `appname: <app-name>`).

#### Task 7: Verify DR protection
Follow [1.6 Verify DR protection](#16-verify-dr-protection).

---

### Step 2: Failover or Relocate
Both operations are started on the **hub**, either from the ACM console or by
patching the DRPC with the CLI.

#### Before you start
On the hub cluster, check that the `Protected` condition of the DRPC is `True`:

```bash
oc get drpc <drpc-name> -n <namespace> -o jsonpath='{.status.conditions[?(@.type=="Protected")].status}{"\n"}{.status.conditions[?(@.type=="Protected")].message}{"\n"}'
```

`Protected` is `True` only when the VRG on the primary cluster reports all of the
following:

- The `VolumeReplication` of every PVC is Primary.
- The `VolumeReplication` of every PVC has `status.destinationVolumeID` set: the
  ID of its volume on the other storage system.
- Every PVC has a last sync time.
- The Kubernetes resources of the workload are stored in the S3 store.

If it is not `True`, its message shows which of these is still missing. Wait until
it is `True`, then start the Failover or Relocate.

#### Before you start (VG inside a partition)
For a VG **outside** a partition, the replication policy is created automatically on
the secondary storage system and assigned to the replicated VG.

For a VG **inside** a partition, this does not happen. The storage system creates
the replicated VG in the partition of the secondary storage system, but it does
**not** create the replication policy there and does **not** assign a policy to the
replicated VG. The VG cannot be promoted without a policy, so before you run a
Failover or Relocate to the secondary cluster, do the following in the partition on
the secondary storage system:

1. Create a replication policy with topology `async-dr`, with the name set in the
   VolumeReplicationClass `replication_policy` parameter, if it does not exist yet.
2. Assign the policy to the replicated VG.

If the policy exists but is not assigned, the CSI Driver also assigns it during
promote. If the policy does not exist, the promote fails and the
`VolumeReplication` reports an error that asks you to create the policy.

#### 2.1 Failover (unplanned)
Moves the workload from `<managed-cluster-1>` to `<managed-cluster-2>` when
`<managed-cluster-1>` is unavailable. First, the VG on `<managed-cluster-2>` is
**promoted**, which makes it the primary copy. When `<managed-cluster-1>` is reachable,
the workload there is cleaned up, and the VG on `<managed-cluster-1>` is **demoted**.

- **ACM console:** Go to **Applications**, open the actions menu of the
  application, and select **Failover application**. Select `<managed-cluster-2>`
  as the target cluster and start the failover.
- **Hub CLI:**

```bash
oc patch drpc <drpc-name> -n <namespace> --type merge \
  -p '{"spec":{"action":"Failover","failoverCluster":"<managed-cluster-2>"}}'
```

#### 2.2 Verify Failover
Check each of the following, in order.

**a) Promote on the new primary (`<managed-cluster-2>`)**

Check that the workload is running, and that the VRG and the `VolumeReplication`
for each protected PVC are in the **Primary** state.

```bash
oc get pod,pvc,vrg,volumereplication -n <namespace>
```

**b) Cleanup and demote on the old primary (`<managed-cluster-1>`)**

While this step runs, the DRPC progression on the hub shows `Cleaning Up`. When it
completes, check that the workload and its resources are removed, and that only
the VRG remains, in the **Secondary** state.

```bash
oc get pod,pvc,vrg,volumereplication -n <namespace>
```

If the storage systems could not reach each other during the Failover, the
progression stays at `Cleaning Up` until you restart replication from
`<managed-cluster-2>` to `<managed-cluster-1>`. See
[VG left independent after a Failover during a storage link outage](#a-vg-left-independent-after-a-failover-during-a-storage-link-outage).

If the worker nodes use NVMe with native multipath, this step may need manual
cleanup on the storage system and on the worker nodes. See
[Failover cleanup does not complete with NVMe native multipath](#c-failover-cleanup-does-not-complete-with-nvme-native-multipath).

**c) DRPC status (hub)**

Check that the DRPC phase is `FailedOver` and the progression is `Completed`.

```bash
oc get drpc <drpc-name> -n <namespace> -o wide
```

**d) VG replication mode on storage (optional)**

Check that the VG is now the **production** copy on the storage system of
`<managed-cluster-2>` and the **recovery** copy on the storage system of
`<managed-cluster-1>`.

#### 2.3 Relocate (planned)
Moves the workload back from `<managed-cluster-2>` to `<managed-cluster-1>`. First, the
workload on `<managed-cluster-2>` is cleaned up, and the VG there is **demoted**, which
waits until all its data is synced to the storage system of `<managed-cluster-1>`. Then
the VG on `<managed-cluster-1>` is **promoted**, which makes it the primary copy.

Relocate starts only when both managed clusters are reachable, the cleanup of the
previous Failover or Relocate of this workload (this DRPC) has completed, and the
VRG of this workload on the current primary cluster reports that its data is ready
and its Kubernetes resources are stored in the S3 store.

- **ACM console:** Go to **Applications**, open the actions menu of the
  application, and select **Relocate application**. Select `<managed-cluster-1>`
  as the target cluster and start the relocation.
- **Hub CLI:**

```bash
oc patch drpc <drpc-name> -n <namespace> --type merge \
  -p '{"spec":{"action":"Relocate","preferredCluster":"<managed-cluster-1>"}}'
```

#### 2.4 Verify Relocate
Check each of the following, in order.

**a) Cleanup and demote on the current primary (`<managed-cluster-2>`)**

Check that the workload and its resources are removed, and that only the VRG
remains, in the **Secondary** state.

```bash
oc get pod,pvc,vrg,volumereplication -n <namespace>
```

**b) Promote on the new primary (`<managed-cluster-1>`)**

Check that the workload is running, and that the VRG and the `VolumeReplication`
for each protected PVC are in the **Primary** state.

```bash
oc get pod,pvc,vrg,volumereplication -n <namespace>
```

**c) DRPC status (hub)**

Check that the DRPC phase is `Relocated` and the progression is `Completed`.

```bash
oc get drpc <drpc-name> -n <namespace> -o wide
```

**d) VG replication mode on storage (optional)**

Check that the VG is now the **production** copy on the storage system of
`<managed-cluster-1>` and the **recovery** copy on the storage system of
`<managed-cluster-2>`.

---

### Step 3: Disable DR Protection
To stop protecting the workload, delete its DRPC on the hub cluster. This removes
only the DR protection: the workload keeps running on its current cluster.

```bash
oc delete drpc <drpc-name> -n <namespace>
```

When the DRPC is deleted, Ramen deletes the VRG on both managed clusters, first
the Secondary and then the Primary, together with the `VolumeReplication` objects
of the workload. The CSI Driver then removes the replication policy from the VG on
the storage system of the current primary cluster, so the storage system stops
replicating the VG.

On the storage system of the current primary cluster, the VG and its volumes
remain, and the workload keeps using them. On the storage system of the other
cluster, the storage system deletes the replicated VG and its volumes.

**Important:** Do not remove the
`cluster.open-cluster-management.io/experimental-scheduling-disable` annotation
from the Placement. If OCM schedules the Placement again and selects another
cluster, it can delete the workload and its storage from the current cluster. For
more information, see
[Disable DR for a DR enabled application](https://github.com/RamenDR/ocm-ramen-samples/blob/main/README.md#disable-dr-for-a-dr-enabled-application)
in ocm-ramen-samples.

**Verify:**

1. On the hub cluster, check that the DRPC no longer exists:

```bash
oc get drpc -n <namespace>
```

2. On each managed cluster, check that no VRG or `VolumeReplication` remains, and
   on the current primary cluster, that the workload is still running:

```bash
oc get pod,pvc,vrg,volumereplication -n <namespace>
```

3. **(Optional)** On the storage system of the current primary cluster, check that
   the VG no longer has a replication policy. On the storage system of the other
   cluster, check that the replicated VG and its volumes no longer exist.

## Troubleshooting

### A. VG left independent after a Failover during a storage link outage
**When it occurs:**

1. Cluster A or its storage system goes down, and you fail over the workload to
   cluster B. The workload now runs on B.
2. The storage system of B cannot reach the storage system of A, so the VG on B
   cannot become the production copy. It becomes **independent** instead: the
   workload can use its data on B, but the data is not replicated to A.
3. When the storage system of A is back and connected again, its VG also becomes
   independent. Each storage system now has its own copy of the data, and nothing is
   replicated between them.

Replication does not restart on its own. The workload runs on B, so B has the
current data, and you must restart replication **from B to A**.

**What you see on the hub cluster:** The Failover does not complete. The DRPC
progression stays at `Cleaning Up`, and its `PeerReady` condition stays `False`.
This is expected: the VG on A cannot be demoted while it is independent. The
Failover completes after you restart replication from B to A. Until then, you cannot
relocate the workload back to A.

**Identify the state:** Check the replication mode of the VG in either of the
following ways:

- **a. On the storage system of B**, if you have access to it. This shows the current
  state. The VG is independent when `local_dr_replication_mode` is `independent`:

  ```bash
  lsvolumegroupreplication <volume-group-name>
  ```

- **b. On the hub cluster**, check the message of the `ReplicationHealthy`
  condition of the DRPC:

  ```bash
  oc get drpc <drpc-name> -n <namespace> -o jsonpath='{.status.conditions[?(@.type=="ReplicationHealthy")].message}{"\n"}'
  ```

  The VG is independent when the message shows `local mode is independent`:

  ```
  VolumeReplication for PVC <namespace>/<pvc-name>: PersistentVolumeClaim is not replicating: local mode is independent, DR link is <dr-link-status>, DR storage <system-name> is <status>
  ```

  Ramen copies this message from the `VolumeReplication` objects on cluster B, where
  it is refreshed every half `schedulingInterval` of the VolumeReplicationClass. So it
  can still show the state from before A came back.

**Restart replication from B to A:** You do this by making the VG on B the
production copy. The VG on A then becomes the recovery copy and receives the data
from B.

First, check that both of the following are true:

- The storage system of A is back and connected to the storage system of B.
- The workload no longer runs on cluster A.

**Attention:** Restarting replication from B to A replaces the data of the VG on A
with the data from B. Data that was written on A but never replicated to B is lost.

Then make the VG on B the production copy, in **one** of the following ways. Option a
is recommended. Use option b if you do not have access to the storage system of B.

- **a. On the storage system of B (recommended)**, run:

  ```bash
  chvolumegroupreplication -mode production <volume-group-name>
  ```

  No change is needed on the cluster.

- **b. On cluster B**, force-promote the VG by labeling **one** VR of the workload.
  The VR has the same name as its PVC, and its desired state must be `primary`.
  Since the CSI Driver acts on the **entire VG**, one VR is enough.

  ```bash
  oc label volumereplication <vr-name> -n <namespace> ramen.io/force-promote=true --overwrite
  ```

  **Label behavior:**

  - **On success:** The label is set back to `false`. This is expected.
  - **On failure:** The label stays `true`, the VR `status.message` shows the
    error, and the promote is retried. It is retried every 10 seconds while the
    storage system of A reports that its VG is not yet independent, that it is not
    ready, or an internal error. For other errors, such as the storage system of A
    being unreachable, the wait between retries grows up to about 16 minutes. To
    retry at once, set the label to `false` and back to `true`.
  - **On a VR that is not Primary:** The label is set back to `false` without a
    promote.

  Check that the label is `false`:

  ```bash
  oc get volumereplication <vr-name> -n <namespace> -o jsonpath='{.metadata.labels.ramen\.io/force-promote}{"\n"}'
  ```

**Verify:**

- **Replication:** On the storage systems, check that the VG is the production copy
  on B and the recovery copy on A. Without storage access, run the command in
  **Identify the state** (b): the message shows that the VolumeReplication
  resources are replicating. If you used option a, this can take up to half the
  `schedulingInterval`.
- **Failover:** On the hub cluster, check that the DRPC progression is `Completed`
  and `PEER READY` is `True`:

  ```bash
  oc get drpc <drpc-name> -n <namespace> -o wide
  ```

### B. Relocate does not complete
Relocate first demotes the VG on the current primary cluster, and only then
promotes it on the target cluster. The demote waits until all the data of the
VG is synced to the target storage system, and it is retried every 15 seconds
until then. While the demote waits, the Relocate does not complete.

The following issues can keep the demote waiting. To find which one applies,
check the message of a VR of the workload on the current primary cluster:

```bash
oc get volumereplication <vr-name> -n <namespace> -o jsonpath='{.status.message}{"\n"}'
```

| Message | Cause | Resolution |
|---|---|---|
| `final sync of volume group <volume-group-name> to DR storage cannot complete, replication mode is '<mode>' and DR link status is '<dr-link-status>'` | The VG is in the **independent** state, or the DR link status is not `running` or `running_missing_connectivity`. | Restore the DR link to `running`. If the VG is independent, make it the production copy. |
| `final sync of volume group <volume-group-name> waits, volumes are still mapped to hosts: <hosts>` | Volumes of the VG are still mapped to the listed hosts, so new writes are still possible. | 1. Check that the pods of the workload on the current primary cluster are deleted.<br>2. If they are deleted, check whether the VG contains a volume of a PVC that this DRPC does not protect and that another application uses. If it does, this is not supported (see [PVC selection rule](#pvc-selection-rule)).<br>The demote continues once no volume of the VG is mapped to a host. |

In each case, the Relocate continues on its own once the cause is resolved.

### C. Failover cleanup does not complete with NVMe native multipath
**When it occurs:** The worker nodes of the old primary cluster connect to the volumes
over NVMe with **native** NVMe multipath.

After a Failover, the VG on the old primary cluster becomes the recovery copy, so the worker
nodes can no longer access its volumes. To clean up the workload, these volumes must be
unmounted and detached from the worker nodes. This can hang because the volumes are not
accessible.

**What you see:**

- **On the old primary cluster:**
  - Pods of the workload may stay in the `Terminating` state, and one or more
    VolumeAttachments of the workload are not deleted.
  - The current state of the VRG stays `Unknown` and does not change to `Secondary`, and one
    or more `VolumeReplication` resources stay `Primary`.
- **On the hub cluster:** The DRPC progression stays at `Cleaning Up`.

**What to do:** Manual cleanup may be needed for the volume mappings on the storage system of
the old primary cluster, and for the volume mounts and devices on its worker nodes.

Once the pods and VolumeAttachments are removed, the Failover continues on its own: the VG on
the old primary cluster is demoted, the PVCs of the workload there are removed, and the VRG
becomes `Secondary`. The DRPC progression then changes to `Completed`.