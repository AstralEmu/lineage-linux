# apps extension module

A preconfigured Obtainium store for a LineageOS/AOSP tree. The module builds
in the store app itself and, when the caller asks for it, the Shizuku
integration. The store list comes from the caller: the HTTPS URLs of the
Obtainium export lists it follows, and the additional apps it must list.
Obtainium is always the store; with `shizuku: false` nothing of Shizuku is
shipped.

## Use it

Composite action, after `repo sync` and before the build. The `sources` are
Obtainium-style export lists (`{"apps": [ ... ]}`; the app ids become file
names, so they must be safe). The `apps` entries name the additional apps the
store tracks: Obtainium resolves and verifies their releases on the device,
nothing of them is redistributed here.

```yaml
      - name: Preconfigure the store
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: apps
          module_options: abi=auto
          tree: ${{ github.workspace }}/lineage
          apps: |
            {
              "sources": ["https://example.org/emulation-pack.json"],
              "apps": [
                {
                  "package": "com.nendo.argosy",
                  "name": "Argosy",
                  "github": "rommapp/argosy-launcher",
                  "category": "Frontend"
                }
              ],
              "shizuku": false
            }
```

```yaml
      - name: Turn the Shizuku integration on
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: apps
          module_options: abi=auto
          tree: ${{ github.workspace }}/lineage
          apps: |
            {"sources": [], "apps": [], "shizuku": true}
```

Obtainium and the privileged-ADB service are the module's builtins: the
module redistributes them itself, with their grants, license texts and
server libraries, so the caller never names them. The `apps` input is the
JSON object above (sources, additional apps, shizuku), parsed and checked
by `tools/apps_module.py`.

The reusable workflow `integrate.yml` takes the same `apps` input. From the
command line:

```sh
python3 tools/integrate.py apply /path/to/tree --module apps --apps "$(cat apps.json)"
python3 tools/integrate.py verify /path/to/tree --module apps
```

## What the module builds and ships

`vendor/extra/apps/`, generated from the declaration: the Obtainium APK, its
GPL-3.0 license, its source offer and its `POST_NOTIFICATIONS` default grant
(revocable), `obtainium-sources.list` (the URLs above), one `<package>.json`
per additional app (the layout of Obtainium's `app_data`, written the way
the ROM list-entry helper writes them), `Android.bp`, `product.mk` and
`apps.lock.json` (versions and SHA-256, read by `verify`).

`vendor/extra/apps/obtainium/`: the `obtainium-store` init service and its
`obtainium-parse` helper (the JSON reader; nothing of the list is merged
before a fetched document is validated), and `obtainium-prefs`, the helper
that merges the store defaults into Obtainium's private preferences (the
welcome screens are skipped, the list is grouped by category, checks daily;
what the app or the user set always wins).

`vendor/extra/apps/shizuku/`, only with `shizuku: true`: the server script
and its init service as the shell user, the API MIT licence text and a
notice. The Shizuku APK, its three extracted native libraries and the
`API_V23` default grant to Obtainium (revocable, that package only) are
generated beside them. The server APK installs on the system partition (/system/priv-app) beside the script that reads it there, and its privapp whitelist follows it to /system/etc/permissions: the server JVM is an app_process whose linker namespace searches /system/lib64, and a /product classloader cannot load the extracted libraries (ROM run 51902064519).

The `abi` option (`module_options: abi=arm64-v8a`) sets `{abi}`; the default
`auto` reads `TARGET_CPU_ABI` from the device board files and fails when they
do not set exactly one. `GITHUB_TOKEN` is used for the GitHub API when set
(the action passes the job token). A re-run without `apps` keeps the
declaration and re-resolves the latest releases; a declaration change without
shizuku removes everything shizuku had installed.

## The list on the device

`obtainium-store` starts at `boot_completed` + CE unlock and runs one cycle,
then one every day (the fetch tool is curl, else wget; neither is present:
the cycle is logged and retried). Every cycle merges the declared additional
apps, fetches every source URL (HTTPS only, 16 MiB cap, an optional
`SHA256 <hex> <url>` line pins the content, the JSON shape is validated by
`obtainium-parse` before anything is merged) and copies one `<id>.json` per
entry into Obtainium's list, which Obtainium reads at load (its external
`app_data` directory; `apps_provider_lifecycle.dart`, `getAppsDir`,
`loadApps`). What Obtainium itself proved on the reference ROM: the list is
the set of files Obtainium reads there, so a fetched list reaches it without
any dialog.

The merge keeps the user's work: an entry whose source or name differs from
what the service wrote is left alone, and a removed entry is never re-added
(a `removed` marker). A refused source merges nothing of itself.

## Security compromises, recorded

- The prefs helper writes Obtainium's private `app_data_file`: the platform
  neverallows reserve that type to app domains, so
  `sepolicy-neverallows.patch` declares the `obtainium_prefs` domain in
  platform private policy (a system_ext type cannot be named by the platform
  policy and a new public attribute fails the public-API freeze) and exempts
  it from the eight app-data neverallows. The exemptions are class-wide:
  another domain given both `mlstrustedsubject` and `app_data_file` allows
  would escape them too. The helper runs at Obtainium's own UID (no DAC
  override) and takes the data directory's SELinux context as the creation
  context, so no MLS category is broken. The exemptions keep exactly the rules
  the helper exercises; the standalone `app_data_file:dir getattr` of the
  first revision was a `create_dir_perms` duplicate (the macro already carries
  `getattr` through `r_dir_perms`) and is dropped (audit L61 2.2, L64).
- The store service fetches URLs the caller declares: an HTTPS-only,
  size-capped, shape-validated fetch runs in the `obtainium_applist` domain
  (the platform private policy the module ships), which carries the
  `netdomain` attribute and reads internal storage. A malicious or lying
  source can only inject list entries Obtainium then downloads and verifies
  itself; it cannot run code in the ROM. Pin the content (`SHA256`) when the
  source is not fully trusted, and never put credentials in a URL (a URL
  whose query names a credential is refused at declaration time, as is any
  `user:password@` form).
- With `shizuku: true`, Obtainium is granted `API_V23` by default: it runs
  shell commands through the server with no prompt, so an Obtainium breach
  becomes a shell breach at every boot. The grant is scoped to that package,
  stays revocable, and the server runs as `shell`, never root. The Settings
  tile and the launcher hiding of the reference ROM are not ported: the
  manager stays in the launcher.

## Not verified

- No Soong build, no ROM image and no device boot ran with this module: the
  Soong parse of the generated and shipped files, the installed paths, the
  service start, the SELinux policy compilation and the fetches on a device
  are all unverified. Host tests cover the declaration, the generated files,
  the neverallow patch against fixture excerpts of the upstream blocks and
  the merge rules of the service.
- The device fetch tool: the service uses `curl`, falls back to `wget`;
  whether one of them ships in the caller's image is the caller's build.
  Without either, the cycle is logged and retried.
- A repo sync that changes `system/sepolicy` must restore the patch first:
  `python3 tools/apps_module.py sepolicy-restore --tree <tree>`.
