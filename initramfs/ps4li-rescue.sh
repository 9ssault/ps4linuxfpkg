#!/bin/sh
# ps4li - rescue-shell helper for ps4-linux-installer.
#
# The app queues an unattended install (ps4li.conf) and the initramfs runs it
# without a prompt. When that job is missing, failed, or was never written, the
# console drops to a shell and the operator is left to find the device, the
# archive and the right install script by hand. This turns that into one word.
#
#   ps4li              detect everything, show it, install on confirmation
#   ps4li status       what is on this console, and what is missing
#   ps4li guide        the manual steps, with real device names filled in
#   ps4li install [-y] write the job next to the boot files and run it
#   ps4li wipe         same, but erases an existing Linux image

. /bin/functions/all.sh 2>/dev/null

FS=ext4
SIZE_GB=0
JOBDIR=''
DISTRO=''
MODE=''
IMAGE='/ps4hdd/app/linux.img'

say()  { einfo "ps4li: $*"; }
warn() { ewarn "ps4li: $*"; }
die()  { eerror "ps4li: $*"; exit 1; }

mount_ro() {
	mkdir -p /mnt/ps4li
	mount -o ro "$1" /mnt/ps4li 2>/dev/null
}

unmount_src() {
	umount /mnt/ps4li 2>/dev/null
}

# ------------------------------------------------------------------ detection

# The directory holding bzImage + initramfs.cpio.gz sits on the first partition
# of whichever disk the loader booted from, or on /data for internal installs.
find_jobdir() {
	for d in /dev/sd[a-z]; do
		[ -b "${d}1" ] || continue
		mount_ro "${d}1" || continue
		if [ -f /mnt/ps4li/bzImage ] && [ -f /mnt/ps4li/initramfs.cpio.gz ]; then
			JOBDIR="${d}1"
			return 0
		fi
		unmount_src
	done

	for d in /ps4hdd/data/linux/boot /ps4hdd/linux/boot \
	         /ps4hdd/data/linux /ps4hdd/linux; do
		if [ -f "${d}/bzImage" ]; then
			JOBDIR="${d}"
			return 0
		fi
	done

	return 1
}

# External installs keep the archive beside the boot files; internal ones put it
# on /data because /user/system is read-only while the console is running.
find_distro() {
	for d in /ps4hdd/data/linux/distro.tar.xz /ps4hdd/linux/distro.tar.xz; do
		[ -f "${d}" ] && DISTRO="${d}" && return 0
	done

	if [ -n "${JOBDIR}" ]; then
		case "${JOBDIR}" in
			/dev/*)
				mount_ro "${JOBDIR}" || return 1
				[ -f /mnt/ps4li/distro.tar.xz ] && DISTRO="/mnt/ps4li/distro.tar.xz"
				return 0
				;;
			*)
				[ -f "${JOBDIR}/distro.tar.xz" ] && DISTRO="${JOBDIR}/distro.tar.xz"
				return 0
				;;
		esac
	fi

	return 1
}

# Internal install when the loader handed us /ps4hdd, external when a second
# writable disk is present. The archive's location is the honest signal.
choose_mode() {
	case "${JOBDIR}" in
		/dev/*) MODE='ext' ;;
		*)      MODE='internal' ;;
	esac
}

# ------------------------------------------------------------------ commands

cmd_status() {
	find_jobdir || true
	[ -n "${JOBDIR}" ] || die "no bzImage + initramfs.cpio.gz found on any disk"

	say "boot files : ${JOBDIR}"
	find_distro || true

	if [ -n "${DISTRO}" ]; then
		say "distro     : ${DISTRO}"
	else
		warn "distro     : none found (bzImage and initramfs are there, the archive is not)"
	fi

	choose_mode
	say "mode       : ${MODE} (ext4${SIZE_GB:+ }, ${SIZE_GB} GB when set)"

	if [ -f "${IMAGE}" ]; then
		say "existing   : ${IMAGE} is present, so an install already exists"
		say "             'ps4li install' keeps it; 'ps4li wipe' formats it"
	else
		say "existing   : nothing at ${IMAGE}"
	fi

	[ -f "${JOBDIR}/ps4li.installed" ] && say "marker     : ps4li.installed present"
	[ -f "${JOBDIR}/ps4li.conf" ] && warn "stale job  : ${JOBDIR}/ps4li.conf will run on the next boot"
	[ -f "${JOBDIR}/bootargs.extra" ] && say "extra args : $(cat "${JOBDIR}/bootargs.extra")"
	return 0
}

cmd_guide() {
	find_jobdir || true
	find_distro || true
	choose_mode

	cat <<EOF

Manual install, for when you would rather not use the job file
-------------------------------------------------------------
boot files : ${JOBDIR:-<not found>}
archive    : ${DISTRO:-<not found>}
image      : ${IMAGE}

  mount -o remount,rw ${JOBDIR}
  ps4li install -y            # queue the job and run it now

If the job path is broken, the stock scripts still work:

  install-linux-ext.sh ${DISTRO:-/path/to/distro.tar.xz}
  install-linux-int.sh ${DISTRO:-/path/to/distro.tar.xz}

Neither form needs the app: everything above runs from this shell.
EOF
	return 0
}

cmd_install() {
	find_jobdir || true
	[ -n "${JOBDIR}" ] || die "no boot directory found"
	find_distro || true
	[ -n "${DISTRO}" ] || die "no distro.tar.xz found next to the boot files or on /data"
	choose_mode

	case "${JOBDIR}" in
		/dev/*) mount -o remount,rw "${JOBDIR}" ;;
	esac

	cat > "${JOBDIR}/ps4li.conf" <<EOF
mode=${MODE}
fs=${FS}
size_gb=${SIZE_GB}
job=$(cut -c1-8 /proc/sys/kernel/random/uuid 2>/dev/null | tr -d '-' || echo rescue01)
EOF

	[ -f "${JOBDIR}/ps4li.conf" ] || die "could not write ${JOBDIR}/ps4li.conf"

	# Force the unattended run by removing the done marker for this target.
	rm -f "${JOBDIR}/ps4li.installed"
	say "job queued in ${JOBDIR}/ps4li.conf"

	if [ "${1}" = "-y" ]; then
		sh /bin/ps4li-auto.sh
		return $?
	fi

	printf 'Install now? [Y/n] '
	read -r answer
	case "${answer}" in
		n|N|no|NO) say "queued only; it runs on the next boot" ;;
		*)         sh /bin/ps4li-auto.sh ;;
	esac
	return 0
}

main() {
	case "${1:-install}" in
		status)  cmd_status ;;
		guide)   cmd_guide ;;
		install) cmd_install "${2}" ;;
		wipe)    FS=ext4; IMAGE=/ps4hdd/app/linux.img; cmd_install "${2}" ;;
		*)       cat <<EOF
ps4li - install or repair Linux from the rescue shell

  ps4li              detect, show, and install (asks first)
  ps4li status       what is here and what is missing
  ps4li guide        the manual steps with real device names
  ps4li install -y   queue the job and run it with no prompt
  ps4li wipe -y      the same, formatting an existing image
EOF
		 ;;
	esac
}

main "$@"