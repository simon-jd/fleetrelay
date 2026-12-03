# Sourced by the PostgreSQL mechanism probes (mechanism-probe/v*/run.sh). Docker writes each container ID to its
# cidfile before start, so cleanup also owns containers whose start failed. Removal is by that full ID, never by
# name, so a same-named container of someone else stays untouched.
resource_ids=$(mktemp -d)

create_container() {  # create_container KEY DOCKER-CREATE-ARGS...
  local key=$1
  shift
  docker create --cidfile "$resource_ids/$key.cid" "$@" >/dev/null
}

remove_container() {  # remove_container KEY: remove it with its anonymous volumes; keep the ID file on failure
  local path=$resource_ids/$1.cid
  [[ -s $path ]] || return 0
  docker rm -fv "$(<"$path")" >/dev/null && rm "$path"
}

release_resources() {
  local path failed=0
  for path in "$resource_ids"/*.cid; do
    [[ -e $path ]] || continue
    if [[ -s $path ]]; then
      name=${path##*/}
      remove_container "${name%.cid}" || failed=1
    else
      rm "$path"
    fi
  done
  if (( failed )); then
    echo "Resource cleanup incomplete; the remaining IDs are in $resource_ids" >&2
    return 1
  fi
  rm -r "$resource_ids"
}
