from __future__ import annotations

AUTOMATED_MARKERS = (
    "api-services-support",
    "To discuss automated access to Amazon data",
)
CAPTCHA_MARKERS = (
    "Enter the characters you see below",
    "Sorry, we just need to make sure you're not a robot",
)
WAF_MARKERS = (
    "awsWafCookieDomainList",
    "challenge-container",
)
BLOCK_KINDS = frozenset({"automated_access", "captcha", "waf_challenge", "rate_limited", "soft_block"})
COOLDOWN_LADDER = (900, 3600, 21600, 86400)
CAPTCHA_MIN_COOLDOWN = 21600
ERROR_COOLDOWN = 900
ERROR_COOLDOWN_AFTER = 3
SOFT_BLOCK_MAX_BYTES = 20000


def classify(status: int, body: str) -> str:
    if status == 404:
        return "not_found"
    if any(marker in body for marker in AUTOMATED_MARKERS):
        return "automated_access"
    if any(marker in body for marker in CAPTCHA_MARKERS):
        return "captcha"
    if status == 200 and "productTitle" in body:
        return "ok"
    if status == 202 or any(marker in body for marker in WAF_MARKERS):
        return "waf_challenge"
    if status in (429, 503):
        return "rate_limited"
    if status == 0:
        return "transport"
    if status >= 500:
        return "http_error"
    if status == 200:
        return "soft_block" if len(body) < SOFT_BLOCK_MAX_BYTES else "invalid"
    return "http_error"


def is_block(kind: str) -> bool:
    return kind in BLOCK_KINDS


def cooldown_seconds(kind: str, consecutive_blocks: int) -> int:
    index = min(max(consecutive_blocks, 1) - 1, len(COOLDOWN_LADDER) - 1)
    seconds = COOLDOWN_LADDER[index]
    if kind == "captcha":
        seconds = max(seconds, CAPTCHA_MIN_COOLDOWN)
    return seconds
