from fastapi import Response


def set_no_store_headers(response: Response) -> None:
    """Prevent shared or browser caching of authenticated/private responses."""
    response.headers["Cache-Control"] = "no-store, private"


def set_public_cache_headers(
    response: Response,
    *,
    max_age_seconds: int = 30,
    stale_while_revalidate_seconds: int = 180,
) -> None:
    """Allow short-lived public caching with stale-while-revalidate on anonymous discovery."""
    response.headers["Cache-Control"] = (
        f"public, max-age={max_age_seconds}, "
        f"stale-while-revalidate={stale_while_revalidate_seconds}"
    )
