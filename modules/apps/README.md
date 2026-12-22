# apps extension module

Preinstalls the apps you declare into a LineageOS/AOSP tree. The module has no
app of its own: every app, its source and its permissions come from the
`apps` input.

## Use it

Composite action, after `repo sync` and before the build. Obtainium and Shizuku
are two independent entries of this example: keep either one, or replace them.

```yaml
      - name: Preinstall apps
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: apps
          module_options: abi=auto
          tree: ${{ github.workspace }}/lineage
          apps: |
            [
              {
                "name": "Obtainium",
                "package": "dev.imranr.obtainium",
                "github": "ImranR98/Obtainium",
                "asset": "app-{abi}-release.apk",
                "license": "GPL-3.0",
                "permissions": ["android.permission.POST_NOTIFICATIONS"]
              },
              {
                "name": "moe.shizuku.privileged.api",
                "package": "moe.shizuku.privileged.api",
                "github": "thedjchi/Shizuku",
                "asset": "shizuku-{tag}.apk",
                "license": "Apache-2.0",
                "privileged": true,
                "privapp_permissions": ["android.permission.WRITE_SECURE_SETTINGS"]
              }
            ]
```

The reusable workflow `integrate.yml` takes the same `apps` input. From the
command line:

```sh
python3 tools/integrate.py apply /path/to/tree --module apps --apps "$(cat apps.json)"
python3 tools/integrate.py verify /path/to/tree --module apps
```

A re-run without `apps` keeps the declared list and resolves the latest
releases again. An app removed from the list is removed from the tree.

## Fields of an entry

| Field | Meaning |
| --- | --- |
| `name` | Soong module name and APK name, unique in your tree |
| `package` | Android package id, checked against the APK manifest |
| `license` | SPDX id. For GitHub it must equal what GitHub detects at the release tag (`NOASSERTION` when it detects none) |
| `github`, `asset` | Repository and asset name of its latest release; `{tag}`, `{abi}` and `*` allowed, exactly one match |
| `url`, `sha256`, `license_url`, `license_sha256` | Instead of `github`: a fixed download |
| `sha256` | With `github`, only needed when the release publishes no digest |
| `privileged` | Install into `priv-app` |
| `permissions` | Runtime permissions granted by default (the user can revoke them) |
| `privapp_permissions` | Privileged permissions allowed, needs `privileged` |

The `abi` option (`module_options: abi=arm64-v8a`) sets `{abi}`; the default
`auto` reads `TARGET_CPU_ABI` from the device board files and fails when they
do not set exactly one.

`GITHUB_TOKEN` is used for the GitHub API when set (the action passes the job
token).

## What it adds to a tree

`vendor/extra/apps/`: the APKs, their license texts, a notice with the source
address, `Android.bp` (upstream signature kept), permission XML files,
`product.mk` and `apps.lock.json` (versions and SHA-256, read by `verify`).

## Limits

- The module only installs and grants. It starts no service and configures no
  app: the Shizuku server is not started at boot, and no list is loaded into
  Obtainium.
- A permission grant to a privileged or powerful app is your decision; a
  default grant lets that app act with it without a prompt.
- No Soong build or device boot has been run with this module.
