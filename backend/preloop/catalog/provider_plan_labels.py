"""Device label aliases keyed by provider and subscription catalog plan."""

DEVICE_LABELS = {
    "anthropic": {
        "claude_pro": ("pro", "claude_pro", "claude pro"),
        "claude_max": ("max", "claude_max", "claude max"),
        "claude_ultra": ("ultra", "claude_ultra", "claude ultra"),
        "claude_team": ("team", "claude_team", "claude team"),
    },
    "openai": {
        "chatgpt_plus": ("plus", "chatgpt plus"),
        "chatgpt_pro": ("pro", "chatgpt pro"),
        "chatgpt_business": ("business", "team", "chatgpt business"),
    },
}
