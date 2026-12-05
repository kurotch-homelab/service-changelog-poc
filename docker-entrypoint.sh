#!/bin/sh
set -eu
umask 077

# Help and deterministic fixture previews work fully offline.
install_cli=true
for arg do
    case "$arg" in --fixture|--help|-h) install_cli=false ;; esac
done
if "$install_cli" && ! command -v claude >/dev/null; then
    runtime=$(mktemp -d)
    # Install directly from Anthropic for the current user, without delivery credentials.
    env -i PATH="$PATH" HOME="$runtime" npm install --prefix "$runtime" \
        --no-audit --no-fund --loglevel=error @anthropic-ai/claude-code@2.1.337 >&2
    PATH="$runtime/node_modules/.bin:$PATH"
    export PATH
fi
if [ "$#" -eq 1 ] && [ "$1" = --claude-version ]; then
    exec env -i PATH="$PATH" HOME="${runtime:-$HOME}" claude --version
fi
exec python3 /app/monitor.py --state /data/monitor.sqlite "$@"
