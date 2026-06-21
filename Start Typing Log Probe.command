#!/bin/bash
# Watches the macOS unified log for iMessage "typing" events — no SIP, no
# Messages window. Have someone type to you while this runs, then Ctrl-C.
#
# We stream the iMessage-related daemons at debug level and show any line
# mentioning "typ" (typing). If a clear start/stop event shows up, we can read
# it headlessly with the `log` command.

echo "Watching for typing events… have someone start & stop typing to you."
echo "(Press Ctrl-C to stop.)"
echo "--------------------------------------------------------------------"

log stream --level debug --style compact \
  --predicate 'process == "imagent" OR process == "identityservicesd" OR process == "apsd" OR process == "Messages"' \
  2>&1 | grep --line-buffered -iE 'typing|isincomingtyp|iscanceltyp|typingindicator|started typing|stopped typing'
