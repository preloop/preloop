#!/bin/sh
# Materialize cases.tsv under the skills directory given as $1 (sh twin of the
# Go and PowerShell materializers). Prints the case names in file order.
set -eu
skills=$1
corpus=$(dirname "$0")/cases.tsv
TAB=$(printf '\t')
mkdir -p "$skills"
seen=" "
grep -v '^#' "$corpus" | while IFS="$TAB" read -r name op path arg; do
	[ -n "$name" ] || continue
	case "$seen" in *" $name "*) ;; *) seen="$seen$name " && printf '%s\n' "$name" ;; esac
	full="$skills/$path"
	case "$op" in
	dir) mkdir -p "$full" ;;
	file) mkdir -p "$(dirname "$full")" && printf '%b' "$arg" >"$full" ;;
	repeat)
		mkdir -p "$(dirname "$full")"
		i=1
		while [ "$i" -le "$arg" ]; do
			printf '%s' "$i" >"$(printf '%s' "$full" | sed "s/%03d/$(printf '%03d' "$i")/")"
			i=$((i + 1))
		done ;;
	big) mkdir -p "$(dirname "$full")" && head -c "$arg" /dev/zero | tr '\000' x >"$full" ;;
	link) mkdir -p "$(dirname "$full")" && ln -s "$arg" "$full" ;;
	*) echo "unknown op $op" >&2; exit 1 ;;
	esac
done
