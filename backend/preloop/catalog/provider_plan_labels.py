"""Device label aliases keyed by provider and subscription catalog plan."""

DEVICE_LABELS = {
    "anthropic": {
        "claude_pro": ("pro", "claude_pro"),
        "claude_max": ("max", "claude_max"),
        "claude_ultra": ("ultra", "claude_ultra"),
        "claude_team": ("team", "claude_team"),
    },
    "openai": {
        "chatgpt_plus": ("plus",),
        "chatgpt_pro": ("pro",),
        "chatgpt_business": ("business", "team"),
    },
}
