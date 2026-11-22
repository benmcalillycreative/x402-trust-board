"""What kind of thing an endpoint sells, from what its catalog says about it.

Deterministic and cheap: catalog tags (weighted most), the service name, the description and the URL
path are matched against keyword lists. No paid calls and no judgement about how good the content
is: the board groups sellers so agents can compare like with like, and grades them only on what it
measures (uptime, honest pricing, payout safety).
"""

import json
import re
from collections import Counter

# (slug, label, keywords). Order breaks ties: earlier wins.
CATEGORIES = [
    ("markets", "Markets & prices", [
        "price", "prices", "pricing feed", "market", "markets", "ticker", "ohlc", "candle", "stock", "stocks",
        "forex", "fx", "exchange rate", "trading", "trade", "quote", "quotes", "funding rate", "orderbook",
        "volatility", "options", "futures", "perp", "perps", "sentiment index", "fear and greed"]),
    ("onchain", "Crypto & on-chain", [
        "onchain", "on-chain", "blockchain", "wallet", "wallets", "token", "tokens", "nft", "nfts", "defi",
        "dex", "swap", "smart contract", "contract", "rpc", "solana", "ethereum", "base chain", "evm", "whale",
        "holders", "memecoin", "airdrop", "transaction", "transactions", "tx", "ens", "staking", "yield"]),
    ("ai", "AI models", [
        "llm", "gpt", "claude", "gemini", "inference", "model", "models", "chat", "completion", "completions",
        "embedding", "embeddings", "agent", "prompt", "summarize", "summary", "summarization", "translate",
        "translation", "classify", "classification", "reasoning", "openai", "anthropic", "venice"]),
    ("media", "Images, audio & video", [
        "image", "images", "video", "videos", "audio", "music", "voice", "speech", "tts", "text-to-speech",
        "transcribe", "transcription", "photo", "art", "avatar", "thumbnail", "upscale", "background removal"]),
    ("search", "Search & web data", [
        "search", "web search", "scrape", "scraper", "scraping", "crawl", "crawler", "serp", "browse",
        "browser", "fetch", "extract", "extraction", "url", "website", "webpage", "screenshot", "seo"]),
    ("news", "News & social", [
        "news", "headline", "headlines", "twitter", "tweet", "tweets", "x.com", "social", "reddit",
        "farcaster", "telegram", "discord", "youtube", "tiktok", "influencer", "mentions", "trend", "trends"]),
    ("data", "Data & lookups", [
        "weather", "forecast", "geocode", "geocoding", "map", "maps", "location", "address", "company",
        "companies", "business", "enrichment", "enrich", "lead", "leads", "email", "phone", "domain", "whois",
        "dns", "ip", "census", "dataset", "data", "facts", "sports", "odds", "flight", "flights"]),
    ("security", "Security & trust", [
        "security", "scan", "scanner", "audit", "risk", "fraud", "sanction", "sanctions", "compliance",
        "kyc", "aml", "verify", "verification", "trust", "reputation", "malware", "phishing", "vulnerability",
        "cve", "payout proof"]),
    ("commerce", "Shopping & services", [
        "gift card", "gift cards", "giftcard", "shop", "shopping", "product", "products", "order", "buy",
        "purchase", "checkout", "travel", "booking", "hotel", "esim", "mobile top-up", "top-up", "topup",
        "card", "cards", "bank", "bill", "bills", "delivery", "print"]),
    ("dev", "Developer tools", [
        "api", "code", "compile", "deploy", "github", "test", "testing", "pdf", "convert", "conversion",
        "ocr", "json", "csv", "regex", "qr", "storage", "upload", "hosting", "compute", "sandbox", "email send",
        "notification", "webhook", "cron", "queue"]),
    ("fun", "Games & fun", [
        "game", "games", "joke", "jokes", "horoscope", "fortune", "trivia", "quiz", "meme", "memes", "random",
        "dice", "lottery", "story", "poem"]),
]
LABELS = {slug: label for slug, label, _ in CATEGORIES}
LABELS["other"] = "Other"
ORDER = [slug for slug, _, _ in CATEGORIES] + ["other"]

_PATTERNS = {slug: [(k, re.compile(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])")) for k in kws]
             for slug, _, kws in CATEGORIES}
# "data" and "api" are everywhere; they only decide when nothing more specific matches.
_WEAK = {("data", "data"), ("dev", "api"), ("ai", "agent"), ("ai", "model"), ("search", "url"),
         ("onchain", "tx"), ("commerce", "card"), ("commerce", "order"), ("data", "ip")}


def _tags(value):
    if isinstance(value, list):
        return [str(t) for t in value]
    try:
        out = json.loads(value or "[]")
        return [str(t) for t in out] if isinstance(out, list) else []
    except (TypeError, ValueError):
        return []


def categorize(row):
    """The category slug for one endpoint row (resource, service_name, description, tags)."""
    tags = " | ".join(_tags(row.get("tags"))).lower()
    path = (row.get("resource") or "").lower()
    path = re.sub(r"^https?://", "", path)
    host, _, rest = path.partition("/")
    text = " | ".join(str(row.get(k) or "") for k in ("service_name", "description")).lower()
    words = " ".join([text, rest.replace("/", " ").replace("-", " ").replace("_", " "), host.replace(".", " ")])
    scores = Counter()
    for slug, pats in _PATTERNS.items():
        for kw, pat in pats:
            weight = 0.25 if (slug, kw) in _WEAK else 1.0
            if tags and pat.search(tags):
                scores[slug] += 3 * weight
            if pat.search(words):
                scores[slug] += weight
    best = max(scores.values(), default=0)
    if best < 0.5:
        return "other"  # nothing, or only a generic word like "data" or "api"
    return min((s for s in scores if scores[s] == best), key=ORDER.index)

def seller_category(rows):
    """A seller's main category: the most common among its endpoints, 'other' only if nothing else."""
    counts = Counter(r.get("category") or categorize(r) for r in rows)
    named = [(n, -ORDER.index(c), c) for c, n in counts.items() if c != "other"]
    return max(named)[2] if named else "other"
