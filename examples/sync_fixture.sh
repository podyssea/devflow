#!/bin/sh
# A local simulation. Prints progress and sleeps without accessing project files.
set -eu

printf '%s\n' 'Preparing synthetic workspace...'
case "${1:-success}" in
    success)
        sleep 0.5
        printf '%s\n' 'Scanning sample changes...'
        sleep 0.5
        printf '%s\n' 'Simulated sync complete. 3 sample files checked.'
        ;;
    failure)
        printf '%s\n' 'Simulated transfer failed.' >&2
        printf 'token=%s' 'synthetic-'
        sleep 0.2
        printf '%s\n' 'value'
        exit 7
        ;;
    timeout|cancellation)
        printf '%s\n' 'Waiting on a simulated transfer...'
        sleep 30
        ;;
    *)
        printf '%s\n' 'Choose success, failure, timeout, or cancellation.' >&2
        exit 2
        ;;
esac
