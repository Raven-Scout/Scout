"""The options of the copy and extract programs the run gate judges (scout.kb.other_reads.COPY_PROGRAMS).

The long options are what this Mac's tools print in their --help and man pages (bsdtar, bsdcpio, openrsync, zip,
ditto, Homebrew's GNU coreutils), joined with GNU tar's, rsync's and cpio's from their manuals (review of #842); the
short options, and which options take a value, are from each implementation's man page. An option a program's call
uses that isn't listed here is one the gate can't read, and the call is judged as writing anywhere (fail closed).
A real option the gate should read is added here, with whether it takes a value and whether that value is a file the
program writes; a value-taking one is then in other_reads' value table too (tests/unit/test_copy_extract_write_gate.py
holds the two together).
"""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Known:
    """What one program kind accepts."""

    longs: frozenset[str]  # every long option, ``--name``
    long_values: frozenset[str]  # the long options that take a value
    shorts: str  # every short option letter
    short_values: str  # the letters that take a value in every implementation that has them
    unclear: str  # letters one implementation reads with a value and another without: fail closed
    written: frozenset[str]  # options whose value names a file the program writes

    def values(self) -> set[str]:
        """The options that take a value, as other_reads' value tables spell them."""
        return set(self.long_values) | {f"-{c}" for c in self.short_values}


KNOWN: dict[str, Known] = {
    "cp": Known(
        longs=frozenset({
            "--archive", "--attributes-only", "--backup", "--context", "--copy-contents", "--debug",
            "--dereference", "--force", "--help", "--interactive", "--keep-directory-symlink", "--link",
            "--no-clobber", "--no-dereference", "--no-preserve", "--no-target-directory", "--one-file-system",
            "--parents", "--preserve", "--recursive", "--reflink", "--remove-destination", "--sparse",
            "--strip-trailing-slashes", "--suffix", "--symbolic-link", "--target-directory", "--update",
            "--verbose", "--version"
        }),
        long_values=frozenset({
            "--no-preserve", "--sparse", "--suffix", "--target-directory"
        }),
        shorts="abdfHiLlnPpRrSstTuvxZcNX",
        short_values="t",
        unclear="S",  # GNU's -S SUFFIX; macOS cp -S (sparse) takes none
        written=frozenset(),
    ),
    "cpio": Known(
        longs=frozenset({
            "--absolute-filenames", "--append", "--binary", "--block-size", "--create", "--dereference",
            "--device-independent", "--directory", "--dot", "--extract", "--file", "--force-local", "--format",
            "--help", "--ignore-devno", "--insecure", "--io-size", "--link", "--list", "--lrzip", "--lz4", "--lzma",
            "--lzop", "--make-directories", "--message", "--no-absolute-filenames", "--no-preserve-owner",
            "--nonmatching", "--null", "--numeric-uid-gid", "--only-verify-crc", "--owner", "--pass-through",
            "--passphrase", "--pattern-file", "--preserve-modification-time", "--preserve-owner", "--pwb",
            "--quiet", "--rename", "--rename-batch-file", "--renumber-inodes", "--reproducible",
            "--reset-access-time", "--rsh-command", "--sparse", "--swap", "--swap-bytes", "--swap-halfwords",
            "--to-stdout", "--unconditional", "--usage", "--verbose", "--version", "--warning", "--xz", "--zstd"
        }),
        long_values=frozenset({
            "--block-size", "--directory", "--file", "--format", "--io-size", "--message", "--owner",
            "--passphrase", "--pattern-file", "--rename-batch-file", "--rsh-command", "--warning"
        }),
        shorts="0aABcCdDEfFHiIjJlLmMnoOprRsStuvVyzZ6",
        short_values="CDEFHIMOR",
        unclear="f",  # bsdcpio's -f PATTERN; GNU cpio's -f (--nonmatching) takes none
        written=frozenset(),
    ),
    "csplit": Known(
        longs=frozenset({
            "--digits", "--elide-empty-files", "--help", "--keep-files", "--prefix", "--quiet", "--silent",
            "--suffix-format", "--suppress-matched", "--version"
        }),
        long_values=frozenset({
            "--digits", "--prefix", "--suffix-format"
        }),
        shorts="bfknsz",
        short_values="bfn",
        unclear="",
        written=frozenset(),
    ),
    "ditto": Known(
        longs=frozenset({
            "--acl", "--arch", "--bom", "--clone", "--extattr", "--help", "--hfsCompression", "--keepBinaries",
            "--keepBinariesList", "--keepBinariesPattern", "--keepParent", "--lang", "--noacl", "--nocache",
            "--noclone", "--noextattr", "--nohfsCompression", "--nonAtomicCopies", "--nopersistRootless",
            "--nopreserveHFSCompression", "--noqtn", "--norsrc", "--option", "--outBom", "--password",
            "--persistRootless", "--preserveHFSCompression", "--qtn", "--rsrc", "--segmentLargeFiles",
            "--sequesterRsrc", "--zlibCompressionLevel"
        }),
        long_values=frozenset({
            "--arch", "--bom", "--keepBinariesList", "--keepBinariesPattern", "--lang", "--outBom",
            "--zlibCompressionLevel"
        }),
        shorts="hvVXcxzjk",
        short_values="",
        unclear="",
        written=frozenset({
            "--keepBinariesList", "--outBom"
        }),
    ),
    "install": Known(
        longs=frozenset({
            "--backup", "--compare", "--context", "--debug", "--directory", "--group", "--help", "--mode",
            "--no-target-directory", "--owner", "--preserve-context", "--preserve-timestamps", "--strip",
            "--strip-program", "--suffix", "--target-directory", "--verbose", "--version"
        }),
        long_values=frozenset({
            "--group", "--mode", "--owner", "--strip-program", "--suffix", "--target-directory"
        }),
        shorts="bBcCdDfgmopsStTUvZM",
        short_values="Bfgmot",
        unclear="ST",
        written=frozenset(),
    ),
    "pax": Known(
        longs=frozenset({

        }),
        long_values=frozenset({

        }),
        shorts="acdijklnOPrtuvwXzHLbfsxopBGTUE",
        short_values="bfsxopBGTUE",
        unclear="",
        written=frozenset(),
    ),
    "rsync": Known(
        longs=frozenset({
            "--8-bit-output", "--acls", "--address", "--append", "--append-verify", "--archive", "--atimes",
            "--backup", "--backup-dir", "--block-size", "--blocking-io", "--bwlimit", "--cache", "--cc",
            "--checksum", "--checksum-choice", "--checksum-seed", "--chmod", "--chown", "--compare-dest",
            "--compress", "--compress-choice", "--compress-level", "--config", "--contimeout", "--copy-as",
            "--copy-dest", "--copy-devices", "--copy-dirlinks", "--copy-links", "--copy-unsafe-links", "--crtimes",
            "--cvs-exclude", "--daemon", "--debug", "--del", "--delay-updates", "--delete", "--delete-after",
            "--delete-before", "--delete-delay", "--delete-during", "--delete-excluded", "--delete-missing-args",
            "--devices", "--dirs", "--dparam", "--dry-run", "--early-input", "--exclude", "--exclude-from",
            "--executability", "--existing", "--extended-attributes", "--fake-super", "--files-from", "--filter",
            "--force", "--from0", "--fsync", "--fuzzy", "--group", "--groupmap", "--hard-links", "--help",
            "--human-readable", "--iconv", "--ignore-errors", "--ignore-existing", "--ignore-missing-args",
            "--ignore-non-existing", "--ignore-times", "--include", "--include-from", "--info", "--inplace",
            "--ipv4", "--ipv6", "--itemize-changes", "--keep-dirlinks", "--link-dest", "--links", "--list-only",
            "--log-file", "--log-file-format", "--max-alloc", "--max-delete", "--max-size", "--min-size",
            "--mkpath", "--modify-window", "--munge-links", "--no-cache", "--no-detach", "--no-dirs",
            "--no-implied-dirs", "--no-motd", "--no-super", "--numeric-ids", "--old-args", "--old-d", "--old-dirs",
            "--omit-dir-times", "--omit-link-times", "--one-file-system", "--only-write-batch", "--open-noatime",
            "--out-format", "--outbuf", "--owner", "--partial", "--partial-dir", "--password-file", "--perms",
            "--port", "--preallocate", "--progress", "--protect-args", "--protocol", "--prune-empty-dirs",
            "--quiet", "--read-batch", "--recursive", "--relative", "--remote-option", "--remove-source-files",
            "--rsh", "--rsync-path", "--safe-links", "--secluded-args", "--size-only", "--skip-compress",
            "--sockopts", "--sparse", "--specials", "--stats", "--stderr", "--stop-after", "--stop-at", "--suffix",
            "--super", "--temp-dir", "--timeout", "--times", "--trust-sender", "--update", "--usermap", "--verbose",
            "--version", "--whole-file", "--write-batch", "--write-devices", "--xattrs", "--zc", "--zl"
        }),
        long_values=frozenset({
            "--address", "--backup-dir", "--block-size", "--bwlimit", "--cc", "--checksum-choice",
            "--checksum-seed", "--chmod", "--chown", "--compare-dest", "--compress-choice", "--compress-level",
            "--config", "--contimeout", "--copy-as", "--copy-dest", "--debug", "--dparam", "--early-input",
            "--exclude", "--exclude-from", "--files-from", "--filter", "--groupmap", "--iconv", "--include",
            "--include-from", "--info", "--link-dest", "--log-file", "--log-file-format", "--max-alloc",
            "--max-delete", "--max-size", "--min-size", "--modify-window", "--only-write-batch", "--out-format",
            "--outbuf", "--partial-dir", "--password-file", "--port", "--protocol", "--read-batch",
            "--remote-option", "--rsh", "--rsync-path", "--skip-compress", "--sockopts", "--stderr", "--stop-after",
            "--stop-at", "--suffix", "--temp-dir", "--timeout", "--usermap", "--write-batch", "--zc", "--zl"
        }),
        shorts="vqcarRbuldLkKHpEAXUNogDtOJSnWxCyzhPFiMTBef0468@smIV",
        short_values="efMTB@",
        unclear="",
        written=frozenset({
            "--log-file", "--only-write-batch", "--write-batch"
        }),
    ),
    "scp": Known(
        longs=frozenset({

        }),
        long_values=frozenset({

        }),
        shorts="346ABCOpqRrsTvcDFiJloPSX",
        short_values="cDFiJloPSX",
        unclear="",
        written=frozenset(),
    ),
    "split": Known(
        longs=frozenset({
            "--additional-suffix", "--bytes", "--elide-empty-files", "--filter", "--help", "--hex-suffixes",
            "--line-bytes", "--lines", "--number", "--numeric-suffixes", "--separator", "--suffix-length",
            "--unbuffered", "--verbose", "--version"
        }),
        long_values=frozenset({
            "--additional-suffix", "--bytes", "--filter", "--line-bytes", "--lines", "--number", "--separator",
            "--suffix-length"
        }),
        shorts="abCdelnptux",
        short_values="abClnpt",
        unclear="",
        written=frozenset(),
    ),
    "tar": Known(
        longs=frozenset({
            "--absolute-names", "--absolute-paths", "--acls", "--add-file", "--after-date", "--anchored",
            "--append", "--atime-preserve", "--auto-compress", "--backup", "--block-number", "--block-size",
            "--blocking-factor", "--bunzip2", "--bzip", "--bzip2", "--catenate", "--cd", "--check-device",
            "--check-links", "--checkpoint", "--checkpoint-action", "--chroot", "--clamp-mtime",
            "--clear-nochange-fflags", "--compare", "--compress", "--concatenate", "--confirmation", "--create",
            "--delay-directory-restore", "--delete", "--dereference", "--diff", "--directory", "--exclude",
            "--exclude-backups", "--exclude-caches", "--exclude-caches-all", "--exclude-caches-under",
            "--exclude-from", "--exclude-ignore", "--exclude-ignore-recursive", "--exclude-tag",
            "--exclude-tag-all", "--exclude-tag-under", "--exclude-vcs", "--exclude-vcs-ignores", "--extract",
            "--fast-read", "--fflags", "--file", "--files-from", "--force-local", "--format", "--full-time",
            "--get", "--gid", "--gname", "--group", "--group-map", "--gunzip", "--gzip", "--hard-dereference",
            "--help", "--hfsCompression", "--hole-detection", "--ignore-case", "--ignore-command-error",
            "--ignore-failed-read", "--ignore-zeros", "--include", "--incremental", "--index-file", "--info-script",
            "--insecure", "--interactive", "--keep-directory-symlink", "--keep-newer-files", "--keep-old-files",
            "--label", "--level", "--list", "--listed-incremental", "--lrzip", "--lz4", "--lzip", "--lzma",
            "--lzop", "--mac-metadata", "--mode", "--modification-time", "--mtime", "--multi-volume",
            "--new-volume-script", "--newer", "--newer-mtime", "--newer-mtime-than", "--newer-than", "--no-acls",
            "--no-anchored", "--no-auto-compress", "--no-check-device", "--no-delay-directory-restore",
            "--no-fflags", "--no-ignore-case", "--no-ignore-command-error", "--no-mac-metadata", "--no-null",
            "--no-overwrite-dir", "--no-quote-chars", "--no-read-sparse", "--no-recursion", "--no-safe-writes",
            "--no-same-owner", "--no-same-permissions", "--no-seek", "--no-selinux", "--no-unquote",
            "--no-verbatim-files-from", "--no-wildcards", "--no-wildcards-match-slash", "--no-xattrs", "--nodump",
            "--nopreserveHFSCompression", "--norecurse", "--null", "--numeric-owner", "--occurrence",
            "--old-archive", "--older", "--older-mtime", "--older-mtime-than", "--older-than", "--one-file-system",
            "--one-top-level", "--options", "--overwrite", "--overwrite-dir", "--owner", "--owner-map",
            "--passphrase", "--pax-option", "--portability", "--posix", "--preserve", "--preserve-order",
            "--preserve-permissions", "--quote-chars", "--quoting-style", "--read-full-blocks",
            "--read-full-records", "--read-sparse", "--record-size", "--recursion", "--recursive-unlink",
            "--remove-files", "--restrict", "--rmt-command", "--rsh-command", "--safe-writes", "--same-order",
            "--same-owner", "--same-permissions", "--seek", "--selinux", "--set-mtime-command",
            "--set-mtime-format", "--show-defaults", "--show-omitted-dirs", "--show-snapshot-field-ranges",
            "--show-stored-names", "--show-transformed-names", "--skip-old-files", "--sort", "--sparse",
            "--sparse-version", "--starting-file", "--strip-components", "--suffix", "--tape-length",
            "--test-label", "--to-command", "--to-stdout", "--totals", "--touch", "--transform", "--uid", "--uname",
            "--uncompress", "--ungzip", "--unlink", "--unlink-first", "--unquote", "--update", "--usage",
            "--use-compress-program", "--utc", "--verbatim-files-from", "--verbose", "--verify", "--version",
            "--volno-file", "--warning", "--wildcards", "--wildcards-match-slash", "--xattrs", "--xattrs-exclude",
            "--xattrs-include", "--xform", "--xz", "--zstd"
        }),
        long_values=frozenset({
            "--add-file", "--after-date", "--block-size", "--blocking-factor", "--cd", "--checkpoint-action",
            "--directory", "--exclude", "--exclude-from", "--exclude-ignore", "--exclude-ignore-recursive",
            "--exclude-tag", "--exclude-tag-all", "--exclude-tag-under", "--file", "--files-from", "--format",
            "--gid", "--gname", "--group", "--group-map", "--hole-detection", "--include", "--index-file",
            "--info-script", "--label", "--level", "--listed-incremental", "--mode", "--mtime",
            "--new-volume-script", "--newer", "--newer-mtime", "--newer-mtime-than", "--newer-than",
            "--no-quote-chars", "--older", "--older-mtime", "--older-mtime-than", "--older-than", "--options",
            "--owner", "--owner-map", "--passphrase", "--pax-option", "--quote-chars", "--quoting-style",
            "--record-size", "--rmt-command", "--rsh-command", "--set-mtime-command", "--set-mtime-format",
            "--sort", "--sparse-version", "--starting-file", "--strip-components", "--suffix", "--tape-length",
            "--to-command", "--transform", "--uid", "--uname", "--use-compress-program", "--volno-file",
            "--warning", "--xattrs-exclude", "--xattrs-include", "--xform"
        }),
        shorts="AabBcCdfFgGhHiIjJkKlLmMnNoOpPqrRsStTuUvVwWxXyzZ",
        short_values="bCfFgIKNTVX",
        unclear="HLsW",  # bsdtar's -W NAME=VALUE is --NAME=VALUE (other_reads reads it so); GNU's -W takes none
        written=frozenset({
            "--index-file", "--listed-incremental", "--volno-file", "-g"
        }),
    ),
    "zip": Known(
        longs=frozenset({
            "--DOS-names", "--Q-flag", "--VMS-dot-versions", "--VMS-portable", "--VMS-specific", "--VMS-versions",
            "--absolute-path", "--adjust-sfx", "--archive-clear", "--archive-comment", "--archive-set", "--ascii",
            "--before-date", "--binary", "--compression-method", "--copy", "--copy-entries", "--datafork",
            "--delete", "--dif", "--difference-archive", "--display-bytes", "--display-counts", "--display-dots",
            "--display-globaldots", "--display-usize", "--display-volume", "--dot-size", "--encrypt",
            "--entry-comments", "--exclude", "--fifo", "--filesync", "--fix", "--fixfix", "--freshen",
            "--from-crlf", "--from-date", "--grow", "--help", "--ignore-case", "--include", "--junk-paths",
            "--junk-sfx", "--latest-time", "--license", "--log-append", "--log-info", "--logfile-path",
            "--longnames", "--more-help", "--move", "--must-match", "--names-stdin", "--no-dir-entries",
            "--no-extra", "--no-image", "--no-wild", "--notes", "--out", "--output-file", "--password", "--paths",
            "--preserve-case", "--preserve-case-2", "--preserve-case-5", "--quiet", "--recurse-paths",
            "--recurse-patterns", "--regex", "--show-command", "--show-files", "--show-just-unicode",
            "--show-options", "--show-unicode", "--split-bell", "--split-pause", "--split-size", "--split-verbose",
            "--suffixes", "--symlinks", "--system-hidden", "--temp-path", "--test", "--to-crlf",
            "--unicode", "--unzip-command", "--update", "--use-privileges", "--verbose", "--volume-label",
            "--wild-stop-dirs"
        }),
        long_values=frozenset({
            "--before-date", "--compression-method", "--dot-size", "--exclude", "--from-date", "--include",
            "--logfile-path", "--out", "--output-file", "--password", "--split-size", "--suffixes", "--temp-path",
            "--unzip-command"
        }),
        shorts="",
        short_values="",
        unclear="",
        written=frozenset({
            "--logfile-path"
        }),
    ),
}  # fmt: skip


# rsync's --no-OPTION forms (upstream's options.c, and openrsync's --no-cache): only an option that others imply,
# or whose default varies, can be turned off, and none takes a value (review of #842, rounds 5 and 6).
_RSYNC_NO = (
    "8", "8-bit-output", "A", "D", "H", "J", "N", "O", "R", "S", "U", "W", "X", "acls", "append", "atimes",
    "blocking-io", "c", "cache", "checksum", "compress", "contimeout", "crtimes", "d", "detach", "devices", "dirs",
    "force", "fuzzy", "g", "group", "h", "hard-links", "human-readable", "i", "i-d", "i-r", "iconv",
    "implied-dirs", "inc-recursive", "inplace", "itemize-changes", "l", "links", "m", "mkpath", "motd",
    "msgs2stderr", "munge-links", "o", "omit-dir-times", "omit-link-times", "one-file-system", "open-noatime",
    "owner", "p", "partial", "perms", "progress", "protect-args", "prune-empty-dirs", "r", "recursive", "relative",
    "s", "secluded-args", "sparse", "specials", "super", "t", "timeout", "times", "v", "verbose", "whole-file",
    "write-devices", "x", "xattrs", "y", "z",
)  # fmt: skip
KNOWN["rsync"] = replace(KNOWN["rsync"], longs=KNOWN["rsync"].longs | {f"--no-{n}" for n in _RSYNC_NO})
