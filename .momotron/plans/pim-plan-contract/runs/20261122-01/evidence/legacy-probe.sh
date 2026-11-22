#!/bin/bash
# Legacy compatibility probe: old pim writes, new pim reads/guards.
set -uo pipefail
ROOT=/Users/james/workspace/dixson3/pim
OLD=${OLD:-/Users/james/.local/share/pim/releases/e26aad707e78/pim-cli/bin/pim}
NEW=${NEW:-$ROOT/target/debug/pim}
WORK=$(mktemp -d /tmp/pimlegacy.XXXXXX); cd "$WORK"
export PIM_OWNER_RUNTIME_DIR="$WORK/rt" PIM_OWNER_STATE_DIR="$WORK/state" PIM_ACTOR=legacy
S="ladybug:$WORK/store"
o() { "$OLD" --json --store "$S" "$@"; }
n() { "$NEW" --json --store "$S" "$@"; }
stop() { "$1" --json owner stop --store-dir "$WORK/store" --wait-ms 5000 >/dev/null; }
echo "== old: $("$OLD" --version)"
"$OLD" --json doc instantiate "$ROOT/docs/tutorial/publication.edn" instance.edn >/dev/null
"$OLD" --json doc freeze instance.edn "$WORK/store" >/dev/null
r() { o --namespace reviews run "$@"; }
run=$(r start publish | jq -er '.data.run')
occ() { r ready "$run" | jq -er --arg s "publish/$1" '.data.actionable[] | select(.element==$s) | .occurrence'; }
x=$(occ inspect); r claim "$x" >/dev/null; r complete "$x" --outputs '{"route":"accept"}' >/dev/null
x=$(occ decision); r claim "$x" >/dev/null; r complete "$x" >/dev/null
x=$(occ distribute); r claim "$x" >/dev/null; r complete "$x" >/dev/null
echo "old run status: $(r show "$run" | jq -r .data.status)"
o --namespace work init --app issue >/dev/null 2>&1 || o app bind issue --namespace work >/dev/null 2>&1
E=$(o --namespace work create 'Legacy epic' --kind epic | jq -er .data.node.id) || { echo "create epic failed"; o --namespace work create 'Legacy epic' --kind epic; }
T=$(o --namespace work create 'Legacy task' | jq -er .data.node.id)
U=$(o --namespace work create 'Legacy unguarded' | jq -er .data.node.id)
stop "$OLD"
echo "== new: $("$NEW" --version)"
echo "legacy run outcome: $(n --namespace reviews run show "$run" | jq -c '.data.outcome // .data | {outcome, recorded, success}')"
echo "unguarded close: $(n --namespace work close "$U" | jq -c '{ok, status: .data.node.status}')"
echo "guard enable epic: $(n --namespace work node guard enable "$E" | jq -c '{ok, code: .error.code}')"
echo "seal epic hook review: $(n --namespace work node guard seal "$E" --hook review | jq -c '{ok, code: .error.code}')"
echo "guard show: $(n --namespace work node guard show "$E" | jq -c '.data | {generation: .generation, hooks: .hooks, closable: (.closable // .can_close)}')"
echo "close guarded epic (expect refused): $(n --namespace work close "$E" | jq -c '{ok, code: .error.code, msg: (.error.message|tostring|.[0:160])}')"
echo "generic status close (expect refused): $(n --namespace work node update "$E" --status closed | jq -c '{ok, code: .error.code}')"
stop "$NEW"
echo WORK=$WORK
