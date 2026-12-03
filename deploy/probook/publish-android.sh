#!/usr/bin/env bash
set -euo pipefail

apk=${1:?Pass the staged roadvision-VERSION_CODE.apk}
name=${apk##*/}
[[ $name =~ ^roadvision-([1-9][0-9]*)\.apk$ ]] || { echo 'Invalid APK name' >&2; exit 2; }
version=${BASH_REMATCH[1]}
[[ ${#version} -le 10 && $version -le 2100000000 ]]
directory=/var/www/roadvision-android
install -d -m 755 "$directory"
exec 9>"$directory/.publish.lock"
flock -x 9

target="$directory/$name"
index="$directory/latest.json"
if [[ -f $index ]]; then
    previous=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["versionCode"])' "$index")
    [[ $version -ge $previous ]] || { echo "Version must be at least $previous" >&2; exit 2; }
    if [[ $version -eq $previous ]]; then
        cmp -s "$apk" "$target" || { echo 'Published version cannot be replaced' >&2; exit 2; }
    fi
fi

staging=$(mktemp -d "$directory/.release.XXXXXXXX")
trap 'rm -f -- "$staging/$name" "$staging/latest.json" "$staging/latest.apk"; rmdir -- "$staging"' EXIT
install -m 644 "$apk" "$staging/$name"
size=$(stat -c %s "$staging/$name")
[[ $size -gt 0 && $size -le 134217728 ]]
sha=$(sha256sum "$staging/$name")
printf '{"schema":1,"versionCode":%s,"size":%s,"sha256":"%s"}\n' \
    "$version" "$size" "${sha%% *}" > "$staging/latest.json"
chmod 644 "$staging/latest.json"
if [[ -e $target ]]; then
    cmp -s "$staging/$name" "$target" || { echo 'APK version already exists' >&2; exit 2; }
else
    mv -T "$staging/$name" "$target"
fi
ln -s "$name" "$staging/latest.apk"
mv -T "$staging/latest.json" "$index"
mv -Tf "$staging/latest.apk" "$directory/latest.apk"
