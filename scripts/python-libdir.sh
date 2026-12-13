#!/usr/bin/env sh
# Prints the LD_LIBRARY_PATH value that lets `cargo test` find the libpython
# PyO3 was linked against: the LIBDIR of the mise-managed interpreter comes
# first and the caller's existing entries are kept.
#
# NOTE: never call `mise` from this script. Rendering the [env] template spawns
# mise itself, so a nested `mise which` recurses and burns ~1 min of CPU on
# every shell prompt. Resolve the install directory directly instead.
#
# The Python version is read from mise.toml (a single `python = "x.y"` line, so
# awk is enough without a TOML parser) so the lookup follows the project's
# pinned interpreter. Among several installed patch releases the newest one
# wins, which is the one mise resolves to.
version="$(awk -F'"' '/^python = "/ { print $2 }' "$(dirname "$0")/../mise.toml")"
libdir=""
for py in "${MISE_DATA_DIR:-$HOME/.local/share/mise}"/installs/python/"$version"*/bin/python3; do
    [ -x "$py" ] || continue
    libdir="$("$py" -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
done

# No fallback to the system interpreter: its LIBDIR does not match the CPython
# PyO3 was built against, so it would only move the failure to link time. An
# empty value is harmless (mise is installing Python at that point).
[ -n "$libdir" ] || exit 0

# Idempotent: the shell hook re-renders this template on every prompt, so the
# LIBDIR must not be prepended twice.
current="${LD_LIBRARY_PATH:-}"
if [ -z "$current" ]; then
    echo "$libdir"
else
    case ":$current:" in
        *":$libdir:"*) echo "$current" ;;
        *) echo "$libdir:$current" ;;
    esac
fi
