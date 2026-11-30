#!/usr/bin/env bash
# Runs the example against fakes: a good seller gets paid, a hijacked one doesn't.
set -u
cd "$(dirname "$0")/.."
export NODE_NO_WARNINGS=1
export EVM_PRIVATE_KEY=$(node -e 'import("viem/accounts").then(m=>console.log(m.generatePrivateKey()))')
run() { npx tsx --import ./test/offline.mjs index.ts "$@"; }
fail=0
run check https://seller.example/good     | grep -q "^OK"    || { echo "FAIL check good"; fail=1; }
run check https://seller.example/hijacked | grep -q "^AVOID" || { echo "FAIL check hijacked"; fail=1; }
run pay https://seller.example/good       | grep -q "paid content" || { echo "FAIL pay good"; fail=1; }
run pay https://seller.example/hijacked >/dev/null 2>&1; [ $? -eq 2 ] || { echo "FAIL pay hijacked was not refused"; fail=1; }
[ $fail -eq 0 ] && echo "ok: good seller paid, hijacked seller refused"
exit $fail
