FAKE_ADB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$ADB_LOG"
case "$3" in
    get-state) printf '%s\\n' "${ADB_STATE:-sideload}" ;;
    fail) exit 1 ;;
esac
"""
