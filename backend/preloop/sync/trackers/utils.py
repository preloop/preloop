"""
Utility functions for tracker implementations.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from functools import wraps
from typing import Any, Callable, List, Mapping, Optional, Type, Union
from urllib.parse import unquote

from ..exceptions import (
    InvalidTrackerIdError,
    ReviewedCommitMovedError,
    TrackerResponseError,
)

logger = logging.getLogger(__name__)

# Constants for common API limits and defaults
JIRA_MAX_COMMENTS_PER_ISSUE = 20
JIRA_MAX_CHANGELOG_ITEMS = 40
GITHUB_DEFAULT_PAGE_SIZE = 100
GITLAB_DEFAULT_PAGE_SIZE = 100
JIRA_DEFAULT_PAGE_SIZE = 100
MAX_RETRY_ATTEMPTS = 3
DEFAULT_RETRY_DELAY = 1.0

# HTTP Status Code Constants
HTTP_STATUS_OK = 200
HTTP_STATUS_CREATED = 201
HTTP_STATUS_NO_CONTENT = 204
HTTP_STATUS_NOT_MODIFIED = 304
HTTP_STATUS_UNAUTHORIZED = 401
HTTP_STATUS_NOT_FOUND = 404
HTTP_STATUS_CONFLICT = 409
HTTP_STATUS_UNPROCESSABLE_ENTITY = 422

# HTTP Status Code Ranges
HTTP_SUCCESS_MIN = 200
HTTP_SUCCESS_MAX = 299


@dataclass(frozen=True)
class ConditionalResponse:
    """One conditional GET: 200 with a body, or 304 with none.

    Attributes:
        status: ``200`` or ``304``.
        body: Parsed JSON (or an explicitly streamed response) on 200, None on 304.
        etag: The validator to send as ``If-None-Match`` next time; on 304
            the one that was sent when the provider repeats none.
        headers: Response metadata when exposed by the tracker client.
    """

    status: int
    body: Any
    etag: Optional[str]
    headers: Mapping[str, str] = field(default_factory=dict)

    @property
    def not_modified(self) -> bool:
        """Whether the provider confirmed the cached representation."""
        return self.status == HTTP_STATUS_NOT_MODIFIED


def parse_retry_after(
    headers: Mapping[str, str], *, now: Optional[float] = None
) -> Optional[float]:
    """Seconds a throttled provider asked the caller to wait.

    Reads ``Retry-After`` (delta seconds or an HTTP date), then the GitHub
    and GitLab reset headers (``x-ratelimit-reset`` / ``ratelimit-reset``,
    epoch seconds). Header names are matched case-insensitively.

    Args:
        headers: Response headers.
        now: Current epoch seconds; defaults to the wall clock.

    Returns:
        A non-negative wait in seconds, or None when no header names one.
    """
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    current = time.time() if now is None else now
    raw = lowered.get("retry-after", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            try:
                return max(0.0, parsedate_to_datetime(raw).timestamp() - current)
            except (TypeError, ValueError):
                pass
    for name in ("x-ratelimit-reset", "ratelimit-reset"):
        reset = lowered.get(name, "").strip()
        if reset:
            try:
                return max(0.0, float(reset) - current)
            except ValueError:
                continue
    return None


def rate_limit_delay(error: BaseException) -> Optional[float]:
    """The wait a tracker error asks for, or None when it is not throttling.

    A 429, or any tracker error that carries a provider ``retry_after``, is
    throttling. A throttled error without a hint returns 0.0 so callers can
    still apply their own floor.
    """
    retry_after = getattr(error, "retry_after", None)
    if retry_after is not None:
        return float(retry_after)
    if getattr(error, "status_code", None) == 429:
        return 0.0
    return None


def is_http_error(error: Exception, status_code: int) -> bool:
    """
    Standardized HTTP error detection across different tracker clients.

    Args:
        error: The exception to check
        status_code: The HTTP status code to check for

    Returns:
        True if the error indicates the specified HTTP status code
    """
    # Check if error has response_code attribute (python-gitlab style)
    if hasattr(error, "response_code") and error.response_code == status_code:
        return True

    # Check if error has status_code attribute (requests style)
    if hasattr(error, "status_code") and error.status_code == status_code:
        return True

    # Check if error has response with status_code (httpx style)
    if hasattr(error, "response") and hasattr(error.response, "status_code"):
        if error.response.status_code == status_code:
            return True

    # Check if status code appears in string representation (as a fallback)
    # Use word boundaries to avoid false positives from memory addresses
    error_str = str(error)
    status_str = str(status_code)

    # Common patterns in error messages:
    # - "404 Not Found"  -> starts with code followed by space
    # - "Error 404: "    -> code followed by colon
    # - "status 404 "    -> code surrounded by spaces
    if (
        error_str.startswith(f"{status_str} ")
        or error_str.startswith(f"{status_str}:")
        or f" {status_str} " in error_str
        or f" {status_str}:" in error_str
        or f":{status_str} " in error_str
        or f":{status_str}:" in error_str
    ):
        return True

    return False


def is_not_found_error(error: Exception) -> bool:
    """Check if an error indicates a 404 Not Found response."""
    return is_http_error(error, HTTP_STATUS_NOT_FOUND)


def is_authentication_error(error: Exception) -> bool:
    """Check if an error indicates a 401 Unauthorized response."""
    return is_http_error(error, HTTP_STATUS_UNAUTHORIZED)


def is_conflict_error(error: Exception) -> bool:
    """Check if an error indicates a 409 Conflict response."""
    return is_http_error(error, HTTP_STATUS_CONFLICT)


def require_number(value: object, what: str) -> str:
    """Return an id that is a positive whole number, as path text.

    Args:
        value: Id as the caller passed it.
        what: Name of the object, used in the error.

    Returns:
        The digits, safe to place in a request path.

    Raises:
        InvalidTrackerIdError: The value is anything else.
    """
    text = "" if isinstance(value, bool) else str(value).strip()
    if not re.fullmatch(r"[1-9][0-9]*", text):
        raise InvalidTrackerIdError(f"The {what} id must be a number.")
    return text


def require_reference_number(reference: object, what: str) -> str:
    """Return the number of ``12``, ``#12``, ``owner/repo#12`` or an issue URL.

    Args:
        reference: Reference as the caller passed it.
        what: Name of the object, used in the error.

    Returns:
        The digits, safe to place in a request path.

    Raises:
        InvalidTrackerIdError: The reference does not end in a number.
    """
    return require_number(str(reference).split("/")[-1].split("#")[-1], what)


def require_token(value: object, what: str) -> str:
    """Return an id made only of letters, digits, ``-`` and ``_``.

    Args:
        value: Id as the caller passed it.
        what: Name of the object, used in the error.

    Returns:
        The id, safe to place in a request path.

    Raises:
        InvalidTrackerIdError: The value has any other character.
    """
    text = str(value).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise InvalidTrackerIdError(f"The {what} id is not valid.")
    return text


def require_commit_prefix(value: object) -> str:
    """Return a commit id of at least seven hex digits, in lower case.

    Args:
        value: Commit id as the caller passed it.

    Returns:
        The full or shortened commit id.

    Raises:
        InvalidTrackerIdError: The value is anything else.
    """
    text = str(value).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,64}", text):
        raise InvalidTrackerIdError(
            "The commit id must be the full id, or its first 7 or more digits."
        )
    return text


def check_request_path(path: str) -> None:
    """Refuse a request path that would not reach the address it spells.

    HTTP clients fold ``..`` away and cut the path at ``#`` before sending, so
    such a path names a different object than the one the caller built.

    Args:
        path: Path, or absolute URL, with an optional query string.

    Raises:
        InvalidTrackerIdError: The path is ambiguous.
    """
    plain = path.split("?", 1)[0]
    decoded = unquote(plain)
    if (
        "#" in plain
        or "\\" in decoded
        or any(ord(character) < 32 for character in decoded)
        or any(part in (".", "..") for part in decoded.split("/"))
    ):
        raise InvalidTrackerIdError("The request path is not valid.")


def async_retry(
    max_attempts: int = MAX_RETRY_ATTEMPTS,
    delay: float = DEFAULT_RETRY_DELAY,
    exceptions: Union[Type[Exception], tuple] = Exception,
    backoff_factor: float = 1.0,
    non_retryable: tuple[type[Exception], ...] = (),
):
    """
    Async retry decorator for handling transient failures.

    Args:
        max_attempts: Maximum number of retry attempts
        delay: Initial delay between retries in seconds
        exceptions: Exception types to retry on
        backoff_factor: Multiplier for delay after each retry
        non_retryable: Failures that should propagate immediately.
    """

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def wrapper(*args, **kwargs):
            current_delay = delay
            last_exception = None

            for attempt in range(max_attempts):
                try:
                    return await func(*args, **kwargs)
                except (
                    InvalidTrackerIdError,
                    ReviewedCommitMovedError,
                    *non_retryable,
                ):
                    raise
                except exceptions as e:
                    last_exception = e
                    if attempt == max_attempts - 1:
                        # Last attempt, re-raise the exception
                        raise

                    logger.warning(
                        f"Attempt {attempt + 1}/{max_attempts} failed for {func.__name__}: {type(e).__name__}. Retrying in {current_delay}s..."
                    )
                    await asyncio.sleep(current_delay)
                    current_delay *= backoff_factor

            # Unreachable if max_attempts >= 1; keep mypy/CodeQL happy.
            if last_exception is not None:
                raise last_exception
            raise RuntimeError(
                f"retry_async exhausted without an exception for {func.__name__}"
            )

        return wrapper

    return decorator


def extract_repo_name_from_url(url: str) -> Optional[str]:
    """
    Extract repository name from various Git URL formats.

    Args:
        url: Git repository URL

    Returns:
        Repository name in 'owner/repo' format, or None if parsing fails
    """
    import re

    patterns = [
        r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$",
        r"gitlab\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$",
    ]

    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)

    return None


def truncate_description(description: str, max_length: int) -> str:
    """
    Truncate a description to fit within database constraints.

    Args:
        description: The original description
        max_length: Maximum allowed length

    Returns:
        Truncated description with indicator if truncation occurred
    """
    if not description or len(description) <= max_length:
        return description

    truncation_indicator = "... [content truncated]"
    available_length = max_length - len(truncation_indicator)

    if available_length <= 0:
        return truncation_indicator[:max_length]

    return description[:available_length] + truncation_indicator


def normalize_datetime_string(dt_str: str) -> str:
    """
    Normalize datetime strings from different APIs to ISO format.

    Args:
        dt_str: Datetime string in various formats

    Returns:
        Normalized ISO format datetime string
    """
    from datetime import datetime

    # Common patterns from different APIs
    patterns = [
        "%Y-%m-%dT%H:%M:%S.%fZ",  # GitHub format
        "%Y-%m-%dT%H:%M:%S.%f%z",  # Jira format with timezone
        "%Y-%m-%dT%H:%M:%SZ",  # Simple ISO format
        "%Y-%m-%dT%H:%M:%S%z",  # ISO with timezone
    ]

    for pattern in patterns:
        try:
            dt = datetime.strptime(dt_str, pattern)
            return dt.isoformat()
        except ValueError:
            continue

    # If no pattern matches, return as-is
    logger.warning(f"Could not normalize datetime string: {dt_str}")
    return dt_str


def safe_dict_get(data: dict, keys: List[str], default: Any = None) -> Any:
    """
    Safely navigate nested dictionary structures.

    Args:
        data: The dictionary to navigate
        keys: List of keys to traverse (e.g., ['user', 'profile', 'name'])
        default: Default value if any key is missing

    Returns:
        The value at the nested path, or default if not found
    """
    current = data
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def request_failure(
    action: str, identifier: str, error: Exception, log: logging.Logger
) -> TrackerResponseError:
    """Log a failed provider call and wrap it without losing the response.

    A 404 is an answer about what the caller named, so it is only a warning.

    Args:
        action: What was attempted, for example "update pull request".
        identifier: Number of the object acted on.
        error: The failure to wrap.
        log: Logger of the calling tracker.

    Returns:
        The error to raise, with the provider status and throttle delay.
    """
    status_code = getattr(error, "status_code", None)
    log.log(
        logging.WARNING if status_code == 404 else logging.ERROR,
        f"Failed to {action} {identifier}: {type(error).__name__}",
    )
    return TrackerResponseError(
        f"Failed to {action}: {error}",
        status_code=status_code,
        retry_after=getattr(error, "retry_after", None),
    )
