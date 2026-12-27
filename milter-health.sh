#!/bin/bash
# Health check for postconfirm: open a milter session on localhost and require an
# answer to the option negotiation that starts it. A port that only accepts
# the connection does not pass: the kernel does that even when the process
# behind it is frozen.
#
# Usage: milter-health.sh [port] [timeout-seconds]
# Needs only bash. The timeout is per read. Exits 0 when healthy, 1 if not.
export LC_ALL=C
port="${1:-1999}"
timeout="${2:-3}"

{ exec 3<>"/dev/tcp/127.0.0.1/$port"; } 2>/dev/null || exit 1

# SMFIC_OPTNEG: length 13, 'O', protocol version 6, every action, every option
printf '\0\0\0\015O\0\0\0\006\0\0\001\377\0\037\377\377' >&3 || exit 1

# The answer starts with a 4-byte length (three NULs, then the low byte) and
# 'O'. read -d '' ends at a NUL, so a NUL byte reads as an empty string.
for want in '' '' '' any O; do
  IFS= read -r -d '' -n 1 -t "$timeout" byte <&3 || exit 1
  [ "$want" = any ] || [ "$byte" = "$want" ] || exit 1
done

# SMFIC_QUIT, so the milter sees a clean end instead of a lost connection
printf '\0\0\0\001Q' >&3
exec 3>&-
