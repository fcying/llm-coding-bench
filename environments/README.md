# QEMU guest image and protocol

This is an experimental isolation mechanism, **not an independently verified security boundary**. QEMU and its guest kernel can have vulnerabilities; use a dedicated, unprivileged controller account, external host resource controls, and an appropriately isolated machine. Never use it to protect high-value host secrets. The controller must independently trust both QEMU and the guest image. A SHA-256 digest supplied alongside an arbitrary image does not establish trust. Provision and approve the image and digest separately from candidate input. No image or digest is distributed by this project.

The controller requires `qemu-system-x86_64` and `qemu-img`, copies and hashes a raw image (maximum 4 GiB), and uses a new qcow2 overlay for every case. QEMU uses TCG, bounded memory and vCPUs, no network device, no host filesystem sharing, and a bounded overlay file. The host kills the VM process group on completion or deadline. The image must contain no secrets and must not be writable by the candidate. Each guest receives one input only; expected outputs and other cases are never sent. The guest runs candidate processes as an unprivileged dedicated account; the root-owned protocol agent owns the serial port. The service cgroup limits task count; process rlimits, guest disk capacity, console limits, and the host deadline are additional bounds. These measures do not prove resistance to hostile guest-kernel or hypervisor escapes.

## Provisioning a pinned image

The following recipe targets a trusted Debian amd64 Linux build host with `debootstrap`, `debian-archive-keyring`, `dosfstools`, `e2fsprogs`, `util-linux`, `mount`, `grub-pc-bin`, and root privileges. Run it in a disposable build environment, not on a machine holding secrets. It installs a bootable raw image from Debian's dated archive; use an authenticated Debian archive keyring and record its version, the archive date, package versions (`dpkg-query -W` in the image), host tool versions, and resulting SHA-256 in your own trusted deployment metadata. Snapshots make the package inputs repeatable; filesystem timestamps and generated identifiers mean the raw bytes are not guaranteed reproducible across builds. Review and approve the exact resulting bytes and runner before pinning. No network access is provided when the resulting image runs.

From the repository root, with a dedicated empty build directory and no valuable loop devices in use:

```sh
set -eu
BUILD=$(mktemp -d)
IMG="$BUILD/guest.raw"
ROOT="$BUILD/root"
mkdir "$ROOT"
truncate -s 2G "$IMG"
printf 'label: dos\nunit: sectors\n\nstart=2048, type=83, bootable\n' | sfdisk "$IMG"
LOOP=$(losetup --find --show --partscan "$IMG")
mkfs.ext4 -F -L benchroot "${LOOP}p1"
mount "${LOOP}p1" "$ROOT"
SNAPSHOT=https://snapshot.debian.org/archive/debian/20250101T000000Z
# Trust the host's Debian archive keyring; do not disable signature verification.
debootstrap --arch=amd64 --variant=minbase bookworm "$ROOT" "$SNAPSHOT"
printf 'Acquire::Check-Valid-Until "false";\n' > "$ROOT/etc/apt/apt.conf.d/99snapshot"
printf 'deb %s bookworm main\n' "$SNAPSHOT" > "$ROOT/etc/apt/sources.list"
mount --bind /dev "$ROOT/dev"
mount -t proc proc "$ROOT/proc"
mount -t sysfs sys "$ROOT/sys"
chroot "$ROOT" apt-get update
DEBIAN_FRONTEND=noninteractive chroot "$ROOT" apt-get install -y --no-install-recommends linux-image-amd64 grub-pc python3 gcc g++ libc6-dev golang-go bash nodejs node-typescript systemd-sysv ca-certificates
chroot "$ROOT" useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin benchcandidate
install -m 0700 environments/guest_runner.py "$ROOT/usr/local/sbin/bench-guest"
printf 'LABEL=benchroot / ext4 defaults 0 1\n' > "$ROOT/etc/fstab"
printf 'GRUB_TIMEOUT=0\nGRUB_CMDLINE_LINUX_DEFAULT="quiet loglevel=0 console=tty0"\n' > "$ROOT/etc/default/grub"
cat > "$ROOT/etc/systemd/system/bench-guest.service" <<'UNIT'
[Unit]
Description=Single-request benchmark guest agent
After=local-fs.target
[Service]
Type=simple
ExecStartPre=/bin/chmod 0600 /dev/ttyS0
ExecStart=/usr/local/sbin/bench-guest
StandardInput=null
StandardOutput=null
StandardError=journal
TasksMax=64
KillMode=control-group
NoNewPrivileges=yes
[Install]
WantedBy=multi-user.target
UNIT
chroot "$ROOT" systemctl enable bench-guest.service
chroot "$ROOT" systemctl mask serial-getty@ttyS0.service
chroot "$ROOT" grub-install --target=i386-pc "$LOOP"
chroot "$ROOT" update-grub
chroot "$ROOT" dpkg-query -W > "$BUILD/packages.txt"
umount "$ROOT/sys" "$ROOT/proc" "$ROOT/dev" "$ROOT"
losetup -d "$LOOP"
sha256sum "$IMG"
printf 'Image: %s\nPackage inventory: %s\n' "$IMG" "$BUILD/packages.txt"
```

Ensure the build network's DNS and package mirrors are trustworthy even though package signatures are checked. Review the service, installed packages, kernel configuration, file permissions, accounts, and image before deployment; never install SSH keys, credentials, host mounts, or candidate-provided software into this image. The service must remain root, `/dev/ttyS0` must remain root-only, `benchcandidate` must be the only account running candidate code, and the agent service must remain in its own systemd cgroup. Boot-test and audit your approved image in an isolated test environment before use; the project does not ship a prevalidated build. Go compilation uses `GOPROXY=off`, `GOTOOLCHAIN=local`, and `GO111MODULE=off`; no external modules are fetched.

## Protocol version 1

The guest opens `/dev/ttyS0` root-only, configures raw mode, and emits `LCB_READY_1\n`. The controller sends one UTF-8 JSON object followed by a newline, at most 1 MiB including the newline: `{"version":1,"language":"python","source":"...","input":"...","timeout":10,"compile_timeout":60}`. `timeout` and `compile_timeout` are separate integer deadlines in seconds; the controller's separate deadline includes boot and both operations. Only one request is handled per boot. The guest replies with `LCB_RESULT_1 ` followed by a single JSON object and newline. Its keys are `version`, `status`, `stdout`, `stderr`, `compile_stdout`, and `compile_stderr`. Status is `ok`, `compile_error`, `runtime_error`, `timeout`, `output_limit`, or `sandbox_error`; output is UTF-8 with invalid bytes replaced. Each output stream is limited to 16 KiB before encoding. No expected answer or score is sent to the guest. Protocol failures are sandbox errors, never passing grades.

The only accepted fixed commands are: Python `/usr/bin/python3 -I main.py`; Bash `/bin/bash --noprofile --norc main.sh`; C `gcc -std=c11 -O2 main.c -o program`; C++ `g++ -std=c++17 -O2 main.cpp -o program`; Go `go build -o program main.go`; TypeScript `tsc --strict --target ES2020 --module commonjs --outDir . main.ts`, followed by `node main.js`. C, C++ and Go programs run as `./program`. Before C compilation, the guest compiles and links a fixed C program using the standard headers. Before TypeScript compilation, it compiles and runs a fixed probe with the same compiler options. A failed preflight, including a missing TypeScript compiler or Node runtime, is an infrastructure error, not a candidate failure. The candidate cannot choose commands, environment variables, working directory, or privileges via the protocol. Compile and execution stdout/stderr are collected through pipes; candidates are never attached to the serial console.
