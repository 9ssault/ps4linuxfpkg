#!/bin/bash
# Cap CPU frequency when the PS4 APU gets hot, restore it when cool.
# The stock ps4-fan driver exposes no PWM, so limiting package power is the
# only software lever against thermal lockups.
#
# The APU has real intermediate P-states (1600/1400/1200/1000/800 kHz), so this
# steps down one state at a time instead of dropping straight to 1200 kHz. The
# old single cliff threw away a quarter of the clock the instant the package
# crossed the threshold, even when the thermal budget could still afford
# 1400 kHz; a stepped ramp keeps the highest clock that is actually sustainable
# and climbs back gradually rather than sawtoothing.
set -u

HOT=83000                                  # millidegrees C: step down one state
COOL=75000                                 # millidegrees C: step up one state
STATES=(1600000 1400000 1200000 1000000)   # descending P-states
LAST=$(( ${#STATES[@]} - 1 ))
idx=0

find_temp() {
    for h in /sys/class/hwmon/hwmon*; do
        if [ "$(cat "$h/name" 2>/dev/null)" = "k10temp" ]; then
            echo "$h/temp1_input"
            return 0
        fi
    done
    return 1
}

TEMP_FILE=$(find_temp) || { logger -t ps4-thermal "k10temp not found"; exit 1; }

apply() {
    local f="${STATES[$1]}"
    for p in /sys/devices/system/cpu/cpufreq/policy*; do
        echo "$f" > "$p/scaling_max_freq" 2>/dev/null || true
    done
}

restore() { idx=0; apply 0; }
trap 'restore; exit 0' TERM INT

apply 0

while true; do
    t=$(cat "$TEMP_FILE" 2>/dev/null || echo 0)
    if [ "$t" -ge "$HOT" ] && [ "$idx" -lt "$LAST" ]; then
        idx=$((idx + 1)); apply "$idx"
        logger -t ps4-thermal "APU ${t}mC >= ${HOT}mC: capped to ${STATES[$idx]}kHz"
    elif [ "$t" -le "$COOL" ] && [ "$idx" -gt 0 ]; then
        idx=$((idx - 1)); apply "$idx"
        logger -t ps4-thermal "APU ${t}mC <= ${COOL}mC: raised to ${STATES[$idx]}kHz"
    fi
    sleep 5
done
