#!/usr/bin/env bash
# Prepare private trees for record.py. The repository cache and classpath must come from a successful
# host control-api verify on this checkout. The scratch directory must be new.
set -euo pipefail
if [[ $# != 3 ]]; then
    echo "usage: prepare.sh NEW_DIRECTORY CONTROL_API_JUNIT_XML MAVEN_ARTIFACT_REPOSITORY" >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
state=$(realpath -m "$1")
xml=$(realpath "$2")
cache=$(realpath "$3")
base=23b157b4b4832a8b024847a05cfc0b4a76bf477b
mkdir "$state"
mkdir "$state"/{original,source,native}
git -C "$repo" archive "$base" -- api cmd gen go.mod go.sum internal java migrations tests |
    tar -xf - -C "$state/original"
cp -a --reflink=auto "$state/original/." "$state/source/"
filedir=java/control-api/src/test/java/dev/fleetrelay/controlapi
cp "$repo/$filedir/"{ControlApiProcessIT,RawHttp}.java "$state/source/$filedir/"
patch --batch --fuzz=0 -p1 -d "$state/original" < "$here/original-instrumentation.patch"
"$state/original/java/scripts/go-bin"
cp "$xml" "$state/host-launcher.xml"
cp -aL --reflink=auto "$cache" "$state/repo"
# The isolated wrapper runs offline. The copied artifacts may have been downloaded via a different mirror.
find "$state/repo" -type f -name _remote.repositories -delete
mkdir -p "$state/wrapper/dists/apache-maven-3.9.16"
ln -s /maven "$state/wrapper/dists/apache-maven-3.9.16/56ba1f9f"
cp "$(command -v ss)" "$state/ss"
ldd "$state/ss" | awk '$2 == "=>" && $3 ~ /^\// { print $3 }' |
    while read -r lib; do cp -L "$lib" "$state/native/"; done
for variant in original source; do
    echo '<settings><mirrors><mirror><id>fixture-cache</id><mirrorOf>*</mirrorOf><url>file:///cache/empty</url></mirror></mirrors></settings>' > "$state/$variant/cache-settings.xml"
done
