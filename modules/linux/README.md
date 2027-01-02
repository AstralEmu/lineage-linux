# Linux extension module

The Linux application stack for a LineageOS 24 tree: the PcWayland compositor,
the PcTerminal container daemon (pc-containerd), the zstd it needs and the
container kernel fragment. This is the module the L12/L23 integration installs,
unchanged.

## What it adds to a tree

- `manifest.xml`: the local manifest of the pinned projects (PcWayland,
  PcTerminal, zstd and frameworks/base), copied to
  `.repo/local_manifests/linux.xml`. The tree keeps its own LineageOS Launcher3:
  the module no longer replaces it (L49).
- `patches/PcWayland`, `patches/PcTerminal`, `patches/zstd`: the patch sets
  applied to those projects at their pins. `0019-pcwayland-window-below-system-bars`
  (L71, window bars): a Linux window is laid out edge-to-edge, so the status bar and the taskbar
  were drawn over its header; the Activity now pads its content by the bars that are shown
  (`SystemBarInsets`), a hidden bar (a full screen game) leaves the whole panel, on both displays
  and in desktop mode. The real Android bars are never replaced or faked. Host test:
  `tests/l71-bars/test.sh`; not yet verified on a device. The PcTerminal set ends with
  `0018-pcterminal-termius-touch-gestures.patch`, the Termius touch gestures
  of the terminal view (L58); the earlier
  `0015-containerd-policy-moves-to-the-platform.patch` empties the
  system_ext declaration of the pc_containerd domain (the platform policy
  owns it now). `0021-containerd-delete-survives-its-leftover.patch` finishes the
  `.removing-<name>` tree an interrupted removal left behind before the next delete, and a delete of a
  name that is already out of the list still cleans (the console refused "delete alpine" for ever, L66);
  `0024-pcterminal-double-tap-slop.patch` counts a finger double tap by the double tap slop of the
  screen and the window from its previous lift, where the Termius gestures first reused the mouse's
  one cell counter (L68), and the keyboard ask of a finger waits for that window, so the taps of one
  double tap never land on the keyboard the first tap opened; 
  `0025-pcterminal-double-tap-window-scope.patch` hands that window to the `TerminalCanvas`
  composable whose pointer loop asks the keyboard for it: the value was read one composable
  above, out of the loop's scope (L59, the compile gate);
- `patches/frameworks`: every Linux app PcWayland publishes is a launcher entry
  of its own, label and icon included, for any launcher (L48): the entries come
  from the dynamic shortcuts the publisher sends in the
  `org.lineageos.pcwayland.category.LINUX_APP` category, the holder activities
  (`AppsActivity` and the `LinuxApps1..40` aliases) leave the list once an entry
  exists (`AppsActivity` has no screen of its own: no title bar, no list, no refresh button; opened by anything it
  refreshes the entries in the background and closes, `0015-pcwayland-apps-holder-without-screen.patch`), and an entry launches through its publisher shortcut. The patch set is
  an ordered chain: `0001` lists and launches the entries for
  `LauncherApps` calls, `0002` takes a plain, explicit start of an entry
  (any launcher, no `LauncherApps` call) over at the activity start service and
  launches the same publisher shortcut, the launcher staying the caller the
  shortcut service judges the access with. No launcher fork and no per-launcher
  code. `0003-pcwayland-self-decorated-windows.patch` honours the self-decorated
  Linux windows (L25): `DesktopModeCompatPolicy` reads the app property
  `org.lineageos.desktop.PROPERTY_SELF_DECORATED` (the root activity's manifest
  property, through `PackageManager.getProperty`, cached per component),
  `DefaultWindowDecoration` gives freeform self-decorated tasks
  `CaptionType.NO_CAPTION` with their resize edges kept (the client's title bar
  drives move, resize, maximize and minimize), and the legacy decor path
  (`DesktopModeWindowDecorViewModel.shouldCreateWindowDecor`, the branch the
  window-decoration-refactor flag is off on) gives such tasks no decoration at
  all. Tests: `tests/test_l25_self_decorated.py` (unit, no network) and
  `modules/linux/tests/l25/test.sh` (live pins).
Which entries publish is the rule of the publisher
  (0010-pcwayland-real-desktop-applications.patch, L59): real desktop applications
  publish, one entry per app with its real name and icon; a
  settings entry (the preferences editor of an app) and the non-canonical
  launcher of a program (its server) list nowhere, NoDisplay entries stay
  open-with handlers, every entry of a Flatpak install publishes, and
  PcWayland's own app list (the desktop mode's app view) follows the same rule
  as the published plan, so every launcher and the compositor name the same
  set. No package is named: the rule reads the Categories vocabulary and the
  canonical desktop id. The icon an entry shows follows the icon the service
  decoded (0004 and 0005-launcher-entry-icon-from-pixels.patch, L59): the
  launcher copy of a shortcut has no bitmap path, so the entry class carries a
  digest of the decoded pixels (the icon identity), the shared entry id parses
  it off so starts still reach the same shortcut. A re-publish of the same
  icon keeps the component (the home-screen placement stays), a changed icon
  renames it, so no launcher icon cache, which keys an entry by its component,
  keeps the first glyph it drew; an entry whose icon is not readable is not
  listed at all, never with a fallback. The first list after this patch renames
  every entry once (unstamped class to stamped class), so a shortcut the user
  already placed on a home screen is lost once.
  The icon itself reaches every launcher through a resource id (0006 and
  PcWayland 0012-pcwayland-icon-slots-overlay.patch, L59): a launcher loads the
  icon of an entry from the resource id of its activity info and never from a
  bitmap, so the entry names a slot resource of PcWayland
  (drawable/linux_app_icon_<n>, the slot rides the extras of the shortcut) and
  PcWayland fills each used slot with the app's own icon through a fabricated
  overlay on its own package, committed before the shortcut is published. The
  framework reads the slot by name; tests/l48/slots_cross.py keeps the key, the
  resource name and the slot count of both sides equal. Unproven on a device:
  that the overlay daemon reads the icon files from a package-installer
  session (apk_tmp_file, system/sepolicy/private/idmap.te) and that a
  fabricated overlay of an app on its own package is accepted.
- PcWayland speaks every Android locale (`0016-pcwayland-strings-every-locale.patch`, L70):
  the patch adds `res/values-<locale>/strings.xml` for each locale of
  `tests/l70/locales.txt` (the `values-<locale>` directories of
  `frameworks/base/core/res/res`) and `tests/l70/locales-lineage.txt` (the locales only
  LineageOS translates), so the launcher entry names, the open-with dialog, the
  uninstall flow and the not-responding dialog no longer fall back to English. The
  existing `pt` and `zh-rCN` files are kept; a regional variant repeats the text of its
  language (`pt-rBR` the `pt` file, English regions the source). Brand names would be
  `translatable="false"` in `values/`; the source has none. The accented and non-Latin
  characters are `\uXXXX` escapes. The translations are machine written, not reviewed by native
  speakers. `tests/l70/test.sh` fails on a missing locale, a missing or unknown key, a changed
  placeholder or an empty value (red on a mutated copy for each), and `aapt2 compile` runs on
  every resource directory when the host has one (this host has none: the CI job notes it
  and skips). A Soong build of the directories and a console in a non-English locale are not
  verified.
 `frameworks` sits at the lineage-24.0 commit the patch was written
  against; before the first publication the manifest entries stand, and the
  source has `product_modules: false` in the contract: its Soong modules are
  never read and the product fragment installs nothing from it.
- `platform-patches/`: the patches applied to the tree's `system/sepolicy` by
  `tools/platform_patches.py` (applied at integration, undone before every
  sync). The sets of the stack apply before any module tooling of the run and
  stack with each other: a set whose files carry a change that no applied set
  of the stack explains is refused. `0001-pc-containerd-enforcing-policy.patch` declares the runtime
  domain of pc-containerd in platform private policy and carries the six
  targeted neverallow lines of the enforcing policy (L18); raw block device
  access stays refused and every allow rule names its evidence in a comment.
  `0002-pc-containerd-flow-grants.patch` carries on that platform copy the
  three grants the flow series had added on the pin (the pty fd and the
  daemon fds the system app receives, and the read of the rendered
  container-profile options.conf). `0005-pc-containerd-console-start.patch`
  holds what the alpine start still asked for on ROM 2e88659: the DAC work in
  the user namespace, the rootfs hard links, the cgroup2 mount point and the
  container's own /dev.
  `0003-pc-containerd-start-denials.patch` carries the grants the enforcing
  boot of the runtime asked for with the alpine container (ROM 241e684): the
  chown walk's fsetid, the lchown setattr of the trees' symlinks, the
  container-root mounton (rootfs), the read of the Android packages list and
  the boot stat of the trees' device nodes.
  `0007-pc-containerd-shell-denials.patch` holds the open shell and the own home of ROM d961ef3: the
  TIOCSPTLCK and TIOCGPTPEER ioctls the pty master needs and the platform allowlist misses, the chroot
  fallback of the container start in its real namespaces and inside the user namespace, the mkdir of the
  own home on the person's storage, the search of the mount folder and the event-node gamepad probe (the
  EVIOCGBIT(EV_KEY, 96) ioctl granted, as the one value the headers compute,
  through allowxperm). For ROM 1798644116 it also grants the sudo pty (the lock of the pty slave and, on the
  same allowxperm line, TIOCGPTN and TCXONC), the rename of the trees' symlinks (apk), the join of the
  compositor's socket (connectto system_app), the fontconfig caches of the home (the atomic link and
  the 0x5413 probe), the 0x5413 ioctls of the trees' files and of the daemon's own pipes, and the
  unlink of the device nodes an interrupted delete left behind. ROM build 1798660868 (the
  console pass) adds the QML JIT of the graphical apps (the process execmem; the memfd
  execmod denial answers the generic tmpfs type of the JIT file and the pinned policy
  neverallows execute on an fs_type file, so it carries no grant), the walk of /dev/dri,
  the compositor's keymap memfd, the core_pattern read of the Qt crash handler, and the
  own labelled overflowuid and overflowgid proc files
  (genfs_contexts of the same patch) bwrap reads before unsharing. The console
  pass of ROM 1798667605 adds the map of the keymap memfd (the client mmaps
  it; that was the fatal error), the getattr ride of core_pattern, the
  setpcap of bwrap's user-namespace root, the proc_stat read and the storage
  mount of rootless podman over the home (its overlay driver creates the 0:0
  whiteout nodes of the overlaid trees and move_mount reparents the mounts),
  and labels the /dev/dri folder gpu_device in the private file contexts,
  with its file-contexts test-data line. The selinuxfs write and the nsfs
  getattr of the same pass stay ungranted (their record names no type; the
  next pass captures them), and bwrap's umount and loopback failures log no
  avc (not a policy matter). The second console pass of ROM 6c774a8
  (2026-12-31) grants the container shell's /proc/uptime read (podman info
  fails on it), the fresh proc superblock mount and the nsfs probe of bwrap (the nsfs
  type is declared and labelled by a genfscon of the same patch, so the
  inodes no longer fall to unlabeled), the busybox command symlinks of
  podman's alpine rootfs, the /dev/snd walk of the daemon's device list
  (HOST_DEVICES of PcTerminal src/mounts.c:43) and the TIOCGWINSZ probe of
  the pulse pid file on the container tmpfs (S40 to S48). The neverallow rule
  of L66 same day then withdrew the two carveouts the pass carried (the
  proc:dir mounton of private/domain.te and the sysfs line of
  private/coredomain.te): the fresh proc mounts over a folder the grants
  already cover and the gamepad probe asks the event node instead of
  capabilities/key, and the neverallow guard (neverallow_guard.py) keeps every
  other platform neverallow line the pin's own, the six documented exemptions
  of 0001 apart. The fourth console pass of ROM 8ff98df (2026-12-31 23:28,
  Enforcing) grants the setns handles of the open shell: open_namespaces
  (PcTerminal pin containerd/src/sysops_linux.c:518-633) opens
  /proc/<pid>/ns/<ns> O_RDONLY before every setns, the inodes now carry the
  nsfs type the genfscon of the second pass created, and the
  nine { read } records (audit 41-49, six inodes) answer with { open read }
  on the type: an open(O_RDONLY) needs the pair, the kernel checks read before
  open so the denied read is the record that appears, and 0001 already granted
  the same files { open read } while they fell to unlabeled
  (S51 in tests/l66, 50 checks now).
- `patches/PcWayland/0018-pcwayland-android-palette-to-toolkits.patch` (L73): Linux apps wear Android's theme.
  PcWayland sends the role colors of the running theme (`android:color/system_<role>_<light|dark>`, read by name, none
  written in the code) in `portal.settings`; pc-portal writes them as the GTK 3 and GTK 4/libadwaita `gtk.css` (a marked
  block, the person's own CSS stays), `~/.local/share/color-schemes/Android.colors` and the groups of `~/.config/kdeglobals`,
  only when the content changes, and serves the exact `primary` as the portal accent. Dark or light keeps following the
  portal's `color-scheme`. Shapes (pill buttons, 12 dp fields and cards, 28 dp dialogs) come with the GTK CSS; KDE/Qt Breeze
  has no radius setting, so KDE follows the colors only. Not done and open (needs a device): repainting apps already running
  (GTK 3 has no file watcher; KDE needs its config-change notification), the live repaint of a running Qt/KDE app.
  Qt and KDE apps read `kdeglobals` through the `kde` platform theme: PcTerminal patch 0030 sets `QT_QPA_PLATFORMTHEME=kde`
  and adds plasma-integration to the optional base packages (postmarketos, alpine, archlinux, cachyos) and to the image
  (`image/build-image.sh`); an existing container gets the package when the manager's base-packages action runs again.
- `overlay/BoardConfigExtra.mk`: the board block written to
  `vendor/extra/BoardConfigExtra.mk` (the system_ext sepolicy directory of the
  daemon and the container kernel fragment name).
- `overlay/kernel/container.config`: the kernel fragment copied into the kernel
  configs directory before the build.
- The policy `overlay/sepolicy/pc_wayland.te`: the system_ext grants the
  compositor's serving side and the catalog's direct icon reads need over the
  pc-containerd policy the pins ship (L13), installed with the module's
  SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS line.
- The product fragment `vendor/extra/linux/product.mk`, generated from the
  Android.bp files of the sources by `tools/integrate.py` (frameworks/base
  contributes none).

## One step in a workflow

```yaml
      - name: Add the linux extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: linux
          tree: ${{ github.workspace }}/lineage
```

Or from the command line, on a synced tree:

    python3 tools/use_linux_android.py --tree /path/to/lineage --stack . --module linux

`--module linux` is also the default when the input or option is omitted.

## Tests

The module carries its own tests under `tests/`: `tests/kernel/test.sh`
(kernel fragment and its merge), `tests/l6`, `tests/l7`, `tests/l8`,
`tests/l9`, `tests/l10`, `tests/l11`, `tests/l13`, `tests/l14`, `tests/l18`, `tests/l73`,
`tests/l35`, `tests/l40`, `tests/l48`, `tests/l53`, `tests/l67` (the sudo of the containers: the PAM module, the image checks and the real daemon built from the pin, started with the sockets the way init hands them over, as `ANDROID_SOCKET_<name>` with every non-alphanumeric character of the name as `_`), `tests/l65` (SELinux: the enforcing policy of pc-containerd, its six targeted
neverallow exemptions on the platform and the refusal regressions) and the container
definitions `tests/Containerfile.l*`. Run one from the repository root, for
example `bash modules/linux/tests/kernel/test.sh`; CI runs the same scripts. The
launch-chain suite also carries the SELinux test of the compositor grants,
`tests/l13/policy.sh`, and `tests/l13/shm.sh` for the shared memory of the graphical clients (L13): the
platform patch `0009-pc-containerd-client-shm-fds.patch` gives the pc-containerd domain a tmpfs type of its own
(`pc_containerd_tmpfs`, `tmpfs_domain`), so the memfd a Wayland client sends for its wl_shm pool no longer carries the
generic tmpfs type the compositor (system_app) was refused, and the compositor is granted that type only; the PcWayland
patch `0014-pcwayland-compositor-never-frozen.patch` makes the compositor app persistent, so the app freezer (which froze
it while a client waited in poll) never freezes it, with no notification.

Every priv-app of the module carries a `privapp-permissions` allowlist that names exactly the privileged permissions
(protectionLevel including `privileged`) its manifest requests: without an entry, `PermissionService.onSystemReady`
throws in system_server and the device loops in boot (PcWayland and `CHANGE_OVERLAY_PACKAGES`, console 156ea02). PcTerminal
ships its own file upstream; the PcWayland patch `0017-pcwayland-privapp-permissions.patch` adds
`etc/privapp-permissions-pcwayland.xml` (system_ext, the app's `required`). `tests/l71/test.sh` reads each pinned app with
the patch set applied and the protection levels of the pinned `frameworks/base` manifest, and proves each check bites.

The launcher entry icons (L59) reach their overlay through a second priv-app, PcWaylandIcons (PcWayland patch
`0019-pcwayland-icons-package.patch`, `icons/` of the pin, its own allowlist `etc/privapp-permissions-pcwaylandicons.xml`).
The compositor has the system uid, so it runs in the `system_app` domain, which may not read the
`apk_tmp_file` a package-installer session stages, and the first attempt died in system_server
(`avc: denied { read } ... apk_tmp_file`, then `DeadSystemException`, console 156ea02). PcWaylandIcons is platform-signed with a
uid of its own (no `sharedUserId`, domain `platform_app`), holds `CHANGE_OVERLAY_PACKAGES` (moved out of PcWayland and its
allowlist) and stages the images itself; the compositor only sends it the PNG bytes over a bound service behind a
signature permission (`IconTransfer`: one message per slot, at most 256 KiB each, PNG only). The split adds no SELinux
rule: `tests/l59/test.sh` refuses a patch 0019 that touches policy, `tests/l71/test.sh` keeps both allowlists exact, and
`tests/l59-compile-all/test.sh` compiles the package against the tree and runs `IconTransferTest`.
