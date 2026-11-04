#!/bin/sh
# Sourced by init via run_hooks. Keep this tiny: the real work lives in
# /bin/ps4li-auto.sh, which exits early unless a ps4li.conf job is present.

if [ -f /bin/ps4li-auto.sh ]; then
	# The rescue shell is where a missing or failed job lands. Say so once,
	# here, instead of leaving the operator to work it out.
	echo "ps4li: no install job queued - type 'ps4li' for a guided install, 'ps4li status' to see what is here"
	sh /bin/ps4li-auto.sh
fi

return 0
