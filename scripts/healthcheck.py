"""Ask the running service whether it is ready to trade.

    uv run python scripts/healthcheck.py
    HEALTHCHECK_URL=http://api:8080/api/v1/health/ready uv run python scripts/healthcheck.py

Exit code 0 means every dependency answered; 1 means it did not, and the
response body is printed so the reason is visible in `docker inspect` or a
Kubernetes event rather than hidden behind a bare status code.

No project imports on purpose: this runs inside a container where the only
guarantee is the interpreter, and a healthcheck that fails because of an import
is worse than no healthcheck.
"""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8080/api/v1/health/ready"
TIMEOUT_SECONDS = 5.0


def main() -> int:
    url = os.environ.get("HEALTHCHECK_URL", DEFAULT_URL)
    if not url.startswith(("http://", "https://")):
        print(f"not ready: refusing a non-HTTP healthcheck URL: {url}", file=sys.stderr)
        return 1
    try:
        # The scheme is checked above; S310 is about arbitrary schemes.
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            body = response.read().decode("utf-8", errors="replace")
            if response.status == 200:
                return 0
            print(f"not ready: HTTP {response.status}\n{body}", file=sys.stderr)
            return 1
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        print(f"not ready: HTTP {exc.code}\n{detail}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"not ready: {url}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
