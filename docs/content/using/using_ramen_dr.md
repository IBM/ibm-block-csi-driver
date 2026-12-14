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

- **Container Orchestration Platform:** Kubernetes **1.34 or above**, or OpenShift
  Container Platform (OCP) **4.19 or above**

- **IBM Block CSI Driver:** Version **1.15.0 or above**

- **IBM Storage Virtualize (SVC):** Version **9.2.0.0 or above**, which supports the
  `remote_volume_uid` field in `lsvdisk`


## Installation and Configuration

- **Ramen:** For installation, configuration, and usage instructions, refer to the
  [Ramen documentation](https://github.com/RamenDR/ramen/blob/main/README.md#getting-started).

- **IBM Block CSI Driver:** For installation, configuration, and usage instructions,
  refer to the
  [IBM Block CSI Driver 1.15.0 documentation](https://www.ibm.com/docs/en/stg-block-csi-driver/1.15.0).

## How Ramen Replication Works with IBM Block CSI Driver
The IBM Block CSI Driver supports Ramen **Regional DR (Async)** using Enhanced
Asynchronous Replication (EAR), which replicates at the **Volume Group (VG) level**.
Replication is supported for both VGs **inside a storage partition** and VGs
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
| **Replication policy** | Topology `2-site-async-dr`. Create it on the primary storage system; it is created automatically on the secondary. | Topology `async-dr`. Create it in the partition on **each** storage system, with the name set in the VolumeReplicationClass `replication_policy` parameter. On the secondary storage system, you must also assign it to the replicated VG yourself (see [Before you start (VG inside a partition)](#before-you-start-vg-inside-a-partition)). |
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
Complete the following in order. The steps assume that the PVCs do not exist
yet. If they already exist, read
[If the PVCs already exist](#if-the-pvcs-already-exist) before you start: it
lists three additional tasks and the steps where you complete them.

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
  compares the two values as text.
- **Reclaim policy:** `Retain` is the preferred StorageClass `reclaimPolicy`.
  `Delete` is also supported. During Failover and Relocate, Ramen removes the PVCs
  from the old primary cluster. With either policy, the volumes are **not** deleted
  from the storage system and stay part of the replicated VG:

  - **`Retain`:** The PVs stay on the old primary cluster in the `Released` state.
    Before you move the workload back to that cluster, delete these `Released` PVs.
    See [PV restore blocked when returning to a previous primary cluster](#b-pv-restore-blocked-when-returning-to-a-previous-primary-cluster).
  - **`Delete`:** The PVs are deleted from the old primary cluster. The CSI Driver
    skips the deletion of their volumes on the storage system.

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

#### If the PVCs already exist
Use this section if the PVCs that you want to protect already exist on
`<managed-cluster-1>`. Ramen can protect them only when their volumes are in the
VG. Follow steps 1.1 to 1.6, and complete the following three tasks at the steps
where they are marked:

**a) Add the volumes to the VG (in 1.1)**

After you create the VG in 1.1, add the volume of each PVC to it on the storage
system of `<managed-cluster-1>`. For a VG inside a storage partition, add them in
that partition. Do this before you create the DRPC in 1.5, while the VG does not
yet have a replication policy.

1. Get the volume ID of the PVC. The PV `spec.csi.volumeHandle` ends with
   `<volume-id>;<volume-uid>`:

```bash
oc get pv <pv-name> -o jsonpath='{.spec.csi.volumeHandle}{"\n"}'
```

2. Add the volume to the VG:

```bash
chvdisk -volumegroup <volume-group-name> <volume-id>
```

**b) Re-create the StorageClass of the PVCs (in 1.2)**

On `<managed-cluster-1>`, the PVCs use a StorageClass without the `volume_group`
parameter and without the Ramen labels. The labels of a StorageClass can be
changed, but its parameters cannot. To add the parameter, delete the StorageClass
and create it again with the **same name** and the same settings, adding:

- The `volume_group: <volume-group-name>` parameter.
- The `ramendr.openshift.io/storageid` and `ramendr.openshift.io/replicationid`
  labels (see **Ramen labels** in 1.2).

Deleting the StorageClass does not affect the PVCs and PVs that already exist, and
the PVCs keep referring to it by name.

The existing PVCs do not need the `volume_group` parameter to be protected,
because the CSI Driver finds the VG of each volume on the storage system. You add
it anyway so that any PVC that you create later from this StorageClass is created
in the VG. Give such a PVC the common label too, so that the DRPC protects it (see
[PVC selection rule](#pvc-selection-rule)).

**c) Label the PVCs (in 1.4)**

Your PVCs already exist, so you do not create them in 1.4. Add the common label to
**all PVCs** of the VG instead:

```bash
oc label pvc <pvc-name> -n <namespace> appname=<app-name>
```

---

### Step 2: Failover or Relocate
Both operations are started on the **hub**, either from the ACM console or by
patching the DRPC with the CLI.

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

If the policy exists but is not assigned, the CSI Driver assigns it during
promote. If the policy does not exist, the promote fails and the
`VolumeReplication` reports an error that asks you to create the policy.

#### 2.1 Failover (unplanned)
Moves the workload from `<managed-cluster-1>` to `<managed-cluster-2>` when
`<managed-cluster-1>` is unavailable. Ramen first **promotes** the VG on
`<managed-cluster-2>`, which makes it the primary copy. When `<managed-cluster-1>`
is reachable, Ramen cleans up the workload there and **demotes** the VG on
`<managed-cluster-1>`.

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

**c) DRPC status (hub)**

Check that the DRPC phase is `FailedOver` and the progression is `Completed`.

```bash
oc get drpc <drpc-name> -n <namespace> -o wide
```

**d) VG replication mode on storage (optional)**

Check that the VG is now **primary** on the storage system of `<managed-cluster-2>`
and **secondary** on the storage system of `<managed-cluster-1>`.

#### 2.3 Relocate (planned)
Moves the workload back from `<managed-cluster-2>` to `<managed-cluster-1>`. Ramen
first cleans up the workload and **demotes** the VG on `<managed-cluster-2>`, which
waits until all its data is synced to the storage system of `<managed-cluster-1>`.
Ramen then **promotes** the VG on `<managed-cluster-1>`, which makes it the primary
copy.

Relocate starts only when both managed clusters are reachable, the cleanup of the
previous Failover or Relocate has completed, and the VRG on the current primary
cluster reports that its data is protected.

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

**d) VG replication roles on storage (optional)**

Check that the VG is now **primary** on the storage system of `<managed-cluster-1>`
and **secondary** on the storage system of `<managed-cluster-2>`.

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
   the VG no longer has a replication policy.

## Troubleshooting

### A) Recovering from a Storage Link Outage

#### VG left independent after a Failover during a storage link outage
**When it occurs:** Cluster A or its storage system goes down, and you fail over
the workload to cluster B. Cluster B is now the primary in Ramen. However, while
the storage link is down, the VG on the storage system of B cannot become the
production copy: it stays in the **independent** state. When A and its storage
system come back, the VG is still independent, so replication from B to A does not
resume on its own.

**Identify the state:** On cluster B, check the `Replicating` condition of any VR
of the workload:

```bash
oc get volumereplication <vr-name> -n <namespace> -o jsonpath='{.status.conditions[?(@.type=="Replicating")].status}{"\n"}{.status.conditions[?(@.type=="Replicating")].message}{"\n"}'
```

The VG is independent when the status is `False` and the message shows
`local mode is independent`, for example:
`PersistentVolumeClaim is not replicating: local mode is independent, DR link is <dr-link-status>, DR storage <system-name> is <status>`

This condition is refreshed only once per `schedulingInterval` of the
VolumeReplicationClass, or once per hour if `schedulingInterval` is set in days.
If the interval is long, the condition may still show the state from before A came
back. In that case, check the replication mode of the VG directly on the storage
system of B before you continue.

**Recover:** On cluster B, force-promote the VG by labeling **one** VR of the
workload. The VR has the same name as its PVC, and its desired state must be
`primary`. Since the CSI Driver acts on the **entire VG**, one VR is enough.

```bash
oc label volumereplication <vr-name> -n <namespace> ramen.io/force-promote=true --overwrite
```

The force-promote makes the VG on B the production copy, and replication from B
to A resumes.

**Label behavior:**

- **On success:** The label is set back to `false`. This is expected.
- **On failure:** The label stays `true`, the error is shown in the
  `status.message` field of the VR, and the promote is retried. It is retried
  every 10 seconds while the VG on the storage system of A is not yet
  independent. For other errors, the wait between retries grows up to about 16
  minutes. To retry immediately, set the label to `false` and then back to `true`.
- **On a VR that is not Primary:** The label is set back to `false` without a
  promote.

**Verify:** The label is `false`, and about 15 seconds later the `Replicating`
condition is `True` and its message shows `local mode is production`. If you have
access to the storage systems, also check that the VG is the production copy on
the storage system of B and the recovery copy on the storage system of A.

```bash
oc get volumereplication <vr-name> -n <namespace> -o jsonpath='{.metadata.labels.ramen\.io/force-promote}{"\n"}'
```

**Note:** Newer Ramen versions also report the `Replicating` state on the hub, in
the `ReplicationHealthy` condition of the DRPC.

#### Relocate does not complete during a storage link outage
Before Relocate promotes the VG on the target cluster, it demotes the VG on the
current primary cluster. The demote completes only after all the data of the VG
is synced to the target storage system. This sync runs only when the VG is the
**production** copy and the DR link status is `running` or
`running_missing_connectivity`. In any other state, the demote is retried every
15 seconds, and the Relocate waits.

On the current primary cluster, the VR shows the reason:

```bash
oc get volumereplication <vr-name> -n <namespace> -o jsonpath='{.status.message}{"\n"}'
```

The message is similar to:
`final sync of volume group <volume-group-name> to DR storage cannot complete, replication mode is '<mode>' and DR link status is '<dr-link-status>'`

**Resolution:**

- **DR link down or suspended:** Restore the connectivity or resolve the storage
  error. The Relocate then continues on its own.
- **VG in the independent state:** Force-promote the VG on the current primary
  cluster, as described above. The Relocate then continues.
- **Current primary cluster or its storage system unavailable:** Use Failover
  instead of Relocate.

### B) PV restore blocked when returning to a previous primary cluster

#### When it occurs
The StorageClass uses `reclaimPolicy: Retain`. You run a Failover or Relocate from
cluster A to cluster B, and later move back to cluster A.

When the PVCs are removed from A during the Failover or Relocate to B, their PVs
are not deleted, because the StorageClass uses `reclaimPolicy: Retain`. Instead,
the PVs stay on A in the `Released` state.

When you later move back to A, the VRG on A becomes Primary and Ramen restores the
PVs from the backup. The restore fails because PVs with the same names already
exist on A.

#### Symptoms
- The Failover or Relocate does not complete.
- On cluster A, the `ClusterDataReady` condition of the VRG is `False`:

```bash
oc get vrg <vrg-name> -n <namespace> -o jsonpath='{.status.conditions[?(@.type=="ClusterDataReady")].message}{"\n"}'
```
  The message is similar to:
  `failed to restore all []v1.PersistentVolume. Total/Restored N/0`

#### Resolution
On cluster A, delete the `Released` PVs of the protected PVCs. Ramen retries the
restore automatically and recreates the PVs from the backup. Once the PVs are
deleted, check that `ClusterDataReady` becomes `True` and the Failover or Relocate
progresses.

**Note:** Delete only PVs in the `Released` state that belong to the protected
PVCs. Deleting a PV removes only the Kubernetes object. Because the reclaim policy
is `Retain`, the volume stays on the storage system.

**Prevention:** Before you move back to a cluster, delete the `Released` PVs of the
protected PVCs on that cluster.
