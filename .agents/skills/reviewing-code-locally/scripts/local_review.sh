#!/usr/bin/env bash
set -euo pipefail
# The Make recipe supplies the package root when it executes this committed
# launcher. An external adopter can also invoke it from a published Core checkout.
package="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd -P)}"
package_git() {
    env -i PATH="$PATH" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
        git --no-replace-objects -C "$package" "$@"
}
edition="${2:-$(package_git rev-parse --verify HEAD)}"
if ! [[ "$edition" =~ ^([[:xdigit:]]{40}|[[:xdigit:]]{64})$ ]]; then
    echo "Select an immutable Core package revision" >&2
    exit 1
fi
runner=".agents/skills/reviewing-code-locally/scripts/indexed_review.py"
if [[ "$edition" == 047560893aa8ad85dc82754f50b500d7d1e8b78f ]]; then
    # This first Core adoption has no committed Codex runner. Its independently
    # reviewed bootstrap bytes are pinned here and must exist in the object store.
    source=38a39449e622fbfc5237e567a5b7b868822a27f5
else
    source="$edition:$runner"
fi
package_git cat-file blob "$source" | python3 -I -B - "$package" "$edition"
