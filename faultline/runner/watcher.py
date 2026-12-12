from collections.abc import Callable


def watch(
    execute: Callable[[], tuple[int, str | None, str | None]],
    review_failure: Callable[[int, str | None, str | None], bool],
) -> int:
    """Retry only after the failure reviewer reports an applied patch."""
    while True:
        status, stdout, stderr = execute()
        if status == 0 or not review_failure(status, stdout, stderr):
            return status
