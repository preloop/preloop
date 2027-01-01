"""
Custom exceptions for preloop.sync.
"""


class PreloopSyncError(Exception):
    """Base exception for all Preloop Sync errors."""

    pass


class ConfigurationError(PreloopSyncError):
    """Raised when there's an issue with the configuration."""

    pass


class DatabaseError(PreloopSyncError):
    """Raised when there's an issue with the database operations."""

    pass


class TrackerError(PreloopSyncError):
    """Base exception for all tracker-related errors."""

    pass


class TrackerAuthenticationError(TrackerError):
    """Raised when there's an authentication issue with a tracker."""

    pass


class TrackerConnectionError(TrackerError):
    """Raised when there's a connection issue with a tracker."""

    pass


class TrackerRateLimitError(TrackerError):
    """Raised when a tracker API rate limit is hit.

    `retry_after` is the provider's advised wait in seconds (``Retry-After``
    or a rate-limit reset header), or None when the response named none.
    """

    def __init__(self, *args: object, retry_after: float | None = None) -> None:
        super().__init__(*args)
        self.status_code = 429
        self.retry_after = retry_after


class TrackerResponseError(TrackerError):
    """Raised when a tracker API returns an error response.

    `status_code` carries the provider status when the raising call site knows
    it, so callers can branch on the response structurally instead of parsing
    the message. It stays None for the call sites that only have a message.
    """

    def __init__(
        self,
        *args: object,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(*args)
        self.status_code = status_code
        # Provider-advised wait in seconds on a throttled response, else None.
        self.retry_after = retry_after


class InvalidTrackerIdError(TrackerResponseError):
    """An id or path cannot name a provider object, so no request was sent.

    Sending it again cannot help, so retries skip this error.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=400)


class ReviewedCommitMovedError(TrackerResponseError):
    """The pull request has commits that the approving review did not cover.

    No approval was sent. Sending it again cannot help, so retries skip this
    error.

    Attributes:
        head_sha: The newest commit of the pull request.
    """

    def __init__(self, reviewed_sha: str, head_sha: str) -> None:
        super().__init__(
            f"The reviewed commit {reviewed_sha} is no longer the newest commit. "
            f"The head is now {head_sha}.",
            status_code=409,
        )
        self.reviewed_sha = reviewed_sha
        self.head_sha = head_sha


class TrackerPermissionError(TrackerResponseError):
    """Provider explicitly denied permission, excluding throttling/auth failures."""


class EmbeddingError(PreloopSyncError):
    """Raised when there's an issue with generating embeddings."""

    pass


class TrackerIssueIsPullRequestError(TrackerResponseError):
    """The issues API returned a pull request instead of an issue."""
