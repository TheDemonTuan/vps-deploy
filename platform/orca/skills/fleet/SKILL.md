---
name: fleet
description: Root on every vps-deploy node (n1 … n8) from this Orca server, as from the owner's workstation - ssh, sudo, scp, rsync and ansible. Use to check, fix, clean up or deploy anything on the nodes, the Hermes agents included.
---

# The fleet

- `ssh n4 'sudo …'`: n1 … n8, the full name (`n4-rdd-nj-x86-8c16g`) or the address all work. The user is
  `opc` with passwordless sudo; `ssh n6` is this server's own host. Host keys are pinned
  (`/etc/ssh/ssh_config.d/fleet-known-hosts`).
- Scripts: `ssh n6 'sudo bash -s' < script.sh`. Files: `scp`/`rsync` (`--rsync-path='sudo rsync'`).
- Ansible: in `~/work/coding/vps-deploy/ansible` (pull `main` first), `ansible-playbook site.yml --limit <node>
  --tags <role>` (`--check --diff` first). Follow that repo's `platform/README.md`: one node at a
  time, secrets only on the nodes, never in git.
- The Hermes agents: `ssh n6 'sudo docker exec -u hermes hermes hermes …'` (n6: the owner's `hermes`).
