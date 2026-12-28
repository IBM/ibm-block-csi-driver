{{site.data.keyword.attribute-definition-list}}

# What's new in 1.15.0

IBM® block storage CSI driver 1.15.0 adds support for:
-- Extended support to RedHat OpenShift® 5.0
-- Extended support to Kubernetes 1.38
-- FIPS mode support
-- Flashsystem grid support
-- Support of NVMe over TCP hosts
-- Enhanced scalibility of CSI driver

**General availability date:** December 2026

## Miscellaneous resolved issues

For information about the resolved issues in version 1.15.0, see [1.15.0](changelog_1.15.0.md).


If you have any configuration changes that you want saved over upgrade, notice the following.{: attention}

For configuration persistency over upgrade, a config map procedure was added:
Prior to upgrading to IBM® block storage CSI driver 1.13.0 (or above) from releases before 1.13.0, please create a configmap with your existing changes. Please refer to [Configuring the host definer](../configuration/configuring_hostdefiner.md)
