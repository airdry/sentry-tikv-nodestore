#!/usr/bin/env sh
# Prints the PD endpoint of the single-node development cluster, whether or not
# it is currently running. Shared by up.sh and the mise `test-integration` task.
: "${TIKV_DEV_HOST_IP:=$(hostname -I | awk '{print $1}')}"
echo "${TIKV_DEV_HOST_IP}:2379"
