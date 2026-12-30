# Container profile module

The profile choice of the Linux containers: **confined by default**, privileged
as a build option. The owner asked for the choice (ticket L39, for a ROM that
integrates Kali NetHunter Pro's kind of tooling): a privileged container keeps
the container daemon's user namespace, so it runs as real root with the host
capabilities, while the confined default stays exactly what the stack already
did - a container whose ids are id-mapped through a user namespace and whose
processes run as the container's account.

Nothing here relaxes the platform SELinux policy (that is L18's work, under the
owner's decision): a privileged container is a runtime configuration of
pc-containerd, and the daemon runs in its own dedicated domain (pc_containerd,
today permissive). The privileged profile widens what the containers can do
inside the runtime, not what the platform policy allows.

One step in a caller's workflow:

```yaml
      - name: Add the container-profile extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: container-profile
          tree: ${{ github.workspace }}/lineage
          module_options: 'container_profile=privileged'
```

Or from the command line:

```sh
python3 tools/integrate.py apply /path/to/tree --module container-profile \
    --option container_profile=privileged
```

## What it adds to a tree

- `overlay/product.mk`: copies the rendered `options.conf` into the image at
  `/system_ext/etc/container-profile/options.conf`. That is the whole wiring.
- the declaration of the option, in the contract:

      container_profile: confined (the default) or privileged

  The ROM build passes it through the module_options input of the linux-android
  action; the value the caller gives wins over the rendered default like every
  module option.

## How pc-containerd applies it

The daemon reads the conf at `/system_ext/etc/container-profile/options.conf`
(whenever it starts a container or execs inside one), looks for the
`container_profile` key and runs its containers accordingly:

- `privileged`: the container start does not unshare a user namespace and writes
  no id map, so the container keeps the daemon's identity and capabilities, and
  every process inside (init and execs) runs as real root.
  A `setgroups` error of the privileged exec is fatal: the exec aborts
  (`fail_exit`) instead of running a root process whose identity work did not
  finish (audit L61 2.1, L64).
- anything else, or no conf at all: the confined profile, unchanged behaviour.

The conf is a plain file of `/system_ext` (the platform labels it `system_file`),
so the daemon needs one targeted read rule on its dedicated domain (the
PcTerminal patch `0009-containerd-profile-policy.patch`). No property, no
property contexts, no new SELinux label.

## Tests

`tests/test.sh`: the contract declaration, the product fragment make-runs in a
host make (one copy line, the path the daemon reads, no other wiring), and the
privileged kernel probe (only meaningful as root: run the suite once with sudo
to exercise the real unshare the profile relies on). The daemon's profile
behaviour is covered by PcTerminal's suite through the l6 harness
(test_profile.c), and the SELinux side by pc-hid's policy probe compile.
