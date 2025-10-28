import requests
import time
from datetime import datetime, timedelta
import json
import sys
from typing import List, Dict, Any, Optional

# ============= CONFIGURATION =============
CONFIG = {
    # Chain to scan (solana, ethereum, base, bsc, arbitrum, etc)
    "chain": "solana",

    # Liquidity filters
    "min_liquidity_usd": 10000,   # realistic entry range for new Solana memes
    "max_liquidity_usd": 250000,

    # Volume filters
    "min_24h_volume_usd": 15000,
    "min_volume_to_liquidity_ratio": 0.5,
    "max_volume_to_liquidity_ratio": 8.0,

    # Market cap filters
    "min_marketcap_usd": 20000,
    "max_marketcap_usd": 1000000,

    # Age filters (in hours)
    "min_age_hours": 1,
    "max_age_hours": 168,

    # Holder filters
    "min_holder_count": 30,
    "max_top10_holder_percentage": 45,

    # Price change filters (optional)
    "min_24h_price_change_percent": -60,
    "max_24h_price_change_percent": 800,

    # Number of top tokens to scan
    "scan_limit": 400,

    # Sort by: "volume" or "liquidity" or "marketCap"
    "sort_by": "volume",

    # Show failed tokens details
    "show_failed_reasons": True,
    "max_failed_to_show": 15,

    # HTTP settings
    "http_timeout": 12,
    "request_retries": 2,
    "request_backoff": 0.6
}

# ============= API ENDPOINTS =============
DEXSCREENER_BASE = "https://api.dexscreener.com/latest/dex"
RUGCHECK_BASE = "https://api.rugcheck.xyz/v1"
BIRDEYE_API = "https://public-api.birdeye.so/public/tokenlist"  # public tokenlist (works well for Solana)

# ============= Helper HTTP with retry =============
def http_get(url: str, timeout: int = 12, retries: int = 2, backoff: float = 0.5, headers: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
    """Simple GET with retry and JSON parsing. Returns dict or None."""
    attempt = 0
    while attempt <= retries:
        try:
            resp = requests.get(url, timeout=timeout, headers=headers)
            resp.raise_for_status()
            # Some endpoints may return empty string or invalid JSON; protect against that
            text = resp.text.strip()
            if not text:
                return None
            return resp.json()
        except Exception as e:
            attempt += 1
            if attempt > retries:
                # final failure
                print(f"[http_get] Failed {url}: {e}")
                return None
            time.sleep(backoff * attempt)
    return None

# ============= Token fetchers =============
def get_top_tokens(chain: str, limit: int = 500) -> List[Dict[str, Any]]:
    """Get tokens preferring DEX search results and graceful handling of trending/boosted nulls."""
    print(f"Fetching tokens from {chain}...")

    tokens: List[Dict[str, Any]] = []
    seen = set()

    # Try Dexscreener trending & boosted safely (these sometimes return 'pairs': null)
    for endpoint in ("tokens/trending", "tokens/boosted"):
        try:
            print(f"Trying dexscreener/{endpoint} ...")
            url = f"{DEXSCREENER_BASE}/{endpoint}"
            data = http_get(url, timeout=CONFIG["http_timeout"], retries=CONFIG["request_retries"], backoff=CONFIG["request_backoff"])
            if not data:
                print(f"  -> No data returned for {endpoint}")
                continue

            pairs = data.get("pairs") or []
            if not pairs:
                print(f"  -> {endpoint} returned empty pairs")
                continue

            for pair in pairs:
                pair_chain = (pair.get("chainId") or "").lower()
                pair_addr = pair.get("pairAddress")
                if pair_chain == chain.lower() and pair_addr and pair_addr not in seen:
                    seen.add(pair_addr)
                    tokens.append(pair)
                    if len(tokens) >= limit:
                        break

            print(f"  -> Collected {len(tokens)} tokens so far from {endpoint}")
            if len(tokens) >= limit:
                break
            time.sleep(0.2)
        except Exception as e:
            print(f"Error fetching {endpoint}: {e}")
            continue

    # DEX-specific search fallback (works reliably for Solana and others)
    dex_names = {
        'solana': ['raydium', 'orca', 'phoenix', 'meteora'],
        'ethereum': ['uniswap', 'sushiswap'],
        'base': ['uniswap', 'aerodrome', 'baseswap'],
        'bsc': ['pancakeswap'],
        'arbitrum': ['uniswap', 'camelot']
    }

    if chain.lower() in dex_names:
        for dex in dex_names[chain.lower()]:
            if len(tokens) >= limit:
                break
            try:
                print(f"Searching {dex}...")
                url = f"{DEXSCREENER_BASE}/search?q={dex}"
                data = http_get(url, timeout=CONFIG["http_timeout"], retries=CONFIG["request_retries"], backoff=CONFIG["request_backoff"])
                if not data:
                    print(f"  -> no data for search {dex}")
                    continue

                pairs = data.get("pairs") or []
                if not pairs:
                    print(f"  -> search {dex} returned no pairs")
                    continue

                for pair in pairs[:200]:
                    pair_chain = (pair.get("chainId") or "").lower()
                    pair_addr = pair.get("pairAddress")
                    if pair_chain == chain.lower() and pair_addr and pair_addr not in seen:
                        seen.add(pair_addr)
                        tokens.append(pair)
                        if len(tokens) >= limit:
                            break

                print(f"  -> Total tokens: {len(tokens)}")
                time.sleep(0.25)
            except Exception as e:
                print(f"Error searching {dex}: {e}")
                continue

    print(f"Found {len(tokens)} total pairs to analyze (limit requested {limit})")
    return tokens[:limit]

def get_birdeye_tokens(chain: str, limit: int = 300) -> List[Dict[str, Any]]:
    """Fetch tokens from Birdeye public tokenlist (helpful fallback for Solana)."""
    try:
        print("Fetching Birdeye tokenlist fallback...")
        headers = {}
        data = http_get(BIRDEYE_API, timeout=CONFIG["http_timeout"], retries=CONFIG["request_retries"], backoff=CONFIG["request_backoff"], headers=headers)
        if not data:
            return []
        # Birdeye return structure may vary; try common keys
        tokens = []
        if isinstance(data.get("data"), dict) and "tokens" in data["data"]:
            tokens = data["data"]["tokens"]
        elif isinstance(data.get("tokens"), list):
            tokens = data["tokens"]
        # Flatten to match dexscreener-like minimal fields if possible
        result = []
        for t in tokens[:limit]:
            # Make a normalized, minimal pair-like object for analyzer
            base_token = {
                "address": t.get("address") or t.get("mint") or t.get("tokenAddress"),
                "name": t.get("name"),
                "symbol": t.get("symbol"),
            }
            pair = {
                "baseToken": base_token,
                "chainId": chain,
                "dexId": "birdeye",
                "pairAddress": t.get("pair") or t.get("address") or base_token["address"],
                "url": t.get("url") or "",
                "liquidity": {"usd": t.get("liquidity", 0)},
                "volume": {"h24": t.get("volume24h", 0)},
                "marketCap": t.get("marketCap", 0),
                "priceChange": {"h24": t.get("change24h", 0)},
                # birdeye tokens rarely have pairCreatedAt in same format; we'll leave missing
            }
            result.append(pair)
        print(f"Got {len(result)} tokens from Birdeye")
        return result
    except Exception as e:
        print(f"Birdeye fetch error: {e}")
        return []

# ============= Utilities =============
def calculate_token_age(pair_created_at) -> Optional[float]:
    """Calculate token age in hours. Accepts timestamps in seconds or milliseconds."""
    if not pair_created_at:
        return None
    try:
        # If it's milliseconds (common), detect by large value
        ts = float(pair_created_at)
        # heuristics: if > 10**11 treat as ms (since 2001 in seconds is ~1e9)
        if ts > 1e11:
            created = datetime.fromtimestamp(ts / 1000.0)
        elif ts > 1e9:
            # likely seconds
            created = datetime.fromtimestamp(ts)
        else:
            # fallback treat as ms
            created = datetime.fromtimestamp(ts / 1000.0)
        age_hours = (datetime.now() - created).total_seconds() / 3600.0
        return age_hours
    except Exception:
        return None

def check_rugcheck(token_address: str, chain: str = "solana") -> Optional[Dict[str, Any]]:
    """Check token safety using RugCheck API (Solana only)"""
    if chain.lower() != "solana" or not token_address:
        return None
    try:
        url = f"{RUGCHECK_BASE}/tokens/{token_address}/report"
        data = http_get(url, timeout=8, retries=1, backoff=0.2)
        if not data:
            return None
        score = data.get("score", 0)
        return {
            "risk_score": score,
            "risks": data.get("risks", []),
            "is_safe": score > 50
        }
    except Exception:
        return None

# ============= Analyzer =============
def analyze_token(pair: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
    """Analyze a single token pair against criteria"""
    info = pair.get("info", {}) or {}
    socials = info.get("socials", []) or []
    twitter_url = None
    telegram_url = None
    discord_url = None
    website_url = None

    for social in socials:
        social_type = (social.get("type") or "").lower()
        social_url = social.get("url") or ""
        if social_type == "twitter":
            twitter_url = social_url
        elif social_type == "telegram":
            telegram_url = social_url
        elif social_type == "discord":
            discord_url = social_url

    websites = info.get("websites") or []
    if websites and isinstance(websites, list) and len(websites) > 0:
        # websites may be list of strings or list of dicts
        first = websites[0]
        if isinstance(first, dict):
            website_url = first.get("url") or ""
        elif isinstance(first, str):
            website_url = first

    token_address = (pair.get("baseToken") or {}).get("address")
    token_name = (pair.get("baseToken") or {}).get("name")
    token_symbol = (pair.get("baseToken") or {}).get("symbol")

    results = {
        "pass": True,
        "reasons": [],
        "warnings": [],
        "token": {
            "address": token_address,
            "name": token_name,
            "symbol": token_symbol,
            "chain": pair.get("chainId"),
            "dex": pair.get("dexId"),
            "pair_address": pair.get("pairAddress"),
            "url": pair.get("url"),
            "twitter": twitter_url,
            "telegram": telegram_url,
            "discord": discord_url,
            "website": website_url
        },
        "metrics": {}
    }

    # Extract metrics with safe defaults
    def safe_float(x):
        try:
            return float(x or 0)
        except Exception:
            return 0.0

    liquidity_usd = safe_float((pair.get("liquidity") or {}).get("usd", 0))
    volume_24h = safe_float((pair.get("volume") or {}).get("h24", 0))
    # Some providers put marketCap at top-level; ensure numeric
    marketcap = safe_float(pair.get("marketCap", 0))
    price_change_24h = safe_float((pair.get("priceChange") or {}).get("h24", 0) or pair.get("priceChange", 0) or 0)
    pair_created_at = pair.get("pairCreatedAt") or pair.get("createdAt") or pair.get("timestamp")

    results["metrics"].update({
        "liquidity_usd": liquidity_usd,
        "volume_24h": volume_24h,
        "marketcap": marketcap,
        "price_change_24h": price_change_24h,
        "fdv": pair.get("fdv")
    })

    # Liquidity checks
    if liquidity_usd < config["min_liquidity_usd"]:
        results["pass"] = False
        results["reasons"].append(f"Liquidity too low: ${liquidity_usd:,.0f}")

    if liquidity_usd > config["max_liquidity_usd"]:
        # Not always a fail but in your original logic it's treated as fail
        results["pass"] = False
        results["reasons"].append(f"Liquidity too high: ${liquidity_usd:,.0f}")

    # Volume checks
    if volume_24h < config["min_24h_volume_usd"]:
        results["pass"] = False
        results["reasons"].append(f"Volume too low: ${volume_24h:,.0f}")

    # Vol/Liq ratio
    if liquidity_usd > 0:
        vol_liq_ratio = volume_24h / liquidity_usd
        results["metrics"]["vol_liq_ratio"] = vol_liq_ratio
        if vol_liq_ratio < config["min_volume_to_liquidity_ratio"]:
            results["pass"] = False
            results["reasons"].append(f"Vol/Liq ratio too low: {vol_liq_ratio:.2f}")
        if vol_liq_ratio > config["max_volume_to_liquidity_ratio"]:
            results["warnings"].append(f"Vol/Liq ratio high: {vol_liq_ratio:.2f} (possible wash/bot)")

    # Market cap checks
    if marketcap > 0:
        if marketcap < config["min_marketcap_usd"]:
            results["pass"] = False
            results["reasons"].append(f"Market cap too low: ${marketcap:,.0f}")
        if marketcap > config["max_marketcap_usd"]:
            results["pass"] = False
            results["reasons"].append(f"Market cap too high: ${marketcap:,.0f}")
    else:
        results["warnings"].append("Market cap data not available")

    # Age checks
    if pair_created_at:
        age_hours = calculate_token_age(pair_created_at)
        if age_hours is not None:
            results["metrics"]["age_hours"] = age_hours
            results["metrics"]["age_days"] = age_hours / 24.0
            if age_hours < config["min_age_hours"]:
                results["pass"] = False
                results["reasons"].append(f"Too new: {age_hours:.1f} hours old")
            if age_hours > config["max_age_hours"]:
                results["pass"] = False
                results["reasons"].append(f"Too old: {age_hours/24.0:.1f} days old")
        else:
            results["warnings"].append("Age parse failed")
    else:
        results["warnings"].append("Age data not available")

    # Price change
    if price_change_24h < config["min_24h_price_change_percent"]:
        results["pass"] = False
        results["reasons"].append(f"Price dumping: {price_change_24h:.1f}%")
    if price_change_24h > config["max_24h_price_change_percent"]:
        results["warnings"].append(f"24h change abnormally high: {price_change_24h:.1f}%")

    # Basic info checks
    if not website_url:
        results["warnings"].append("No website listed")
    if not socials:
        results["warnings"].append("No social links")

    return results

# ============= Main scanner =============
def scan_tokens(config: Dict[str, Any]):
    print("\n" + "="*60)
    print("MEMECOIN SCANNER STARTED")
    print("="*60)
    print(f"\nConfiguration:")
    print(f"  Chain: {config['chain']}")
    print(f"  Min Liquidity: ${config['min_liquidity_usd']:,}")
    print(f"  Min Volume: ${config['min_24h_volume_usd']:,}")
    print(f"  Min Market Cap: ${config['min_marketcap_usd']:,}")
    print(f"  Age Range: {config['min_age_hours']}-{config['max_age_hours']} hours")
    print("\n")

    # Fetch tokens (primary)
    tokens = get_top_tokens(config["chain"], config["scan_limit"])

    # Fallback to Birdeye when Dexscreener returns little/no data (common for some Solana windows)
    if (not tokens or len(tokens) < 50) and config["chain"].lower() == "solana":
        print("⚠️ Dexscreener returned few tokens — trying Birdeye fallback...")
        be_tokens = get_birdeye_tokens(config["chain"], limit=max(0, config["scan_limit"] - len(tokens)))
        # append unique by pair_address
        for t in be_tokens:
            pa = t.get("pairAddress")
            if pa and all(existing.get("pairAddress") != pa for existing in tokens):
                tokens.append(t)
        print(f"After Birdeye fallback, total tokens: {len(tokens)}")

    if not tokens:
        print("No tokens found to analyze")
        return

    # Analyze each token
    passed_tokens = []
    failed_tokens = []

    print(f"\nAnalyzing {len(tokens)} tokens...\n")

    for i, pair in enumerate(tokens, 1):
        token_name = (pair.get("baseToken") or {}).get("symbol", "UNKNOWN")
        print(f"[{i}/{len(tokens)}] Analyzing {token_name}...", end=" ")

        try:
            result = analyze_token(pair, config)

            # Additional RugCheck for Solana if available and token passed filters so far
            if config["chain"].lower() == "solana" and result["pass"]:
                token_address = result["token"]["address"]
                if token_address:
                    rugcheck = check_rugcheck(token_address, chain="solana")
                    if rugcheck:
                        result["rugcheck"] = rugcheck
                        if not rugcheck["is_safe"]:
                            result["warnings"].append(f"RugCheck score: {rugcheck['risk_score']}/100")

            if result["pass"]:
                print("PASSED")
                passed_tokens.append(result)
            else:
                reason_summary = result["reasons"][0] if result["reasons"] else "Unknown"
                print(f"FAILED ({reason_summary})")
                failed_tokens.append(result)
        except Exception as e:
            print(f"ERROR during analysis: {e}")
            # treat as failed with reason
            failed_tokens.append({
                "pass": False,
                "reasons": [f"Analysis error: {e}"],
                "token": {"symbol": token_name, "name": None, "address": pair.get("pairAddress")},
                "metrics": {}
            })

        # Rate limiting
        time.sleep(0.15)

    # Display results
    print("\n" + "="*60)
    print(f"RESULTS: {len(passed_tokens)} tokens passed, {len(failed_tokens)} failed")
    print("="*60)

    if passed_tokens:
        print(f"\nPASSED TOKENS ({len(passed_tokens)}):\n")
        for i, result in enumerate(passed_tokens, 1):
            token = result["token"]
            metrics = result["metrics"]
            print(f"{i}. {token.get('symbol')} ({token.get('name')})")
            print(f"   Chain: {token.get('chain')} | DEX: {token.get('dex')}")
            print(f"   Token Address: {token.get('address')}")
            print(f"   Pair Address: {token.get('pair_address')}")
            print(f"   Liquidity: ${metrics.get('liquidity_usd', 0):,.0f}")
            print(f"   Volume 24h: ${metrics.get('volume_24h', 0):,.0f}")
            print(f"   Market Cap: ${metrics.get('marketcap', 0):,.0f}")
            if 'vol_liq_ratio' in metrics:
                print(f"   Vol/Liq Ratio: {metrics['vol_liq_ratio']:.2f}x")
            if 'age_days' in metrics:
                print(f"   Age: {metrics['age_days']:.1f} days")
            if 'price_change_24h' in metrics:
                change = metrics['price_change_24h']
                print(f"   24h Change: {change:+.1f}%")
            if result.get("rugcheck"):
                rc = result["rugcheck"]
                print(f"   RugCheck Score: {rc.get('risk_score')}/100")
            if result["warnings"]:
                print(f"   Warnings: {', '.join(result['warnings'])}")
            print(f"   DEXScreener / Source URL: {token.get('url')}")
            if token.get('twitter'):
                print(f"   Twitter: {token.get('twitter')}")
            if token.get('telegram'):
                print(f"   Telegram: {token.get('telegram')}")
            if token.get('discord'):
                print(f"   Discord: {token.get('discord')}")
            if token.get('website'):
                print(f"   Website: {token.get('website')}")
            print()
    else:
        print("\nNo tokens passed the filters.")

    # Show sample of failed tokens if enabled
    if config.get("show_failed_reasons") and failed_tokens:
        max_show = min(config.get("max_failed_to_show", 10), len(failed_tokens))
        print(f"\nSample of Failed Tokens (showing {max_show} of {len(failed_tokens)}):\n")
        for i, result in enumerate(failed_tokens[:max_show], 1):
            token = result.get("token", {})
            metrics = result.get("metrics", {})
            print(f"{i}. {token.get('symbol') or token.get('address')} - Reasons:")
            for reason in result.get("reasons", []):
                print(f"   - {reason}")
            print(f"   Metrics: Liq=${metrics.get('liquidity_usd', 0):,.0f}, Vol=${metrics.get('volume_24h', 0):,.0f}, MC=${metrics.get('marketcap', 0):,.0f}")
            if 'age_days' in metrics:
                print(f"   Age: {metrics['age_days']:.1f} days")
            if result.get("warnings"):
                print(f"   Warnings: {', '.join(result['warnings'])}")
            print()

    print("\nDISCLAIMER: This is not financial advice. Always DYOR!")

if __name__ == "__main__":
    scan_tokens(CONFIG)
