#!/bin/sh

export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES

# Legacy HCP path only: ./build.sh -e publish_backend=hcp
if [ "${PUBLISH_BACKEND:-github}" = "hcp" ] || printf '%s\n' "$@" | grep -q "publish_backend=hcp"; then
  hcp auth login
fi

ansible-playbook ansible/site.yaml "$@"
