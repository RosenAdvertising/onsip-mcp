"""Public failure messages. Only local constants and numeric status codes reach clients."""

RECOVERY = {
    "AUTH_FAILED": "Check the configured credentials before trying again.",
    "PERMISSION_DENIED": "Ask an administrator to check access to this operation.",
    "NOT_FOUND": "Check the identifier and scope with list_call_detail_records.",
    "VALIDATION_ERROR": "Review the supplied parameters against the tool schema.",
    "RATE_LIMITED": "Wait at least a minute before another read.",
    "UPSTREAM_ERROR": "Check service availability and verify any write before repeating it.",
    "TIMEOUT": "Check the outcome before repeating the request.",
    "UNSUPPORTED": "Choose a supported operation from the capabilities resource.",
}

_CODES = {
    400: "VALIDATION_ERROR",
    401: "AUTH_FAILED",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    405: "UNSUPPORTED",
    408: "TIMEOUT",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    501: "UNSUPPORTED",
    504: "TIMEOUT",
}


def http_error(status: int, *, retried: bool = False) -> str:
    code = _CODES.get(status, "UPSTREAM_ERROR")
    detail = f"OnSIP returned HTTP {status}"
    if status == 429:
        detail += " after retries" if retried else " without retries"
    return f"{code}: {detail}. {RECOVERY[code]}"


def network_error(timeout: bool) -> str:
    if timeout:
        return f"TIMEOUT: The OnSIP request timed out. {RECOVERY['TIMEOUT']}"
    return f"UPSTREAM_ERROR: The OnSIP network request failed. {RECOVERY['UPSTREAM_ERROR']}"
