obj-m := bitland-mifs-wmi.o

# CachyOS stable and LTS expose different generations of the WMI API.
# Inspect the target headers, including kernels which backport these APIs.
ccflags-y += $(shell grep -q 'wmidev_invoke_method' $(srctree)/include/linux/wmi.h && echo -DBITLAND_WMI_INVOKE)
ccflags-y += $(shell grep -q 'notify_new' $(srctree)/include/linux/wmi.h && echo -DBITLAND_WMI_NOTIFY_NEW)
ccflags-y += $(shell grep -q 'attrs_const' $(srctree)/include/linux/sysfs.h && echo -DBITLAND_SYSFS_CONST)
