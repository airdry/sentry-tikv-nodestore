#!/usr/bin/env sh
# Prints the LIBDIR (where libpython lives) of the mise-managed interpreter that
# PyO3 links against. Templates render before mise activates tools, so the
# interpreter is resolved explicitly instead of relying on PATH.
#
# NOTE: never call `mise` from this script. Rendering the [env] template spawns
# mise itself, so a nested `mise which` recurses and burns ~1 min of CPU on
# every shell prompt. Resolve the install directory directly instead.
for py in "${MISE_DATA_DIR:-$HOME/.local/share/mise}"/installs/python/3.12*/bin/python3; do
    [ -x "$py" ] || continue
    exec "$py" -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))'
done
# Fallback: mise-managed python not installed yet (e.g. during `mise install`).
# Emit the system interpreter's LIBDIR so template rendering succeeds.
py="$(command -v python3 2>/dev/null)" && exec "$py" -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))'
echo "error: no python3 found" >&2
exit 1
