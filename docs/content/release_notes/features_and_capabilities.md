
| Feature                              | CSI driver version | Description                                                                                      |
|--------------------------------------|---------------------|--------------------------------------------------------------------------------------------------|
| Dynamic storage provisioning         | 1.0.0              | Automates the creation and attachment of storage volumes in Kubernetes                          |
| iSCSI and FC support                 | 1.0.0              | Enables compatibility with iSCSI and Fibre Channel (FC) protocols                               |
| ReadWriteOnce (RWO) access mode      | 1.0.0              | Allows a single pod to read/write to a volume at a time                                         |
| DS8k, OCP, and zLinux support        | 1.1.0              | Adds support for DS8k, Red Hat OpenShift Container Platform (OCP), and IBM zLinux environments |
| Community operator support           | 1.2.0              | Simplifies deployment and management through a community-driven operator                        |
| Snapshots (Legacy)                   | 1.2.0              | Provides point-in-time copies of data for backup and restore                                    |
| Power support                        | 1.2.0              | Ensures compatibility with IBM Power systems                                                    |
| Topology awareness                   | 1.7.0              | Enhances storage management by understanding the topology of connected systems                  |
| Replication support                  | 1.7.0              | Enables data replication across storage systems for disaster recovery                           |
| NVMe+FC support                      | 1.8.0              | Automatically defines hosts for NVMe over FC environments                                       |
| HyperSwap                             | 1.8.0              | Enables high availability with synchronous replication and automatic failover                   |
| IO group support                     | 1.9.0              | Adds support for IO groups, improving host and volume management                                |
| SVC Enhanced Stretch Cluster         | 1.9.0              | Enhances stretch cluster capabilities for SVC                                                   |
| Volume groups                         | 1.10.0             | Groups multiple volumes for simplified management                                               |
| Volume metrics support                | 1.10.0             | Provides metrics for monitoring and analyzing storage volumes                                    |
| Dynamic host definition – Host Definer| 1.10.0             | Automates host definitions across multiple protocols (e.g., iSCSI, FC, NVMe)                   |
| Snapshots                             | 1.10.0             | An improved snapshots feature with enhanced capabilities                                        |
| PBR (Policy-based replication)        | 1.11.0             | Automates replication based on user-defined policies                                            |
| Detached (air-gap) official support   | 1.12.0             | Enables deployments in air-gapped environments without internet access                          |
| Portset host definer setting          | 1.12.0             | Allows fine-grained control of host definitions using portsets                                  |
| ReadWriteMany (RWX) access mode       | 1.12.0             | Allows multiple pods to read/write to the same volume simultaneously                            |
| Call Home                              | 1.12.2             | Sends diagnostic data to IBM for proactive support and issue resolution                         |
| PBHA (Policy-based High Availability) over host FC connectivity | 1.13.0             | Extends replication policies to automate high availability                                      |
| PBHA (Policy-based High Availability) over host iSCSI connectivity | 1.13.1| Extends replication policies to automate high availability|
| NVMe+TCP support                      | 1.15.0              | Support NVMe over TCP host connectivity, including automated defintion |
|FIPS mode OCP support                  | 1.15.0              | CSI supported on FIPS enabled OCP clusters |
|FlashSystem Grid support               | 1.15.0              | Support for FlashSystem Grid topology |