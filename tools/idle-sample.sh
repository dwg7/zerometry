#!/bin/sh
# Sample how "awake" the system is over a window, without changing anything.
# Prints one TSV line:
#   label secs irq_per_s ctxt_per_s cpu_busy_pct f700 f800 f900 f1000 top_irqs
# fNNN = share (%) of the window spent at NNN MHz (cpufreq time_in_state).
# top_irqs = the three busiest interrupt lines, "name:per_s".
#
#   sh idle-sample.sh LABEL [SECONDS]
set -eu
LABEL=${1:?label}
SECS=${2:-60}
TIS=/sys/devices/system/cpu/cpu0/cpufreq/stats/time_in_state

irqs() { awk 'NR>1 {s=0; for(i=2;i<=NF;i++){ if($i ~ /^[0-9]+$/) s+=$i; else break } n=$NF; print $1 n, s}' /proc/interrupts; }
stat() { awk '/^cpu /{print $2+$3+$4+$7+$8, $5+$6} /^ctxt/{print $2}' /proc/stat | tr '\n' ' '; }

T=$(mktemp -d)
irqs > "$T/i1"; S1=$(stat); cat "$TIS" > "$T/f1"
sleep "$SECS"
irqs > "$T/i2"; S2=$(stat); cat "$TIS" > "$T/f2"

set -- $S1; B1=$1; I1=$2; C1=$3
set -- $S2; B2=$1; I2=$2; C2=$3

TOTAL=$(awk 'NR==FNR{a[$1]=$2; next} {d+=$2-a[$1]} END{print d}' "$T/i1" "$T/i2")
TOP=$(awk -v s="$SECS" 'NR==FNR{a[$1]=$2; next} {print ($2-a[$1])/s, $1}' "$T/i1" "$T/i2" \
      | sort -rn | head -3 | awk '{printf "%s%s:%.1f", (NR>1?",":""), $2, $1}')
FREQ=$(awk 'NR==FNR{a[$1]=$2; next} {d[$1]=$2-a[$1]; t+=d[$1]} END{for(f in d) printf "%s %.1f\n", f, (t?100*d[f]/t:0)}' "$T/f1" "$T/f2" \
       | sort -n | awk '{printf "%s\t", $2}')
rm -rf "$T"

awk -v l="$LABEL" -v s="$SECS" -v irq="$TOTAL" -v c="$((C2 - C1))" \
    -v b="$((B2 - B1))" -v i="$((I2 - I1))" -v f="$FREQ" -v top="$TOP" \
    'BEGIN{printf "%s\t%d\t%.1f\t%.1f\t%.2f\t%s%s\n", l, s, irq/s, c/s, (b+i?100*b/(b+i):0), f, top}'
