#!/usr/bin/env bash
#
# Launch Claude Code with the project's environment loaded from `.env`.
#
# Why this wrapper exists
# -----------------------
# `.mcp.json` authenticates the JobDataLake MCP server with the
# `${JOBDATALAKE_API_KEY}` reference.  Claude Code expands that reference
# from the environment *it* was started with - it does not read `.env` on
# its own, and the `env` block in `.claude/settings.json` only accepts
# literal values (which would mean writing the key into a tracked file).
#
# This wrapper loads `.env` into the environment and then execs Claude Code,
# so `.env` remains the single source of truth for the secret and the key
# never lands in `.mcp.json`, `.claude/settings.json`, or any commit.
#
# Usage:
#   ./scripts/claude.sh                 # interactive session
#   ./scripts/claude.sh mcp list        # any `claude` subcommand works
#
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PROJECT_ROOT}/.env"

if [ ! -f "$ENV_FILE" ]; then
    printf 'error: %s not found.\n' "$ENV_FILE" >&2
    printf '       Copy .env.example to .env and fill in your keys.\n' >&2
    exit 1
fi

# Parse KEY=VALUE pairs without executing `.env` as a shell script.
# Supports an optional "export " prefix, optional surrounding quotes and
# "# comment" lines.  Only the value is ever placed in the environment -
# it is never echoed.
while IFS= read -r raw_line || [ -n "$raw_line" ]; do
    line="${raw_line%$'\r'}"

    # Trim surrounding whitespace.
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"

    if [ -z "$line" ]; then
        continue
    fi
    case "$line" in
        \#*) continue ;;
    esac

    case "$line" in
        export[[:space:]]*) line="${line#export }" ;;
    esac

    case "$line" in
        *=*) ;;
        *) continue ;;
    esac

    key="${line%%=*}"
    value="${line#*=}"

    # Trim whitespace around the key.
    key="${key%"${key##*[![:space:]]}"}"

    # Only accept valid environment variable names.
    if ! printf '%s' "$key" | grep -Eq '^[A-Za-z_][A-Za-z0-9_]*$'; then
        continue
    fi

    # Unquote, or strip a trailing inline comment from an unquoted value.
    if [ "${#value}" -ge 2 ]; then
        case "$value" in
            \"*\")
                value="${value:1:${#value}-2}"
                ;;
            \'*\')
                value="${value:1:${#value}-2}"
                ;;
            *)
                value="${value%"${value##*[![:space:]]}"}"
                if printf '%s' "$value" | grep -Eq '^(.*[^[:space:]])[[:space:]]+#.*$'; then
                    value="$(printf '%s' "$value" | sed -E 's/^(.*[^[:space:]])[[:space:]]+#.*$/\1/')"
                fi
                ;;
        esac
    fi

    export "$key=$value"
done < "$ENV_FILE"

exec claude "$@"
