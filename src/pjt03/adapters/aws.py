"""Short AWS requests. Model inference and monitoring have separate timeouts."""

from botocore.config import Config


def short_request_config() -> Config:
    return Config(
        retries={"total_max_attempts": 1},
        proxies={},
        connect_timeout=2,
        read_timeout=5,
        ignore_configured_endpoint_urls=True,
    )
