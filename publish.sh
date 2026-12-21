#!/bin/bash
# Publish the latest board. run.sh calls this after each cycle.
#   X402T_PUBLISH_TARGET=github      (default) the gh-pages branch of X402T_PUBLISH_REPO; every publish
#                                    replaces the branch with a single fresh commit, so the repo never bloats.
#   X402T_PUBLISH_TARGET=cloudflare  Cloudflare Pages project X402T_CF_PROJECT (default settlewatch), with
#                                    CLOUDFLARE_API_TOKEN (Cloudflare Pages: Edit, nothing else) and
#                                    CLOUDFLARE_ACCOUNT_ID in settings.env.
#   X402T_PUBLISH_TARGET="github cloudflare" does both.
set -e
cd "$(dirname "$0")"
# ssh and launchd start without the login shell's PATH; find Node (for Cloudflare's wrangler) the usual places.
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.volta/bin:$PATH"
if ! command -v npx >/dev/null 2>&1 && [ -s "$HOME/.nvm/nvm.sh" ]; then . "$HOME/.nvm/nvm.sh" >/dev/null 2>&1 || true; fi
[ -f ./settings.env ] && set -a && . ./settings.env && set +a

TARGET="${X402T_PUBLISH_TARGET:-github}"
want() { case " $TARGET " in *" $1 "*) return 0;; esac; return 1; }
REPO="${X402T_PUBLISH_REPO:-}"
KEY="${X402T_PUBLISH_KEY:-$HOME/.ssh/x402trust_deploy}"
if want github && [ -z "$REPO" ]; then
  want cloudflare || { echo "Publishing is off (X402T_PUBLISH_REPO is not set in settings.env)."; exit 0; }
  TARGET="cloudflare"
fi
if want cloudflare && { [ -z "${CLOUDFLARE_API_TOKEN:-}" ] || [ -z "${CLOUDFLARE_ACCOUNT_ID:-}" ]; }; then
  echo "Cloudflare publishing needs CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID in settings.env."; exit 1
fi
REPORTS="${X402T_DATA_DIR:-$HOME/x402-trust-data}/reports"
[ -f "$REPORTS/leaderboard.html" ] || { echo "No report yet; run a cycle first."; exit 1; }
if want github; then
  [ -f "$KEY" ] || { echo "Deploy key $KEY not found; run ./setup-publish.sh first."; exit 1; }
fi

SITE="$(mktemp -d)"
trap 'rm -rf "$SITE"' EXIT
cp "$REPORTS/leaderboard.html" "$SITE/index.html"
cp "$REPORTS/scores.json" "$SITE/scores.json"
[ -f "$REPORTS/onchain.json" ] && cp "$REPORTS/onchain.json" "$SITE/onchain.json"
[ -f "$REPORTS/payouts.json" ] && cp "$REPORTS/payouts.json" "$SITE/payouts.json"
[ -f "$REPORTS/sellers.html" ] && cp "$REPORTS/sellers.html" "$SITE/sellers.html"
[ -f "$REPORTS/pro.html" ] && cp "$REPORTS/pro.html" "$SITE/pro.html"
[ -f "$REPORTS/method.html" ] && cp "$REPORTS/method.html" "$SITE/method.html"
[ -f "$REPORTS/privacy.html" ] && cp "$REPORTS/privacy.html" "$SITE/privacy.html"
[ -f "$REPORTS/listing.html" ] && cp "$REPORTS/listing.html" "$SITE/listing.html"
[ -f "$REPORTS/proofs.html" ] && cp "$REPORTS/proofs.html" "$SITE/proofs.html"
[ -f "$REPORTS/proven-share.html" ] && cp "$REPORTS/proven-share.html" "$SITE/proven-share.html"
[ -f "$REPORTS/proven-share.json" ] && cp "$REPORTS/proven-share.json" "$SITE/proven-share.json"
[ -f "$REPORTS/categories.html" ] && cp "$REPORTS/categories.html" "$SITE/categories.html"
# Plain-text versions for AI agents (agentdocs.py).
[ -f "$REPORTS/llms.txt" ] && cp "$REPORTS/llms.txt" "$SITE/llms.txt"
[ -f "$REPORTS/sellers.md" ] && cp "$REPORTS/sellers.md" "$SITE/sellers.md"
[ -f "$REPORTS/sitemap.xml" ] && cp "$REPORTS/sitemap.xml" "$SITE/sitemap.xml"
[ -f "$REPORTS/robots.txt" ] && cp "$REPORTS/robots.txt" "$SITE/robots.txt"
[ -d "$REPORTS/seller" ] && cp -R "$REPORTS/seller" "$SITE/seller"
[ -d "$REPORTS/badge" ] && cp -R "$REPORTS/badge" "$SITE/badge"
[ -d "$REPORTS/state" ] && cp -R "$REPORTS/state" "$SITE/state"
# Daily history fingerprints and their timestamp proofs (fingerprint.py).
FP="${X402T_DATA_DIR:-$HOME/x402-trust-data}/fingerprints"
[ -d "$FP" ] && mkdir -p "$SITE/fingerprints" && cp "$FP"/index.txt "$FP"/*.json "$FP"/*.ots "$SITE/fingerprints/" 2>/dev/null || true
touch "$SITE/.nojekyll"
# Static pages (like verify.html), with the contact address filled in.
for f in site/*.html; do
  [ -f "$f" ] || continue
  if [ -n "${X402T_CONTACT:-}" ]; then
    sed "s|__CONTACT__|$X402T_CONTACT|g" "$f" > "$SITE/$(basename "$f")"
  else
    sed 's|<span class="contact-line">.*</span>||' "$f" > "$SITE/$(basename "$f")"
  fi
done
# Images for link previews (share cards).
for f in site/*.png site/*.svg; do if [ -f "$f" ]; then cp "$f" "$SITE/"; fi; done
# House style: the shared stylesheet and its fonts (every page links /brand.css).
[ -f site/brand.css ] && cp site/brand.css "$SITE/brand.css"
[ -d site/fonts ] && mkdir -p "$SITE/fonts" && cp site/fonts/* "$SITE/fonts/"
# The board's own domain (GitHub Pages reads it from this file; github.io links redirect there).
# Set X402T_PUBLISH_DOMAIN= (empty) in settings.env to publish without one.
DOMAIN="${X402T_PUBLISH_DOMAIN-settlewatch.com}"
[ -n "$DOMAIN" ] && echo "$DOMAIN" > "$SITE/CNAME"

if want cloudflare && ! command -v npx >/dev/null 2>&1; then
  echo "Cloudflare publishing needs Node (npx), which isn't on this machine's PATH. Install it with: brew install node"
  CF_FAILED=1; TARGET="${TARGET/cloudflare/}"
fi
if want cloudflare; then
  # Cloudflare Pages refuses files over 25 MiB. scores.json is bigger than that, so it is split into
  # scores/part-N.json and scores.json becomes a small index naming the parts (same generated_at).
  CF="$(mktemp -d)"
  trap 'rm -rf "$SITE" "$CF"' EXIT
  cp -R "$SITE/." "$CF/"
  rm -f "$CF/CNAME" "$CF/.nojekyll"
  python3 ./split_scores.py "$CF" || { echo "Couldn't split scores.json; publishing without it."; rm -f "$CF/scores.json"; }
  find "$CF" -type f -size +25M -print -delete | sed 's/^/Too big for Cloudflare Pages, left out: /'
  # Cloudflare Pages takes at most 20,000 files per deployment on the free plan (X402T_CF_MAX_FILES
  # to change after an upgrade). Over it, leave out the per-seller .md copies first (agents can read
  # seller/<host>.json), then the badges, rather than fail the whole publish.
  MAX="${X402T_CF_MAX_FILES:-20000}"; ROOM=$((MAX - 200))
  count() { find "$CF" -type f | wc -l | tr -d ' '; }
  N=$(count)
  if [ "$N" -gt "$ROOM" ]; then
    find "$CF/seller" -type f -name '*.md' -delete 2>/dev/null || true
    echo "Over Cloudflare's $MAX-file limit ($N files): left out the per-seller .md copies"; N=$(count)
  fi
  if [ "$N" -gt "$ROOM" ]; then
    rm -rf "$CF/badge"
    echo "Still over Cloudflare's $MAX-file limit ($N files): left out the seller badges"; N=$(count)
  fi
  echo "Cloudflare deployment: $N files (limit $MAX)"
  npx --yes wrangler@4.169.0 pages deploy "$CF" --project-name "${X402T_CF_PROJECT:-settlewatch}" \
      --branch main --commit-dirty=true >/dev/null \
    && echo "Published to Cloudflare Pages (${X402T_CF_PROJECT:-settlewatch})" \
    || { echo "Cloudflare publish failed"; CF_FAILED=1; }
fi
want github || exit "${CF_FAILED:-0}"

cd "$SITE"
git init -q
git checkout -q -b gh-pages
git add -A
git -c user.name="Settle Watch" -c user.email="board@settlewatch.com" \
    commit -q -m "Board update $(date -u +%Y-%m-%dT%H:%MZ)"
GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new" \
    git push -q -f "${X402T_PUBLISH_REMOTE:-git@github.com:$REPO.git}" gh-pages
if [ -n "$DOMAIN" ]; then echo "Published to GitHub Pages (https://$DOMAIN/)"; else
echo "Published to https://$(echo "$REPO" | cut -d/ -f1 | tr '[:upper:]' '[:lower:]').github.io/$(echo "$REPO" | cut -d/ -f2)/"; fi
