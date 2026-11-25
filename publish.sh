#!/bin/bash
# Publish the latest board to GitHub Pages (the gh-pages branch of X402T_PUBLISH_REPO).
# Every publish replaces the branch with a single fresh commit, so the repo never bloats.
# run.sh calls this after each cycle once X402T_PUBLISH_REPO is set in settings.env.
set -e
cd "$(dirname "$0")"
[ -f ./settings.env ] && set -a && . ./settings.env && set +a

REPO="${X402T_PUBLISH_REPO:-}"
if [ -z "$REPO" ]; then
  echo "Publishing is off (X402T_PUBLISH_REPO is not set in settings.env)."
  exit 0
fi
KEY="${X402T_PUBLISH_KEY:-$HOME/.ssh/x402trust_deploy}"
REPORTS="${X402T_DATA_DIR:-$HOME/x402-trust-data}/reports"
[ -f "$REPORTS/leaderboard.html" ] || { echo "No report yet; run a cycle first."; exit 1; }
[ -f "$KEY" ] || { echo "Deploy key $KEY not found; run ./setup-publish.sh first."; exit 1; }

SITE="$(mktemp -d)"
trap 'rm -rf "$SITE"' EXIT
cp "$REPORTS/leaderboard.html" "$SITE/index.html"
cp "$REPORTS/scores.json" "$SITE/scores.json"
[ -f "$REPORTS/onchain.json" ] && cp "$REPORTS/onchain.json" "$SITE/onchain.json"
[ -f "$REPORTS/payouts.json" ] && cp "$REPORTS/payouts.json" "$SITE/payouts.json"
[ -f "$REPORTS/stats.json" ] && cp "$REPORTS/stats.json" "$SITE/stats.json"
[ -f "$REPORTS/sellers.html" ] && cp "$REPORTS/sellers.html" "$SITE/sellers.html"
[ -f "$REPORTS/pro.html" ] && cp "$REPORTS/pro.html" "$SITE/pro.html"
[ -f "$REPORTS/method.html" ] && cp "$REPORTS/method.html" "$SITE/method.html"
[ -f "$REPORTS/listing.html" ] && cp "$REPORTS/listing.html" "$SITE/listing.html"
[ -f "$REPORTS/proofs.html" ] && cp "$REPORTS/proofs.html" "$SITE/proofs.html"
[ -f "$REPORTS/categories.html" ] && cp "$REPORTS/categories.html" "$SITE/categories.html"
# Plain-text versions for AI agents (agentdocs.py).
[ -f "$REPORTS/llms.txt" ] && cp "$REPORTS/llms.txt" "$SITE/llms.txt"
[ -f "$REPORTS/sellers.md" ] && cp "$REPORTS/sellers.md" "$SITE/sellers.md"
[ -f "$REPORTS/sitemap.xml" ] && cp "$REPORTS/sitemap.xml" "$SITE/sitemap.xml"
[ -f "$REPORTS/robots.txt" ] && cp "$REPORTS/robots.txt" "$SITE/robots.txt"
[ -d "$REPORTS/seller" ] && cp -R "$REPORTS/seller" "$SITE/seller"
[ -d "$REPORTS/badge" ] && cp -R "$REPORTS/badge" "$SITE/badge"
[ -d "$REPORTS/state" ] && cp -R "$REPORTS/state" "$SITE/state"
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
for f in site/*.png; do if [ -f "$f" ]; then cp "$f" "$SITE/"; fi; done
# The board's own domain (GitHub Pages reads it from this file; github.io links redirect there).
# Set X402T_PUBLISH_DOMAIN= (empty) in settings.env to publish without one.
DOMAIN="${X402T_PUBLISH_DOMAIN-settlewatch.com}"
[ -n "$DOMAIN" ] && echo "$DOMAIN" > "$SITE/CNAME"

cd "$SITE"
git init -q
git checkout -q -b gh-pages
git add -A
git -c user.name="Settle Watch" -c user.email="noreply@users.noreply.github.com" \
    commit -q -m "Board update $(date -u +%Y-%m-%dT%H:%MZ)"
GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new" \
    git push -q -f "${X402T_PUBLISH_REMOTE:-git@github.com:$REPO.git}" gh-pages
if [ -n "$DOMAIN" ]; then echo "Published to https://$DOMAIN/"; else
echo "Published to https://$(echo "$REPO" | cut -d/ -f1 | tr '[:upper:]' '[:lower:]').github.io/$(echo "$REPO" | cut -d/ -f2)/"; fi
